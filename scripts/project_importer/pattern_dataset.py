"""ピアノアレンジパターン＆ベロシティ抑揚データセット収録・管理モジュール。"""

from __future__ import annotations

import contextlib
import json
import math
import re
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import librosa
import mido
import numpy as np

from scripts.common.midi_utils import CACHE_DIR, get_session_effective_bpm
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.chord_analyzer import (
    ChordAnalysisResult,
    ChordSegment,
    parse_chord_full,
    restore_chords_from_soundcraft,
)
from scripts.project_importer.piano_transcriber import (
    load_midi_notes_for_hand_split,
    transcribe_piano_audio_to_midi,
)
from scripts.project_importer.track_sync import _bounce_single_track, _parse_tempo_events

TICKS_PER_QUARTER = 960
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARRANGE_DIR = PROJECT_ROOT / "datasets" / "piano_arrange"
DEFAULT_VELOCITY_DIR = PROJECT_ROOT / "datasets" / "velocity_dynamics"


@dataclass
class PrerequisiteCheckResult:
    """収録・生成前の必須準備チェック結果。"""

    ok: bool
    items: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class NormalizedNoteEvent:
    """コードルート基準・拍正規化時刻で表現された 1 ノート。"""

    rel_semi: int
    norm_start: float
    norm_dur: float
    velocity: int
    rel_beat: float = 0.0
    dur_beats: float = 0.25
    is_lead_in: bool = False


