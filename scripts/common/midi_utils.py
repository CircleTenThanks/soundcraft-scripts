"""MIDI SMF 変換・クリップ長整合反映・セッションテンポ取得・上書き削除の共通基盤モジュール。"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import mido
import numpy as np
import soundfile as sf

from scripts.common.soundcraft_client import SoundCraftClient

DEFAULT_TICKS_PER_QUARTER = 960
PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORK_DIR = PROJECT_ROOT / "work"
CACHE_DIR = PROJECT_ROOT / "cache"
STATE_DIR = PROJECT_ROOT / "state"


def session_tempo_tick_positions(session: dict[str, Any]) -> list[tuple[int, int, float]]:
    """セッションのテンポマップを (tick, sample_pos, bpm) の昇順リストとして返す。"""
    sr = max(1, int(session.get("sample_rate", 48000)))
    raw = session.get("tempo", [])
    if not isinstance(raw, list) or not raw:
        return [(0, 0, 120.0)]

    # SoundCraft の session.inspect("tempo") は {bpm, tick} を返す。
    # テスト等で旧形式 {bpm, at}（サンプル単位）が渡された場合も後方互換で扱う。
    if any(isinstance(item, dict) and "tick" in item for item in raw):
        tick_items: list[tuple[int, float]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            tick_val = max(0, int(item.get("tick", 0)))
            bpm = max(10.0, float(item.get("bpm", 120.0)))
            tick_items.append((tick_val, bpm))
        if not tick_items:
            return [(0, 0, 120.0)]
        tick_items.sort(key=lambda x: x[0])
        if tick_items[0][0] > 0:
            tick_items.insert(0, (0, tick_items[0][1]))

        resolved: list[tuple[int, int, float]] = []
        acc_samples = 0.0
        prev_tick = 0
        prev_bpm = tick_items[0][1]
        for tick_val, bpm in tick_items:
            if tick_val > prev_tick:
                dt_sec = ((tick_val - prev_tick) / float(DEFAULT_TICKS_PER_QUARTER)) * (
                    60.0 / prev_bpm
                )
                acc_samples += dt_sec * sr
            resolved.append((tick_val, round(acc_samples), bpm))
            prev_tick = tick_val
            prev_bpm = bpm
        return resolved

    legacy: list[tuple[int, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        at_samp = max(0, int(item.get("at", 0)))
        bpm = max(10.0, float(item.get("bpm", 120.0)))
        legacy.append((at_samp, bpm))
    if not legacy:
        return [(0, 0, 120.0)]
    legacy.sort(key=lambda x: x[0])
    if legacy[0][0] > 0:
        legacy.insert(0, (0, legacy[0][1]))
    return [(at_samp, at_samp, bpm) for at_samp, bpm in legacy]


def parse_tempo_events_from_session(session: dict[str, Any]) -> list[tuple[int, float]]:
    """セッションのテンポマップを (sample_pos, bpm) の昇順リストとして返す。"""
    return [(sample_pos, bpm) for _tick, sample_pos, bpm in session_tempo_tick_positions(session)]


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
    positions = session_tempo_tick_positions(session)
    # event.tempo_remove の `at` は整数指定時にサンプル位置として解釈されるため、
    # サンプル位置へ換算した上で後ろのイベントから順に削除して後続ずれを防ぐ
    targets = sorted(
        {(tick_val, sample_pos) for tick_val, sample_pos, _bpm in positions if tick_val > 0},
        key=lambda x: x[0],
        reverse=True,
    )
    removed = 0
    failed_ticks: list[int] = []
    for tick_val, sample_pos in targets:
        deleted = False
        # 端数丸めによる ±1〜2 サンプル差を吸収して確実に該当 tick を削除する
        for delta in (0, -1, 1, -2, 2):
            probe = max(1, sample_pos + delta)
            res = client.execute("event.tempo_remove", {"at": probe})
            if isinstance(res, dict) and res.get("removed") is True:
                removed += 1
                deleted = True
                break
        if not deleted:
            failed_ticks.append(tick_val)
    if removed > 0 and log_cb is not None:
        log_cb(f"既存のテンポ変更イベント {removed} 件を削除しました。")
    if failed_ticks and log_cb is not None:
        log_cb(
            "警告: 一部の既存テンポイベントを削除できませんでした "
            f"(tick={failed_ticks})。\n"
            "SoundCraft 上で不要なテンポマーカーが残っていないか確認してください。"
        )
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

    out_dir = (work_dir or CACHE_DIR).resolve()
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


_MACOS_DLS_PATH = Path(
    "/System/Library/Components/CoreAudio.component/Contents/Resources/gs_instruments.dls"
)


def _find_piano_soundfont() -> Path | None:
    """環境変数または work/・assets/ 配下からユーザー配置のピアノ .sf2 を探索する。"""
    env_path = os.environ.get("SOUNDCRAFT_SF2_PATH", "").strip()
    if env_path:
        p = Path(env_path).expanduser()
        if p.is_file():
            return p.resolve()
    for directory in (WORK_DIR / "soundfonts", WORK_DIR, PROJECT_ROOT / "assets"):
        if directory.is_dir():
            candidates = sorted(directory.glob("*.sf2"))
            if candidates:
                return candidates[0].resolve()
    return None


def _ensure_macos_dls_renderer() -> Path | None:
    """macOS 用オフライン DLS/SF2 レンダラバイナリを準備してパスを返す。"""
    if sys.platform != "darwin":
        return None
    bin_path = CACHE_DIR / "bin" / "midi_dls_render"
    src_path = Path(__file__).resolve().parent / "midi_dls_render.swift"
    if bin_path.is_file() and (
        not src_path.is_file() or bin_path.stat().st_mtime >= src_path.stat().st_mtime
    ):
        return bin_path
    swiftc = shutil.which("swiftc")
    if not swiftc or not src_path.is_file():
        return None
    try:
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        modcache = Path(tempfile.gettempdir()) / "soundcraft_swift_modcache"
        subprocess.run(
            [
                swiftc,
                "-O",
                "-module-cache-path",
                str(modcache),
                str(src_path),
                "-o",
                str(bin_path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return bin_path if bin_path.is_file() else None
    except Exception:
        return None


def _render_with_fluidsynth(
    midi_path: Path,
    sf2_path: Path,
    out_wav: Path,
    sample_rate: int,
) -> bool:
    """FluidSynth CLI を用いて .sf2 で MIDI を WAV へレンダリングする。"""
    fs_bin = shutil.which("fluidsynth")
    if not fs_bin:
        return False
    try:
        subprocess.run(
            [
                fs_bin,
                "-ni",
                "-q",
                "-g",
                "0.8",
                "-r",
                str(int(sample_rate)),
                "-F",
                str(out_wav),
                str(sf2_path),
                str(midi_path),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        return out_wav.is_file() and out_wav.stat().st_size > 44
    except Exception:
        return False


def _render_with_macos_dls(
    shifted_notes: list[tuple[float, float, int, int]],
    total_sec: float,
    out_wav: Path,
    sample_rate: int,
    soundbank_path: Path,
) -> bool:
    """macOS AVAudioUnitSampler (DLS/SF2) を用いてピアノ音をオフライン合成する。"""
    renderer = _ensure_macos_dls_renderer()
    if renderer is None or not soundbank_path.is_file():
        return False
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".tsv", encoding="utf-8", delete=False
        ) as tmp:
            tsv_path = Path(tmp.name)
            for s_sec, e_sec, pitch, vel in shifted_notes:
                tmp.write(f"{s_sec:.6f}\t{e_sec:.6f}\t{int(pitch)}\t{int(vel)}\n")
        try:
            subprocess.run(
                [
                    str(renderer),
                    str(tsv_path),
                    str(out_wav),
                    f"{total_sec:.4f}",
                    str(int(sample_rate)),
                    str(soundbank_path),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            return out_wav.is_file() and out_wav.stat().st_size > 44
        finally:
            with contextlib.suppress(OSError):
                tsv_path.unlink()
    except Exception:
        return False


def _render_notes_python_synth(
    shifted_notes: list[tuple[float, float, int, int]],
    total_samples: int,
    sample_rate: int,
) -> np.ndarray:
    """ベロシティ連動倍音・音域別減衰・ステレオ共鳴付きのピアノシンセで波形を生成する。"""
    stereo = np.zeros((total_samples, 2), dtype=np.float32)
    att = max(1, int(0.004 * sample_rate))
    rel = max(1, int(0.045 * sample_rate))

    for s_sec, e_sec, pitch, vel in shifted_notes:
        s_idx = max(0, int(round(s_sec * sample_rate)))
        pitch_tail = 0.25 if pitch >= 72 else (0.45 if pitch >= 48 else 0.70)
        e_idx = min(total_samples, max(s_idx + 1, int(round((e_sec + pitch_tail) * sample_rate))))
        dur = e_idx - s_idx
        t = np.arange(dur, dtype=np.float32) / float(sample_rate)

        vel_norm = max(0.05, min(1.0, float(vel) / 127.0))
        bright = vel_norm**1.35
        freq = 440.0 * (2.0 ** ((pitch - 69) / 12.0))

        # ピアノ弦の非調和性 (inharmonicity) とベロシティに応じた高次倍音ロールオフ
        inharm = 0.00015 * (1.0 + max(0, pitch - 48) * 0.04)
        max_harm = min(7, max(2, int(2 + bright * 5)))
        wave = np.zeros(dur, dtype=np.float32)
        for k in range(1, max_harm + 1):
            k_freq = freq * k * float(np.sqrt(1.0 + inharm * (k * k)))
            if k_freq >= sample_rate * 0.45:
                break
            harm_weight = (1.0 / (k ** (1.9 - 0.85 * bright))) * (
                1.0 if k == 1 else (0.55 + 0.45 * bright)
            )
            wave += harm_weight * np.sin(2.0 * np.pi * k_freq * t)

        # ハンマー打鍵アタック (強打ほど短く明瞭な打鍵ノイズ成分)
        hammer_len = min(dur, max(1, int((0.006 - 0.002 * bright) * sample_rate)))
        if hammer_len > 2 and bright > 0.2:
            h_t = np.arange(hammer_len, dtype=np.float32) / float(sample_rate)
            hammer = np.sin(2.0 * np.pi * min(4500.0, freq * 3.5) * h_t) * np.exp(-h_t * 320.0)
            wave[:hammer_len] += (0.28 * bright) * hammer

        # 音域に応じた減衰カーブ (低音は長く伸び、高音は速く減衰)
        decay_rate = 1.4 + max(0.0, (pitch - 36) / 60.0) * 3.6
        env = np.exp(-t * decay_rate).astype(np.float32)
        if dur > att:
            env[:att] *= np.linspace(0.0, 1.0, att, dtype=np.float32)
        r_len = min(rel, dur)
        env[-r_len:] *= np.linspace(1.0, 0.0, r_len, dtype=np.float32)

        mono = (vel_norm**1.2 * 0.24) * env * wave
        pan = max(0.25, min(0.75, 0.5 + ((pitch - 60) / 48.0) * 0.22))
        stereo[s_idx:e_idx, 0] += mono * float(np.sqrt(1.0 - pan))
        stereo[s_idx:e_idx, 1] += mono * float(np.sqrt(pan))

    # 簡易ルーム共鳴 (17ms / 29ms の初期反射)
    d1 = int(0.017 * sample_rate)
    d2 = int(0.029 * sample_rate)
    if total_samples > d2 + 16:
        wet = np.zeros_like(stereo)
        wet[d1:, 0] += stereo[:-d1, 1] * 0.14
        wet[d2:, 1] += stereo[:-d2, 0] * 0.11
        stereo = stereo + wet

    return stereo


def render_midi_file_to_wav(
    midi_path: str | Path,
    out_wav: str | Path,
    *,
    sample_rate: int = 44100,
    trim_leading_silence_sec: float | None = 0.25,
    backend: str = "auto",
) -> tuple[Path, float]:
    """SMF (.mid) をリアルピアノ音源（SF2 / macOS DLS / 高機能シンセ）で WAV へ合成する。"""
    src = Path(midi_path).expanduser().resolve()
    out = Path(out_wav).expanduser().resolve()
    mid = mido.MidiFile(str(src))
    tpb = max(1, int(mid.ticks_per_beat))

    # テンポマップとノート収集 (秒単位)
    merged = mido.merge_tracks(mid.tracks)
    tempo_us = 500_000
    cur_sec = 0.0
    active: dict[tuple[int, int], list[tuple[float, int]]] = {}
    notes: list[tuple[float, float, int, int]] = []

    for msg in merged:
        if msg.time > 0:
            cur_sec += mido.tick2second(msg.time, tpb, tempo_us)
        if msg.is_meta and msg.type == "set_tempo":
            tempo_us = int(msg.tempo)
        elif msg.type == "note_on" and msg.velocity > 0:
            active.setdefault((msg.channel, msg.note), []).append((cur_sec, int(msg.velocity)))
        elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
            key = (msg.channel, msg.note)
            stack = active.get(key)
            if stack:
                s_sec, vel = stack.pop(0)
                notes.append((s_sec, max(s_sec + 0.05, cur_sec), int(msg.note), vel))

    for (_, pitch), stack in active.items():
        for s_sec, vel in stack:
            notes.append((s_sec, s_sec + 0.35, int(pitch), vel))

    if not notes:
        buf = np.zeros((sample_rate, 2), dtype=np.float32)
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), buf, sample_rate, subtype="PCM_24")
        return out, 1.0

    min_start = min(n[0] for n in notes)
    if trim_leading_silence_sec is None:
        shift = 0.0
    else:
        shift = max(0.0, min_start - max(0.0, float(trim_leading_silence_sec)))
    shifted_notes = [(max(0.0, s - shift), max(0.05, e - shift), p, v) for s, e, p, v in notes]
    max_end = max(e for _, e, _, _ in shifted_notes) + 0.55
    total_samples = max(sample_rate // 2, int(round(max_end * sample_rate)))
    total_sec = float(total_samples) / float(sample_rate)

    out.parent.mkdir(parents=True, exist_ok=True)
    rendered_audio: np.ndarray | None = None
    sf2_path = _find_piano_soundfont()

    # Tier 1: FluidSynth + .sf2
    if backend in {"auto", "fluidsynth"} and sf2_path is not None:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            fs_tmp = Path(tmp.name)
        try:
            if _render_with_fluidsynth(src, sf2_path, fs_tmp, sample_rate):
                data, _ = sf.read(str(fs_tmp), dtype="float32", always_2d=True)
                trim_frames = int(round(shift * sample_rate))
                if trim_frames > 0 and trim_frames < len(data):
                    data = data[trim_frames:]
                rendered_audio = data
        finally:
            with contextlib.suppress(OSError):
                fs_tmp.unlink()

    # Tier 2: macOS AVAudioUnitSampler (.sf2 または標準 gs_instruments.dls)
    if rendered_audio is None and backend in {"auto", "dls"}:
        soundbank = sf2_path if sf2_path is not None else _MACOS_DLS_PATH
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            dls_tmp = Path(tmp.name)
        try:
            if _render_with_macos_dls(shifted_notes, total_sec, dls_tmp, sample_rate, soundbank):
                data, _ = sf.read(str(dls_tmp), dtype="float32", always_2d=True)
                rendered_audio = data
        finally:
            with contextlib.suppress(OSError):
                dls_tmp.unlink()

    # Tier 3: ベロシティ連動マルチ倍音 Python ピアノシンセ
    if rendered_audio is None:
        rendered_audio = _render_notes_python_synth(shifted_notes, total_samples, sample_rate)

    peak = float(np.max(np.abs(rendered_audio))) if rendered_audio.size > 0 else 0.0
    if peak > 0.9:
        rendered_audio = rendered_audio * (0.9 / peak)
    elif 0.01 < peak < 0.65:
        rendered_audio = rendered_audio * (0.75 / peak)

    sf.write(str(out), rendered_audio, sample_rate, subtype="PCM_24")
    return out, float(len(rendered_audio)) / float(sample_rate)


def write_simple_notes_smf(
    out_path: str | Path,
    notes: list[Any],
    *,
    bpm: float = 120.0,
    beats_per_bar: int = 4,
    ticks_per_beat: int = DEFAULT_TICKS_PER_QUARTER,
) -> Path:
    """ノート列（属性または辞書）を SMF へ保存する。"""
    out = Path(out_path).expanduser().resolve()
    mid = mido.MidiFile(ticks_per_beat=ticks_per_beat)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(max(10.0, float(bpm))), time=0))
    track.append(
        mido.MetaMessage(
            "time_signature", numerator=max(1, int(beats_per_bar)), denominator=4, time=0
        )
    )

    events: list[tuple[int, int, mido.Message]] = []
    for n in notes:
        if isinstance(n, dict):
            on_t = max(0, int(n.get("abs_ticks", n.get("start_ticks", 0))))
            dur_t = max(1, int(n.get("length_ticks", 1)))
            pitch = max(0, min(127, int(n.get("pitch", 60))))
            vel = max(1, min(127, int(n.get("velocity", 80))))
        else:
            raw_on = getattr(n, "abs_ticks", None)
            if raw_on is None:
                raw_on = getattr(n, "start_ticks", 0)
            on_t = max(0, int(raw_on))
            dur_t = max(1, int(getattr(n, "length_ticks", 1)))
            pitch = max(0, min(127, int(getattr(n, "pitch", 60))))
            vel = max(1, min(127, int(getattr(n, "velocity", 80))))
        off_t = max(on_t + 1, on_t + dur_t)
        events.append(
            (on_t, 1, mido.Message("note_on", note=pitch, velocity=vel, channel=0, time=0))
        )
        events.append(
            (off_t, 0, mido.Message("note_off", note=pitch, velocity=0, channel=0, time=0))
        )

    events.sort(key=lambda item: (item[0], item[1]))
    cur_t = 0
    for tick, _order, msg in events:
        msg.time = max(0, tick - cur_t)
        track.append(msg)
        cur_t = tick
    track.append(mido.MetaMessage("end_of_track", time=0))

    out.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(out))
    return out
