"""既存ピアノ MIDI へベロシティ抑揚データセットを単独適用するモジュール。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import librosa

from scripts.common.midi_utils import (
    CACHE_DIR,
    DEFAULT_TICKS_PER_QUARTER,
    get_session_effective_bpm,
    get_session_meter,
    import_midi_file_to_soundcraft,
)
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.arrange_generator import _select_best_velocity_record
from scripts.project_importer.chord_analyzer import (
    ChordAnalysisResult,
    ChordSegment,
    restore_chords_from_soundcraft,
)
from scripts.project_importer.logic import assign_unique_track_colors
from scripts.project_importer.midi_quantizer import (
    MidiCCEvent,
    MidiTrackData,
    QuantizeNote,
    export_track_midi_data,
    write_midi_data_to_file,
)
from scripts.project_importer.pattern_dataset import (
    PatternDatasetStore,
    VelocityDynamicsRecord,
    _resolve_audio_track_path,
    apply_velocity_dynamics_pattern,
    extract_segment_audio_features,
)


@dataclass(frozen=True)
class SegmentVelocityPreview:
    """小節・コード区間ごとの抑揚適用前後プレビュー情報。"""

    segment_index: int
    bar_label: str
    chord: str
    start_beat: float
    end_beat: float
    start_sec: float
    rms_mean: float
    before_mean_vel: float
    after_mean_vel: float
    note_count: int
    curve_source: str


@dataclass
class TrackVelocityResult:
    """1 トラック分の抑揚適用結果。"""

    src_data: MidiTrackData
    before_notes: list[QuantizeNote]
    after_notes: list[QuantizeNote]
    cc_events: list[MidiCCEvent]


@dataclass
class VelocityApplyPlan:
    """複数トラックへの抑揚単独適用プレビュー＆反映計画。"""

    audio_path: str
    bpm: float
    beats_per_bar: int
    duration_sec: float
    beat_times: list[float]
    strength_pct: float
    min_velocity: int
    max_velocity: int
    track_results: list[TrackVelocityResult]
    segment_previews: list[SegmentVelocityPreview]
    summary_text: str
    segments: list[ChordSegment] = field(default_factory=list)
    seg_features: list[dict[str, float]] = field(default_factory=list)
    vel_records: list[VelocityDynamicsRecord] = field(default_factory=list)
    key_segments: list[Any] = field(default_factory=list)


def apply_dynamics_to_track_notes(
    notes: list[QuantizeNote],
    segments: list[ChordSegment],
    vel_records: list[VelocityDynamicsRecord],
    seg_features: list[dict[str, float]],
    *,
    key_lookup_cb: Callable[[float], tuple[str, int, str]] | None = None,
    strength_pct: float = 100.0,
    min_velocity: int = 20,
    max_velocity: int = 120,
    beats_per_bar: int = 4,
    ticks_per_beat: int = DEFAULT_TICKS_PER_QUARTER,
) -> tuple[list[QuantizeNote], list[SegmentVelocityPreview]]:
    """既存ノート列へ小節・区間ごとの抑揚パターンを適用する。"""
    if not notes:
        return [], []

    lo_v = max(1, min(127, int(min_velocity)))
    hi_v = max(lo_v, min(127, int(max_velocity)))
    ratio = max(0.0, min(2.0, float(strength_pct) / 100.0))

    updated_notes = [replace(n) for n in notes]
    previews: list[SegmentVelocityPreview] = []

    for idx, seg in enumerate(segments):
        s_tick = int(round(seg.start_beat * ticks_per_beat))
        e_tick = int(round(seg.end_beat * ticks_per_beat))
        span_ticks = max(240.0, float(e_tick - s_tick))

        seg_indices = [i for i, n in enumerate(updated_notes) if s_tick <= n.start_ticks < e_tick]
        if not seg_indices:
            continue

        feats = (
            seg_features[idx] if idx < len(seg_features) else {"rms_mean": 0.1, "rms_slope": 0.0}
        )
        rms_val = float(feats.get("rms_mean", 0.1))
        _kname, k_pc, k_mode = (
            key_lookup_cb(seg.start_beat) if key_lookup_cb is not None else ("C major", 0, "major")
        )
        best_rec = _select_best_velocity_record(vel_records, seg, feats, k_pc, k_mode)

        before_vels = [updated_notes[i].velocity for i in seg_indices]
        before_mean = sum(before_vels) / float(len(before_vels))

        if best_rec is not None:
            local_dicts = [
                {
                    "start_ticks": max(0, updated_notes[i].start_ticks - s_tick),
                    "velocity": updated_notes[i].velocity,
                }
                for i in seg_indices
            ]
            target_mean = min(float(hi_v), max(float(lo_v), 55.0 + rms_val * 220.0))
            dyn_out = apply_velocity_dynamics_pattern(
                local_dicts,
                best_rec,
                span_ticks,
                target_mean_velocity=target_mean,
            )
            target_vels = [int(d["velocity"]) for d in dyn_out]
            src_label = f"{best_rec.song_title} (seg {best_rec.segment_index + 1})"
        else:
            # データセット空時のフォールバック: RMS ＋ 拍頭アクセント
            base_target = min(float(hi_v), max(float(lo_v), 58.0 + rms_val * 210.0))
            target_vels = []
            for i in seg_indices:
                rel_b = ((updated_notes[i].start_ticks - s_tick) / float(ticks_per_beat)) % 4.0
                accent = 1.08 if rel_b < 0.2 else (1.03 if abs(rel_b - 2.0) < 0.2 else 0.94)
                target_vels.append(int(round(base_target * accent)))
            src_label = "RMSフォールバック"

        after_vels: list[int] = []
        for i, tgt_v in zip(seg_indices, target_vels, strict=True):
            orig_v = updated_notes[i].velocity
            blended = int(round(orig_v + (float(tgt_v) - float(orig_v)) * ratio))
            clamped = max(lo_v, min(hi_v, blended))
            updated_notes[i] = replace(updated_notes[i], velocity=clamped)
            after_vels.append(clamped)

        after_mean = sum(after_vels) / float(len(after_vels))
        bpb = max(1, int(beats_per_bar))
        s_bar = int(seg.start_beat // bpb) + 1
        e_bar = int(max(seg.start_beat, seg.end_beat - 1e-4) // bpb) + 1
        bar_lbl = f"M{s_bar}" if s_bar == e_bar else f"M{s_bar}-{e_bar}"
        previews.append(
            SegmentVelocityPreview(
                segment_index=idx,
                bar_label=bar_lbl,
                chord=seg.chord,
                start_beat=float(seg.start_beat),
                end_beat=float(seg.end_beat),
                start_sec=float(seg.start_sec),
                rms_mean=rms_val,
                before_mean_vel=round(before_mean, 1),
                after_mean_vel=round(after_mean, 1),
                note_count=len(seg_indices),
                curve_source=src_label,
            )
        )

    return updated_notes, previews


def _fallback_bar_segments(
    max_ticks: int,
    bpm: float,
    beats_per_bar: int,
    ticks_per_beat: int,
) -> list[ChordSegment]:
    tpb = max(1, beats_per_bar) * ticks_per_beat
    n_bars = max(1, (max_ticks + tpb - 1) // tpb)
    sec_per_beat = 60.0 / max(10.0, bpm)
    segs: list[ChordSegment] = []
    for b in range(n_bars):
        sb = float(b * beats_per_bar)
        eb = float((b + 1) * beats_per_bar)
        segs.append(
            ChordSegment(
                start_sec=sb * sec_per_beat,
                end_sec=eb * sec_per_beat,
                start_beat=sb,
                end_beat=eb,
                chord="N.C.",
                confidence=1.0,
            )
        )
    return segs


def build_velocity_apply_plan(
    client: SoundCraftClient,
    *,
    midi_track_ids: list[int],
    audio_track_id: int | None = None,
    chord_json_path: str = "",
    strength_pct: float = 100.0,
    min_velocity: int = 20,
    max_velocity: int = 120,
    log_cb: Callable[[str], None] | None = None,
) -> VelocityApplyPlan:
    """SoundCraft の MIDI トラック群と基準音声・抑揚データセットから適用プランを生成する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not midi_track_ids:
        raise ValueError("抑揚適用対象の MIDI トラックが選択されていません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    session = client.session_inspect("full")
    bpm = get_session_effective_bpm(session)
    beats_per_bar, _ = get_session_meter(session)

    chord_res: ChordAnalysisResult | None = None
    if chord_json_path.strip() and Path(chord_json_path.strip()).is_file():
        chord_res = ChordAnalysisResult.load_json(chord_json_path.strip())
    else:
        try:
            chord_res = restore_chords_from_soundcraft(client)
        except Exception:
            chord_res = None

    track_datas = [export_track_midi_data(client, int(tid)) for tid in midi_track_ids]
    max_ticks = max(
        [DEFAULT_TICKS_PER_QUARTER * beats_per_bar]
        + [n.start_ticks + n.length_ticks for td in track_datas for n in td.notes]
    )
    tpb = track_datas[0].ticks_per_beat if track_datas else DEFAULT_TICKS_PER_QUARTER

    segments = (
        list(chord_res.segments)
        if (chord_res is not None and chord_res.segments)
        else _fallback_bar_segments(max_ticks, bpm, beats_per_bar, tpb)
    )

    audio_path_str = ""
    seg_features: list[dict[str, float]] = []
    if audio_track_id is not None:
        try:
            ap = _resolve_audio_track_path(
                client,
                session,
                int(audio_track_id),
                f"velocity_ref_{audio_track_id}.wav",
                log,
            )
            audio_path_str = str(ap)
            y, sr = librosa.load(audio_path_str, sr=22050, mono=True)
            for seg in segments:
                seg_features.append(
                    extract_segment_audio_features(y, sr, seg.start_sec, seg.end_sec)
                )
        except Exception as exc:
            log(f"警告: 基準音声の解析に失敗したため既定特徴量を使用します: {exc}")

    if not seg_features:
        seg_features = [{"rms_mean": 0.12, "rms_slope": 0.0} for _ in segments]

    store = PatternDatasetStore()
    vel_records = store.load_all_velocity_patterns()
    log(f"抑揚データセット読込完了: {len(vel_records)} パターン")

    track_results: list[TrackVelocityResult] = []
    all_previews: list[SegmentVelocityPreview] = []
    for td in track_datas:
        after_notes, previews = apply_dynamics_to_track_notes(
            td.notes,
            segments,
            vel_records,
            seg_features,
            key_lookup_cb=chord_res.key_at_beat if chord_res is not None else None,
            strength_pct=strength_pct,
            min_velocity=min_velocity,
            max_velocity=max_velocity,
            beats_per_bar=beats_per_bar,
            ticks_per_beat=td.ticks_per_beat,
        )
        track_results.append(
            TrackVelocityResult(
                src_data=td,
                before_notes=list(td.notes),
                after_notes=after_notes,
                cc_events=list(td.cc_events),
            )
        )
        if not all_previews:
            all_previews = previews

    sec_per_beat = 60.0 / max(10.0, bpm)
    duration_sec = (float(max_ticks) / float(max(1, tpb))) * sec_per_beat
    if chord_res is not None and chord_res.beat_times:
        beat_times = list(chord_res.beat_times)
    else:
        num_b = max(1, int(duration_sec / sec_per_beat) + 2)
        beat_times = [i * sec_per_beat for i in range(num_b)]

    summary = (
        f"対象トラック: {len(track_results)} 件 / 抑揚パターン参照数: {len(vel_records)} 件 / "
        f"適用強度: {strength_pct:.0f}% (Velocity {min_velocity}〜{max_velocity})"
    )
    return VelocityApplyPlan(
        audio_path=audio_path_str,
        bpm=bpm,
        beats_per_bar=beats_per_bar,
        duration_sec=duration_sec,
        beat_times=beat_times,
        strength_pct=strength_pct,
        min_velocity=min_velocity,
        max_velocity=max_velocity,
        track_results=track_results,
        segment_previews=all_previews,
        summary_text=summary,
        segments=segments,
        seg_features=seg_features,
        vel_records=vel_records,
    )


def apply_velocity_plan_to_soundcraft(
    client: SoundCraftClient,
    plan: VelocityApplyPlan,
    *,
    suffix: str = " (Dynamics)",
    mute_source: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """抑揚適用済み MIDI トラックを CC#64・クリップ長・音源設定を保って SoundCraft へ出力する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not plan.track_results:
        raise ValueError("出力するトラック結果がありません。")

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    created_ids: list[int] = []
    for tr in plan.track_results:
        out_mid = CACHE_DIR / f"velocity_{tr.src_data.track_id}.mid"
        write_midi_data_to_file(tr.src_data, tr.after_notes, tr.cc_events, out_mid)
        target_name = f"{tr.src_data.track_name}{suffix}"
        ids = import_midi_file_to_soundcraft(
            client,
            out_mid,
            target_name=target_name,
            tempo_map=False,
            mute_source_track_id=(tr.src_data.track_id if mute_source else None),
            copy_instrument_from_track_id=tr.src_data.track_id,
            assign_colors_cb=assign_unique_track_colors,
            log_cb=log,
        )
        created_ids.extend(ids)
    return created_ids