@dataclass
class ArrangePatternRecord:
    """小節／コード区間単位のピアノアレンジパターン（パターンMIDI＋音響・音楽コンテキスト）。"""

    song_id: str
    song_title: str
    segment_index: int
    chord: str
    chord_root_pc: int
    chord_quality: str
    key_name: str
    key_root_pc: int
    key_mode: str
    duration_beats: float
    beats_per_bar: int
    rh_notes: list[NormalizedNoteEvent] = field(default_factory=list)
    lh_notes: list[NormalizedNoteEvent] = field(default_factory=list)
    notes: list[NormalizedNoteEvent] = field(default_factory=list)
    audio_features: dict[str, float] = field(default_factory=dict)
    clip_midi_path: str = ""
    source_start_beat: float = 0.0
    source_end_beat: float = 4.0
    bpm: float = 120.0
    target_bar_start_beat: float = 4.0
    lead_in_beats: float = 0.0
    chord_function: str = "T"
    modulation_context: str = ""
    atmosphere_tags: list[str] = field(default_factory=list)
    status: str = "approved"  # "approved" | "pending" | "rejected"

    def to_dict(self) -> dict[str, Any]:
        return {
            "song_id": self.song_id,
            "song_title": self.song_title,
            "segment_index": self.segment_index,
            "chord": self.chord,
            "chord_root_pc": self.chord_root_pc,
            "chord_quality": self.chord_quality,
            "key_name": self.key_name,
            "key_root_pc": self.key_root_pc,
            "key_mode": self.key_mode,
            "duration_beats": round(self.duration_beats, 4),
            "beats_per_bar": self.beats_per_bar,
            "rh_notes": [asdict(n) for n in self.rh_notes],
            "lh_notes": [asdict(n) for n in self.lh_notes],
            "notes": [asdict(n) for n in self.notes],
            "audio_features": self.audio_features,
            "clip_midi_path": self.clip_midi_path,
            "source_start_beat": round(self.source_start_beat, 4),
            "source_end_beat": round(self.source_end_beat, 4),
            "bpm": round(self.bpm, 3),
            "target_bar_start_beat": round(self.target_bar_start_beat, 4),
            "lead_in_beats": round(self.lead_in_beats, 4),
            "chord_function": self.chord_function,
            "modulation_context": self.modulation_context,
            "atmosphere_tags": list(self.atmosphere_tags),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArrangePatternRecord:
        rh = [NormalizedNoteEvent(**n) for n in data.get("rh_notes", [])]
        lh = [NormalizedNoteEvent(**n) for n in data.get("lh_notes", [])]
        merged = [NormalizedNoteEvent(**n) for n in data.get("notes", [])]
        if not merged and (rh or lh):
            merged = list(rh) + list(lh)
        return cls(
            song_id=str(data["song_id"]),
            song_title=str(data.get("song_title", data["song_id"])),
            segment_index=int(data["segment_index"]),
            chord=str(data["chord"]),
            chord_root_pc=int(data["chord_root_pc"]),
            chord_quality=str(data.get("chord_quality", "")),
            key_name=str(data.get("key_name", "C major")),
            key_root_pc=int(data.get("key_root_pc", 0)),
            key_mode=str(data.get("key_mode", "major")),
            duration_beats=float(data.get("duration_beats", 4.0)),
            beats_per_bar=int(data.get("beats_per_bar", 4)),
            rh_notes=rh,
            lh_notes=lh,
            notes=merged,
            audio_features={k: float(v) for k, v in data.get("audio_features", {}).items()},
            clip_midi_path=str(data.get("clip_midi_path", "")),
            source_start_beat=float(data.get("source_start_beat", 0.0)),
            source_end_beat=float(
                data.get("source_end_beat", float(data.get("duration_beats", 4.0)))
            ),
            bpm=float(data.get("bpm", 120.0)),
            target_bar_start_beat=float(
                data.get("target_bar_start_beat", float(data.get("beats_per_bar", 4)))
            ),
            lead_in_beats=float(data.get("lead_in_beats", 0.0)),
            chord_function=str(data.get("chord_function", "T")),
            modulation_context=str(data.get("modulation_context", "")),
            atmosphere_tags=[str(t) for t in data.get("atmosphere_tags", [])],
            status=str(data.get("status", "approved")),
        )


@dataclass
class VelocityDynamicsRecord:
    """アレンジパターンとは独立したベロシティ抑揚パターン。"""

    song_id: str
    song_title: str
    segment_index: int
    chord: str
    chord_function: str
    key_mode: str
    duration_beats: float
    mean_velocity: float
    velocity_range: float
    rms_mean: float
    rms_slope: float
    beat_velocity_curve: list[float] = field(default_factory=list)
    melody_contour_corr: float = 0.0
    accent_positions: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VelocityDynamicsRecord:
        return cls(
            song_id=str(data["song_id"]),
            song_title=str(data.get("song_title", data["song_id"])),
            segment_index=int(data["segment_index"]),
            chord=str(data["chord"]),
            chord_function=str(data.get("chord_function", "T")),
            key_mode=str(data.get("key_mode", "major")),
            duration_beats=float(data.get("duration_beats", 4.0)),
            mean_velocity=float(data.get("mean_velocity", 80.0)),
            velocity_range=float(data.get("velocity_range", 20.0)),
            rms_mean=float(data.get("rms_mean", 0.1)),
            rms_slope=float(data.get("rms_slope", 0.0)),
            beat_velocity_curve=[float(x) for x in data.get("beat_velocity_curve", [])],
            melody_contour_corr=float(data.get("melody_contour_corr", 0.0)),
            accent_positions=[int(x) for x in data.get("accent_positions", [])],
        )


def _slugify_song_id(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_")
    return clean.lower() or "song_untitled"


def _infer_chord_function(chord: str, key_root_pc: int, key_mode: str) -> str:
    root_pc, _, _ = parse_chord_full(chord)
    deg = (root_pc - key_root_pc) % 12
    if key_mode == "major":
        if deg in {0, 4, 9}:
            return "T"
        if deg in {2, 5}:
            return "SD"
        return "D"
    if deg in {0, 3, 8}:
        return "T"
    if deg in {2, 5}:
        return "SD"
    return "D"


def validate_recording_prerequisites(
    session: dict[str, Any],
    *,
    audio_track_id: int | None = None,
    midi_track_ids: list[int] | None = None,
    rh_track_id: int | None = None,
    lh_track_id: int | None = None,
    chord_json_path: str | Path | None = None,
    use_piano_audio_input: bool = False,
    piano_audio_track_id: int | None = None,
    piano_audio_path: str | Path | None = None,
) -> PrerequisiteCheckResult:
    """収録前の必須準備（基準音声・ピアノ演奏 MIDI/音声・コード/キー情報）を検証する。

    左右手分離は不要であり、単一未分離 MIDI トラックまたは複数 MIDI トラックの統合入力を許容する。
    """
    tracks = [t for t in session.get("tracks", []) if isinstance(t, dict) and "id" in t]
    markers = [m for m in session.get("markers", []) if isinstance(m, dict)]

    audio_tracks = [t for t in tracks if t.get("kind") == "audio"]
    midi_tracks = [t for t in tracks if t.get("kind") in {"instrument", "midi"}]
    midi_id_set = {int(t["id"]) for t in midi_tracks}

    has_audio = (
        any(int(t["id"]) == int(audio_track_id) for t in audio_tracks)
        if audio_track_id is not None
        else len(audio_tracks) > 0
    )

    if use_piano_audio_input:
        has_piano_file = bool(piano_audio_path and Path(piano_audio_path).expanduser().is_file())
        has_piano_tr = piano_audio_track_id is not None and any(
            int(t["id"]) == int(piano_audio_track_id) for t in audio_tracks
        )
        piano_ok = has_piano_file or has_piano_tr
        piano_item = {
            "label": "ピアノ演奏オーディオ (自動MIDI採譜)",
            "ok": piano_ok,
            "detail": (
                "音声ファイル指定済み"
                if has_piano_file
                else ("オーディオトラック選択済み" if has_piano_tr else "ピアノ音声が未指定")
            ),
        }
    else:
        selected_ids = list(midi_track_ids or [])
        if not selected_ids:
            selected_ids = [int(tid) for tid in (rh_track_id, lh_track_id) if tid is not None]
        if selected_ids:
            valid_selected = [tid for tid in selected_ids if int(tid) in midi_id_set]
            midi_ok = len(valid_selected) > 0
            detail_str = (
                f"{len(valid_selected)} トラック選択済み（未分離/複数統合可）"
                if midi_ok
                else "選択された MIDI トラックが見つかりません"
            )
        else:
            midi_ok = len(midi_tracks) > 0
            detail_str = (
                f"{len(midi_tracks)} 件検出（未分離/複数統合可）"
                if midi_ok
                else "MIDI / Instrument トラックがありません"
            )
        piano_item = {
            "label": "ピアノ演奏 MIDI トラック（未分離／複数選択可）",
            "ok": midi_ok,
            "detail": detail_str,
        }

    has_chord_markers = any(int(m.get("ruler", 1)) == 2 for m in markers)
    has_key_markers = any(int(m.get("ruler", 1)) == 3 for m in markers)

    has_json = False
    if chord_json_path:
        p = Path(chord_json_path).expanduser()
        has_json = p.is_file()

    has_chords = has_chord_markers or has_json
    has_keys = has_key_markers or has_json

    items = [
        {
            "label": "基準オーディオトラック",
            "ok": has_audio,
            "detail": f"{len(audio_tracks)} 件検出" if has_audio else "オーディオトラックが未存在",
        },
        piano_item,
        {
            "label": "コード情報 (Markers 2 または JSON)",
            "ok": has_chords,
            "detail": "準備済み" if has_chords else "コードマーカー/JSON が未登録",
        },
        {
            "label": "キー情報 (Markers 3 または JSON)",
            "ok": has_keys,
            "detail": "準備済み" if has_keys else "キーマーカー/JSON が未登録",
        },
    ]

    errors = [f"{it['label']}が未準備です（{it['detail']}）。" for it in items if not it["ok"]]
    return PrerequisiteCheckResult(ok=len(errors) == 0, items=items, errors=errors)


def extract_segment_audio_features(
    y: np.ndarray,
    sr: int,
    start_sec: float,
    end_sec: float,
) -> dict[str, float]:
    """音声区間の RMS・変化勾配・オンセット密度・スペクトル重心・帯域比を抽出する。"""
    s_idx = max(0, int(round(start_sec * sr)))
    e_idx = min(len(y), int(round(end_sec * sr)))
    seg_y = y[s_idx:e_idx]
    if len(seg_y) < max(256, sr // 20):
        return {
            "rms_mean": 0.0,
            "rms_slope": 0.0,
            "onset_density": 0.0,
            "spectral_centroid": 0.0,
            "low_ratio": 0.33,
            "mid_ratio": 0.34,
            "high_ratio": 0.33,
        }

    rms = librosa.feature.rms(y=seg_y)[0]
    rms_mean = float(np.mean(rms))
    if len(rms) >= 2:
        half = len(rms) // 2
        rms_slope = float(np.mean(rms[half:]) - np.mean(rms[:half]))
    else:
        rms_slope = 0.0

    dur = max(0.05, float(len(seg_y)) / float(sr))
    onsets = librosa.onset.onset_detect(y=seg_y, sr=sr)
    onset_density = float(len(onsets)) / dur

    cent = librosa.feature.spectral_centroid(y=seg_y, sr=sr)[0]
    spectral_centroid = float(np.mean(cent)) if len(cent) > 0 else 0.0

    spec = np.abs(np.fft.rfft(seg_y))
    freqs = np.fft.rfftfreq(len(seg_y), d=1.0 / float(sr))
    total_e = float(np.sum(spec)) + 1e-8
    low_e = float(np.sum(spec[freqs < 250.0])) / total_e
    mid_e = float(np.sum(spec[(freqs >= 250.0) & (freqs < 2000.0)])) / total_e
    high_e = float(np.sum(spec[freqs >= 2000.0])) / total_e

    return {
        "rms_mean": round(rms_mean, 5),
        "rms_slope": round(rms_slope, 5),
        "onset_density": round(onset_density, 3),
        "spectral_centroid": round(spectral_centroid, 1),
        "low_ratio": round(low_e, 4),
        "mid_ratio": round(mid_e, 4),
        "high_ratio": round(high_e, 4),
    }


def _collect_track_midi_notes(client: SoundCraftClient, track_id: int) -> list[dict[str, Any]]:
    tr_info = client.track_inspect(track_id)
    notes: list[dict[str, Any]] = []
    for clip in tr_info.get("clips", []):
        if not isinstance(clip, dict) or clip.get("id") is None:
            continue
        clip_start = int(clip.get("start_ticks", clip.get("start", 0)))
        res = client.execute("midi.notes", {"track": track_id, "clip": int(clip["id"])})
        for n in res.get("notes", []) if isinstance(res, dict) else []:
            if not isinstance(n, dict):
                continue
            notes.append(
                {
                    "abs_ticks": int(n.get("start", 0)) + clip_start,
                    "length_ticks": max(60, int(n.get("length", 240))),
                    "pitch": int(n.get("pitch", 60)),
                    "velocity": max(1, min(127, int(n.get("velocity", 80)))),
                }
            )
    notes.sort(key=lambda x: (x["abs_ticks"], x["pitch"]))
    return notes


def _collect_merged_midi_events(
    client: SoundCraftClient,
    track_ids: list[int],
    *,
    melody_track_id: int | None = None,
    mask_top_melody: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """複数 MIDI トラックのノートおよび CC#64 イベントを統合取得する（主旋律マスク対応）。"""
    all_notes: list[dict[str, Any]] = []
    all_cc64: list[dict[str, Any]] = []

    for tid in track_ids:
        exported_ok = False
        with contextlib.suppress(Exception):
            with tempfile.NamedTemporaryFile(suffix=".mid", delete=False) as tf:
                tmp_mid = Path(tf.name)
            try:
                client.execute("file.export_midi", {"path": str(tmp_mid), "tracks": [int(tid)]})
                if tmp_mid.is_file() and tmp_mid.stat().st_size > 14:
                    mid = mido.MidiFile(str(tmp_mid))
                    tpb = max(1, int(mid.ticks_per_beat))
                    scale = float(TICKS_PER_QUARTER) / float(tpb)
                    for tr in mid.tracks:
                        abs_t = 0
                        active: dict[tuple[int, int], list[tuple[int, int]]] = {}
                        for msg in tr:
                            abs_t += int(msg.time)
                            scaled_t = round(abs_t * scale)
                            if msg.type == "control_change" and msg.control == 64:
                                all_cc64.append({"abs_ticks": scaled_t, "value": int(msg.value)})
                            elif msg.type == "note_on" and msg.velocity > 0:
                                active.setdefault((msg.channel, msg.note), []).append(
                                    (scaled_t, int(msg.velocity))
                                )
                            elif msg.type == "note_off" or (
                                msg.type == "note_on" and msg.velocity == 0
                            ):
                                stack = active.get((msg.channel, msg.note))
                                if stack:
                                    s_t, vel = stack.pop(0)
                                    all_notes.append(
                                        {
                                            "abs_ticks": s_t,
                                            "length_ticks": max(60, scaled_t - s_t),
                                            "pitch": int(msg.note),
                                            "velocity": vel,
                                            "track_id": int(tid),
                                        }
                                    )
                    exported_ok = True
            finally:
                with contextlib.suppress(OSError):
                    tmp_mid.unlink()

        if not exported_ok:
            for n in _collect_track_midi_notes(client, int(tid)):
                n["track_id"] = int(tid)
                all_notes.append(n)

    if melody_track_id is not None and int(melody_track_id) not in {int(t) for t in track_ids}:
        mel_notes = _collect_track_midi_notes(client, int(melody_track_id))
        if mel_notes:
            filtered: list[dict[str, Any]] = []
            for n in all_notes:
                t_n = int(n["abs_ticks"])
                p_n = int(n["pitch"])
                is_mel = any(
                    abs(int(m["abs_ticks"]) - t_n) <= 90 and int(m["pitch"]) == p_n
                    for m in mel_notes
                )
                if not is_mel:
                    filtered.append(n)
            all_notes = filtered

    if mask_top_melody and all_notes:
        # 各発音窓 (120 ticks) の最高音 (>=60) と連続する単音メロディ (>=64) を除外
        all_notes.sort(key=lambda x: (x["abs_ticks"], x["pitch"]))
        masked: list[dict[str, Any]] = []
        last_mel_pitch: int | None = None
        i = 0
        while i < len(all_notes):
            t0 = int(all_notes[i]["abs_ticks"])
            grp = [all_notes[i]]
            j = i + 1
            while j < len(all_notes) and int(all_notes[j]["abs_ticks"]) - t0 <= 120:
                grp.append(all_notes[j])
                j += 1
            if len(grp) >= 2:
                max_p = max(int(x["pitch"]) for x in grp)
                if max_p >= 60:
                    last_mel_pitch = max_p
                    grp = [x for x in grp if int(x["pitch"]) != max_p] or grp
            elif len(grp) == 1:
                p_single = int(grp[0]["pitch"])
                if (
                    p_single >= 64
                    and last_mel_pitch is not None
                    and abs(p_single - last_mel_pitch) <= 7
                ):
                    last_mel_pitch = p_single
                    grp = []
            masked.extend(grp)
            i = j
        all_notes = masked

    all_notes.sort(key=lambda x: (x["abs_ticks"], x["pitch"]))
    all_cc64.sort(key=lambda x: x["abs_ticks"])
    return all_notes, all_cc64


def extract_segment_notes_with_arpeggio_lead_in(
    notes: list[dict[str, Any]],
    seg: ChordSegment,
    chord_root_pc: int,
    *,
    beats_per_bar: int = 4,
    max_lead_in_beats: float = 2.0,
) -> tuple[list[NormalizedNoteEvent], float]:
    """対象区間と前小節末尾の先行アルペジオ／装飾音を一体抽出し、2小節目基準で返す。

    Returns:
        (normalized_events, lead_in_beats)
        - rel_beat: 2小節目1拍目 (対象区間開始) を 0.0 とした相対拍位置 (先行音は負値)
    """
    seg_start_beat = float(seg.start_beat)
    seg_end_beat = float(seg.end_beat)
    span_beats = max(0.25, seg_end_beat - seg_start_beat)

    # 先行アルペジオ／装飾音の遡り探索
    search_lo = max(0.0, seg_start_beat - min(float(max_lead_in_beats), float(beats_per_bar) * 0.5))
    pre_candidates = [
        n
        for n in notes
        if search_lo - 1e-4 <= (float(n["abs_ticks"]) / TICKS_PER_QUARTER) < seg_start_beat - 0.03
    ]
    pre_candidates.sort(key=lambda x: float(x["abs_ticks"]), reverse=True)

    lead_in_raw: list[dict[str, Any]] = []
    anchor_beat = seg_start_beat
    for cand in pre_candidates:
        c_beat = float(cand["abs_ticks"]) / TICKS_PER_QUARTER
        c_end_beat = c_beat + float(cand["length_ticks"]) / TICKS_PER_QUARTER
        gap = anchor_beat - c_beat
        # 小節境界へ連続して流れ込むアルペジオ／装飾音 (間隔 <= 0.42 拍、または境界を跨ぐ保持音)
        if gap <= 0.42 or c_end_beat >= seg_start_beat - 0.05:
            lead_in_raw.append(cand)
            anchor_beat = min(anchor_beat, c_beat)
        else:
            break

    lead_in_beats = (
        max(
            0.0,
            seg_start_beat - min(float(n["abs_ticks"]) / TICKS_PER_QUARTER for n in lead_in_raw),
        )
        if lead_in_raw
        else 0.0
    )

    events: list[NormalizedNoteEvent] = []
    for n in sorted(lead_in_raw, key=lambda x: (x["abs_ticks"], x["pitch"])):
        n_beat = float(n["abs_ticks"]) / TICKS_PER_QUARTER
        rel_b = n_beat - seg_start_beat  # 負値
        dur_b = max(0.05, float(n["length_ticks"]) / TICKS_PER_QUARTER)
        events.append(
            NormalizedNoteEvent(
                rel_semi=int(n["pitch"]) - int(chord_root_pc),
                norm_start=round(rel_b / span_beats, 4),
                norm_dur=round(dur_b / span_beats, 4),
                velocity=int(n["velocity"]),
                rel_beat=round(rel_b, 4),
                dur_beats=round(dur_b, 4),
                is_lead_in=True,
            )
        )

    for n in notes:
        n_beat = float(n["abs_ticks"]) / TICKS_PER_QUARTER
        if seg_start_beat - 0.03 <= n_beat < seg_end_beat - 0.02:
            rel_b = max(0.0, n_beat - seg_start_beat)
            dur_b = max(0.05, min(span_beats * 2.0, float(n["length_ticks"]) / TICKS_PER_QUARTER))
            events.append(
                NormalizedNoteEvent(
                    rel_semi=int(n["pitch"]) - int(chord_root_pc),
                    norm_start=round(max(0.0, min(0.99, rel_b / span_beats)), 4),
                    norm_dur=round(max(0.02, min(2.0, dur_b / span_beats)), 4),
                    velocity=int(n["velocity"]),
                    rel_beat=round(rel_b, 4),
                    dur_beats=round(dur_b, 4),
                    is_lead_in=False,
                )
            )

    return events, round(lead_in_beats, 4)


def write_pattern_loop_midi(
    out_midi_path: str | Path,
    events: list[NormalizedNoteEvent],
    *,
    chord_root_pc: int,
    target_bar_start_beat: float,
    duration_beats: float,
    bpm: float = 120.0,
    beats_per_bar: int = 4,
    cc64_events: list[dict[str, Any]] | None = None,
    seg_start_beat: float = 0.0,
    lead_in_beats: float = 0.0,
) -> Path:
    """2小節目1拍目 (target_bar_start_beat) を基準に先行アルペジオ込みパターンMIDIを書き出す。"""
    out = Path(out_midi_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    mid = mido.MidiFile(type=1, ticks_per_beat=TICKS_PER_QUARTER)
    meta_tr = mido.MidiTrack()
    mid.tracks.append(meta_tr)
    tempo_us = max(150_000, min(2_000_000, int(round(60_000_000.0 / max(20.0, float(bpm))))))
    meta_tr.append(mido.MetaMessage("set_tempo", tempo=tempo_us, time=0))
    meta_tr.append(
        mido.MetaMessage(
            "time_signature",
            numerator=max(1, int(beats_per_bar)),
            denominator=4,
            time=0,
        )
    )
    meta_tr.append(mido.MetaMessage("end_of_track", time=0))

    note_tr = mido.MidiTrack()
    mid.tracks.append(note_tr)
    raw_msgs: list[tuple[int, int, str, int, int]] = []

    for ev in events:
        # 2小節目1拍目 (target_bar_start_beat) に本来の区間頭を合わせる (先行音は1小節目末尾へ)
        midi_beat = max(0.0, float(target_bar_start_beat) + float(ev.rel_beat))
        s_tick = max(0, int(round(midi_beat * TICKS_PER_QUARTER)))
        len_ticks = max(60, int(round(float(ev.dur_beats) * TICKS_PER_QUARTER)))
        e_tick = s_tick + len_ticks
        # 元の実ピッチ復元 (C4=60 付近を基準に絶対音域維持)
        pitch = int(chord_root_pc) + int(ev.rel_semi)
        while pitch < 21:
            pitch += 12
        while pitch > 108:
            pitch -= 12
        vel = max(1, min(127, int(ev.velocity)))
        raw_msgs.append((s_tick, 2, "note_on", pitch, vel))
        raw_msgs.append((e_tick, 1, "note_off", pitch, 0))

    if cc64_events:
        win_lo = seg_start_beat - lead_in_beats
        win_hi = seg_start_beat + duration_beats
        for cc in cc64_events:
            cc_b = float(cc["abs_ticks"]) / TICKS_PER_QUARTER
            if win_lo - 0.05 <= cc_b <= win_hi + 0.05:
                rel_b = cc_b - seg_start_beat
                cc_tick = max(0, int(round((target_bar_start_beat + rel_b) * TICKS_PER_QUARTER)))
                raw_msgs.append((cc_tick, 0, "cc", 64, max(0, min(127, int(cc["value"])))))

    raw_msgs.sort(key=lambda x: (x[0], x[1], x[3]))
    last_t = 0
    for tick_pos, _, kind, p1, p2 in raw_msgs:
        delta = max(0, tick_pos - last_t)
        if kind == "cc":
            note_tr.append(
                mido.Message("control_change", channel=0, control=p1, value=p2, time=delta)
            )
        elif kind == "note_on":
            note_tr.append(mido.Message("note_on", channel=0, note=p1, velocity=p2, time=delta))
        else:
            note_tr.append(mido.Message("note_off", channel=0, note=p1, velocity=0, time=delta))
        last_t = tick_pos
    note_tr.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(str(out))
    return out


def _infer_atmosphere_tags(
    feats: dict[str, float],
    lead_in_beats: float,
    note_count: int,
    dur_beats: float,
) -> list[str]:
    tags: list[str] = []
    rms = float(feats.get("rms_mean", 0.0))
    cent = float(feats.get("spectral_centroid", 0.0))
    dens = float(note_count) / max(0.5, float(dur_beats))
    tags.append("energetic" if rms >= 0.12 else "quiet")
    tags.append("bright" if cent >= 1800.0 else "warm")
    tags.append("dense" if dens >= 4.0 else "sparse")
    if lead_in_beats > 0.05:
        tags.append("arpeggiated_lead_in")
    return tags


def transpose_pattern_to_chord(
    pattern: ArrangePatternRecord,
    target_chord: str,
    *,
    rh_center_midi: int = 67,
    lh_center_midi: int = 48,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """相対半音オフセット表現のパターンを任意ターゲットコードへ移調復元する。"""
    target_root_pc, _, _ = parse_chord_full(target_chord)
    span_ticks = max(240.0, pattern.duration_beats * TICKS_PER_QUARTER)

    def _restore(events: list[NormalizedNoteEvent], center: int) -> list[dict[str, Any]]:
        if not events:
            return []
        raw_pitches = [target_root_pc + ev.rel_semi for ev in events]
        avg_p = sum(raw_pitches) / float(len(raw_pitches))
        oct_shift = round((center - avg_p) / 12.0) * 12
        restored: list[dict[str, Any]] = []
        for ev, p in zip(events, raw_pitches, strict=True):
            midi_p = max(21, min(108, int(p + oct_shift)))
            restored.append(
                {
                    "pitch": midi_p,
                    "start_ticks": int(round(ev.norm_start * span_ticks)),
                    "length_ticks": max(60, int(round(ev.norm_dur * span_ticks))),
                    "velocity": int(ev.velocity),
                }
            )
        return restored

    return _restore(pattern.rh_notes, rh_center_midi), _restore(pattern.lh_notes, lh_center_midi)


def extract_velocity_dynamics(
    song_id: str,
    song_title: str,
    seg_index: int,
    seg: ChordSegment,
    key_root_pc: int,
    key_mode: str,
    rh_notes: list[NormalizedNoteEvent],
    lh_notes: list[NormalizedNoteEvent],
    audio_features: dict[str, float],
    *,
    num_bins: int = 8,
) -> VelocityDynamicsRecord:
    """音高パターンとは独立してベロシティの抑揚付け方パターンを抽出する。"""
    all_notes = sorted(rh_notes + lh_notes, key=lambda n: n.norm_start)
    if not all_notes:
        return VelocityDynamicsRecord(
            song_id=song_id,
            song_title=song_title,
            segment_index=seg_index,
            chord=seg.chord,
            chord_function=_infer_chord_function(seg.chord, key_root_pc, key_mode),
            key_mode=key_mode,
            duration_beats=max(0.25, seg.end_beat - seg.start_beat),
            mean_velocity=80.0,
            velocity_range=0.0,
            rms_mean=float(audio_features.get("rms_mean", 0.0)),
            rms_slope=float(audio_features.get("rms_slope", 0.0)),
            beat_velocity_curve=[1.0] * num_bins,
        )

    vels = [float(n.velocity) for n in all_notes]
    mean_v = max(1.0, float(np.mean(vels)))
    v_range = float(max(vels) - min(vels))

    bins: list[list[float]] = [[] for _ in range(num_bins)]
    for n in all_notes:
        b = min(num_bins - 1, max(0, int(n.norm_start * num_bins)))
        bins[b].append(float(n.velocity) / mean_v)

    curve = [round(float(np.mean(b)), 3) if b else 1.0 for b in bins]
    accents = [i for i, val in enumerate(curve) if val >= 1.08]

    # 旋律起伏とベロシティの相関（上昇時に強くなる傾向など）
    corr = 0.0
    if len(rh_notes) >= 3:
        dp = np.diff([float(n.rel_semi) for n in rh_notes])
        dv = np.diff([float(n.velocity) for n in rh_notes])
        if float(np.std(dp)) > 1e-4 and float(np.std(dv)) > 1e-4:
            corr = float(np.corrcoef(dp, dv)[0, 1])
            if math.isnan(corr):
                corr = 0.0

    return VelocityDynamicsRecord(
        song_id=song_id,
        song_title=song_title,
        segment_index=seg_index,
        chord=seg.chord,
        chord_function=_infer_chord_function(seg.chord, key_root_pc, key_mode),
        key_mode=key_mode,
        duration_beats=max(0.25, seg.end_beat - seg.start_beat),
        mean_velocity=round(mean_v, 2),
        velocity_range=round(v_range, 2),
        rms_mean=float(audio_features.get("rms_mean", 0.0)),
        rms_slope=float(audio_features.get("rms_slope", 0.0)),
        beat_velocity_curve=curve,
        melody_contour_corr=round(corr, 3),
        accent_positions=accents,
    )


def apply_velocity_dynamics_pattern(
    notes: list[dict[str, Any]],
    dyn: VelocityDynamicsRecord,
    span_ticks: float,
    *,
    target_mean_velocity: float | None = None,
) -> list[dict[str, Any]]:
    """独立収録した抑揚パターンを既存のノート列へ適用して強弱を付与する。"""
    if not notes:
        return []
    curve = dyn.beat_velocity_curve or [1.0]
    nbins = len(curve)
    base_mean = target_mean_velocity if target_mean_velocity is not None else dyn.mean_velocity
    out: list[dict[str, Any]] = []
    for n in notes:
        rel_pos = max(0.0, min(0.999, float(n["start_ticks"]) / max(1.0, span_ticks)))
        b = min(nbins - 1, int(rel_pos * nbins))
        new_vel = int(round(max(15.0, min(127.0, base_mean * curve[b]))))
        updated = dict(n)
        updated["velocity"] = new_vel
        out.append(updated)
    return out


class PatternDatasetStore:
    """datasets/piano_arrange/ と datasets/velocity_dynamics/ の管理ストア。"""

    def __init__(
        self,
        arrange_dir: Path | None = None,
        velocity_dir: Path | None = None,
    ) -> None:
        self.arrange_dir = (arrange_dir or DEFAULT_ARRANGE_DIR).resolve()
        self.velocity_dir = (velocity_dir or DEFAULT_VELOCITY_DIR).resolve()
        (self.arrange_dir / "songs").mkdir(parents=True, exist_ok=True)
        (self.arrange_dir / "clips").mkdir(parents=True, exist_ok=True)
        (self.velocity_dir / "songs").mkdir(parents=True, exist_ok=True)

    def _index_path(self, base: Path) -> Path:
        return base / "index.json"

    def _load_index(self, base: Path) -> dict[str, Any]:
        p = self._index_path(base)
        if not p.is_file():
            return {"songs": {}}
        return json.loads(p.read_text(encoding="utf-8"))

    def _save_index(self, base: Path, data: dict[str, Any]) -> None:
        self._index_path(base).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _cleanup_song_clips(self, song_id: str) -> None:
        clips_dir = self.arrange_dir / "clips"
        if not clips_dir.is_dir():
            return
        for clip_file in clips_dir.glob(f"{song_id}_seg*.mid"):
            with contextlib.suppress(OSError):
                clip_file.unlink()

    def register_song_patterns(
        self,
        song_id: str,
        song_title: str,
        arrange_records: list[ArrangePatternRecord],
        velocity_records: list[VelocityDynamicsRecord],
    ) -> tuple[int, int]:
        """1 曲分のアレンジパターンと抑揚パターンをそれぞれのデータセットへ追記/更新登録する。"""
        arr_file = self.arrange_dir / "songs" / f"{song_id}.jsonl"
        arr_file.write_text(
            "\n".join(json.dumps(r.to_dict(), ensure_ascii=False) for r in arrange_records) + "\n",
            encoding="utf-8",
        )
        vel_file = self.velocity_dir / "songs" / f"{song_id}.jsonl"
        vel_file.write_text(
            "\n".join(json.dumps(r.to_dict(), ensure_ascii=False) for r in velocity_records) + "\n",
            encoding="utf-8",
        )

        qualities = dict(Counter(r.chord_quality or "maj" for r in arrange_records))
        arr_idx = self._load_index(self.arrange_dir)
        arr_idx.setdefault("songs", {})[song_id] = {
            "song_id": song_id,
            "song_title": song_title,
            "count": len(arrange_records),
            "approved_count": sum(1 for r in arrange_records if r.status != "rejected"),
            "qualities": qualities,
            "file": str(arr_file.relative_to(self.arrange_dir)),
        }
        self._save_index(self.arrange_dir, arr_idx)

        vel_idx = self._load_index(self.velocity_dir)
        vel_idx.setdefault("songs", {})[song_id] = {
            "song_id": song_id,
            "song_title": song_title,
            "count": len(velocity_records),
            "file": str(vel_file.relative_to(self.velocity_dir)),
        }
        self._save_index(self.velocity_dir, vel_idx)
        return len(arrange_records), len(velocity_records)

    def delete_song(self, song_id: str) -> bool:
        """指定曲のデータを両データセットおよびパターンMIDI群から削除する。"""
        removed = False
        self._cleanup_song_clips(song_id)
        for base in (self.arrange_dir, self.velocity_dir):
            idx = self._load_index(base)
            if song_id in idx.get("songs", {}):
                del idx["songs"][song_id]
                self._save_index(base, idx)
                removed = True
            f = base / "songs" / f"{song_id}.jsonl"
            if f.is_file():
                f.unlink()
                removed = True
        return removed

    def list_song_patterns(self, song_id: str) -> list[ArrangePatternRecord]:
        """指定曲に紐づくアレンジパターン一覧を返す。"""
        arr_file = self.arrange_dir / "songs" / f"{song_id}.jsonl"
        if not arr_file.is_file():
            return []
        records: list[ArrangePatternRecord] = []
        for line in arr_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(ArrangePatternRecord.from_dict(json.loads(line)))
        return records

    def set_pattern_status(self, song_id: str, segment_index: int, status: str) -> bool:
        """個別パターンの確認ステータス (approved / pending / rejected) を更新する。"""
        if status not in {"approved", "pending", "rejected"}:
            raise ValueError(f"不正なステータスです: {status}")
        records = self.list_song_patterns(song_id)
        updated = False
        for r in records:
            if r.segment_index == int(segment_index):
                r.status = status
                updated = True
                break
        if not updated:
            return False
        arr_file = self.arrange_dir / "songs" / f"{song_id}.jsonl"
        arr_file.write_text(
            "\n".join(json.dumps(r.to_dict(), ensure_ascii=False) for r in records) + "\n",
            encoding="utf-8",
        )
        arr_idx = self._load_index(self.arrange_dir)
        if song_id in arr_idx.get("songs", {}):
            arr_idx["songs"][song_id]["approved_count"] = sum(
                1 for r in records if r.status != "rejected"
            )
            self._save_index(self.arrange_dir, arr_idx)
        return True

    def delete_pattern(self, song_id: str, segment_index: int) -> bool:
        """個別パターンおよび対応するパターン MIDI ファイルを削除する。"""
        records = self.list_song_patterns(song_id)
        remaining: list[ArrangePatternRecord] = []
        removed_rec: ArrangePatternRecord | None = None
        for r in records:
            if r.segment_index == int(segment_index) and removed_rec is None:
                removed_rec = r
            else:
                remaining.append(r)
        if removed_rec is None:
            return False
        if removed_rec.clip_midi_path:
            clip_p = self.arrange_dir / removed_rec.clip_midi_path
            if clip_p.is_file():
                with contextlib.suppress(OSError):
                    clip_p.unlink()
        arr_file = self.arrange_dir / "songs" / f"{song_id}.jsonl"
        arr_file.write_text(
            ("\n".join(json.dumps(r.to_dict(), ensure_ascii=False) for r in remaining) + "\n")
            if remaining
            else "",
            encoding="utf-8",
        )
        arr_idx = self._load_index(self.arrange_dir)
        if song_id in arr_idx.get("songs", {}):
            arr_idx["songs"][song_id]["count"] = len(remaining)
            arr_idx["songs"][song_id]["approved_count"] = sum(
                1 for r in remaining if r.status != "rejected"
            )
            arr_idx["songs"][song_id]["qualities"] = dict(
                Counter(r.chord_quality or "maj" for r in remaining)
            )
            self._save_index(self.arrange_dir, arr_idx)
        return True

    def list_songs(self) -> list[dict[str, Any]]:
        """登録済み楽曲一覧と各パターン数を返す。"""
        arr_idx = self._load_index(self.arrange_dir).get("songs", {})
        vel_idx = self._load_index(self.velocity_dir).get("songs", {})
        rows: list[dict[str, Any]] = []
        for sid, info in arr_idx.items():
            vinfo = vel_idx.get(sid, {})
            cnt = int(info.get("count", 0))
            rows.append(
                {
                    "song_id": sid,
                    "song_title": info.get("song_title", sid),
                    "arrange_count": cnt,
                    "approved_count": int(info.get("approved_count", cnt)),
                    "velocity_count": int(vinfo.get("count", 0)),
                    "qualities": info.get("qualities", {}),
                }
            )
        return rows

    def get_statistics(self) -> dict[str, Any]:
        """データセット全体の統計・コード品質別カバレッジを返す。"""
        songs = self.list_songs()
        total_arr = sum(s["arrange_count"] for s in songs)
        total_app = sum(s.get("approved_count", s["arrange_count"]) for s in songs)
        total_vel = sum(s["velocity_count"] for s in songs)
        qual_counter: Counter[str] = Counter()
        for s in songs:
            for q, cnt in s.get("qualities", {}).items():
                qual_counter[q] += int(cnt)
        return {
            "song_count": len(songs),
            "arrange_pattern_count": total_arr,
            "approved_pattern_count": total_app,
            "velocity_pattern_count": total_vel,
            "quality_coverage": dict(qual_counter.most_common()),
        }

    def load_all_arrange_patterns(
        self, *, only_approved: bool = False
    ) -> list[ArrangePatternRecord]:
        """全登録済みアレンジパターンを読み込む。"""
        records: list[ArrangePatternRecord] = []
        for p in sorted((self.arrange_dir / "songs").glob("*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = ArrangePatternRecord.from_dict(json.loads(line))
                    if only_approved and rec.status == "rejected":
                        continue
                    records.append(rec)
        return records

    def load_all_velocity_patterns(self) -> list[VelocityDynamicsRecord]:
        """全登録済み抑揚パターンを読み込む。"""
        records: list[VelocityDynamicsRecord] = []
        for p in sorted((self.velocity_dir / "songs").glob("*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    records.append(VelocityDynamicsRecord.from_dict(json.loads(line)))
        return records


def _resolve_audio_track_path(
    client: SoundCraftClient,
    session: dict[str, Any],
    track_id: int,
    bounce_filename: str,
    log_cb: Any = None,
) -> Path:
    """セッション内オーディオトラックのローカルファイルパスを取得またはバウンス書き出しする。"""
    tracks = {int(t["id"]): t for t in session.get("tracks", []) if "id" in t}
    sources = {int(s["id"]): s for s in session.get("sources", []) if "id" in s}
    audio_tr = tracks.get(int(track_id))
    if audio_tr:
        clips = audio_tr.get("clips", [])
        if clips and clips[0].get("source") is not None:
            sid = int(clips[0]["source"])
            if sid in sources:
                cand = Path(str(sources[sid]["path"]))
                if cand.is_file():
                    return cand
    return _bounce_single_track(
        client,
        int(track_id),
        CACHE_DIR / bounce_filename,
        session,
        log_cb=log_cb,
    )


def record_session_to_datasets(
    client: SoundCraftClient,
    *,
    audio_track_id: int,
    midi_track_ids: list[int] | None = None,
    rh_track_id: int | None = None,
    lh_track_id: int | None = None,
    melody_track_id: int | None = None,
    mask_top_melody: bool = True,
    song_title: str,
    chord_json_path: str | Path | None = None,
    use_piano_audio_input: bool = False,
    piano_audio_track_id: int | None = None,
    piano_audio_path: str | Path | None = None,
    checkpoint_path: str | Path | None = None,
    import_transcribed_to_soundcraft: bool = False,
    store: PatternDatasetStore | None = None,
    log_cb: Any = None,
) -> tuple[int, int]:
    """セッション内の準備済み素材（未分離/複数統合 MIDI またはピアノ音声）から収録する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    client.ensure_connected()
    session = client.session_inspect("full")
    resolved_midi_ids = list(midi_track_ids or [])
    if not resolved_midi_ids:
        resolved_midi_ids = [int(tid) for tid in (rh_track_id, lh_track_id) if tid is not None]

    check = validate_recording_prerequisites(
        session,
        audio_track_id=audio_track_id,
        midi_track_ids=resolved_midi_ids or None,
        chord_json_path=chord_json_path,
        use_piano_audio_input=use_piano_audio_input,
        piano_audio_track_id=piano_audio_track_id,
        piano_audio_path=piano_audio_path,
    )
    if not check.ok:
        raise ValueError("収録前提チェック失敗:\n" + "\n".join(check.errors))

    audio_path = _resolve_audio_track_path(
        client, session, int(audio_track_id), f"dataset_ref_{audio_track_id}.wav", log
    )

    if chord_json_path and Path(chord_json_path).expanduser().is_file():
        chord_res = ChordAnalysisResult.load_json(chord_json_path)
    else:
        chord_res = restore_chords_from_soundcraft(
            client,
            audio_path=str(audio_path),
            tempo_events=_parse_tempo_events(session),
        )

    if not chord_res.segments:
        raise ValueError("収録対象のコード区間が見つかりません。")

    song_id = _slugify_song_id(song_title or audio_path.stem)
    cc64_events: list[dict[str, Any]] = []

    if use_piano_audio_input:
        if piano_audio_path and Path(piano_audio_path).expanduser().is_file():
            p_src = Path(piano_audio_path).expanduser().resolve()
        elif piano_audio_track_id is not None:
            p_src = _resolve_audio_track_path(
                client,
                session,
                int(piano_audio_track_id),
                f"dataset_piano_{piano_audio_track_id}.wav",
                log,
            )
        else:
            raise ValueError("ピアノ演奏オーディオが指定されていません。")

        transcribed_mid = CACHE_DIR / f"transcribed_{song_id}.mid"
        out_mid = transcribe_piano_audio_to_midi(
            p_src,
            transcribed_mid,
            beat_times=chord_res.beat_times,
            checkpoint_path=checkpoint_path,
            log_cb=log,
        )
        if import_transcribed_to_soundcraft:
            client.execute("file.import_midi", {"path": str(out_mid), "at": 0})
            log(f"採譜済み MIDI を SoundCraft へ取り込みました: {out_mid.name}")

        raw_notes = load_midi_notes_for_hand_split(out_mid)
    else:
        if not resolved_midi_ids:
            resolved_midi_ids = [
                int(t["id"])
                for t in session.get("tracks", [])
                if isinstance(t, dict) and t.get("kind") in {"instrument", "midi"}
            ]
        raw_notes, cc64_events = _collect_merged_midi_events(
            client,
            resolved_midi_ids,
            melody_track_id=melody_track_id,
            mask_top_melody=mask_top_melody,
        )
        log(
            f"MIDI ノート統合取得完了 ({len(resolved_midi_ids)} トラック): "
            f"notes={len(raw_notes)}, cc64={len(cc64_events)}"
        )

    log(f"基準音声を解析中: {audio_path.name}")
    y, sr = librosa.load(str(audio_path), sr=22050, mono=True)
    target_store = store or PatternDatasetStore()
    target_store._cleanup_song_clips(song_id)

    session_bpm = get_session_effective_bpm(session)
    bpb = max(1, int(chord_res.beats_per_bar))
    target_bar_start_beat = float(bpb)

    arrange_records: list[ArrangePatternRecord] = []
    velocity_records: list[VelocityDynamicsRecord] = []

    prev_key_name = ""
    for idx, seg in enumerate(chord_res.segments):
        root_pc, quality, _ = parse_chord_full(seg.chord)
        k_name, k_pc, k_mode = chord_res.key_at_beat(seg.start_beat)
        mod_ctx = (
            f"{prev_key_name} -> {k_name}" if prev_key_name and prev_key_name != k_name else ""
        )
        prev_key_name = k_name

        events, lead_in_beats = extract_segment_notes_with_arpeggio_lead_in(
            raw_notes,
            seg,
            root_pc,
            beats_per_bar=bpb,
        )
        main_events = [ev for ev in events if not ev.is_lead_in]
        if not main_events:
            continue

        # 後方互換・左右手簡易分離参照のため音高 60 基準で参考分類も保持
        rh_compat = [ev for ev in events if (root_pc + ev.rel_semi) >= 60]
        lh_compat = [ev for ev in events if (root_pc + ev.rel_semi) < 60]

        feats = extract_segment_audio_features(y, sr, seg.start_sec, seg.end_sec)
        dur_beats = max(0.25, float(seg.end_beat - seg.start_beat))
        safe_chord = re.sub(r"[^a-zA-Z0-9#b_-]+", "_", seg.chord).strip("_") or "chord"
        clip_rel_path = f"clips/{song_id}_seg{idx:03d}_{safe_chord}.mid"
        clip_abs_path = target_store.arrange_dir / clip_rel_path

        write_pattern_loop_midi(
            clip_abs_path,
            events,
            chord_root_pc=root_pc,
            target_bar_start_beat=target_bar_start_beat,
            duration_beats=dur_beats,
            bpm=float(chord_res.bpm or session_bpm),
            beats_per_bar=bpb,
            cc64_events=cc64_events,
            seg_start_beat=float(seg.start_beat),
            lead_in_beats=lead_in_beats,
        )

        atmo_tags = _infer_atmosphere_tags(feats, lead_in_beats, len(main_events), dur_beats)
        c_func = _infer_chord_function(seg.chord, k_pc, k_mode)

        arrange_records.append(
            ArrangePatternRecord(
                song_id=song_id,
                song_title=song_title or audio_path.stem,
                segment_index=idx,
                chord=seg.chord,
                chord_root_pc=root_pc,
                chord_quality=quality or "maj",
                key_name=k_name,
                key_root_pc=k_pc,
                key_mode=k_mode,
                duration_beats=dur_beats,
                beats_per_bar=bpb,
                rh_notes=rh_compat,
                lh_notes=lh_compat,
                notes=events,
                audio_features=feats,
                clip_midi_path=clip_rel_path,
                source_start_beat=float(seg.start_beat),
                source_end_beat=float(seg.end_beat),
                bpm=float(chord_res.bpm or session_bpm),
                target_bar_start_beat=target_bar_start_beat,
                lead_in_beats=lead_in_beats,
                chord_function=c_func,
                modulation_context=mod_ctx,
                atmosphere_tags=atmo_tags,
                status="approved",
            )
        )
        velocity_records.append(
            extract_velocity_dynamics(
                song_id=song_id,
                song_title=song_title or audio_path.stem,
                seg_index=idx,
                seg=seg,
                key_root_pc=k_pc,
                key_mode=k_mode,
                rh_notes=rh_compat,
                lh_notes=lh_compat,
                audio_features=feats,
            )
        )

    if not arrange_records:
        raise ValueError("コード区間に対応する MIDI ノートが 1 件も抽出できませんでした。")

    arr_cnt, vel_cnt = target_store.register_song_patterns(
        song_id,
        song_title or audio_path.stem,
        arrange_records,
        velocity_records,
    )
    log(
        f"データセット収録完了: 「{song_title or audio_path.stem}」"
        f" (パターンMIDI={arr_cnt} 件, 抑揚={vel_cnt} 件)"
    )
    return arr_cnt, vel_cnt
