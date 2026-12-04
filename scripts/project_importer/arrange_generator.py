"""パターン＆抑揚データセットを用いたピアノアレンジ自動生成エンジン。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import librosa
import mido

from scripts.common.midi_utils import (
    CACHE_DIR,
    get_session_effective_bpm,
    import_midi_file_to_soundcraft,
)
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.chord_analyzer import (
    ChordAnalysisResult,
    ChordSegment,
    parse_chord_full,
    restore_chords_from_soundcraft,
)
from scripts.project_importer.hand_splitter import HandNote, split_notes_two_hands
from scripts.project_importer.logic import (
    InstrumentPlugin,
    apply_instrument_to_tracks,
    assign_unique_track_colors,
)
from scripts.project_importer.midi_quantizer import (
    MidiCCEvent,
    QuantizeNote,
    deduplicate_same_pitch_notes,
    fold_octave_and_limit_polyphony,
    optimize_sustain_and_note_lengths,
)
from scripts.project_importer.pattern_dataset import (
    TICKS_PER_QUARTER,
    ArrangePatternRecord,
    NormalizedNoteEvent,
    PatternDatasetStore,
    PrerequisiteCheckResult,
    VelocityDynamicsRecord,
    _collect_merged_midi_events,
    _infer_chord_function,
    _resolve_audio_track_path,
    apply_velocity_dynamics_pattern,
    extract_segment_audio_features,
)
from scripts.project_importer.track_sync import _parse_tempo_events


@dataclass(frozen=True)
class PatternCandidateOption:
    """区間に対するアレンジパターン候補と適合スコア。"""

    pattern: ArrangePatternRecord
    score: float
    reason: str


@dataclass
class SegmentArrangementPlan:
    """1 コード区間に対する採用パターン・抑揚・代替候補情報。"""

    segment_index: int
    start_beat: float
    end_beat: float
    start_sec: float
    end_sec: float
    chord: str
    key_name: str
    key_root_pc: int
    key_mode: str
    audio_features: dict[str, float]
    candidates: list[PatternCandidateOption] = field(default_factory=list)
    selected_candidate_index: int = 0
    velocity_record: VelocityDynamicsRecord | None = None

    @property
    def selected_pattern(self) -> ArrangePatternRecord | None:
        if 0 <= self.selected_candidate_index < len(self.candidates):
            return self.candidates[self.selected_candidate_index].pattern
        return None


@dataclass
class ArrangementPlan:
    """楽曲全体のピアノアレンジ生成プランと出力ノート列。"""

    audio_path: str
    duration_sec: float
    bpm: float
    beats_per_bar: int
    beat_times: list[float]
    melody_notes: list[dict[str, Any]]
    bass_notes: list[dict[str, Any]]
    segment_plans: list[SegmentArrangementPlan] = field(default_factory=list)
    rh_notes: list[dict[str, Any]] = field(default_factory=list)
    lh_notes: list[dict[str, Any]] = field(default_factory=list)
    merged_notes: list[dict[str, Any]] = field(default_factory=list)
    cc64_events: list[MidiCCEvent] = field(default_factory=list)


def validate_generation_prerequisites(
    session: dict[str, Any],
    *,
    audio_track_id: int | None = None,
    melody_track_id: int | None = None,
    bass_track_id: int | None = None,
    chord_json_path: str | Path | None = None,
    store: PatternDatasetStore | None = None,
) -> PrerequisiteCheckResult:
    """アレンジ生成前の必須準備（元音声・主旋律MIDI・ベースMIDI・コード/キー・データセット）を検証する。"""
    tracks = [t for t in session.get("tracks", []) if isinstance(t, dict) and "id" in t]
    markers = [m for m in session.get("markers", []) if isinstance(m, dict)]

    audio_tracks = [t for t in tracks if t.get("kind") == "audio"]
    midi_tracks = [t for t in tracks if t.get("kind") in {"instrument", "midi"}]
    midi_ids = {int(t["id"]) for t in midi_tracks}

    has_audio = (
        any(int(t["id"]) == int(audio_track_id) for t in audio_tracks)
        if audio_track_id is not None
        else len(audio_tracks) > 0
    )

    has_melody = (
        melody_track_id is not None and int(melody_track_id) in midi_ids
        if melody_track_id is not None
        else len(midi_tracks) >= 1
    )
    has_bass = (
        bass_track_id is not None
        and int(bass_track_id) in midi_ids
        and (melody_track_id is None or int(bass_track_id) != int(melody_track_id))
        if bass_track_id is not None
        else len(midi_tracks) >= 2
    )

    has_chord_markers = any(int(m.get("ruler", 1)) == 2 for m in markers)
    has_key_markers = any(int(m.get("ruler", 1)) == 3 for m in markers)
    has_json = bool(chord_json_path and Path(chord_json_path).expanduser().is_file())
    has_chords = has_chord_markers or has_json
    has_keys = has_key_markers or has_json

    target_store = store or PatternDatasetStore()
    approved = target_store.load_all_arrange_patterns(only_approved=True)
    has_dataset = len(approved) > 0

    items = [
        {
            "label": "基準（元）オーディオトラック",
            "ok": has_audio,
            "detail": f"{len(audio_tracks)} 件検出" if has_audio else "オーディオトラックが未存在",
        },
        {
            "label": "単純な主旋律 MIDI トラック",
            "ok": has_melody,
            "detail": "選択済み" if has_melody else "主旋律トラックが未選択／未存在",
        },
        {
            "label": "ベース音 MIDI トラック",
            "ok": has_bass,
            "detail": "選択済み"
            if has_bass
            else "ベーストラックが未選択（主旋律と別トラック必要）",
        },
        {
            "label": "コード情報 (Chords / JSON)",
            "ok": has_chords,
            "detail": "準備済み" if has_chords else "コードマーカー/JSON が未登録",
        },
        {
            "label": "キー情報 (Key / JSON)",
            "ok": has_keys,
            "detail": "準備済み" if has_keys else "キーマーカー/JSON が未登録",
        },
        {
            "label": "採用済みパターンデータセット",
            "ok": has_dataset,
            "detail": f"{len(approved)} 件採用済み" if has_dataset else "採用済みパターンが 0 件",
        },
    ]
    errors = [f"{it['label']}が未準備です（{it['detail']}）。" for it in items if not it["ok"]]
    return PrerequisiteCheckResult(ok=len(errors) == 0, items=items, errors=errors)


def _quality_group(quality: str) -> str:
    q = (quality or "maj").lower()
    if any(tok in q for tok in ("min", "m7", "m9", "m11")):
        return "min"
    if "dim" in q:
        return "dim"
    if "sus" in q:
        return "sus"
    if "aug" in q:
        return "aug"
    if "7" in q:
        return "dom7"
    return "maj"


def _signed_semitone_distance(src_pc: int, dst_pc: int) -> int:
    diff = (int(dst_pc) - int(src_pc)) % 12
    return diff - 12 if diff > 6 else diff


def _score_pattern_for_segment(
    pat: ArrangePatternRecord,
    seg: ChordSegment,
    seg_feats: dict[str, float],
    key_root_pc: int,
    key_mode: str,
) -> tuple[float, str]:
    target_root, target_qual, _ = parse_chord_full(seg.chord)
    target_qual = target_qual or "maj"
    src_qual = pat.chord_quality or "maj"

    # 1. コード適合度
    if src_qual == target_qual:
        qual_score = 1.0
    elif _quality_group(src_qual) == _quality_group(target_qual):
        qual_score = 0.78
    else:
        qual_score = 0.35

    target_func = _infer_chord_function(seg.chord, key_root_pc, key_mode)
    func_bonus = 0.12 if pat.chord_function == target_func else 0.0

    # 2. 長さ適合度
    seg_dur = max(0.25, float(seg.end_beat - seg.start_beat))
    pat_dur = max(0.25, float(pat.duration_beats))
    len_score = max(0.0, 1.0 - abs(seg_dur - pat_dur) / max(seg_dur, pat_dur, 0.5))

    # 3. 音響・雰囲気特徴類似度
    rms_diff = abs(
        float(seg_feats.get("rms_mean", 0.1)) - float(pat.audio_features.get("rms_mean", 0.1))
    )
    cent_diff = (
        abs(
            float(seg_feats.get("spectral_centroid", 1500.0))
            - float(pat.audio_features.get("spectral_centroid", 1500.0))
        )
        / 3000.0
    )
    dens_diff = (
        abs(
            float(seg_feats.get("onset_density", 2.0))
            - float(pat.audio_features.get("onset_density", 2.0))
        )
        / 8.0
    )
    audio_score = max(0.0, 1.0 - (rms_diff * 2.5 + cent_diff * 0.6 + dens_diff * 0.4))

    # 4. 移調自然さ
    semi_dist = abs(_signed_semitone_distance(pat.chord_root_pc, target_root))
    trans_score = max(0.0, 1.0 - (semi_dist / 8.0))

    total = min(
        1.0,
        0.38 * qual_score + 0.24 * len_score + 0.22 * audio_score + 0.16 * trans_score + func_bonus,
    )
    reasons = [f"{pat.song_title}#{pat.segment_index + 1} ({pat.chord})"]
    if src_qual == target_qual:
        reasons.append("品質一致")
    if pat.lead_in_beats > 0.05:
        reasons.append(f"アルペジオ+{pat.lead_in_beats:.2f}拍")
    return round(total, 3), " / ".join(reasons)


def _pattern_pitch_center(pat: ArrangePatternRecord, target_root_pc: int) -> float:
    evs = pat.notes or (pat.rh_notes + pat.lh_notes)
    if not evs:
        return 60.0
    shift = _signed_semitone_distance(pat.chord_root_pc, target_root_pc)
    pitches = []
    for ev in evs:
        p = int(pat.chord_root_pc) + int(ev.rel_semi) + shift
        while p < 36:
            p += 12
        while p > 96:
            p -= 12
        pitches.append(p)
    return sum(pitches) / float(len(pitches))


def _select_best_velocity_record(
    vel_records: list[VelocityDynamicsRecord],
    seg: ChordSegment,
    seg_feats: dict[str, float],
    key_root_pc: int,
    key_mode: str,
) -> VelocityDynamicsRecord | None:
    if not vel_records:
        return None
    target_func = _infer_chord_function(seg.chord, key_root_pc, key_mode)
    target_rms = float(seg_feats.get("rms_mean", 0.1))
    target_slope = float(seg_feats.get("rms_slope", 0.0))

    best_rec: VelocityDynamicsRecord | None = None
    best_cost = 1e9
    for vr in vel_records:
        cost = (
            abs(vr.rms_mean - target_rms) * 4.0
            + abs(vr.rms_slope - target_slope) * 2.0
            + (0.0 if vr.chord_function == target_func else 0.25)
            + (0.0 if vr.key_mode == key_mode else 0.1)
        )
        if cost < best_cost:
            best_cost = cost
            best_rec = vr
    return best_rec


def _restore_pattern_notes_for_segment(
    pat: ArrangePatternRecord,
    seg_plan: SegmentArrangementPlan,
    melody_notes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """パターンをターゲットコード・区間位置へ移調復元し、先行アルペジオを前小節末尾へ接続する。"""
    evs: list[NormalizedNoteEvent] = pat.notes or (pat.rh_notes + pat.lh_notes)
    if not evs:
        return []

    target_root, _, _ = parse_chord_full(seg_plan.chord)
    shift = _signed_semitone_distance(pat.chord_root_pc, target_root)
    seg_start_b = float(seg_plan.start_beat)
    seg_end_b = float(seg_plan.end_beat)
    seg_dur_b = max(0.25, seg_end_b - seg_start_b)
    pat_dur_b = max(0.25, float(pat.duration_beats))
    time_scale = seg_dur_b / pat_dur_b

    # この区間に重なる主旋律ノートの音高リスト（伴奏との過度な高音衝突回避用）
    s_tick_lo = int(round(seg_start_b * TICKS_PER_QUARTER))
    s_tick_hi = int(round(seg_end_b * TICKS_PER_QUARTER))
    mel_pitches = [
        int(m["pitch"]) for m in melody_notes if s_tick_lo - 120 <= int(m["abs_ticks"]) < s_tick_hi
    ]
    min_mel_p = min(mel_pitches) if mel_pitches else 84

    restored: list[dict[str, Any]] = []
    for ev in evs:
        # 2小節目1拍目基準の rel_beat があればそのまま先行アルペジオも含め配置する
        if abs(ev.rel_beat) > 1e-6 or ev.is_lead_in or ev.dur_beats != 0.25:
            if ev.is_lead_in or ev.rel_beat < 0.0:
                abs_b = seg_start_b + float(ev.rel_beat)
            else:
                abs_b = seg_start_b + float(ev.rel_beat) * time_scale
            dur_b = max(0.05, float(ev.dur_beats) * (1.0 if ev.is_lead_in else time_scale))
        else:
            abs_b = seg_start_b + float(ev.norm_start) * seg_dur_b
            dur_b = max(0.05, float(ev.norm_dur) * seg_dur_b)

        if abs_b < 0.0:
            continue
        # 区間終端を大きく越えて次区間へはみ出しすぎないよう制限
        if not ev.is_lead_in and abs_b >= seg_end_b - 0.02:
            continue

        raw_pitch = int(pat.chord_root_pc) + int(ev.rel_semi) + shift
        while raw_pitch < 28:
            raw_pitch += 12
        while raw_pitch > 96:
            raw_pitch -= 12

        # 主旋律と被る高音域は 1 オクターブ下げて主旋律のクリアさを保つ
        if mel_pitches and raw_pitch >= min_mel_p and raw_pitch - 12 >= 36:
            raw_pitch -= 12

        s_ticks = max(0, int(round(abs_b * TICKS_PER_QUARTER)))
        l_ticks = max(60, int(round(dur_b * TICKS_PER_QUARTER)))
        restored.append(
            {
                "abs_ticks": s_ticks,
                "length_ticks": l_ticks,
                "pitch": max(21, min(108, raw_pitch)),
                "velocity": max(1, min(127, int(ev.velocity))),
            }
        )

    if seg_plan.velocity_record is not None and restored:
        # 抑揚データセットを適用（先行アルペジオも含めた全体スパンで強弱付け）
        span_ticks = max(240.0, seg_dur_b * TICKS_PER_QUARTER)
        local_list = [
            {
                "start_ticks": max(0, n["abs_ticks"] - s_tick_lo),
                "length_ticks": n["length_ticks"],
                "pitch": n["pitch"],
                "velocity": n["velocity"],
            }
            for n in restored
        ]
        target_mean = min(
            110.0, max(45.0, 58.0 + float(seg_plan.audio_features.get("rms_mean", 0.1)) * 220.0)
        )
        dyn_applied = apply_velocity_dynamics_pattern(
            local_list,
            seg_plan.velocity_record,
            span_ticks,
            target_mean_velocity=target_mean,
        )
        for orig, dyn_n in zip(restored, dyn_applied, strict=True):
            orig["velocity"] = int(dyn_n["velocity"])

    return restored


def rebuild_arrangement_notes(
    plan: ArrangementPlan,
    *,
    include_melody_skeleton: bool = True,
    include_bass_skeleton: bool = True,
    apply_cleanup: bool = True,
    apply_hand_split: bool = True,
) -> None:
    """確定した区間別パターン列から最終ノート列（RH / LH / 統合・CC#64）を再構築する。"""
    combined: list[dict[str, Any]] = []
    for sp in plan.segment_plans:
        pat = sp.selected_pattern
        if pat is None:
            continue
        combined.extend(_restore_pattern_notes_for_segment(pat, sp, plan.melody_notes))

    if include_melody_skeleton:
        for m in plan.melody_notes:
            combined.append(
                {
                    "abs_ticks": int(m["abs_ticks"]),
                    "length_ticks": max(60, int(m["length_ticks"])),
                    "pitch": int(m["pitch"]),
                    "velocity": max(70, min(127, int(m.get("velocity", 95)))),
                }
            )
    if include_bass_skeleton:
        for b in plan.bass_notes:
            combined.append(
                {
                    "abs_ticks": int(b["abs_ticks"]),
                    "length_ticks": max(60, int(b["length_ticks"])),
                    "pitch": int(b["pitch"]),
                    "velocity": max(55, min(120, int(b.get("velocity", 85)))),
                }
            )

    combined.sort(key=lambda x: (x["abs_ticks"], x["pitch"]))
    cc64: list[MidiCCEvent] = []

    if apply_cleanup and combined:
        q_notes = [
            QuantizeNote(
                start_ticks=int(n["abs_ticks"]),
                length_ticks=max(60, int(n["length_ticks"])),
                pitch=int(n["pitch"]),
                velocity=int(n["velocity"]),
            )
            for n in combined
        ]
        q_notes, _ = deduplicate_same_pitch_notes(q_notes)
        q_notes, cc64, _ = optimize_sustain_and_note_lengths(q_notes, [])
        combined = [
            {
                "abs_ticks": qn.start_ticks,
                "length_ticks": qn.length_ticks,
                "pitch": qn.pitch,
                "velocity": qn.velocity,
            }
            for qn in q_notes
        ]

    plan.cc64_events = cc64

    def _chord_lookup(tick: int) -> str | None:
        b = float(tick) / float(TICKS_PER_QUARTER)
        for sp in plan.segment_plans:
            if sp.start_beat <= b < sp.end_beat:
                return sp.chord
        return plan.segment_plans[-1].chord if plan.segment_plans else None

    def _cleanup_hand_notes(hand_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not apply_cleanup or not hand_list:
            return hand_list
        hq = [
            QuantizeNote(
                start_ticks=int(n["abs_ticks"]),
                length_ticks=max(60, int(n["length_ticks"])),
                pitch=int(n["pitch"]),
                velocity=int(n["velocity"]),
            )
            for n in hand_list
        ]
        hq, _, _ = fold_octave_and_limit_polyphony(hq, chord_at_tick=_chord_lookup)
        return [
            {
                "abs_ticks": qn.start_ticks,
                "length_ticks": qn.length_ticks,
                "pitch": qn.pitch,
                "velocity": qn.velocity,
            }
            for qn in hq
        ]

    if apply_hand_split and combined:
        hand_inputs = [
            HandNote(
                note_id=i,
                clip_index=0,
                clip_id=0,
                note_index_in_clip=i,
                abs_ticks=int(n["abs_ticks"]),
                start_ticks=int(n["abs_ticks"]),
                length_ticks=max(60, int(n["length_ticks"])),
                pitch=int(n["pitch"]),
                velocity=int(n["velocity"]),
            )
            for i, n in enumerate(combined)
        ]
        split_res, _ = split_notes_two_hands(
            hand_inputs, beats_per_bar=max(1, int(plan.beats_per_bar))
        )
        plan.rh_notes = _cleanup_hand_notes(
            [
                {
                    "abs_ticks": hn.abs_ticks,
                    "length_ticks": hn.length_ticks,
                    "pitch": hn.pitch,
                    "velocity": hn.velocity,
                }
                for hn in split_res
                if hn.hand == "RH"
            ]
        )
        plan.lh_notes = _cleanup_hand_notes(
            [
                {
                    "abs_ticks": hn.abs_ticks,
                    "length_ticks": hn.length_ticks,
                    "pitch": hn.pitch,
                    "velocity": hn.velocity,
                }
                for hn in split_res
                if hn.hand == "LH"
            ]
        )
        plan.merged_notes = sorted(
            [*plan.rh_notes, *plan.lh_notes],
            key=lambda x: (x["abs_ticks"], x["pitch"]),
        )
    else:
        plan.merged_notes = combined
        plan.rh_notes = list(combined)
        plan.lh_notes = []


def generate_arrangement_plan(
    client: SoundCraftClient,
    *,
    audio_track_id: int,
    melody_track_id: int,
    bass_track_id: int,
    chord_json_path: str | Path | None = None,
    include_melody_skeleton: bool = True,
    include_bass_skeleton: bool = True,
    apply_cleanup: bool = True,
    apply_hand_split: bool = True,
    store: PatternDatasetStore | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> ArrangementPlan:
    """前提チェック・DP 最適パターン選択・抑揚付与・仕上げ処理を実行しアレンジプランを返す。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    client.ensure_connected()
    session = client.session_inspect("full")
    target_store = store or PatternDatasetStore()

    chk = validate_generation_prerequisites(
        session,
        audio_track_id=audio_track_id,
        melody_track_id=melody_track_id,
        bass_track_id=bass_track_id,
        chord_json_path=chord_json_path,
        store=target_store,
    )
    if not chk.ok:
        raise ValueError("生成前提チェック失敗:\n" + "\n".join(chk.errors))

    audio_path = _resolve_audio_track_path(
        client, session, int(audio_track_id), f"arrange_ref_{audio_track_id}.wav", log
    )
    if chord_json_path and Path(chord_json_path).expanduser().is_file():
        chord_res = ChordAnalysisResult.load_json(chord_json_path)
    else:
        chord_res = restore_chords_from_soundcraft(
            client, audio_path=str(audio_path), tempo_events=_parse_tempo_events(session)
        )
    if not chord_res.segments:
        raise ValueError("コード区間が見つかりません。")

    mel_notes, _ = _collect_merged_midi_events(
        client, [int(melody_track_id)], mask_top_melody=False
    )
    bass_notes, _ = _collect_merged_midi_events(client, [int(bass_track_id)], mask_top_melody=False)
    log(f"骨格 MIDI 取得完了: 主旋律={len(mel_notes)} notes, ベース={len(bass_notes)} notes")

    patterns = target_store.load_all_arrange_patterns(only_approved=True)
    vel_records = target_store.load_all_velocity_patterns()
    log(f"データセット読込: パターン={len(patterns)} 件, 抑揚={len(vel_records)} 件")

    y, sr = librosa.load(str(audio_path), sr=22050, mono=True)
    seg_plans: list[SegmentArrangementPlan] = []
    dp_candidates: list[list[PatternCandidateOption]] = []

    for idx, seg in enumerate(chord_res.segments):
        k_name, k_pc, k_mode = chord_res.key_at_beat(seg.start_beat)
        feats = extract_segment_audio_features(y, sr, seg.start_sec, seg.end_sec)
        scored: list[PatternCandidateOption] = []
        for pat in patterns:
            sc, reason = _score_pattern_for_segment(pat, seg, feats, k_pc, k_mode)
            scored.append(PatternCandidateOption(pattern=pat, score=sc, reason=reason))
        scored.sort(key=lambda c: c.score, reverse=True)
        top_cands = scored[:6]
        dp_candidates.append(top_cands)
        vel_rec = _select_best_velocity_record(vel_records, seg, feats, k_pc, k_mode)
        seg_plans.append(
            SegmentArrangementPlan(
                segment_index=idx,
                start_beat=float(seg.start_beat),
                end_beat=float(seg.end_beat),
                start_sec=float(seg.start_sec),
                end_sec=float(seg.end_sec),
                chord=seg.chord,
                key_name=k_name,
                key_root_pc=k_pc,
                key_mode=k_mode,
                audio_features=feats,
                candidates=top_cands,
                selected_candidate_index=0,
                velocity_record=vel_rec,
            )
        )

    # DP による声部連結・同一曲連続性を考慮した最適パターン列選択
    n_segs = len(seg_plans)
    if n_segs > 0 and all(dp_candidates):
        dp_cost: list[list[float]] = []
        dp_back: list[list[int]] = []
        for k_i, cand in enumerate(dp_candidates[0]):
            dp_cost_0 = 1.0 - cand.score
            if k_i == 0:
                dp_cost.append([dp_cost_0])
                dp_back.append([-1])
            else:
                dp_cost[0].append(dp_cost_0)
                dp_back[0].append(-1)

        for s_i in range(1, n_segs):
            row_cost: list[float] = []
            row_back: list[int] = []
            dst_root, _, _ = parse_chord_full(seg_plans[s_i].chord)
            prev_root, _, _ = parse_chord_full(seg_plans[s_i - 1].chord)
            for cand in dp_candidates[s_i]:
                cur_center = _pattern_pitch_center(cand.pattern, dst_root)
                best_v = 1e9
                best_p = 0
                for p_idx, p_cand in enumerate(dp_candidates[s_i - 1]):
                    prev_center = _pattern_pitch_center(p_cand.pattern, prev_root)
                    jump_pen = abs(cur_center - prev_center) / 36.0
                    same_song_bonus = (
                        -0.06 if cand.pattern.song_id == p_cand.pattern.song_id else 0.0
                    )
                    total_c = (
                        dp_cost[s_i - 1][p_idx]
                        + (1.0 - cand.score)
                        + 0.18 * jump_pen
                        + same_song_bonus
                    )
                    if total_c < best_v:
                        best_v = total_c
                        best_p = p_idx
                row_cost.append(best_v)
                row_back.append(best_p)
            dp_cost.append(row_cost)
            dp_back.append(row_back)

        last_best = min(range(len(dp_cost[-1])), key=lambda k: dp_cost[-1][k])
        cur_k = last_best
        for s_i in range(n_segs - 1, -1, -1):
            seg_plans[s_i].selected_candidate_index = cur_k
            cur_k = dp_back[s_i][cur_k]

    session_bpm = float(chord_res.bpm or get_session_effective_bpm(session))
    plan = ArrangementPlan(
        audio_path=str(audio_path),
        duration_sec=float(chord_res.duration_sec),
        bpm=session_bpm,
        beats_per_bar=int(chord_res.beats_per_bar),
        beat_times=list(chord_res.beat_times),
        melody_notes=mel_notes,
        bass_notes=bass_notes,
        segment_plans=seg_plans,
    )
    rebuild_arrangement_notes(
        plan,
        include_melody_skeleton=include_melody_skeleton,
        include_bass_skeleton=include_bass_skeleton,
        apply_cleanup=apply_cleanup,
        apply_hand_split=apply_hand_split,
    )
    log(
        f"ピアノアレンジ生成完了: {len(seg_plans)} 区間, "
        f"RH={len(plan.rh_notes)} notes, LH={len(plan.lh_notes)} notes, "
        f"CC64={len(plan.cc64_events)}"
    )
    return plan


def write_notes_to_smf(
    out_midi_path: str | Path,
    notes: list[dict[str, Any]],
    cc64_events: list[MidiCCEvent],
    *,
    bpm: float = 120.0,
    beats_per_bar: int = 4,
) -> Path:
    """アレンジノート列と CC#64 イベントを SMF (.mid) へ書き出す。"""
    out = Path(out_midi_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    mid = mido.MidiFile(type=1, ticks_per_beat=TICKS_PER_QUARTER)
    meta_tr = mido.MidiTrack()
    mid.tracks.append(meta_tr)
    tempo_us = max(150_000, min(2_000_000, int(round(60_000_000.0 / max(20.0, float(bpm))))))
    meta_tr.append(mido.MetaMessage("set_tempo", tempo=tempo_us, time=0))
    meta_tr.append(
        mido.MetaMessage(
            "time_signature", numerator=max(1, int(beats_per_bar)), denominator=4, time=0
        )
    )
    meta_tr.append(mido.MetaMessage("end_of_track", time=0))

    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    raw_msgs: list[tuple[int, int, str, int, int]] = []
    for cc in cc64_events:
        raw_msgs.append((max(0, int(cc.tick)), 0, "cc", int(cc.control), int(cc.value)))
    for n in notes:
        s_t = max(0, int(n["abs_ticks"]))
        e_t = s_t + max(60, int(n["length_ticks"]))
        p = max(0, min(127, int(n["pitch"])))
        v = max(1, min(127, int(n["velocity"])))
        raw_msgs.append((s_t, 2, "note_on", p, v))
        raw_msgs.append((e_t, 1, "note_off", p, 0))

    raw_msgs.sort(key=lambda x: (x[0], x[1], x[3]))
    last_t = 0
    for tick_pos, _, kind, p1, p2 in raw_msgs:
        delta = max(0, tick_pos - last_t)
        if kind == "cc":
            tr.append(mido.Message("control_change", channel=0, control=p1, value=p2, time=delta))
        elif kind == "note_on":
            tr.append(mido.Message("note_on", channel=0, note=p1, velocity=p2, time=delta))
        else:
            tr.append(mido.Message("note_off", channel=0, note=p1, velocity=0, time=delta))
        last_t = tick_pos
    tr.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(str(out))
    return out


def apply_arrangement_to_soundcraft(
    client: SoundCraftClient,
    plan: ArrangementPlan,
    *,
    rh_track_name: str = "AI Arrange (RH)",
    lh_track_name: str = "AI Arrange (LH)",
    single_track_name: str = "AI Arrange",
    split_hands: bool = True,
    instrument: InstrumentPlugin | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """生成アレンジを SoundCraft へ反映（右手→左手順・固有カラー・音源プリセット適用）する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    created_ids: list[int] = []

    if split_hands and plan.rh_notes and plan.lh_notes:
        rh_mid = CACHE_DIR / "arrange_out_rh.mid"
        lh_mid = CACHE_DIR / "arrange_out_lh.mid"
        write_notes_to_smf(
            rh_mid, plan.rh_notes, plan.cc64_events, bpm=plan.bpm, beats_per_bar=plan.beats_per_bar
        )
        write_notes_to_smf(
            lh_mid, plan.lh_notes, plan.cc64_events, bpm=plan.bpm, beats_per_bar=plan.beats_per_bar
        )
        # 右手 → 左手の順に取り込む
        rh_ids = import_midi_file_to_soundcraft(
            client,
            rh_mid,
            target_name=rh_track_name,
            tempo_map=False,
            assign_colors_cb=assign_unique_track_colors,
            log_cb=log,
        )
        lh_ids = import_midi_file_to_soundcraft(
            client,
            lh_mid,
            target_name=lh_track_name,
            tempo_map=False,
            assign_colors_cb=assign_unique_track_colors,
            log_cb=log,
        )
        created_ids.extend(rh_ids)
        created_ids.extend(lh_ids)
    else:
        full_mid = CACHE_DIR / "arrange_out_full.mid"
        write_notes_to_smf(
            full_mid,
            plan.merged_notes,
            plan.cc64_events,
            bpm=plan.bpm,
            beats_per_bar=plan.beats_per_bar,
        )
        ids = import_midi_file_to_soundcraft(
            client,
            full_mid,
            target_name=single_track_name,
            tempo_map=False,
            assign_colors_cb=assign_unique_track_colors,
            log_cb=log,
        )
        created_ids.extend(ids)

    if instrument is not None and created_ids:
        apply_instrument_to_tracks(
            client,
            created_ids,
            instrument_plugin_id=None if instrument.preset_path else instrument.id,
            instrument_preset_path=instrument.preset_path,
            log=log,
        )

    log(f"生成ピアノアレンジを SoundCraft へ出力しました (track_ids={created_ids})。")
    return created_ids
