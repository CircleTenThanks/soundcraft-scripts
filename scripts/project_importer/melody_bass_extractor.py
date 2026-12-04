"""単一／複数 MIDI トラックから主旋律・ベース骨格を抽出・検証・SoundCraft 出力するモジュール。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import mido

from scripts.common.midi_utils import (
    CACHE_DIR,
    DEFAULT_TICKS_PER_QUARTER,
    get_session_effective_bpm,
    get_session_meter,
    import_midi_file_to_soundcraft,
)
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.chord_analyzer import (
    ChordAnalysisResult,
    parse_chord_full,
    restore_chords_from_soundcraft,
)
from scripts.project_importer.hand_splitter import fetch_track_notes_for_split, pitch_to_note_name
from scripts.project_importer.logic import assign_unique_track_colors

NOTE_NAME_TO_PC: dict[str, int] = {
    "C": 0,
    "C#": 1,
    "Db": 1,
    "D": 2,
    "D#": 3,
    "Eb": 3,
    "E": 4,
    "F": 5,
    "F#": 6,
    "Gb": 6,
    "G": 7,
    "G#": 8,
    "Ab": 8,
    "A": 9,
    "A#": 10,
    "Bb": 10,
    "B": 11,
}


@dataclass
class SkeletonNote:
    """骨格抽出対象の 1 ノート情報。"""

    note_id: int
    source_track_id: int
    abs_ticks: int
    length_ticks: int
    pitch: int
    velocity: int
    role: str = "exclude"  # "melody" | "bass" | "exclude"
    overridden: bool = False


@dataclass
class MelodyBassPlan:
    """主旋律・ベース骨格抽出結果および検証サマリー。"""

    source_track_ids: list[int]
    source_track_label: str
    bpm: float
    beats_per_bar: int
    total_ticks: int
    melody_min_pitch: int
    bass_max_pitch: int
    notes: list[SkeletonNote]
    missing_melody_bars: list[int]
    missing_bass_bars: list[int]
    bar_count: int
    summary_text: str


def _chord_bass_pc_at_tick(
    chord_result: ChordAnalysisResult | None,
    abs_ticks: int,
) -> tuple[int | None, int | None]:
    """指定 tick 位置の (ルート PC, オンベース PC) を返す。"""
    if chord_result is None or not chord_result.segments:
        return None, None
    beat = float(abs_ticks) / float(DEFAULT_TICKS_PER_QUARTER)
    for seg in chord_result.segments:
        if seg.start_beat - 1e-6 <= beat < seg.end_beat - 1e-6:
            root_pc, _quality, bass_str = parse_chord_full(seg.chord)
            bass_pc = NOTE_NAME_TO_PC.get(bass_str, root_pc) if bass_str else root_pc
            return root_pc, bass_pc
    return None, None


def extract_melody_and_bass(
    notes: list[SkeletonNote],
    *,
    melody_min_pitch: int = 60,
    bass_max_pitch: int = 59,
    chord_result: ChordAnalysisResult | None = None,
    beats_per_bar: int = 4,
) -> tuple[list[SkeletonNote], list[int], list[int], int]:
    """ノート列から主旋律・ベース骨格を抽出し、手動上書きを保ったまま欠落小節を検証する。"""
    if not notes:
        return [], [], [], 1

    ordered = sorted(notes, key=lambda n: (n.abs_ticks, n.pitch, n.note_id))
    working: list[SkeletonNote] = []
    for n in ordered:
        role = n.role if n.overridden else "exclude"
        working.append(
            SkeletonNote(
                note_id=n.note_id,
                source_track_id=n.source_track_id,
                abs_ticks=n.abs_ticks,
                length_ticks=n.length_ticks,
                pitch=n.pitch,
                velocity=n.velocity,
                role=role,
                overridden=n.overridden,
            )
        )

    # 120 ticks (16分音符半分相当) 以内を同一オンセット群としてグルーピング
    onset_tol = DEFAULT_TICKS_PER_QUARTER // 8
    groups: list[list[int]] = []
    cur_group: list[int] = []
    cur_start = -1
    for idx, n in enumerate(working):
        if not cur_group or n.abs_ticks - cur_start <= onset_tol:
            if not cur_group:
                cur_start = n.abs_ticks
            cur_group.append(idx)
        else:
            groups.append(cur_group)
            cur_group = [idx]
            cur_start = n.abs_ticks
    if cur_group:
        groups.append(cur_group)

    # 1) ベースライン抽出: 低音域 (<= bass_max_pitch) からコードルート/オンベース整合＆最低音を優先
    prev_bass_end = -1
    for grp in groups:
        cands = [i for i in grp if not working[i].overridden and working[i].pitch <= bass_max_pitch]
        if not cands:
            # 既に手動で bass が含まれていればその終端だけ更新
            for i in grp:
                if working[i].overridden and working[i].role == "bass":
                    prev_bass_end = max(
                        prev_bass_end, working[i].abs_ticks + working[i].length_ticks
                    )
            continue

        # 既存手動 bass がこのグループにある場合は重複追加しない
        if any(working[i].overridden and working[i].role == "bass" for i in grp):
            continue

        grp_tick = working[grp[0]].abs_ticks
        root_pc, bass_pc = _chord_bass_pc_at_tick(chord_result, grp_tick)

        def _bass_score(
            i: int,
            r_pc: int | None = root_pc,
            b_pc: int | None = bass_pc,
            p_end: int = prev_bass_end,
        ) -> float:
            n = working[i]
            score = -float(n.pitch) * 1.2
            # 長めの音を優先（装飾音を避ける）
            score += min(4.0, float(n.length_ticks) / float(DEFAULT_TICKS_PER_QUARTER)) * 3.0
            if b_pc is not None and (n.pitch % 12) == b_pc:
                score += 10.0
            elif r_pc is not None and (n.pitch % 12) == r_pc:
                score += 6.0
            # 前ベース音継続中に短い内声低音が入るのを抑える
            if n.abs_ticks < p_end - onset_tol:
                score -= 6.0
            return score

        best_idx = max(cands, key=_bass_score)
        working[best_idx].role = "bass"
        prev_bass_end = max(
            prev_bass_end, working[best_idx].abs_ticks + working[best_idx].length_ticks
        )

    # 2) 主旋律ライン抽出: ベース以外かつ >= melody_min_pitch の音からスカイライン＋声部連結で選択
    prev_mel_pitch: int | None = None
    prev_mel_end = -1
    for grp in groups:
        if any(working[i].overridden and working[i].role == "melody" for i in grp):
            mel_ov = [i for i in grp if working[i].overridden and working[i].role == "melody"]
            top = max(mel_ov, key=lambda idx: working[idx].pitch)
            prev_mel_pitch = working[top].pitch
            prev_mel_end = max(prev_mel_end, working[top].abs_ticks + working[top].length_ticks)
            continue

        cands = [
            i
            for i in grp
            if not working[i].overridden
            and working[i].role != "bass"
            and working[i].pitch >= melody_min_pitch
        ]
        if not cands:
            continue

        max_pitch_in_grp = max(working[i].pitch for i in cands)

        def _melody_score(
            i: int,
            top_p: int = max_pitch_in_grp,
            p_mel: int | None = prev_mel_pitch,
            p_end: int = prev_mel_end,
        ) -> float:
            n = working[i]
            # スカイライン（最高音）を基本重視
            score = float(n.pitch) * 1.3
            if n.pitch == top_p:
                score += 6.0
            # 音価と強さ
            score += min(3.0, float(n.length_ticks) / float(DEFAULT_TICKS_PER_QUARTER)) * 2.5
            score += (float(n.velocity) / 127.0) * 3.0
            # 声部連続性: 前旋律音からの大跳躍（1オクターブ超）に緩いペナルティ
            if p_mel is not None:
                jump = abs(n.pitch - p_mel)
                if jump > 12:
                    score -= float(jump - 12) * 0.8
            # 前の主旋律が鳴り続けている途中のアルペジオ内声を抑える
            if n.abs_ticks < p_end - onset_tol and n.pitch < top_p:
                score -= 5.0
            return score

        best_idx = max(cands, key=_melody_score)
        working[best_idx].role = "melody"
        prev_mel_pitch = working[best_idx].pitch
        prev_mel_end = max(
            prev_mel_end, working[best_idx].abs_ticks + working[best_idx].length_ticks
        )

    missing_mel, missing_bass, bar_count = validate_skeleton_coverage(
        working, beats_per_bar=beats_per_bar
    )
    return working, missing_mel, missing_bass, bar_count


def validate_skeleton_coverage(
    notes: list[SkeletonNote],
    *,
    beats_per_bar: int = 4,
) -> tuple[list[int], list[int], int]:
    """小節ごとの主旋律・ベース有無を検証し、欠落小節（1-based）と総小節数を返す。"""
    if not notes:
        return [], [], 1
    ticks_per_bar = max(1, int(beats_per_bar)) * DEFAULT_TICKS_PER_QUARTER
    max_tick = max(n.abs_ticks + max(1, n.length_ticks) for n in notes)
    bar_count = max(1, (max_tick + ticks_per_bar - 1) // ticks_per_bar)

    mel_bars: set[int] = set()
    bass_bars: set[int] = set()
    for n in notes:
        bar_idx = min(bar_count, (max(0, n.abs_ticks) // ticks_per_bar) + 1)
        if n.role == "melody":
            mel_bars.add(bar_idx)
        elif n.role == "bass":
            bass_bars.add(bar_idx)

    missing_mel = [b for b in range(1, bar_count + 1) if b not in mel_bars]
    missing_bass = [b for b in range(1, bar_count + 1) if b not in bass_bars]
    return missing_mel, missing_bass, bar_count


def build_skeleton_summary(
    source_label: str,
    notes: list[SkeletonNote],
    missing_mel: list[int],
    missing_bass: list[int],
    bar_count: int,
    *,
    melody_min_pitch: int,
    bass_max_pitch: int,
) -> str:
    """主旋律・ベース骨格抽出＆検証の要約テキストを生成する。"""
    mel_cnt = sum(1 for n in notes if n.role == "melody")
    bass_cnt = sum(1 for n in notes if n.role == "bass")
    exc_cnt = sum(1 for n in notes if n.role == "exclude")
    ov_cnt = sum(1 for n in notes if n.overridden)

    mel_cov = ((bar_count - len(missing_mel)) / max(1, bar_count)) * 100.0
    bass_cov = ((bar_count - len(missing_bass)) / max(1, bar_count)) * 100.0

    lines = [
        f"対象: {source_label} / 総ノート数: {len(notes)} (全 {bar_count} 小節)",
        f"抽出結果: 主旋律={mel_cnt} / ベース={bass_cnt} / 除外={exc_cnt} / 手動調整={ov_cnt}",
        f"境界目安: 主旋律下限={pitch_to_note_name(melody_min_pitch)} ({melody_min_pitch}) / "
        f"ベース上限={pitch_to_note_name(bass_max_pitch)} ({bass_max_pitch})",
        f"小節カバー率: 主旋律={mel_cov:.1f}% (欠落 {len(missing_mel)} 小節) / "
        f"ベース={bass_cov:.1f}% (欠落 {len(missing_bass)} 小節)",
    ]
    if missing_mel:
        preview = ", ".join(str(b) for b in missing_mel[:15])
        suffix = " ..." if len(missing_mel) > 15 else ""
        lines.append(f"主旋律欠落小節: {preview}{suffix}")
    if missing_bass:
        preview = ", ".join(str(b) for b in missing_bass[:15])
        suffix = " ..." if len(missing_bass) > 15 else ""
        lines.append(f"ベース欠落小節: {preview}{suffix}")
    if not missing_mel and not missing_bass:
        lines.append("検証OK: 全小節に主旋律・ベース骨格が存在します。")
    return "\n".join(lines)


def build_melody_bass_plan_from_tracks(
    client: SoundCraftClient,
    track_ids: list[int],
    *,
    melody_min_pitch: int = 60,
    bass_max_pitch: int = 59,
    chord_json_path: str = "",
    log_cb: Callable[[str], None] | None = None,
) -> MelodyBassPlan:
    """SoundCraft の指定トラック群からノートを読み込み、主旋律・ベース抽出プランを作成する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not track_ids:
        raise ValueError("抽出対象の MIDI トラックが選択されていません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    session = client.session_inspect("full")
    bpm = get_session_effective_bpm(session)
    beats_per_bar, _ = get_session_meter(session)

    chord_result: ChordAnalysisResult | None = None
    if chord_json_path.strip() and Path(chord_json_path.strip()).is_file():
        chord_result = ChordAnalysisResult.load_json(chord_json_path.strip())
    else:
        try:
            chord_result = restore_chords_from_soundcraft(client)
        except Exception:
            chord_result = None

    merged: list[SkeletonNote] = []
    names: list[str] = []
    next_id = 1
    for tid in track_ids:
        _sess, tr, hand_notes = fetch_track_notes_for_split(client, tid, log_cb=log)
        names.append(str(tr.get("name", f"Track {tid}")))
        for hn in hand_notes:
            merged.append(
                SkeletonNote(
                    note_id=next_id,
                    source_track_id=int(tid),
                    abs_ticks=hn.abs_ticks,
                    length_ticks=hn.length_ticks,
                    pitch=hn.pitch,
                    velocity=hn.velocity,
                )
            )
            next_id += 1

    if not merged:
        raise ValueError("選択トラック内にノートが見つかりませんでした。")

    source_label = " + ".join(names)
    extracted, missing_mel, missing_bass, bar_count = extract_melody_and_bass(
        merged,
        melody_min_pitch=melody_min_pitch,
        bass_max_pitch=bass_max_pitch,
        chord_result=chord_result,
        beats_per_bar=beats_per_bar,
    )
    total_ticks = max(
        DEFAULT_TICKS_PER_QUARTER * beats_per_bar,
        max(n.abs_ticks + n.length_ticks for n in extracted),
    )
    summary = build_skeleton_summary(
        source_label,
        extracted,
        missing_mel,
        missing_bass,
        bar_count,
        melody_min_pitch=melody_min_pitch,
        bass_max_pitch=bass_max_pitch,
    )
    return MelodyBassPlan(
        source_track_ids=list(track_ids),
        source_track_label=source_label,
        bpm=bpm,
        beats_per_bar=beats_per_bar,
        total_ticks=total_ticks,
        melody_min_pitch=melody_min_pitch,
        bass_max_pitch=bass_max_pitch,
        notes=extracted,
        missing_melody_bars=missing_mel,
        missing_bass_bars=missing_bass,
        bar_count=bar_count,
        summary_text=summary,
    )


def _write_skeleton_smf(
    out_path: Path,
    notes: list[SkeletonNote],
    *,
    bpm: float,
    beats_per_bar: int,
) -> Path:
    mid = mido.MidiFile(ticks_per_beat=DEFAULT_TICKS_PER_QUARTER)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(max(10.0, bpm)), time=0))
    track.append(mido.MetaMessage("time_signature", numerator=beats_per_bar, denominator=4, time=0))

    events: list[tuple[int, int, mido.Message]] = []
    for n in notes:
        on_t = max(0, int(n.abs_ticks))
        off_t = max(on_t + 1, on_t + max(1, int(n.length_ticks)))
        vel = max(1, min(127, int(n.velocity)))
        pitch = max(0, min(127, int(n.pitch)))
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

    out_path.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(out_path))
    return out_path


