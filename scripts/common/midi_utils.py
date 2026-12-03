"""MIDI SMF 変換・クリップ長整合反映・セッションテンポ取得・上書き削除の共通基盤モジュール。"""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import mido

from scripts.common.soundcraft_client import SoundCraftClient

DEFAULT_TICKS_PER_QUARTER = 960
WORK_DIR = Path(__file__).resolve().parents[2] / "work"


def parse_tempo_events_from_session(session: dict[str, Any]) -> list[tuple[int, float]]:
    """セッションのテンポマップを (sample_pos, bpm) の昇順リストとして返す。"""
    raw = session.get("tempo", [])
    events: list[tuple[int, float]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            at = int(item.get("at", 0))
            bpm = max(10.0, float(item.get("bpm", 120.0)))
            events.append((at, bpm))
    if not events:
        return [(0, 120.0)]
    events.sort(key=lambda x: x[0])
    if events[0][0] > 0:
        events.insert(0, (0, events[0][1]))
    return events


def get_session_effective_bpm(
    session: dict[str, Any],
    *,
    at_sample: int | None = None,
) -> float:
    """ソート済みテンポマップから基準 BPM（または指定サンプル位置の有効 BPM）を返す。"""
    events = parse_tempo_events_from_session(session)
    if at_sample is None:
        return float(events[0][1])
    current = float(events[0][1])
    for ev_at, ev_bpm in events:
        if ev_at <= at_sample:
            current = float(ev_bpm)
        else:
            break
    return current


def get_session_meter(session: dict[str, Any]) -> tuple[int, int]:
    """セッションの先頭拍子 (numerator, denominator) を返す。"""
    meters = session.get("meter", [])
    if isinstance(meters, list) and meters:
        sorted_m = sorted(
            (m for m in meters if isinstance(m, dict)),
            key=lambda m: int(m.get("at", 0)),
        )
        if sorted_m:
            num = max(1, int(sorted_m[0].get("numerator", 4)))
            den = max(1, int(sorted_m[0].get("denominator", 4)))
            return num, den
    return 4, 4


def clear_session_tempos(
    client: SoundCraftClient,
    *,
    log_cb: Callable[[str], None] | None = None,
) -> int:
    """既存の 0 以外のテンポ変更イベントをすべて削除し、上書き反映時の残存を防ぐ。"""
    session = client.session_inspect("summary")
    tempos = session.get("tempo", [])
    if not isinstance(tempos, list):
        return 0
    # 後ろから削除してサンプル位置のずれを最小化する
    removable_ats = sorted(
        {
            int(item.get("at", 0))
            for item in tempos
            if isinstance(item, dict) and int(item.get("at", 0)) > 0
        },
        reverse=True,
    )
    removed = 0
    for at_val in removable_ats:
        res = client.execute("event.tempo_remove", {"at": at_val})
        if isinstance(res, dict) and res.get("removed", True):
            removed += 1
        else:
            removed += 1
    if removed > 0 and log_cb is not None:
        log_cb(f"既存のテンポ変更イベント {removed} 件を削除しました。")
    return removed


def clear_session_markers(
    client: SoundCraftClient,
    *,
    rulers: set[int],
    session: dict[str, Any] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> set[int]:
    """指定ルーラーの既存マーカーをすべて削除し、削除したマーカー ID 集合を返す。"""
    sess = session or client.session_inspect("full")
    existing = [
        m
        for m in sess.get("markers", [])
        if isinstance(m, dict) and int(m.get("ruler", 1)) in rulers
    ]
    removed_ids = {int(m["id"]) for m in existing if m.get("id") is not None}
    for mid in removed_ids:
        client.execute("markers.delete", {"id": mid})
    if removed_ids and log_cb is not None:
        ruler_str = "/".join(str(r) for r in sorted(rulers))
        log_cb(f"既存の Markers {ruler_str} マーカー {len(removed_ids)} 件を削除しました。")
    return removed_ids


def scale_midi_file_events(
    src_midi: str | Path,
    dst_midi: str | Path,
    *,
    factor: float,
) -> tuple[int, int]:
    """SMF 全トラックの全イベント（ノート・CC#64 等）の時刻を factor 倍にして保存する。

    Returns:
        (scaled_note_on_count, total_message_count)
    """
    if factor <= 0:
        raise ValueError("倍率は 0 より大きい値を指定してください。")

    src = Path(src_midi).expanduser().resolve()
    dst = Path(dst_midi).expanduser().resolve()
    mid = mido.MidiFile(str(src))
    out = mido.MidiFile(type=mid.type, ticks_per_beat=mid.ticks_per_beat)

    note_on_count = 0
    total_msgs = 0

    for track in mid.tracks:
        abs_tick = 0
        # (new_tick, order_priority, seq_idx, msg)
        events: list[tuple[int, int, int, mido.Message | mido.MetaMessage]] = []
        for seq_idx, msg in enumerate(track):
            abs_tick += int(msg.time)
            if msg.is_meta and msg.type == "end_of_track":
                continue
            new_tick = max(0, round(abs_tick * factor))
            if msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                prio = 1
            elif msg.type == "note_on":
                prio = 2
                note_on_count += 1
            elif msg.type == "control_change":
                prio = 0
            else:
                prio = 0
            events.append((new_tick, prio, seq_idx, msg))
            total_msgs += 1

        events.sort(key=lambda item: (item[0], item[1], item[2]))
        new_track = mido.MidiTrack()
        last_tick = 0
        for new_tick, _, _, msg in events:
            delta = max(0, new_tick - last_tick)
            new_track.append(msg.copy(time=delta))
            last_tick = new_tick
        new_track.append(mido.MetaMessage("end_of_track", time=0))
        out.tracks.append(new_track)

    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(str(dst))
    return note_on_count, total_msgs


def import_midi_file_to_soundcraft(
    client: SoundCraftClient,
    midi_path: str | Path,
    *,
    target_name: str | None = None,
    at: int = 0,
    tempo_map: bool = False,
    mute_source_track_id: int | None = None,
    copy_instrument_from_track_id: int | None = None,
    assign_colors_cb: Callable[[SoundCraftClient, list[int]], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """SMF を取り込み、トラック名・音源・固有カラー・元ミュートを一括反映する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    src = Path(midi_path).expanduser().resolve()
    res = client.execute(
        "file.import_midi",
        {"path": str(src), "at": int(at), "tempo_map": bool(tempo_map)},
    )
    created = [int(t) for t in res.get("tracks", [])] if isinstance(res, dict) else []
    if not created:
        raise RuntimeError("file.import_midi でトラックが作成されませんでした。")

    if target_name and created:
        client.execute("track.rename", {"track": created[0], "name": target_name.strip()})

    if copy_instrument_from_track_id is not None:
        with contextlib.suppress(Exception):
            with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
                preset_path = Path(tf.name)
            try:
                client.execute(
                    "track.save_preset",
                    {"track": int(copy_instrument_from_track_id), "path": str(preset_path)},
                )
                for tid in created:
                    client.execute(
                        "track.load_preset",
                        {"tracks": [tid], "path": str(preset_path)},
                    )
            finally:
                with contextlib.suppress(OSError):
                    preset_path.unlink()

    if assign_colors_cb is not None:
        assign_colors_cb(client, created)

    if mute_source_track_id is not None:
        client.execute("mix.mute", {"tracks": [int(mute_source_track_id)], "value": True})
        log(f"元トラック (id:{mute_source_track_id}) をミュートしました。")

    return created


def scale_midi_tracks_via_smf(
    client: SoundCraftClient,
    track_ids: list[int],
    *,
    factor: float,
    work_dir: Path | None = None,
    assign_colors_cb: Callable[[SoundCraftClient, list[int]], None] | None = None,
    mute_source: bool = True,
    progress_cb: Callable[[int, int], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """複数 MIDI/Instrument トラックを SMF 経由で factor 倍し、クリップ長と CC#64 を保って反映する。

    `midi.note_edit` による逐次編集と異なり `file.import_midi` (tempo_map=False) を用いるため、
    クリップ長 (`clip.length`) が自動再計算され末尾ノートの欠落や CC#64 ズレが発生しない。
    """

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if factor <= 0:
        raise ValueError("倍率は 0 より大きい値を指定してください。")
    if not track_ids:
        raise ValueError("変換対象トラックが選択されていません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    out_dir = (work_dir or WORK_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    created_tracks: list[int] = []
    total = len(track_ids)

    for idx, track_id in enumerate(track_ids, start=1):
        tr = client.track_inspect(track_id)
        if tr.get("kind") not in {"instrument", "midi"}:
            log(f"スキップ: トラック {track_id} は MIDI トラックではありません。")
            continue
        clips = tr.get("clips", [])
        if not clips:
            log(f"スキップ: トラック {track_id} にクリップがありません。")
            continue

        orig_name = str(tr.get("name", f"Track {track_id}"))
        first_start = min(int(c.get("start", 0)) for c in clips)
        exported_mid = out_dir / f"scale_src_{track_id}.mid"
        scaled_mid = out_dir / f"scale_out_{track_id}.mid"

        client.execute("file.export_midi", {"path": str(exported_mid), "tracks": [track_id]})
        note_count, total_msgs = scale_midi_file_events(
            exported_mid,
            scaled_mid,
            factor=factor,
        )
        if note_count == 0 and total_msgs == 0:
            log(f"スキップ: トラック {track_id} に変換対象の MIDI イベントがありませんでした。")
            continue

        new_name = f"{orig_name} ({factor:.4g}x)"
        created = import_midi_file_to_soundcraft(
            client,
            scaled_mid,
            target_name=new_name,
            at=first_start,
            tempo_map=False,
            mute_source_track_id=track_id if mute_source else None,
            copy_instrument_from_track_id=track_id,
            assign_colors_cb=assign_colors_cb,
            log_cb=log_cb,
        )
        created_tracks.extend(created)
        if progress_cb is not None:
            progress_cb(idx, total)
        log(
            f"トラック「{orig_name}」(id:{track_id}) のノート {note_count} 個・"
            f"イベント {total_msgs} 件を {factor:.6g} 倍で「{new_name}」(id:{created[0]}) "
            "へ反映しました。"
        )

    return created_tracks