def apply_melody_bass_to_soundcraft(
    client: SoundCraftClient,
    plan: MelodyBassPlan,
    *,
    melody_track_name: str,
    bass_track_name: str,
    export_melody: bool = True,
    export_bass: bool = True,
    mute_source: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """抽出した主旋律・ベースを独立した SoundCraft トラックとして取り込む。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    mel_notes = [n for n in plan.notes if n.role == "melody"] if export_melody else []
    bass_notes = [n for n in plan.notes if n.role == "bass"] if export_bass else []
    if not mel_notes and not bass_notes:
        raise ValueError("出力対象（主旋律またはベース）に割り当てられたノートがありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    created_ids: list[int] = []

    if mel_notes:
        mel_mid = _write_skeleton_smf(
            CACHE_DIR / "skeleton_melody.mid",
            mel_notes,
            bpm=plan.bpm,
            beats_per_bar=plan.beats_per_bar,
        )
        ids = import_midi_file_to_soundcraft(
            client,
            mel_mid,
            target_name=melody_track_name.strip() or "Melody Skeleton",
            tempo_map=False,
            assign_colors_cb=assign_unique_track_colors,
            log_cb=log,
        )
        created_ids.extend(ids)

    if bass_notes:
        bass_mid = _write_skeleton_smf(
            CACHE_DIR / "skeleton_bass.mid",
            bass_notes,
            bpm=plan.bpm,
            beats_per_bar=plan.beats_per_bar,
        )
        ids = import_midi_file_to_soundcraft(
            client,
            bass_mid,
            target_name=bass_track_name.strip() or "Bass Skeleton",
            tempo_map=False,
            assign_colors_cb=assign_unique_track_colors,
            log_cb=log,
        )
        created_ids.extend(ids)

    if mute_source and plan.source_track_ids:
        for tid in plan.source_track_ids:
            client.execute("mix.mute", {"track": int(tid), "muted": True})
        log(f"元トラックをミュートしました: {plan.source_track_ids}")

    return created_ids
