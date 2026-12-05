"""ビート同期クロマ解析＋ビタビ平滑化によるコード検出・候補ランキングモジュール。"""

from __future__ import annotations

import contextlib
import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import librosa
import numpy as np

from scripts.common.midi_utils import DEFAULT_TICKS_PER_QUARTER
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.logic import pick_distinct_color
from scripts.project_importer.tempo_analyzer import _extract_waveform_peaks
from scripts.project_importer.track_sync import _beats_to_sample, _sample_to_beats

NOTE_NAMES_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
NOTE_NAMES_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
NOTE_TO_PC: dict[str, int] = {
    "C": 0,
    "B#": 0,
    "C#": 1,
    "Db": 1,
    "D": 2,
    "D#": 3,
    "Eb": 3,
    "E": 4,
    "Fb": 4,
    "F": 5,
    "E#": 5,
    "F#": 6,
    "Gb": 6,
    "G": 7,
    "G#": 8,
    "Ab": 8,
    "A": 9,
    "A#": 10,
    "Bb": 10,
    "B": 11,
    "Cb": 11,
}

# シャープ系表記を使う調 (Major root_pc / Minor root_pc)
_SHARP_MAJOR_ROOTS = {0, 7, 2, 9, 4, 11, 6, 1}
_SHARP_MINOR_ROOTS = {9, 4, 11, 6, 1, 8, 3}


def _use_sharps_for_key(key_root: int, key_mode: str) -> bool:
    if key_mode == "minor":
        return key_root in _SHARP_MINOR_ROOTS
    return key_root in _SHARP_MAJOR_ROOTS


def _pc_name(pc: int, use_sharps: bool = True) -> str:
    names = NOTE_NAMES_SHARP if use_sharps else NOTE_NAMES_FLAT
    return names[pc % 12]


# コードクオリティ定義: (suffix, intervals_from_root, weights, complexity_penalty)
CHORD_TEMPLATES: list[tuple[str, tuple[int, ...], tuple[float, ...], float]] = [
    ("", (0, 4, 7), (1.0, 0.85, 0.9), 0.0),
    ("m", (0, 3, 7), (1.0, 0.85, 0.9), 0.0),
    ("7", (0, 4, 7, 10), (1.0, 0.8, 0.8, 0.72), 0.025),
    ("maj7", (0, 4, 7, 11), (1.0, 0.8, 0.8, 0.72), 0.025),
    ("m7", (0, 3, 7, 10), (1.0, 0.8, 0.8, 0.72), 0.025),
    ("m7b5", (0, 3, 6, 10), (1.0, 0.8, 0.78, 0.72), 0.03),
    ("sus4", (0, 5, 7), (1.0, 0.8, 0.88), 0.025),
    ("dim", (0, 3, 6), (1.0, 0.85, 0.85), 0.05),
    ("6", (0, 4, 7, 9), (1.0, 0.8, 0.78, 0.65), 0.055),
    ("m6", (0, 3, 7, 9), (1.0, 0.8, 0.78, 0.65), 0.055),
    ("aug", (0, 4, 8), (1.0, 0.85, 0.85), 0.06),
    ("add9", (0, 2, 4, 7), (1.0, 0.65, 0.82, 0.85), 0.055),
]

# Krumhansl-Schmuckler キープロファイル
MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    dtype=np.float32,
)
MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    dtype=np.float32,
)


@dataclass(frozen=True)
class ChordCandidate:
    """コード候補（名前・スコア・カテゴリ・推奨理由）。"""

    chord: str
    score: float
    category: str  # "detected" | "assistant" | ...
    reason: str = ""


@dataclass(frozen=True)
class SimilarConfirmedProposal:
    """楽曲内の既出確定区間から抽出した類似コード＆確定長提案。"""

    chord: str
    duration_beats: float
    ref_segment_index: int
    ref_bar_label: str
    score: float
    reason: str


@dataclass
class ChordSegment:
    """タイムライン上の 1 つのコード区間（小数拍対応）。"""

    start_sec: float
    end_sec: float
    start_beat: float
    end_beat: float
    chord: str
    confidence: float
    original_chord: str = ""
    pre_predict_chord: str = ""
    predicted_by_edit: bool = False
    was_split: bool = False
    was_merged: bool = False
    original_span_beats: float = 0.0
    merged_from_originals: list[str] = field(default_factory=list)
    predicted_group_id: str = ""
    pre_merge_snapshots: list[dict[str, Any]] = field(default_factory=list)
    rejected_predictions: list[str] = field(default_factory=list)
    suspect_level: int = 0  # 0: 正常, 1: やや注意, 2: 要確認
    suspect_reason: str = ""
    detected_candidates: list[ChordCandidate] = field(default_factory=list)
    base_detected_candidates: list[ChordCandidate] = field(default_factory=list)
    proximity_candidates: list[ChordCandidate] = field(default_factory=list)
    cof_candidates: list[ChordCandidate] = field(default_factory=list)
    cadence_candidates: list[ChordCandidate] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.start_beat = float(self.start_beat)
        self.end_beat = float(self.end_beat)
        if not self.original_chord:
            self.original_chord = self.chord
        if not self.pre_predict_chord:
            self.pre_predict_chord = self.original_chord
        if self.original_span_beats <= 0:
            self.original_span_beats = max(0.25, float(self.end_beat - self.start_beat))
        if not self.base_detected_candidates and self.detected_candidates:
            self.base_detected_candidates = list(self.detected_candidates)

    def record_prediction_feedback(self, chosen_chord: str) -> str | None:
        """先読みで変更されていた区間が先読み前コードへ戻された場合、誤予測として記録する。"""
        clean = str(chosen_chord).strip()
        cur_c = str(self.chord).strip()
        pre_c = str(self.pre_predict_chord or self.original_chord).strip()
        orig_c = str(self.original_chord).strip()
        if (
            self.predicted_by_edit
            and cur_c
            and clean
            and cur_c != clean
            and clean in {pre_c, orig_c}
        ):
            if cur_c not in self.rejected_predictions:
                self.rejected_predictions.append(cur_c)
            return cur_c
        return None

    def mark_confirmed(self) -> None:
        """手動編集・確定時に先読み用メタデータを解除する。"""
        self.predicted_by_edit = False
        self.predicted_group_id = ""
        self.pre_merge_snapshots.clear()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "start_beat": round(float(self.start_beat), 4),
            "end_beat": round(float(self.end_beat), 4),
            "chord": self.chord,
            "original_chord": self.original_chord,
            "pre_predict_chord": self.pre_predict_chord or self.original_chord,
            "predicted_by_edit": self.predicted_by_edit,
            "was_split": self.was_split,
            "was_merged": self.was_merged,
            "confidence": round(self.confidence, 4),
            "detected_candidates": [asdict(c) for c in self.detected_candidates],
            "base_detected_candidates": [
                asdict(c) for c in (self.base_detected_candidates or self.detected_candidates)
            ],
            "proximity_candidates": [asdict(c) for c in self.proximity_candidates],
            "cof_candidates": [asdict(c) for c in self.cof_candidates],
            "cadence_candidates": [asdict(c) for c in self.cadence_candidates],
        }
        if self.predicted_group_id:
            payload["predicted_group_id"] = self.predicted_group_id
        if self.pre_merge_snapshots:
            payload["pre_merge_snapshots"] = list(self.pre_merge_snapshots)
        if self.rejected_predictions:
            payload["rejected_predictions"] = list(self.rejected_predictions)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChordSegment:
        def _cands(key: str) -> list[ChordCandidate]:
            return [ChordCandidate(**c) for c in data.get(key, [])]

        chord_val = str(data["chord"])
        orig_val = str(data.get("original_chord") or chord_val)
        raw_snaps = data.get("pre_merge_snapshots") or []
        raw_rejects = data.get("rejected_predictions") or []
        return cls(
            start_sec=float(data["start_sec"]),
            end_sec=float(data["end_sec"]),
            start_beat=float(data.get("start_beat", 0.0)),
            end_beat=float(data.get("end_beat", 0.0)),
            chord=chord_val,
            original_chord=orig_val,
            pre_predict_chord=str(data.get("pre_predict_chord") or orig_val),
            predicted_by_edit=bool(data.get("predicted_by_edit", False)),
            was_split=bool(data.get("was_split", False)),
            was_merged=bool(data.get("was_merged", False)),
            predicted_group_id=str(data.get("predicted_group_id") or ""),
            pre_merge_snapshots=[dict(item) for item in raw_snaps if isinstance(item, dict)],
            rejected_predictions=[str(x).strip() for x in raw_rejects if str(x).strip()],
            confidence=float(data.get("confidence", 1.0)),
            detected_candidates=_cands("detected_candidates"),
            base_detected_candidates=_cands("base_detected_candidates"),
            proximity_candidates=_cands("proximity_candidates"),
            cof_candidates=_cands("cof_candidates"),
            cadence_candidates=_cands("cadence_candidates"),
        )


@dataclass
class KeySegment:
    """タイムライン上の調（キー）区間。"""

    start_sec: float
    end_sec: float
    start_beat: int
    end_beat: int
    key_name: str
    key_root_pc: int
    key_mode: str  # "major" | "minor"

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "start_beat": self.start_beat,
            "end_beat": self.end_beat,
            "key_name": self.key_name,
            "key_root_pc": self.key_root_pc,
            "key_mode": self.key_mode,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KeySegment:
        return cls(
            start_sec=float(data["start_sec"]),
            end_sec=float(data["end_sec"]),
            start_beat=int(data.get("start_beat", 0)),
            end_beat=int(data.get("end_beat", 0)),
            key_name=str(data["key_name"]),
            key_root_pc=int(data.get("key_root_pc", 0)),
            key_mode=str(data.get("key_mode", "major")),
        )


@dataclass
class ChordAnalysisResult:
    """コード検出結果全体。"""

    audio_path: str
    duration_sec: float
    key_name: str
    key_root_pc: int
    key_mode: str  # "major" | "minor"
    bpm: float
    beats_per_bar: int
    beat_times: list[float]
    waveform_peaks: list[float]
    segments: list[ChordSegment]
    edited_until_index: int = -1
    beat_top_scores: list[dict[str, float]] = field(default_factory=list)
    key_segments: list[KeySegment] = field(default_factory=list)
    last_predict_trace: list[str] = field(default_factory=list)
    used_midi: bool = False
    midi_beat_pcs: list[list[float]] = field(default_factory=list)
    midi_beat_bass_pc: list[int | None] = field(default_factory=list)

    def key_at_beat(self, beat: float) -> tuple[str, int, str]:
        """指定拍位置における調 (key_name, key_root_pc, key_mode) を返す。"""
        for ks in self.key_segments:
            if ks.start_beat <= beat < ks.end_beat:
                return ks.key_name, ks.key_root_pc, ks.key_mode
        if self.key_segments:
            last = (
                self.key_segments[-1]
                if beat >= self.key_segments[-1].end_beat
                else self.key_segments[0]
            )
            return last.key_name, last.key_root_pc, last.key_mode
        return self.key_name, self.key_root_pc, self.key_mode

    def save_json(self, path: str | Path) -> Path:
        out = Path(path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "audio_path": self.audio_path,
            "duration_sec": round(self.duration_sec, 4),
            "key_name": self.key_name,
            "key_root_pc": self.key_root_pc,
            "key_mode": self.key_mode,
            "bpm": round(self.bpm, 3),
            "beats_per_bar": self.beats_per_bar,
            "edited_until_index": self.edited_until_index,
            "beat_times": [round(t, 4) for t in self.beat_times],
            "key_segments": [k.to_dict() for k in self.key_segments],
            "used_midi": bool(self.used_midi),
            "midi_beat_pcs": [
                [round(float(v), 3) for v in row] if row else [] for row in self.midi_beat_pcs
            ],
            "midi_beat_bass_pc": list(self.midi_beat_bass_pc),
            "segments": [s.to_dict() for s in self.segments],
        }
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    @classmethod
    def load_json(cls, path: str | Path) -> ChordAnalysisResult:
        """保存済みコード進行 JSON から編集状態を復元する。"""
        src = Path(path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"コード進行 JSON が見つかりません: {src}")
        data = json.loads(src.read_text(encoding="utf-8"))
        audio_path = str(data.get("audio_path", ""))
        duration_sec = float(data.get("duration_sec", 0.0))
        waveform_peaks: list[float] = []
        if audio_path and Path(audio_path).is_file():
            with contextlib.suppress(Exception):
                y, sr = librosa.load(audio_path, sr=22050, mono=True)
                if duration_sec <= 0.0:
                    duration_sec = float(len(y) / max(1, sr))
                waveform_peaks = _extract_waveform_peaks(y)
        segs = [ChordSegment.from_dict(s) for s in data.get("segments", [])]
        key_segs = [KeySegment.from_dict(k) for k in data.get("key_segments", [])]
        res = cls(
            audio_path=audio_path,
            duration_sec=duration_sec,
            key_name=str(data.get("key_name", "C major")),
            key_root_pc=int(data.get("key_root_pc", 0)),
            key_mode=str(data.get("key_mode", "major")),
            bpm=float(data.get("bpm", 120.0)),
            beats_per_bar=int(data.get("beats_per_bar", 4)),
            beat_times=[float(t) for t in data.get("beat_times", [])],
            waveform_peaks=waveform_peaks,
            segments=segs,
            edited_until_index=int(data.get("edited_until_index", -1)),
            key_segments=key_segs,
            used_midi=bool(data.get("used_midi", False)),
            midi_beat_pcs=[
                [float(v) for v in row] if isinstance(row, list) else []
                for row in data.get("midi_beat_pcs", [])
            ],
            midi_beat_bass_pc=[
                (int(v) if v is not None else None) for v in data.get("midi_beat_bass_pc", [])
            ],
        )
        refresh_all_candidates_with_context(res)
        compute_chord_suspect_scores(res)
        return res


def parse_chord_full(chord_name: str) -> tuple[int, str, int | None]:
    """コード名（例: 'F#/A#', 'Emin7', 'Cmaj7'）を (root_pc, suffix, bass_pc) に分解する。"""
    text = chord_name.strip()
    if not text:
        return 0, "", None

    bass_pc: int | None = None
    if "/" in text:
        upper, bass_part = text.split("/", 1)
        text = upper.strip()
        bass_str = bass_part.strip()
        if len(bass_str) >= 2 and bass_str[1] in {"#", "b"}:
            bass_pc = NOTE_TO_PC.get(bass_str[:2])
        elif bass_str:
            bass_pc = NOTE_TO_PC.get(bass_str[:1])

    if len(text) >= 2 and text[1] in {"#", "b"}:
        root_str = text[:2]
        suffix = text[2:]
    else:
        root_str = text[:1]
        suffix = text[1:]

    root_pc = NOTE_TO_PC.get(root_str, 0)
    alias_map = {
        "min": "m",
        "min7": "m7",
        "min6": "m6",
        "M7": "maj7",
        "Δ": "maj7",
        "Δ7": "maj7",
        "m7-5": "m7b5",
    }
    norm_suffix = alias_map.get(suffix, suffix)
    return root_pc, norm_suffix, bass_pc


def parse_chord_symbol(chord_name: str) -> tuple[int, str]:
    """コード名を (root_pc, suffix) に分解する。"""
    root_pc, suffix, _ = parse_chord_full(chord_name)
    return root_pc, suffix


def chord_name_to_midi_pitches(chord_name: str, base_octave: int = 4) -> list[int]:
    """コード名から試聴・MIDI 生成用のピアノ構成音（オンコード低音対応）を返す。"""
    root_pc, suffix, bass_pc = parse_chord_full(chord_name)
    intervals: tuple[int, ...] = (0, 4, 7)
    for tmpl_suffix, tmpl_intervals, _, _ in CHORD_TEMPLATES:
        if tmpl_suffix == suffix:
            intervals = tmpl_intervals
            break

    lowest_pc = bass_pc if bass_pc is not None else root_pc
    bass = 12 * base_octave + lowest_pc
    upper_base = 12 * (base_octave + 1) + root_pc
    pitches = [bass]
    for iv in intervals:
        p = upper_base + iv
        if p > 84:
            p -= 12
        pitches.append(p)
    return sorted(set(pitches))


def _build_chord_vocabulary() -> tuple[
    list[int], list[str], list[tuple[int, ...]], list[float], np.ndarray
]:
    """全テンプレート（12音 × クオリティ）の正規化クロマ行列と複雑度ペナルティを構築する。"""
    roots: list[int] = []
    suffixes: list[str] = []
    intervals_list: list[tuple[int, ...]] = []
    complexities: list[float] = []
    vectors: list[np.ndarray] = []

    for root_pc in range(12):
        for suffix, intervals, weights, penalty in CHORD_TEMPLATES:
            vec = np.zeros(12, dtype=np.float32)
            for iv, w in zip(intervals, weights, strict=True):
                vec[(root_pc + iv) % 12] += w
            norm = float(np.linalg.norm(vec))
            if norm > 0:
                vec /= norm
            roots.append(root_pc)
            suffixes.append(suffix)
            intervals_list.append(intervals)
            complexities.append(penalty)
            vectors.append(vec)

    return roots, suffixes, intervals_list, complexities, np.vstack(vectors)


(
    _VOCAB_ROOTS,
    _VOCAB_SUFFIXES,
    _VOCAB_INTERVALS,
    _VOCAB_COMPLEXITIES,
    _VOCAB_MATRIX,
) = _build_chord_vocabulary()


def _estimate_key(mean_chroma: np.ndarray) -> tuple[str, int, str]:
    """Krumhansl-Schmuckler プロファイルで全体の調を推定する。"""
    if float(np.linalg.norm(mean_chroma)) < 1e-8:
        return "C major", 0, "major"

    best_corr = -2.0
    best_root = 0
    best_mode = "major"

    for root in range(12):
        rolled = np.roll(mean_chroma, -root)
        maj_corr = float(np.corrcoef(rolled, MAJOR_PROFILE)[0, 1])
        min_corr = float(np.corrcoef(rolled, MINOR_PROFILE)[0, 1])
        if not math.isnan(maj_corr) and maj_corr > best_corr:
            best_corr = maj_corr
            best_root = root
            best_mode = "major"
        if not math.isnan(min_corr) and min_corr > best_corr:
            best_corr = min_corr
            best_root = root
            best_mode = "minor"

    use_sharps = _use_sharps_for_key(best_root, best_mode)
    return f"{_pc_name(best_root, use_sharps)} {best_mode}", best_root, best_mode


def _key_correlations_24(chroma_vec: np.ndarray) -> np.ndarray:
    """12次元クロマから 24 調 (0..11=Major, 12..23=Minor) との相関係数を返す。"""
    scores = np.zeros(24, dtype=np.float32)
    if float(np.linalg.norm(chroma_vec)) < 1e-8:
        return scores
    for root in range(12):
        rolled = np.roll(chroma_vec, -root)
        maj_c = float(np.corrcoef(rolled, MAJOR_PROFILE)[0, 1])
        min_c = float(np.corrcoef(rolled, MINOR_PROFILE)[0, 1])
        scores[root] = 0.0 if math.isnan(maj_c) else maj_c
        scores[12 + root] = 0.0 if math.isnan(min_c) else min_c
    return scores


def detect_key_segments(
    combined_chroma: np.ndarray,
    sr: int,
    beat_times: list[float],
    duration_sec: float,
    beats_per_bar: int,
    *,
    hop_length: int = 512,
    switch_penalty: float = 3.8,
    min_section_bars: int = 12,
) -> list[KeySegment]:
    """小節単位スライディング窓＋ビタビ平滑化で転調（キー切り替わり区間）を検出する。"""
    bpb = max(1, beats_per_bar)
    bar_bounds: list[tuple[int, int, float, float]] = []
    for sb in range(0, len(beat_times), bpb):
        eb = min(sb + bpb, len(beat_times))
        ss = beat_times[sb]
        es = beat_times[eb] if eb < len(beat_times) else duration_sec
        bar_bounds.append((sb, eb, ss, es))

    if not bar_bounds:
        g_name, g_root, g_mode = _estimate_key(np.mean(combined_chroma, axis=1))
        return [KeySegment(0.0, duration_sec, 0, len(beat_times), g_name, g_root, g_mode)]

    n_bars = len(bar_bounds)
    bar_chromas = np.zeros((12, n_bars), dtype=np.float32)
    for b_idx, (_, _, ss, es) in enumerate(bar_bounds):
        f_s = max(0, int(librosa.time_to_frames(ss, sr=sr, hop_length=hop_length)))
        f_e = min(
            combined_chroma.shape[1],
            int(librosa.time_to_frames(es, sr=sr, hop_length=hop_length)),
        )
        if f_e <= f_s:
            f_e = min(combined_chroma.shape[1], f_s + 1)
        bar_chromas[:, b_idx] = np.mean(combined_chroma[:, f_s:f_e], axis=1)

    global_scores = _key_correlations_24(np.mean(bar_chromas, axis=1))
    global_best = int(np.argmax(global_scores))

    # 曲長に応じて最小セクション長・転調ペナルティを調整
    effective_min_bars = (
        max(min_section_bars, int(n_bars * 0.18)) if n_bars >= 32 else max(4, n_bars // 4)
    )
    effective_penalty = (
        max(switch_penalty, n_bars * 0.08) if n_bars >= 32 else max(1.2, n_bars * 0.06)
    )

    # 前後 4 小節 (計 9 小節、短い曲は 5 小節) の窓平均で各小節の 24 調相関を算出
    half_win = 4 if n_bars >= 24 else 2
    obs = np.zeros((n_bars, 24), dtype=np.float32)
    raw_bar_obs = np.zeros((n_bars, 24), dtype=np.float32)
    for b_idx in range(n_bars):
        raw_bar_obs[b_idx] = _key_correlations_24(bar_chromas[:, b_idx])
        w_s = max(0, b_idx - half_win)
        w_e = min(n_bars, b_idx + half_win + 1)
        win_vec = np.mean(bar_chromas[:, w_s:w_e], axis=1)
        obs[b_idx] = _key_correlations_24(win_vec)
        obs[b_idx, global_best] += 0.03

    dp = np.zeros((n_bars, 24), dtype=np.float32)
    back = np.zeros((n_bars, 24), dtype=np.int32)
    dp[0] = obs[0]

    for t in range(1, n_bars):
        prev_dp = dp[t - 1]
        best_prev = int(np.argmax(prev_dp))
        best_val = float(prev_dp[best_prev])
        for k in range(24):
            # 近接調（五度圏±1 / 平行調）への一時的な揺れはペナルティを重くする
            r_prev, m_prev = best_prev % 12, best_prev >= 12
            r_cur, m_cur = k % 12, k >= 12
            is_close = (m_prev == m_cur and (r_cur - r_prev) % 12 in {5, 7}) or (
                m_prev != m_cur and (r_cur - r_prev) % 12 in {0, 3, 9}
            )
            pen = effective_penalty * (1.4 if is_close else 1.0)
            best_sc = best_val - pen
            best_from = best_prev
            stay_sc = float(prev_dp[k])
            if stay_sc >= best_sc:
                best_sc = stay_sc
                best_from = k
            dp[t, k] = best_sc + float(obs[t, k])
            back[t, k] = best_from

    chosen = [0] * n_bars
    chosen[-1] = int(np.argmax(dp[-1]))
    for t in range(n_bars - 1, 0, -1):
        chosen[t - 1] = int(back[t, chosen[t]])

    # 連続同一キーを結合し、最小セクション長未満の短い区間は前（または後）へ吸収する
    raw_segs: list[tuple[int, int, int]] = []
    start_b = 0
    for t in range(1, n_bars + 1):
        if t == n_bars or chosen[t] != chosen[start_b]:
            raw_segs.append((start_b, t - 1, chosen[start_b]))
            start_b = t

    merged_segs: list[tuple[int, int, int]] = []
    for s_bar, e_bar, k_idx in raw_segs:
        if merged_segs and (e_bar - s_bar + 1) < effective_min_bars:
            ps, _, pk = merged_segs[-1]
            merged_segs[-1] = (ps, e_bar, pk)
        else:
            merged_segs.append((s_bar, e_bar, k_idx))

    # 先頭区間が最小長未満なら次区間へ吸収
    if len(merged_segs) >= 2 and (merged_segs[0][1] - merged_segs[0][0] + 1) < effective_min_bars:
        _, e1, k1 = merged_segs[1]
        merged_segs[0:2] = [(merged_segs[0][0], e1, k1)]

    # 同一キーが隣り合った場合の再マージ
    final_segs: list[tuple[int, int, int]] = []
    for s_bar, e_bar, k_idx in merged_segs:
        if final_segs and final_segs[-1][2] == k_idx:
            ps, _, pk = final_segs[-1]
            final_segs[-1] = (ps, e_bar, pk)
        else:
            final_segs.append((s_bar, e_bar, k_idx))

    # 転調境界を 1 小節単位の生相関 (raw_bar_obs) で前後 ±4 小節の範囲で精密スナップする
    for idx in range(len(final_segs) - 1):
        s1, e1, k1 = final_segs[idx]
        s2, e2, k2 = final_segs[idx + 1]
        lo = max(s1 + 2, s2 - 4)
        hi = min(e2 - 2, s2 + 4)
        if lo <= hi:
            best_split = s2
            best_total = -1e9
            for cand_s2 in range(lo, hi + 1):
                sc1 = float(np.sum(raw_bar_obs[lo:cand_s2, k1]))
                sc2 = float(np.sum(raw_bar_obs[cand_s2 : hi + 1, k2]))
                if sc1 + sc2 > best_total:
                    best_total = sc1 + sc2
                    best_split = cand_s2
            final_segs[idx] = (s1, best_split - 1, k1)
            final_segs[idx + 1] = (best_split, e2, k2)

    out: list[KeySegment] = []
    for s_bar, e_bar, k_idx in final_segs:
        root_pc = k_idx % 12
        mode = "major" if k_idx < 12 else "minor"
        use_sharps = _use_sharps_for_key(root_pc, mode)
        k_name = f"{_pc_name(root_pc, use_sharps)} {mode}"
        out.append(
            KeySegment(
                start_sec=bar_bounds[s_bar][2],
                end_sec=bar_bounds[e_bar][3],
                start_beat=bar_bounds[s_bar][0],
                end_beat=bar_bounds[e_bar][1],
                key_name=k_name,
                key_root_pc=root_pc,
                key_mode=mode,
            )
        )
    return out


def _is_diatonic_chord(root_pc: int, suffix: str, key_root: int, key_mode: str) -> bool:
    """指定コードが推定キーのダイアトニックコード付近かどうかを判定する。"""
    rel = (root_pc - key_root) % 12
    if key_mode == "major":
        diatonic = {
            0: {"", "maj7", "6", "add9", "sus4"},
            2: {"m", "m7"},
            4: {"m", "m7"},
            5: {"", "maj7", "6", "add9"},
            7: {"", "7", "sus4", "6"},
            9: {"m", "m7", "m6"},
            11: {"dim", "m7b5"},
        }
    else:
        diatonic = {
            0: {"m", "m7", "m6", "sus4"},
            2: {"dim", "m7b5"},
            3: {"", "maj7", "6"},
            5: {"m", "m7"},
            7: {"m", "m7", "", "7"},
            8: {"", "maj7", "6"},
            10: {"", "7"},
        }
    return suffix in diatonic.get(rel, set())


def _is_secondary_dominant(root_pc: int, suffix: str, key_root: int, key_mode: str) -> bool:
    """推定キーのセカンダリードミナント (V7/ii, V7/iii, V7/IV, V7/V, V7/vi) か判定する。"""
    if suffix not in {"7", ""}:
        return False
    rel = (root_pc - key_root) % 12
    if key_mode == "major":
        return rel in {2, 4, 9, 11, 0} and suffix == "7"
    return rel in {0, 2, 5, 7} and suffix == "7"


def _is_in_key_scale(pc: int, key_root: int, key_mode: str) -> bool:
    """指定ピッチクラスがキーのスケール音（ダイアトニック）か判定する。"""
    rel = (pc - key_root) % 12
    if key_mode == "major":
        return rel in {0, 2, 4, 5, 7, 9, 11}
    return rel in {0, 2, 3, 5, 7, 8, 10, 11}


def _build_proximity_candidates(
    chord_name: str, key_root: int, key_mode: str
) -> list[ChordCandidate]:
    """現在コード・調に対する近親・代理・オンコード候補をスコア付きで生成する。"""
    use_sharps = _use_sharps_for_key(key_root, key_mode)
    root_pc, suffix, bass_pc = parse_chord_full(chord_name)
    is_minor_chord = suffix.startswith("m") and not suffix.startswith("maj")
    candidates: list[tuple[str, float]] = []

    upper_name = f"{_pc_name(root_pc, use_sharps)}{suffix}"
    if bass_pc is not None:
        candidates.append((upper_name, 0.94))

    # オンコード（転回形: 第3音ベース・第5音ベース）
    third_iv = 3 if is_minor_chord else 4
    candidates.append((f"{upper_name}/{_pc_name(root_pc + third_iv, use_sharps)}", 0.89))
    candidates.append((f"{upper_name}/{_pc_name(root_pc + 7, use_sharps)}", 0.85))

    # 同ルートの展開・バリエーション
    same_root_alts = (
        ["m7", "m6", "m", "m7b5", "sus4"]
        if is_minor_chord
        else ["maj7", "7", "6", "sus4", "add9", "m"]
    )
    for idx, alt_suf in enumerate(same_root_alts):
        if alt_suf != suffix:
            candidates.append((f"{_pc_name(root_pc, use_sharps)}{alt_suf}", 0.90 - idx * 0.05))

    # 平行調・同主調・代理コード (3度上下、トライトーン代理)
    rel_pc = (root_pc + 3) % 12 if is_minor_chord else (root_pc - 3) % 12
    rel_suf = "" if is_minor_chord else "m"
    candidates.append((f"{_pc_name(rel_pc, use_sharps)}{rel_suf}", 0.82))
    candidates.append((f"{_pc_name(root_pc + 4, use_sharps)}m7", 0.74))
    candidates.append((f"{_pc_name(root_pc + 6, use_sharps)}7", 0.70))

    # キーのダイアトニック補完
    scale_pcs = (0, 2, 4, 5, 7, 9, 11) if key_mode == "major" else (0, 2, 3, 5, 7, 8, 10)
    for pc_off in scale_pcs:
        pc = (key_root + pc_off) % 12
        for suf in ("", "m", "7", "m7"):
            if _is_diatonic_chord(pc, suf, key_root, key_mode):
                cname = f"{_pc_name(pc, use_sharps)}{suf}"
                if cname != chord_name:
                    candidates.append((cname, 0.66))

    seen: set[str] = set()
    out: list[ChordCandidate] = []
    for cname, sc in sorted(candidates, key=lambda x: x[1], reverse=True):
        if cname in seen or cname == chord_name:
            continue
        seen.add(cname)
        out.append(ChordCandidate(chord=cname, score=round(sc, 3), category="proximity"))
        if len(out) >= 12:
            break
    return out


def _build_cof_candidates(chord_name: str, use_sharps: bool = True) -> list[ChordCandidate]:
    """五度圏に基づく近傍コード候補をスコア付きで生成する。"""
    root_pc, _ = parse_chord_symbol(chord_name)
    steps = [
        ((root_pc + 7) % 12, "", 0.92),
        ((root_pc + 7) % 12, "7", 0.88),
        ((root_pc + 5) % 12, "", 0.86),
        ((root_pc + 5) % 12, "m", 0.80),
        ((root_pc + 2) % 12, "m7", 0.76),
        ((root_pc + 10) % 12, "", 0.72),
        ((root_pc + 9) % 12, "m", 0.68),
        ((root_pc + 4) % 12, "m", 0.64),
        ((root_pc + 3) % 12, "", 0.60),
    ]
    out: list[ChordCandidate] = []
    seen: set[str] = {chord_name}
    for pc, suf, sc in steps:
        cname = f"{_pc_name(pc, use_sharps)}{suf}"
        if cname in seen:
            continue
        seen.add(cname)
        out.append(ChordCandidate(chord=cname, score=sc, category="circle_of_fifths"))
    return out


def _build_cadence_candidates(
    prev_chord: str | None,
    next_chord: str | None,
    key_root: int,
    key_mode: str,
) -> list[ChordCandidate]:
    """前後コードおよび五度進行 (V->I, II->V->I) に基づくカデンツ候補を算出する。"""
    use_sharps = _use_sharps_for_key(key_root, key_mode)
    prev_root = parse_chord_symbol(prev_chord)[0] if prev_chord else None
    next_root = parse_chord_symbol(next_chord)[0] if next_chord else None

    scored: list[tuple[str, float]] = []
    for idx in range(len(_VOCAB_ROOTS)):
        r_pc = _VOCAB_ROOTS[idx]
        suf = _VOCAB_SUFFIXES[idx]
        if suf not in {"", "m", "7", "maj7", "m7", "m7b5", "sus4"}:
            continue
        cname = f"{_pc_name(r_pc, use_sharps)}{suf}"
        score = 0.45
        if _is_diatonic_chord(r_pc, suf, key_root, key_mode):
            score += 0.25
        if prev_root is not None:
            diff_from_prev = (r_pc - prev_root) % 12
            if diff_from_prev == 5:
                score += 0.22
            elif diff_from_prev in {2, 7, 10}:
                score += 0.12
        if next_root is not None:
            diff_to_next = (next_root - r_pc) % 12
            if diff_to_next == 5:
                score += 0.25 if suf in {"7", ""} else 0.14
            elif diff_to_next == 1:
                score += 0.12
        scored.append((cname, min(0.99, score)))

    scored.sort(key=lambda x: x[1], reverse=True)
    return [
        ChordCandidate(chord=cname, score=round(sc, 3), category="cadence")
        for cname, sc in scored[:10]
    ]


def refresh_segment_candidates(
    segments: list[ChordSegment],
    key_root: int,
    key_mode: str,
) -> None:
    """全区間の近親・五度圏・カデンツ候補リストを最新化する。"""
    use_sharps = _use_sharps_for_key(key_root, key_mode)
    for i, seg in enumerate(segments):
        prev_c = segments[i - 1].chord if i > 0 else None
        next_c = segments[i + 1].chord if i + 1 < len(segments) else None
        seg.proximity_candidates = _build_proximity_candidates(seg.chord, key_root, key_mode)
        seg.cof_candidates = _build_cof_candidates(seg.chord, use_sharps=use_sharps)
        seg.cadence_candidates = _build_cadence_candidates(prev_c, next_c, key_root, key_mode)


def _generate_beat_grid_from_tempo_events(
    duration_sec: float,
    tempo_events: list[tuple[int, float]] | None,
    sample_rate: int,
    beats_per_bar: int,
    fallback_bpm: float,
) -> tuple[list[float], float]:
    """セッションテンポイベント（または推定テンポ）から SoundCraft 基準の拍時刻列を生成する。"""
    if tempo_events:
        events = sorted(tempo_events, key=lambda x: x[0])
        base_bpm = float(events[0][1])
        beat_times: list[float] = []
        b = 0
        while True:
            t_sec = _beats_to_sample(float(b), events, sample_rate) / float(sample_rate)
            if t_sec >= duration_sec - 0.03:
                break
            beat_times.append(t_sec)
            b += 1
        if len(beat_times) >= max(2, beats_per_bar):
            return beat_times, base_bpm

    bpm = max(30.0, float(fallback_bpm))
    step = 60.0 / bpm
    beat_times = []
    t = 0.0
    while t < duration_sec - 0.03:
        beat_times.append(t)
        t += step
    return beat_times, bpm


def collect_tracks_midi_notes_sec(
    client: SoundCraftClient,
    track_ids: list[int],
    tempo_events: list[tuple[int, float]] | None,
    sample_rate: int,
    *,
    log_cb: Callable[[str], None] | None = None,
) -> list[tuple[float, float, int, int]]:
    """指定 MIDI/Instrument トラック群からタイムライン上のノート一覧を収集する。"""
    sr = max(1, int(sample_rate))
    events = sorted(tempo_events, key=lambda x: x[0]) if tempo_events else [(0, 120.0)]
    collected: list[tuple[float, float, int, int]] = []
    empty_tracks: list[str] = []

    for tid in track_ids:
        tr = client.track_inspect(tid)
        t_name = str(tr.get("name", f"Track {tid}"))
        if str(tr.get("kind", "")) not in {"instrument", "midi"}:
            continue
        clips = tr.get("clips", [])
        track_count = 0
        for clip in clips:
            if clip.get("muted", False):
                continue
            cid = int(clip["id"])
            clip_start_samp = int(clip.get("start", 0))
            clip_end_samp = int(clip.get("end", clip_start_samp + int(clip.get("length", 0))))
            clip_end_sec = float(clip_end_samp) / float(sr)
            clip_start_beats = _sample_to_beats(clip_start_samp, events, sr)

            notes_res = client.execute("midi.notes", {"clip": cid})
            raw_notes = notes_res if isinstance(notes_res, list) else notes_res.get("notes", [])
            for item in raw_notes:
                start_t = int(item.get("start", item.get("start_ticks", 0)))
                len_t = max(1, int(item.get("length", item.get("length_ticks", 240))))
                pitch = int(item.get("pitch", 60))
                vel = max(1, min(127, int(item.get("velocity", 80))))
                s_beats = clip_start_beats + float(start_t) / float(DEFAULT_TICKS_PER_QUARTER)
                e_beats = s_beats + float(len_t) / float(DEFAULT_TICKS_PER_QUARTER)
                s_sec = max(0.0, float(_beats_to_sample(s_beats, events, sr)) / float(sr))
                e_sec = float(_beats_to_sample(e_beats, events, sr)) / float(sr)
                if clip_end_sec > s_sec:
                    e_sec = min(e_sec, clip_end_sec)
                if e_sec > s_sec + 1e-4:
                    collected.append((s_sec, e_sec, pitch, vel))
                    track_count += 1
        if track_count == 0:
            empty_tracks.append(f"{t_name} (id:{tid})")

    if log_cb is not None:
        if collected:
            log_cb(
                f"併用 MIDI ノートを {len(collected)} 件取得しました"
                f"（対象トラック {len(track_ids)} 件）。"
            )
        if empty_tracks:
            log_cb(
                "注意: チェックされた MIDI トラックに有効なノートがありません "
                f"({', '.join(empty_tracks)})。音声のみで解析を続行します。"
            )
    return collected


def _build_midi_frame_chromas(
    midi_notes: list[tuple[float, float, int, int]],
    n_frames: int,
    sr: int,
    hop_length: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """MIDI ノート列からフレーム単位の (上物クロマ, ベースクロマ, ノート占有フラグ) を構築する。"""
    midi_upper = np.zeros((12, n_frames), dtype=np.float32)
    midi_bass = np.zeros((12, n_frames), dtype=np.float32)
    active = np.zeros(n_frames, dtype=np.float32)
    if not midi_notes or n_frames <= 0:
        return midi_upper, midi_bass, active

    min_pitch = np.full(n_frames, 128, dtype=np.int16)
    min_weight = np.zeros(n_frames, dtype=np.float32)

    for s_sec, e_sec, pitch, vel in midi_notes:
        fs = max(0, int(librosa.time_to_frames(s_sec, sr=sr, hop_length=hop_length)))
        fe = min(n_frames, int(librosa.time_to_frames(e_sec, sr=sr, hop_length=hop_length)))
        if fe <= fs:
            fe = min(n_frames, fs + 1)
        if fs >= n_frames:
            continue

        pc = int(pitch) % 12
        vel_w = float((max(1, min(127, vel)) / 127.0) ** 0.7)
        upper_w = vel_w * (0.85 if pitch < 48 else 1.0)
        midi_upper[pc, fs:fe] += upper_w
        active[fs:fe] = 1.0

        # 最低音候補（特に C4=60 未満の左手指・ベース帯域を優先記録）
        if pitch < 55:
            midi_bass[pc, fs:fe] += vel_w * 0.40
        slice_min = min_pitch[fs:fe]
        lower_mask = pitch < slice_min
        if np.any(lower_mask):
            slice_min[lower_mask] = pitch
            min_weight[fs:fe][lower_mask] = vel_w

    bass_frames = np.where(min_pitch < 60)[0]
    if bass_frames.size > 0:
        bass_pcs = min_pitch[bass_frames] % 12
        np.add.at(midi_bass, (bass_pcs, bass_frames), min_weight[bass_frames] * 1.25)

    return midi_upper, midi_bass, active


def analyze_audio_chords(
    audio_path: str | Path,
    *,
    tempo_events: list[tuple[int, float]] | None = None,
    session_sample_rate: int = 48000,
    beats_per_bar: int = 4,
    bars_per_segment: int = 1,
    midi_notes: list[tuple[float, float, int, int]] | None = None,
    midi_blend_weight: float = 0.65,
) -> ChordAnalysisResult:
    """音声ファイル（任意で同期済み MIDI ノートを併用）からコード進行を検出する。"""
    path = Path(audio_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"音声ファイルが見つかりません: {path}")

    y, sr = librosa.load(str(path), sr=22050, mono=True)
    duration_sec = float(len(y)) / float(sr) if sr > 0 else 0.0
    waveform_peaks = _extract_waveform_peaks(y, num_bins=2000)

    if duration_sec <= 0.1:
        raise ValueError("音声ファイルが短すぎるためコード検出を実行できません。")

    # ハーモニック成分を抽出し、チューニング補正付きで上物/ベース帯域クロマを分離計算
    y_harm = librosa.effects.harmonic(y, margin=3.0)
    tuning = float(librosa.estimate_tuning(y=y_harm, sr=sr))
    upper_chroma = librosa.feature.chroma_cqt(
        y=y_harm,
        sr=sr,
        hop_length=512,
        fmin=librosa.note_to_hz("C3"),
        n_octaves=3,
        bins_per_octave=36,
        tuning=tuning,
    )
    bass_chroma = librosa.feature.chroma_cqt(
        y=y_harm,
        sr=sr,
        hop_length=512,
        fmin=librosa.note_to_hz("C1"),
        n_octaves=3,
        bins_per_octave=36,
        tuning=tuning,
    )
    combined_chroma = upper_chroma + 0.40 * bass_chroma

    midi_upper_frames: np.ndarray | None = None
    midi_bass_frames: np.ndarray | None = None
    midi_active_frames: np.ndarray | None = None
    blend_w = max(0.0, min(0.90, float(midi_blend_weight)))
    if midi_notes and blend_w > 0.0:
        midi_upper_frames, midi_bass_frames, midi_active_frames = _build_midi_frame_chromas(
            midi_notes, upper_chroma.shape[1], sr, hop_length=512
        )
        active_idx = np.where(midi_active_frames > 0)[0]
        if active_idx.size > 0:
            # キー・転調検出用クロマに MIDI 構成音を正規化スケールで統合
            audio_norms = np.linalg.norm(combined_chroma[:, active_idx], axis=0, keepdims=True)
            midi_col = midi_upper_frames[:, active_idx] + 0.35 * midi_bass_frames[:, active_idx]
            midi_norms = np.linalg.norm(midi_col, axis=0, keepdims=True)
            valid = midi_norms[0] > 1e-6
            if np.any(valid):
                vi = active_idx[valid]
                scale = np.maximum(audio_norms[0, valid], 1e-3) / midi_norms[0, valid]
                combined_chroma[:, vi] = (1.0 - 0.50 * blend_w) * combined_chroma[:, vi] + (
                    0.50 * blend_w
                ) * midi_col[:, valid] * scale[None, :]

    # 拍時刻の決定（セッションテンポマップ優先、なければ librosa beat_track）
    if tempo_events:
        beat_times, bpm = _generate_beat_grid_from_tempo_events(
            duration_sec, tempo_events, session_sample_rate, beats_per_bar, 120.0
        )
    else:
        tempo_est, beat_frames = librosa.beat.beat_track(y=y, sr=sr, hop_length=512)
        est_bpm = float(np.asarray(tempo_est).reshape(-1)[0]) if np.size(tempo_est) > 0 else 120.0
        raw_beats = librosa.frames_to_time(beat_frames, sr=sr, hop_length=512).tolist()
        if len(raw_beats) >= beats_per_bar:
            beat_times = [float(b) for b in raw_beats]
            bpm = est_bpm if est_bpm > 0 else 120.0
        else:
            beat_times, bpm = _generate_beat_grid_from_tempo_events(
                duration_sec, None, session_sample_rate, beats_per_bar, est_bpm
            )

    # 転調（キー切り替わり区間）の検出と代表キー決定
    key_segments = detect_key_segments(
        combined_chroma, sr, beat_times, duration_sec, beats_per_bar, hop_length=512
    )
    longest_ks = max(key_segments, key=lambda k: k.end_sec - k.start_sec)
    key_name = longest_ks.key_name
    key_root = longest_ks.key_root_pc
    key_mode = longest_ks.key_mode
    use_sharps = _use_sharps_for_key(key_root, key_mode)

    def _beat_key(beat_pos: int) -> tuple[int, str, bool]:
        for ks in key_segments:
            if ks.start_beat <= beat_pos < ks.end_beat:
                return ks.key_root_pc, ks.key_mode, _use_sharps_for_key(ks.key_root_pc, ks.key_mode)
        return key_root, key_mode, use_sharps

    # 拍単位（1拍ごと）に区切り、上物・ベース別のクロマと類似スコアを集約する
    beat_bounds: list[tuple[int, int, float, float]] = []
    for start_b in range(len(beat_times)):
        end_b = start_b + 1
        start_s = beat_times[start_b]
        end_s = beat_times[end_b] if end_b < len(beat_times) else duration_sec
        if end_s - start_s >= 0.08:
            beat_bounds.append((start_b, end_b, start_s, end_s))

    if not beat_bounds:
        beat_bounds.append((0, len(beat_times), 0.0, duration_sec))

    n_beats = len(beat_bounds)
    n_chords = len(_VOCAB_ROOTS)
    obs_scores = np.zeros((n_beats, n_chords), dtype=np.float32)
    bass_vecs = np.zeros((n_beats, 12), dtype=np.float32)
    midi_beat_pcs: list[list[float]] = []
    midi_beat_bass_pc: list[int | None] = []

    for b_idx, (_, _, s_sec, e_sec) in enumerate(beat_bounds):
        f_start = max(0, int(librosa.time_to_frames(s_sec, sr=sr, hop_length=512)))
        f_end = min(
            upper_chroma.shape[1], int(librosa.time_to_frames(e_sec, sr=sr, hop_length=512))
        )
        if f_end <= f_start:
            f_end = min(upper_chroma.shape[1], f_start + 1)

        # 中央値と平均のブレンドで経過音・打鍵ノイズを抑制
        up_slice = upper_chroma[:, f_start:f_end]
        up_vec = 0.6 * np.mean(up_slice, axis=1) + 0.4 * np.median(up_slice, axis=1)
        bs_slice = bass_chroma[:, f_start:f_end]
        bs_vec = 0.6 * np.mean(bs_slice, axis=1) + 0.4 * np.median(bs_slice, axis=1)

        bs_norm = float(np.linalg.norm(bs_vec))
        if bs_norm > 1e-8:
            bs_vec = bs_vec / bs_norm

        beat_midi_pc: list[float] = []
        beat_midi_bass: int | None = None
        if (
            midi_upper_frames is not None
            and midi_bass_frames is not None
            and midi_active_frames is not None
        ):
            coverage = float(np.mean(midi_active_frames[f_start:f_end]))
            if coverage > 0.0:
                m_up = np.mean(midi_upper_frames[:, f_start:f_end], axis=1)
                m_up_max = float(np.max(m_up))
                if m_up_max > 1e-8:
                    beat_midi_pc = [round(float(x / m_up_max), 3) for x in m_up]
                m_up_norm = float(np.linalg.norm(m_up))
                up_norm = float(np.linalg.norm(up_vec))
                if m_up_norm > 1e-8:
                    alpha_up = min(0.85, blend_w * max(0.35, coverage))
                    m_up_unit = m_up / m_up_norm
                    if up_norm > 1e-8:
                        blended_unit = (1.0 - alpha_up) * (up_vec / up_norm) + alpha_up * m_up_unit
                        up_vec = blended_unit * up_norm
                    else:
                        up_vec = m_up_unit

                m_bs = np.mean(midi_bass_frames[:, f_start:f_end], axis=1)
                if float(np.max(m_bs)) > 1e-8:
                    beat_midi_bass = int(np.argmax(m_bs))
                m_bs_norm = float(np.linalg.norm(m_bs))
                if m_bs_norm > 1e-8:
                    alpha_bs = min(0.88, min(1.0, blend_w * 1.15) * max(0.40, coverage))
                    m_bs_unit = m_bs / m_bs_norm
                    if bs_norm > 1e-8:
                        bs_vec = (1.0 - alpha_bs) * bs_vec + alpha_bs * m_bs_unit
                        new_norm = float(np.linalg.norm(bs_vec))
                        if new_norm > 1e-8:
                            bs_vec = bs_vec / new_norm
                    else:
                        bs_vec = m_bs_unit

        midi_beat_pcs.append(beat_midi_pc)
        midi_beat_bass_pc.append(beat_midi_bass)
        bass_vecs[b_idx] = bs_vec

        comb_vec = up_vec + 0.30 * bs_vec * float(np.linalg.norm(up_vec) + 1e-6)
        comb_norm = float(np.linalg.norm(comb_vec))
        if comb_norm > 1e-8:
            comb_vec = comb_vec / comb_norm
            sims = _VOCAB_MATRIX @ comb_vec
        else:
            sims = np.zeros(n_chords, dtype=np.float32)

        b_kr, b_km, _ = _beat_key(beat_bounds[b_idx][0])
        for c_idx in range(n_chords):
            r_pc = _VOCAB_ROOTS[c_idx]
            suf = _VOCAB_SUFFIXES[c_idx]
            # 複雑度ペナルティ（過剰な 6th / add9 誤検出を防止）
            sims[c_idx] -= _VOCAB_COMPLEXITIES[c_idx]
            # 区間キー適合ボーナス
            if _is_diatonic_chord(r_pc, suf, b_kr, b_km):
                sims[c_idx] += 0.06
            elif _is_secondary_dominant(r_pc, suf, b_kr, b_km):
                sims[c_idx] += 0.025
            # ベース音一致スコア（ルートがベース帯域で鳴っている場合に加点）
            sims[c_idx] += 0.14 * float(bs_vec[r_pc])
        obs_scores[b_idx] = sims

    # 拍位置に応じたビタビ平滑化（小節頭・半小節頭でのコード切替を優先し、弱拍での細切れを防止）
    dp = np.zeros((n_beats, n_chords), dtype=np.float32)
    back = np.zeros((n_beats, n_chords), dtype=np.int32)
    dp[0] = obs_scores[0]

    for t in range(1, n_beats):
        beat_pos = beat_bounds[t][0]
        if beat_pos % max(1, beats_per_bar) == 0:
            stay_bonus = 0.09
        elif beats_per_bar >= 4 and beat_pos % 2 == 0:
            stay_bonus = 0.15
        else:
            stay_bonus = 0.25

        prev_dp = dp[t - 1]
        best_prev_idx = int(np.argmax(prev_dp))
        best_prev_val = float(prev_dp[best_prev_idx])
        for c_idx in range(n_chords):
            best_score = best_prev_val
            best_from = best_prev_idx
            stay_score = float(prev_dp[c_idx]) + stay_bonus
            if stay_score > best_score:
                best_score = stay_score
                best_from = c_idx
            dp[t, c_idx] = best_score + float(obs_scores[t, c_idx])
            back[t, c_idx] = best_from

    chosen_upper = [0] * n_beats
    chosen_upper[-1] = int(np.argmax(dp[-1]))
    for t in range(n_beats - 1, 0, -1):
        chosen_upper[t - 1] = int(back[t, chosen_upper[t]])

    # 各拍のオンベース（分数コード）判定: ベース帯域でルート以外の音が明確に強い場合のみ付与
    chosen_labels: list[str] = []
    for t in range(n_beats):
        c_idx = chosen_upper[t]
        r_pc = _VOCAB_ROOTS[c_idx]
        suf = _VOCAB_SUFFIXES[c_idx]
        intervals = _VOCAB_INTERVALS[c_idx]
        chord_pcs = {(r_pc + iv) % 12 for iv in intervals}
        upper_label = f"{_pc_name(r_pc, use_sharps)}{suf}"

        bs_vec = bass_vecs[t]
        top_bass_pc = int(np.argmax(bs_vec))
        bass_strength = float(bs_vec[top_bass_pc])
        root_bass_strength = float(bs_vec[r_pc])
        is_valid_slash = top_bass_pc in chord_pcs or _is_in_key_scale(
            top_bass_pc, key_root, key_mode
        )
        beat_pos = beat_bounds[t][0]
        min_ratio = (
            1.25
            if (beat_pos % max(1, beats_per_bar) == 0 or (beats_per_bar >= 4 and beat_pos % 2 == 0))
            else 1.55
        )
        if (
            top_bass_pc != r_pc
            and is_valid_slash
            and bass_strength >= 0.45
            and bass_strength > root_bass_strength * min_ratio
        ):
            chosen_labels.append(f"{upper_label}/{_pc_name(top_bass_pc, use_sharps)}")
        else:
            chosen_labels.append(upper_label)

    # 連続して同じコード（オンコード含む）となった拍を 1 つの ChordSegment に統合する
    merged_groups: list[tuple[int, int, float, float, str, int, int, int]] = []
    cur_start_idx = 0
    for t in range(1, n_beats + 1):
        if t == n_beats or chosen_labels[t] != chosen_labels[cur_start_idx]:
            sb = beat_bounds[cur_start_idx][0]
            eb = beat_bounds[t - 1][1]
            ss = beat_bounds[cur_start_idx][2]
            es = beat_bounds[t - 1][3]
            merged_groups.append(
                (
                    sb,
                    eb,
                    ss,
                    es,
                    chosen_labels[cur_start_idx],
                    chosen_upper[cur_start_idx],
                    cur_start_idx,
                    t,
                )
            )
            cur_start_idx = t

    segments: list[ChordSegment] = []
    for sb, eb, ss, es, chord_label, c_idx, b_start, b_end in merged_groups:
        sims = np.mean(obs_scores[b_start:b_end], axis=0)
        seg_bass = np.mean(bass_vecs[b_start:b_end], axis=0)
        max_sim = max(1e-6, float(np.max(sims)))
        top_indices = np.argsort(sims)[::-1][:10]

        cand_pairs: list[tuple[str, float]] = []
        top_bass_pc = int(np.argmax(seg_bass))
        top_bass_val = float(seg_bass[top_bass_pc])
        for i_raw in top_indices:
            ii = int(i_raw)
            ir = _VOCAB_ROOTS[ii]
            isuf = _VOCAB_SUFFIXES[ii]
            cname = f"{_pc_name(ir, use_sharps)}{isuf}"
            sc = max(0.0, min(1.0, float(sims[ii]) / max_sim))
            cand_pairs.append((cname, round(sc, 3)))
            if top_bass_pc != ir and top_bass_val >= 0.40:
                slash_name = f"{cname}/{_pc_name(top_bass_pc, use_sharps)}"
                slash_sc = min(0.99, round(sc * 0.96 + 0.04 * top_bass_val, 3))
                cand_pairs.append((slash_name, slash_sc))

        # 重複排除して上位 10 件を Detected 候補として保持
        seen_det: set[str] = set()
        detected: list[ChordCandidate] = []
        for cname, sc in sorted(cand_pairs, key=lambda x: x[1], reverse=True):
            if cname in seen_det:
                continue
            seen_det.add(cname)
            detected.append(ChordCandidate(chord=cname, score=sc, category="detected"))
            if len(detected) >= 10:
                break

        conf = max(0.0, min(1.0, float(sims[c_idx]) / max_sim))
        segments.append(
            ChordSegment(
                start_sec=ss,
                end_sec=es,
                start_beat=sb,
                end_beat=eb,
                chord=chord_label,
                confidence=conf,
                detected_candidates=detected,
            )
        )

    beat_top_scores: list[dict[str, float]] = []
    for t in range(n_beats):
        row = obs_scores[t]
        row_max = max(1e-6, float(np.max(row)))
        top_idx = np.argsort(row)[::-1][:10]
        b_map: dict[str, float] = {}
        for i_raw in top_idx:
            ii = int(i_raw)
            cname = f"{_pc_name(_VOCAB_ROOTS[ii], use_sharps)}{_VOCAB_SUFFIXES[ii]}"
            b_map[cname] = round(max(0.0, min(1.0, float(row[ii]) / row_max)), 3)
        beat_top_scores.append(b_map)

    refresh_segment_candidates(segments, key_root, key_mode)

    result = ChordAnalysisResult(
        audio_path=str(path),
        duration_sec=duration_sec,
        key_name=key_name,
        key_root_pc=key_root,
        key_mode=key_mode,
        bpm=bpm,
        beats_per_bar=beats_per_bar,
        beat_times=beat_times,
        waveform_peaks=waveform_peaks,
        segments=segments,
        beat_top_scores=beat_top_scores,
        key_segments=key_segments,
        used_midi=bool(midi_notes and blend_w > 0.0),
        midi_beat_pcs=midi_beat_pcs,
        midi_beat_bass_pc=midi_beat_bass_pc,
    )
    refine_detected_chords_initially(result)
    refresh_all_candidates_with_context(result)
    compute_chord_suspect_scores(result)
    return result


def beat_to_sec(beat_times: list[float], beat_pos: float, duration_sec: float = 0.0) -> float:
    """小数拍位置（例: 1.5 拍目）を線形補間で秒位置へ変換する。"""
    if not beat_times:
        return max(0.0, float(beat_pos) * 0.5)
    if beat_pos <= 0.0:
        return float(beat_times[0])
    last_idx = len(beat_times) - 1
    if beat_pos >= last_idx:
        step = max(0.05, beat_times[-1] - beat_times[-2]) if last_idx >= 1 else 0.5
        est = beat_times[-1] + (beat_pos - last_idx) * step
        return min(duration_sec, est) if duration_sec > 0 else est
    lo = int(math.floor(beat_pos))
    hi = min(last_idx, lo + 1)
    frac = beat_pos - lo
    return float(beat_times[lo] + (beat_times[hi] - beat_times[lo]) * frac)


def sec_to_beat(beat_times: list[float], sec: float) -> float:
    """秒位置を線形補間で小数拍位置へ変換する。"""
    if not beat_times:
        return max(0.0, float(sec) / 0.5)
    if sec <= beat_times[0]:
        return 0.0
    for i in range(len(beat_times) - 1):
        t0, t1 = beat_times[i], beat_times[i + 1]
        if t0 <= sec <= t1:
            span = max(1e-6, t1 - t0)
            return float(i) + (sec - t0) / span
    if len(beat_times) >= 2:
        step = max(0.05, beat_times[-1] - beat_times[-2])
        return float(len(beat_times) - 1) + (sec - beat_times[-1]) / step
    return 0.0


def _candidates_from_beat_scores(
    beat_top_scores: list[dict[str, float]],
    start_beat: float,
    end_beat: float,
    fallback: list[ChordCandidate],
) -> list[ChordCandidate]:
    """拍別スコア辞書から指定小数拍範囲の Detected 候補を重み付き再集計する。"""
    if not beat_top_scores or start_beat >= end_beat:
        return list(fallback)
    agg: dict[str, float] = {}
    weight_sum = 0.0
    b_lo = max(0, int(math.floor(start_beat)))
    b_hi = min(len(beat_top_scores), int(math.ceil(end_beat)))
    for b in range(b_lo, b_hi):
        overlap = min(float(b + 1), float(end_beat)) - max(float(b), float(start_beat))
        if overlap <= 1e-4:
            continue
        for cname, sc in beat_top_scores[b].items():
            agg[cname] = agg.get(cname, 0.0) + float(sc) * overlap
        weight_sum += overlap
    if weight_sum <= 1e-4 or not agg:
        return list(fallback)
    max_val = max(1e-6, max(agg.values()))
    ranked = sorted(agg.items(), key=lambda x: x[1], reverse=True)[:10]
    return [
        ChordCandidate(
            chord=cname,
            score=round(max(0.0, min(1.0, val / max_val)), 3),
            category="detected",
        )
        for cname, val in ranked
    ]


def _midi_chord_fit(
    result: ChordAnalysisResult,
    start_beat: float,
    end_beat: float,
    chord_name: str,
) -> tuple[bool, float]:
    """指定小数拍範囲における併用 MIDI ノート構成音・最低音と候補コードの適合度 (0..1) を返す。"""
    if not result.used_midi or not result.midi_beat_pcs:
        return False, 0.0
    b_lo = max(0, int(math.floor(start_beat)))
    b_hi = min(len(result.midi_beat_pcs), int(math.ceil(end_beat)))
    if b_hi <= b_lo:
        return False, 0.0

    pc_acc = [0.0] * 12
    bass_votes: dict[int, float] = {}
    active_weight = 0.0
    for b in range(b_lo, b_hi):
        row = result.midi_beat_pcs[b]
        if not row or len(row) != 12:
            continue
        overlap = min(float(b + 1), float(end_beat)) - max(float(b), float(start_beat))
        if overlap <= 1e-4:
            continue
        active_weight += overlap
        for pc in range(12):
            pc_acc[pc] += float(row[pc]) * overlap
        if b < len(result.midi_beat_bass_pc) and result.midi_beat_bass_pc[b] is not None:
            bpc = int(result.midi_beat_bass_pc[b])
            bass_votes[bpc] = bass_votes.get(bpc, 0.0) + overlap

    total_energy = sum(pc_acc)
    if active_weight <= 1e-4 or total_energy <= 1e-6:
        return False, 0.0

    root_pc, _suf, explicit_bass_pc = parse_chord_full(chord_name)
    chord_pitches = chord_name_to_midi_pitches(chord_name)
    chord_pcs = {p % 12 for p in chord_pitches} if chord_pitches else {root_pc}
    expected_bass = explicit_bass_pc if explicit_bass_pc is not None else root_pc

    in_chord_energy = sum(pc_acc[pc] for pc in chord_pcs) / total_energy
    max_pc = max(pc_acc)
    root_present = (pc_acc[root_pc] / max_pc) if max_pc > 1e-6 else 0.0

    bass_match = 0.5
    if bass_votes:
        top_bass = max(bass_votes.items(), key=lambda kv: kv[1])[0]
        if top_bass == expected_bass:
            bass_match = 1.0
        elif top_bass in chord_pcs:
            bass_match = 0.45 if explicit_bass_pc is None else 0.15
        else:
            bass_match = 0.0

    fit = 0.52 * in_chord_energy + 0.25 * root_present + 0.23 * bass_match
    return True, max(0.0, min(1.0, fit))


def _same_bar_span(start_beat: float, end_beat: float, beats_per_bar: int) -> bool:
    """区間 [start_beat, end_beat) が同一小節内に収まっているかを判定する。"""
    bpb = max(1, int(beats_per_bar))
    s_bar = int(math.floor((float(start_beat) + 1e-4) / float(bpb)))
    e_bar = int(math.floor((max(float(start_beat) + 1e-4, float(end_beat) - 1e-4)) / float(bpb)))
    return s_bar == e_bar


def _segment_to_snapshot(seg: ChordSegment) -> dict[str, Any]:
    """先読み結合前に元区間を復元できるよう軽量スナップショットを生成する。"""
    base_chord = seg.pre_predict_chord or seg.original_chord or seg.chord
    return {
        "start_sec": round(float(seg.start_sec), 4),
        "end_sec": round(float(seg.end_sec), 4),
        "start_beat": round(float(seg.start_beat), 4),
        "end_beat": round(float(seg.end_beat), 4),
        "chord": base_chord,
        "original_chord": seg.original_chord or seg.chord,
        "pre_predict_chord": base_chord,
        "confidence": round(float(seg.confidence), 4),
        "was_split": bool(seg.was_split),
        "was_merged": bool(seg.was_merged),
        "original_span_beats": round(float(seg.original_span_beats), 4),
    }


def _collect_merge_snapshots(s1: ChordSegment, s2: ChordSegment) -> list[dict[str, Any]]:
    """2 区間の先読み結合用に、既保持スナップショットを展開しつつ直列化する。"""
    parts: list[dict[str, Any]] = []
    for seg in (s1, s2):
        if seg.predicted_by_edit and seg.pre_merge_snapshots:
            parts.extend(dict(item) for item in seg.pre_merge_snapshots)
        else:
            parts.append(_segment_to_snapshot(seg))
    return parts


def _midi_allows_predicted_merge(
    result: ChordAnalysisResult,
    s2: ChordSegment,
    target_chord: str,
) -> bool:
    """併用 MIDI がある場合に、右側区間 s2 を target_chord へ結合しても和声衝突しないか判定する。"""
    if not result.used_midi:
        return True
    s2_orig = s2.pre_predict_chord or s2.original_chord or s2.chord
    has_m2, fit_s2_target = _midi_chord_fit(result, s2.start_beat, s2.end_beat, target_chord)
    if not has_m2:
        return True
    _, fit_s2_orig = _midi_chord_fit(result, s2.start_beat, s2.end_beat, s2_orig)
    return fit_s2_target >= 0.65 and fit_s2_target >= fit_s2_orig - 0.06


def _midi_allows_predicted_split(
    result: ChordAnalysisResult,
    start_beat: float,
    mid_beat: float,
    end_beat: float,
    orig_chord: str,
    left_chord: str,
    right_chord: str,
) -> bool:
    """併用 MIDI がある場合に、先読み分割が分割前の単一コードより整合するか判定する。"""
    if not result.used_midi:
        return True
    has_ml, fit_l_orig = _midi_chord_fit(result, start_beat, mid_beat, orig_chord)
    has_mr, fit_r_orig = _midi_chord_fit(result, mid_beat, end_beat, orig_chord)
    if not (has_ml and has_mr):
        return True
    _, fit_l_c1 = _midi_chord_fit(result, start_beat, mid_beat, left_chord)
    _, fit_r_c2 = _midi_chord_fit(result, mid_beat, end_beat, right_chord)
    unsplit_avg = 0.5 * (fit_l_orig + fit_r_orig)
    split_avg = 0.5 * (fit_l_c1 + fit_r_c2)
    if min(fit_l_orig, fit_r_orig) >= 0.72:
        return split_avg >= unsplit_avg + 0.06
    return split_avg >= unsplit_avg + 0.02


def _matches_predicted_split_pair(s1: ChordSegment, s2: ChordSegment, beats_per_bar: int) -> bool:
    """連続する 2 区間が同一の先読み分割に由来するか判定する（多重分割・旧保存データ互換対応）。"""
    if not (
        s1.predicted_by_edit
        and s2.predicted_by_edit
        and s1.was_split
        and s2.was_split
        and abs(s1.end_beat - s2.start_beat) <= 1e-3
    ):
        return False
    if s1.predicted_group_id and s2.predicted_group_id:
        return s1.predicted_group_id == s2.predicted_group_id
    if not s1.predicted_group_id and not s2.predicted_group_id:
        max_legacy_span = max(8.0, float(max(1, int(beats_per_bar))) * 2.0 + 0.5)
        return (
            s1.original_chord == s2.original_chord
            and (s2.end_beat - s1.start_beat) <= max_legacy_span
        )
    return False


def _reset_predicted_ahead(result: ChordAnalysisResult, bound: int) -> int:
    """境界より右側の先読み分割・先読み結合を一旦復元し、最新傾向で再評価できるようにする。"""
    segments = result.segments
    reverted = 0

    # 1. 先読みで結合された未確定区間を元の構成区間へ展開復元
    j = bound + 1
    while j < len(segments):
        seg = segments[j]
        if seg.predicted_by_edit and seg.pre_merge_snapshots:
            restored: list[ChordSegment] = []
            for snap in seg.pre_merge_snapshots:
                s_beat = float(snap["start_beat"])
                e_beat = float(snap["end_beat"])
                cands = _candidates_from_beat_scores(
                    result.beat_top_scores, s_beat, e_beat, seg.detected_candidates
                )
                base_c = str(
                    snap.get("pre_predict_chord")
                    or snap.get("original_chord")
                    or snap.get("chord")
                    or seg.original_chord
                )
                restored.append(
                    ChordSegment(
                        start_sec=float(snap["start_sec"]),
                        end_sec=float(snap["end_sec"]),
                        start_beat=s_beat,
                        end_beat=e_beat,
                        chord=base_c,
                        confidence=float(snap.get("confidence", seg.confidence)),
                        original_chord=str(snap.get("original_chord") or base_c),
                        pre_predict_chord=base_c,
                        predicted_by_edit=False,
                        was_split=bool(snap.get("was_split", False)),
                        was_merged=bool(snap.get("was_merged", False)),
                        original_span_beats=float(snap.get("original_span_beats", 0.0)),
                        detected_candidates=cands,
                        base_detected_candidates=list(cands),
                    )
                )
            segments[j : j + 1] = restored
            reverted += 1
            j += len(restored)
            continue
        j += 1

    # 2. 先読みで分割された未確定区間（多重分割含む）をすべて元の 1 区間へ戻す
    j = bound + 1
    while j + 1 < len(segments):
        s1 = segments[j]
        if _matches_predicted_split_pair(s1, segments[j + 1], result.beats_per_bar):
            while j + 1 < len(segments) and _matches_predicted_split_pair(
                s1, segments[j + 1], result.beats_per_bar
            ):
                s2 = segments[j + 1]
                s1.end_sec = s2.end_sec
                s1.end_beat = s2.end_beat
                del segments[j + 1]
                reverted += 1
            base_c = s1.pre_predict_chord or s1.original_chord or s1.chord
            s1.chord = base_c
            s1.pre_predict_chord = base_c
            s1.was_split = False
            s1.predicted_by_edit = False
            s1.predicted_group_id = ""
            s1.detected_candidates = _candidates_from_beat_scores(
                result.beat_top_scores, s1.start_beat, s1.end_beat, s1.detected_candidates
            )
            continue
        j += 1

    # 3. 先読み置換で変更されていた未確定区間のコードも一旦先読み前へ戻して再評価する
    for j in range(bound + 1, len(segments)):
        seg = segments[j]
        if seg.predicted_by_edit:
            base_c = seg.pre_predict_chord or seg.original_chord or seg.chord
            if seg.chord != base_c:
                seg.chord = base_c
                reverted += 1
            if not seg.was_split and not seg.was_merged:
                seg.predicted_by_edit = False
    return reverted


def _collect_confirmed_edit_stats(
    segments: list[ChordSegment],
    *,
    keep_max_index: int | None = None,
    include_right_overrides: bool = False,
) -> tuple[dict[str, dict[str, int]], dict[tuple[str, str], int]]:
    """確定済み区間のコード置換・元コード維持・先読み却下フィードバックを集計する。"""
    rep_counts: dict[str, dict[str, int]] = {}
    reject_counts: dict[tuple[str, str], int] = {}
    bound_lim = len(segments) - 1 if keep_max_index is None else int(keep_max_index)

    for i, seg in enumerate(segments):
        if not include_right_overrides and i > bound_lim:
            break
        orig = seg.original_chord or seg.chord
        pre_c = seg.pre_predict_chord or orig
        cur = seg.chord
        if not seg.predicted_by_edit and (i <= bound_lim or cur != orig):
            rep_counts.setdefault(orig, {})
            rep_counts[orig][cur] = rep_counts[orig].get(cur, 0) + 1
        for rej in seg.rejected_predictions:
            if rej and rej != cur:
                reject_counts[(orig, rej)] = reject_counts.get((orig, rej), 0) + 1
                if pre_c != orig:
                    reject_counts[(pre_c, rej)] = reject_counts.get((pre_c, rej), 0) + 1
    return rep_counts, reject_counts


def _is_prediction_suppressed_by_feedback(
    orig: str,
    cand: str,
    rep_counts: dict[str, dict[str, int]],
    reject_counts: dict[tuple[str, str], int],
) -> bool:
    """先読み差し戻し履歴や元コード維持実績から、cand への先読み変更を抑止すべきか判定する。"""
    if not cand or cand == orig:
        return False
    orig_map = rep_counts.get(orig, {})
    cand_rep_c = orig_map.get(cand, 0)
    keep_c = orig_map.get(orig, 0)
    rej_c = reject_counts.get((orig, cand), 0)
    if rej_c >= 1 and cand_rep_c < rej_c + 2:
        return True
    return keep_c >= 2 and cand_rep_c > 0 and keep_c >= cand_rep_c * 2


_reset_predicted_splits_ahead = _reset_predicted_ahead


def apply_edit_trend_ahead(result: ChordAnalysisResult) -> list[int]:
    """編集済み境界 (edited_until_index) より左側は一切変更せず、右側のみ傾向を先読みして更新する。

    コードの置換・進行傾向に加え、小数拍（付点等）を含む分割・結合パターンおよび小節内リズム分割を学習して右側に反映する。

    Returns:
        先読みによってコードまたは境界が変更された右側区間インデックスのリスト。
    """
    segments = result.segments
    bound = result.edited_until_index
    trace: list[str] = []
    result.last_predict_trace = trace
    if bound < 0 or bound >= len(segments) - 1:
        trace.append("境界が末尾または未設定のため先読みをスキップしました。")
        return []

    bpb = max(1, int(result.beats_per_bar))
    reverted_cnt = _reset_predicted_ahead(result, bound)
    if reverted_cnt > 0:
        trace.append(f"右側未確定の先読み変更 {reverted_cnt} 件を一旦戻して再評価しました。")

    # 1. 確定済み領域 (0 .. bound) から置換・維持・差し戻し・進行・分割・結合パターンを学習する
    rep_counts, reject_counts = _collect_confirmed_edit_stats(
        segments, keep_max_index=bound, include_right_overrides=False
    )
    bigram: dict[str, dict[str, int]] = {}
    trigram: dict[tuple[str, str], dict[str, int]] = {}
    vocab: dict[str, int] = {}
    merge_pairs: dict[tuple[str, str], str] = {}
    has_merge_history = False
    split_by_orig: dict[str, tuple[float, float, str, str]] = {}
    split_chord_pairs: set[tuple[str, str]] = set()
    bar_groups: dict[int, list[ChordSegment]] = {}

    for i in range(bound + 1):
        seg = segments[i]
        orig = seg.original_chord or seg.chord
        cur = seg.chord
        if not seg.predicted_by_edit:
            vocab[cur] = vocab.get(cur, 0) + 1
            if i >= 1 and not segments[i - 1].predicted_by_edit:
                p1 = segments[i - 1].chord
                bigram.setdefault(p1, {})
                bigram[p1][cur] = bigram[p1].get(cur, 0) + 1
            if (
                i >= 2
                and not segments[i - 1].predicted_by_edit
                and not segments[i - 2].predicted_by_edit
            ):
                key2 = (segments[i - 2].chord, segments[i - 1].chord)
                trigram.setdefault(key2, {})
                trigram[key2][cur] = trigram[key2].get(cur, 0) + 1

        if (
            not seg.predicted_by_edit
            and seg.was_merged
            and float(seg.end_beat - seg.start_beat) <= float(bpb) + 0.1
            and _same_bar_span(seg.start_beat, seg.end_beat, bpb)
        ):
            # 小節跨ぎ・過長結合は小節境界を崩すため同一小節内の結合履歴のみ学習する
            has_merge_history = True
            if len(seg.merged_from_originals) >= 2:
                pair = (seg.merged_from_originals[0], seg.merged_from_originals[1])
                merge_pairs[pair] = cur

        if (
            i >= 1
            and not seg.predicted_by_edit
            and not segments[i - 1].predicted_by_edit
            and segments[i - 1].was_split
            and seg.was_split
        ):
            prev_s = segments[i - 1]
            # 結合を経た複数小節区間を分割比率として誤学習しない（同一小節内・同一元コードのみ）
            if (
                not prev_s.was_merged
                and not seg.was_merged
                and abs(prev_s.end_beat - seg.start_beat) <= 1e-3
                and (prev_s.original_chord or prev_s.chord) == orig
                and _same_bar_span(prev_s.start_beat, seg.end_beat, bpb)
            ):
                l_span = max(0.25, float(prev_s.end_beat - prev_s.start_beat))
                r_span = max(0.25, float(seg.end_beat - seg.start_beat))
                if l_span + r_span <= float(bpb) + 0.25:
                    split_by_orig[orig] = (l_span, r_span, prev_s.chord, cur)
                    split_chord_pairs.add((prev_s.chord, cur))

        bar_idx = int(math.floor((seg.start_beat + 1e-4) / bpb))
        bar_groups.setdefault(bar_idx, []).append(seg)

    if reject_counts:
        rej_desc = ", ".join(
            f"{orig_c}≠>{rej_c}({cnt}回)"
            for (orig_c, rej_c), cnt in list(reject_counts.items())[:4]
        )
        trace.append(f"先読み差し戻し学習（先読み前を優先）: {rej_desc}")

    # 小節内リズム分割パターン（小数拍、例: 付点 [1.5, 2.5] や [3.0, 1.0]）を学習
    bar_split_pattern_counts: dict[tuple[float, ...], int] = {}
    latest_bar_split_pattern: tuple[float, ...] | None = None
    for bar_idx in sorted(bar_groups.keys()):
        b_segs = bar_groups[bar_idx]
        if len(b_segs) >= 2 and any(s.was_split for s in b_segs):
            first_start = b_segs[0].start_beat
            last_end = b_segs[-1].end_beat
            if (
                abs(first_start - bar_idx * bpb) <= 0.15
                and abs(last_end - (bar_idx + 1) * bpb) <= 0.15
            ):
                rel_bounds = tuple(round(s.end_beat - bar_idx * bpb, 3) for s in b_segs[:-1])
                if rel_bounds:
                    bar_split_pattern_counts[rel_bounds] = (
                        bar_split_pattern_counts.get(rel_bounds, 0) + 1
                    )
                    latest_bar_split_pattern = rel_bounds

    # 確定領域で 2 回以上繰り返し出現する小節内分割パターンのみを先読み対象にする
    dominant_bar_split: tuple[float, ...] | None = None
    if bar_split_pattern_counts:
        top_pat, top_cnt = max(
            bar_split_pattern_counts.items(),
            key=lambda kv: (kv[1], 1 if kv[0] == latest_bar_split_pattern else 0),
        )
        if top_cnt >= 2:
            dominant_bar_split = top_pat
            trace.append(
                f"学習済み小節内分割パターン: {dominant_bar_split}拍境界 (出現={top_cnt}回)"
            )

    changed_indices: set[int] = set()
    detail_logs: list[str] = []

    # 2A. 結合先読み（厳密に bound + 1 以降、小節跨ぎなし・MIDI 和声整合時のみ）
    if merge_pairs:
        j = bound + 1
        while j + 1 < len(segments):
            s1 = segments[j]
            s2 = segments[j + 1]
            pair = (s1.original_chord or s1.chord, s2.original_chord or s2.chord)
            combined_span = float(s2.end_beat - s1.start_beat)
            if (
                pair in merge_pairs
                and not s1.was_merged
                and not s2.was_merged
                and not s1.was_split
                and not s2.was_split
                and combined_span <= float(bpb) + 0.1
                and _same_bar_span(s1.start_beat, s2.end_beat, bpb)
                and _midi_allows_predicted_merge(result, s2, merge_pairs[pair])
            ):
                target_chord = merge_pairs[pair]
                s1.pre_merge_snapshots = _collect_merge_snapshots(s1, s2)
                s1.end_sec = s2.end_sec
                s1.end_beat = s2.end_beat
                s1.chord = target_chord
                s1.predicted_by_edit = True
                s1.was_merged = True
                s1.merged_from_originals = [pair[0], pair[1]]
                s1.detected_candidates = _candidates_from_beat_scores(
                    result.beat_top_scores, s1.start_beat, s1.end_beat, s1.detected_candidates
                )
                del segments[j + 1]
                changed_indices.add(j)
                if len(detail_logs) < 6:
                    detail_logs.append(f"区間{j + 1}: 結合({pair[0]}+{pair[1]}->{target_chord})")
                continue
            j += 1

    # 2B. 分割先読み（厳密に bound + 1 以降・小数拍対応・既分割再分割抑止・MIDI 整合チェック）
    if split_by_orig or split_chord_pairs or dominant_bar_split:
        j = bound + 1
        while j < len(segments):
            seg = segments[j]
            span = float(seg.end_beat - seg.start_beat)
            orig = seg.pre_predict_chord or seg.original_chord or seg.chord
            if not seg.pre_predict_chord:
                seg.pre_predict_chord = orig
            if 1.5 <= span <= float(bpb) + 0.25 and not seg.was_split and not seg.was_merged:
                split_info = split_by_orig.get(orig)
                mid_beat: float | None = None
                left_chord_hint: str | None = None
                right_chord_hint: str | None = None
                rule_used = ""

                if split_info is not None:
                    l_span, r_span, c1, c2 = split_info
                    ratio = l_span / float(max(0.25, l_span + r_span))
                    half_beat_aligned = (
                        abs(l_span * 2.0 - round(l_span * 2.0)) <= 1e-3
                        and abs(r_span * 2.0 - round(r_span * 2.0)) <= 1e-3
                    )
                    grid_div = 2.0 if half_beat_aligned else 4.0
                    cand_mid = round((seg.start_beat + span * ratio) * grid_div) / grid_div
                    if (
                        seg.start_beat + 0.5 <= cand_mid <= seg.end_beat - 0.5
                        and _midi_allows_predicted_split(
                            result, seg.start_beat, cand_mid, seg.end_beat, orig, c1, c2
                        )
                    ):
                        mid_beat = cand_mid
                        left_chord_hint = c1
                        right_chord_hint = c2
                        rule_used = f"同コード分割比率({l_span:.2f}:{r_span:.2f})"
                if mid_beat is None and split_chord_pairs and result.beat_top_scores:
                    cand_mid = round((seg.start_beat + span * 0.5) * 2.0) / 2.0
                    if seg.start_beat + 0.5 <= cand_mid <= seg.end_beat - 0.5:
                        l_cands = _candidates_from_beat_scores(
                            result.beat_top_scores,
                            seg.start_beat,
                            cand_mid,
                            seg.detected_candidates,
                        )
                        r_cands = _candidates_from_beat_scores(
                            result.beat_top_scores,
                            cand_mid,
                            seg.end_beat,
                            seg.detected_candidates,
                        )
                        if (
                            l_cands
                            and r_cands
                            and (l_cands[0].chord, r_cands[0].chord) in split_chord_pairs
                            and _midi_allows_predicted_split(
                                result,
                                seg.start_beat,
                                cand_mid,
                                seg.end_beat,
                                orig,
                                l_cands[0].chord,
                                r_cands[0].chord,
                            )
                        ):
                            mid_beat = cand_mid
                            left_chord_hint = l_cands[0].chord
                            right_chord_hint = r_cands[0].chord
                            rule_used = "分割コードペア一致"
                if (
                    mid_beat is None
                    and dominant_bar_split is not None
                    and len(dominant_bar_split) == 1
                    and result.beat_top_scores
                ):
                    bar_idx = int(math.floor((seg.start_beat + 1e-4) / bpb))
                    bar_start = float(bar_idx * bpb)
                    if (
                        abs(seg.start_beat - bar_start) <= 0.15
                        and abs(seg.end_beat - (bar_start + bpb)) <= 0.15
                    ):
                        cand_mid = bar_start + dominant_bar_split[0]
                        if seg.start_beat + 0.5 <= cand_mid <= seg.end_beat - 0.5:
                            l_cands = _candidates_from_beat_scores(
                                result.beat_top_scores,
                                seg.start_beat,
                                cand_mid,
                                seg.detected_candidates,
                            )
                            r_cands = _candidates_from_beat_scores(
                                result.beat_top_scores,
                                cand_mid,
                                seg.end_beat,
                                seg.detected_candidates,
                            )
                            if l_cands and r_cands and l_cands[0].chord != r_cands[0].chord:
                                c1, c2 = l_cands[0].chord, r_cands[0].chord
                                l_map = {c.chord: float(c.score) for c in l_cands}
                                r_map = {c.chord: float(c.score) for c in r_cands}
                                acoustic_sep = (
                                    float(l_cands[0].score) - l_map.get(c2, 0.0) >= 0.06
                                    or float(r_cands[0].score) - r_map.get(c1, 0.0) >= 0.06
                                )
                                if acoustic_sep and _midi_allows_predicted_split(
                                    result,
                                    seg.start_beat,
                                    cand_mid,
                                    seg.end_beat,
                                    orig,
                                    c1,
                                    c2,
                                ):
                                    mid_beat = cand_mid
                                    left_chord_hint = c1
                                    right_chord_hint = c2
                                    rule_used = f"小節内リズム分割({dominant_bar_split[0]:.2f}拍)"

                if mid_beat is not None and left_chord_hint and right_chord_hint:
                    mid_sec = beat_to_sec(result.beat_times, mid_beat, result.duration_sec)
                    left_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, seg.start_beat, mid_beat, seg.detected_candidates
                    )
                    right_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, mid_beat, seg.end_beat, seg.detected_candidates
                    )
                    group_id = f"split:{seg.start_beat:.4f}-{seg.end_beat:.4f}"
                    pre_chord = seg.pre_predict_chord or orig
                    left_seg = ChordSegment(
                        start_sec=seg.start_sec,
                        end_sec=mid_sec,
                        start_beat=seg.start_beat,
                        end_beat=mid_beat,
                        chord=left_chord_hint,
                        confidence=seg.confidence,
                        original_chord=orig,
                        pre_predict_chord=pre_chord,
                        predicted_by_edit=True,
                        was_split=True,
                        predicted_group_id=group_id,
                        detected_candidates=left_cands,
                    )
                    right_seg = ChordSegment(
                        start_sec=mid_sec,
                        end_sec=seg.end_sec,
                        start_beat=mid_beat,
                        end_beat=seg.end_beat,
                        chord=right_chord_hint,
                        confidence=seg.confidence,
                        original_chord=orig,
                        pre_predict_chord=pre_chord,
                        predicted_by_edit=True,
                        was_split=True,
                        predicted_group_id=group_id,
                        detected_candidates=right_cands,
                    )
                    segments[j : j + 1] = [left_seg, right_seg]
                    changed_indices.add(j)
                    changed_indices.add(j + 1)
                    if len(detail_logs) < 6:
                        detail_logs.append(
                            f"区間{j + 1}: {rule_used}で {mid_beat:.2f}拍({mid_sec:.2f}s)分割"
                            f" [{left_chord_hint}|{right_chord_hint}]"
                        )
                    j += 2
                    continue
            j += 1

    # 2C. コード置換・進行傾向の先読み（厳密に右側 bound + 1 .. end のみ）
    midi_protected_count = 0
    feedback_suppressed_count = 0
    for j in range(bound + 1, len(segments)):
        seg = segments[j]
        if seg.was_split:
            continue
        orig = seg.pre_predict_chord or seg.original_chord or seg.chord
        if not seg.pre_predict_chord:
            seg.pre_predict_chord = orig
        # 過去の先読み文脈が混入していない元スコアを基準にする
        raw_cands = seg.base_detected_candidates or seg.detected_candidates
        audio_scores: dict[str, float] = {c.chord: float(c.score) for c in raw_cands}
        if orig not in audio_scores:
            audio_scores[orig] = max(0.75, float(seg.confidence))

        cand_set: set[str] = set(audio_scores.keys()) | {orig}
        if orig in rep_counts:
            cand_set |= set(rep_counts[orig].keys())

        p1 = segments[j - 1].chord if j >= 1 else None
        p2 = segments[j - 2].chord if j >= 2 else None

        orig_map = rep_counts.get(orig, {})
        orig_total = sum(orig_map.values())
        bi_map = bigram.get(p1, {}) if p1 else {}
        bi_total = sum(bi_map.values())
        tri_map = trigram.get((p2, p1), {}) if (p1 and p2) else {}
        tri_total = sum(tri_map.values())

        has_midi_here, orig_midi_fit = _midi_chord_fit(result, seg.start_beat, seg.end_beat, orig)
        trend_scale = (0.25 if orig_midi_fit >= 0.70 else 0.55) if has_midi_here else 1.0

        best_chord = orig
        best_score = -1.0
        blocked_by_midi = False
        suppressed_here = False

        for cand in cand_set:
            if cand != orig and _is_prediction_suppressed_by_feedback(
                orig, cand, rep_counts, reject_counts
            ):
                suppressed_here = True
                continue

            base_score = audio_scores.get(cand, 0.72)
            trend_bonus = 0.0

            if orig_total > 0 and cand in orig_map:
                ratio = orig_map[cand] / float(orig_total)
                rep_w = min(0.26, 0.12 + 0.07 * orig_total)
                trend_bonus += rep_w * ratio

            if tri_total > 0 and cand in tri_map:
                w_tri = 0.18 if orig_total > 0 else 0.10
                trend_bonus += w_tri * (tri_map[cand] / float(tri_total))

            if bi_total > 0 and cand in bi_map:
                w_bi = 0.10 if orig_total > 0 else 0.05
                trend_bonus += w_bi * (bi_map[cand] / float(bi_total))

            if cand in vocab:
                trend_bonus += 0.03

            score = base_score + trend_bonus * trend_scale
            if has_midi_here:
                _, cand_midi_fit = _midi_chord_fit(result, seg.start_beat, seg.end_beat, cand)
                score += 0.25 * cand_midi_fit
                # 併用 MIDI が元コードを強く裏付けている場合、劣る候補への上書きを抑止
                if cand != orig and orig_midi_fit >= 0.74 and cand_midi_fit < orig_midi_fit - 0.05:
                    blocked_by_midi = True
                    continue
                # 併用 MIDI がある場合に未置換の元コードへ単純 n-gram だけで上書きしない
                if cand != orig and orig_total == 0 and cand_midi_fit <= orig_midi_fit + 0.02:
                    continue

            if score > best_score:
                best_score = score
                best_chord = cand

        if best_chord == orig:
            if suppressed_here:
                feedback_suppressed_count += 1
            elif blocked_by_midi:
                midi_protected_count += 1

        if seg.chord != best_chord:
            old_c = seg.chord
            seg.chord = best_chord
            changed_indices.add(j)
            if len(detail_logs) < 6:
                detail_logs.append(f"区間{j + 1}: {old_c}->{best_chord}")
        seg.predicted_by_edit = bool(
            (best_chord != orig)
            or seg.was_split
            or (seg.was_merged and bool(seg.pre_merge_snapshots))
        )

    if feedback_suppressed_count > 0:
        trace.append(
            f"先読み前の維持・差し戻し実績により {feedback_suppressed_count} 区間で"
            "上書きを抑止しました。"
        )
    if midi_protected_count > 0:
        trace.append(
            f"併用 MIDI の実音照合により {midi_protected_count} 区間で"
            "先読み前の元コードを維持しました。"
        )

    # 2D. 事後結合: 結合履歴があり、右側で同一コードが同一小節内に連続している場合は統合する
    if has_merge_history:
        j = bound + 1
        while j + 1 < len(segments):
            s1 = segments[j]
            s2 = segments[j + 1]
            if (
                s1.chord == s2.chord
                and not s1.was_split
                and not s2.was_split
                and (s2.end_beat - s1.start_beat) <= float(bpb) + 0.1
                and _same_bar_span(s1.start_beat, s2.end_beat, bpb)
                and _midi_allows_predicted_merge(result, s2, s1.chord)
            ):
                s1.pre_merge_snapshots = _collect_merge_snapshots(s1, s2)
                s1.end_sec = s2.end_sec
                s1.end_beat = s2.end_beat
                s1.predicted_by_edit = True
                s1.was_merged = True
                del segments[j + 1]
                changed_indices.add(j)
                continue
            j += 1

    if detail_logs:
        trace.append("先読み変更例: " + ", ".join(detail_logs))
    elif not changed_indices:
        trace.append("右側区間に先読みルールに一致する変更対象はありませんでした。")

    if changed_indices:
        refresh_segment_candidates(segments, result.key_root_pc, result.key_mode)
    return sorted(changed_indices)


def apply_chords_to_soundcraft_markers(
    client: SoundCraftClient,
    result: ChordAnalysisResult,
    *,
    ruler: int = 2,
    key_ruler: int = 3,
    clear_existing: bool = True,
    log_cb: Any = None,
) -> int:
    """確定コード進行を Markers 2 へ、キー切り替わりを Markers 3 および調へ反映する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not result.segments:
        raise ValueError("反映するコード区間がありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    session = client.session_inspect("full")
    sample_rate = int(session.get("sample_rate", 48000))

    if clear_existing:
        from scripts.common.midi_utils import clear_session_markers

        removed_ids = clear_session_markers(
            client,
            rulers={int(ruler), int(key_ruler)},
            session=session,
            log_cb=log,
        )
    else:
        removed_ids = set()

    # 既存マーカー（他ルーラー等）の使用色を収集し、重複しない固有カラーを割り当てる
    used_colors: set[tuple[int, int, int]] = set()
    for m in session.get("markers", []):
        if not isinstance(m, dict):
            continue
        mid = m.get("id")
        if mid is not None and int(mid) in removed_ids:
            continue
        col = m.get("color")
        if isinstance(col, list) and len(col) == 3:
            used_colors.add((int(col[0]), int(col[1]), int(col[2])))

    key_color = pick_distinct_color(used_colors)
    used_colors.add(key_color)
    chord_color = pick_distinct_color(used_colors)
    used_colors.add(chord_color)

    # 調 (Key Signature) および Markers 3 へのキー名マーカー反映（転調区間対応）
    key_list = result.key_segments or [
        KeySegment(
            start_sec=0.0,
            end_sec=result.duration_sec,
            start_beat=0,
            end_beat=len(result.beat_times),
            key_name=result.key_name,
            key_root_pc=result.key_root_pc,
            key_mode=result.key_mode,
        )
    ]
    for ks in key_list:
        at_k = max(0, round(ks.start_sec * sample_rate))
        client.execute("event.add_key_change", {"key": ks.key_name, "at": at_k})
        res_k = client.execute(
            "markers.add",
            {
                "name": f"Key: {ks.key_name}",
                "at": at_k,
                "kind": "marker",
                "ruler": int(key_ruler),
            },
        )
        if isinstance(res_k, dict) and "id" in res_k:
            with contextlib.suppress(Exception):
                client.execute(
                    "markers.edit",
                    {"id": int(res_k["id"]), "color": list(key_color)},
                )
    log(
        f"キーシグネチャ・Markers {key_ruler} へ {len(key_list)} 件のキーマーカー "
        f"(RGB{list(key_color)}) を配置しました。"
    )

    added = 0
    for seg in result.segments:
        at_samples = max(0, round(seg.start_sec * sample_rate))
        res_c = client.execute(
            "markers.add",
            {
                "name": seg.chord,
                "at": at_samples,
                "kind": "marker",
                "ruler": int(ruler),
            },
        )
        if isinstance(res_c, dict) and "id" in res_c:
            with contextlib.suppress(Exception):
                client.execute(
                    "markers.edit",
                    {"id": int(res_c["id"]), "color": list(chord_color)},
                )
        added += 1

    log(f"Markers {ruler} へ {added} 件のコードマーカー (RGB{list(chord_color)}) を配置しました。")
    with contextlib.suppress(Exception):
        client.execute("view.ruler", {"ruler": "chords", "visible": True})
    with contextlib.suppress(Exception):
        client.execute("view.ruler", {"ruler": "key", "visible": True})
    with contextlib.suppress(Exception):
        client.execute("view.ruler", {"ruler": "markers", "visible": False})
    if int(key_ruler) in {2, 3, 4, 5}:
        with contextlib.suppress(Exception):
            client.execute(f"view.ruler_markers{int(key_ruler)}", {"visible": False})
    with contextlib.suppress(Exception):
        client.execute("view.marker_ruler_lane_color", {"value": True})
    log(
        f"Chords / Key ルーラーを表示・色分け設定にし、"
        f"空の Markers / 重複 Markers {key_ruler} レーンを非表示にしました。"
    )
    return added


def compute_chord_suspect_scores(result: ChordAnalysisResult) -> None:
    """全体の編集統計・音響乖離・調逸脱から各区間の要確認レベル (0/1/2) と理由を更新する。"""
    segments = result.segments
    if not segments:
        return

    # 全体で「元の検出コード -> 変更後コード」と「維持・差し戻し」実績を共通集計する
    bound = result.edited_until_index
    rep_counts, reject_counts = _collect_confirmed_edit_stats(
        segments, keep_max_index=bound, include_right_overrides=True
    )

    # 進行の孤立判定用: 全体の (prev, cur) 出現回数
    bigram_total: dict[tuple[str, str], int] = {}
    for i in range(1, len(segments)):
        pair = (segments[i - 1].chord, segments[i].chord)
        bigram_total[pair] = bigram_total.get(pair, 0) + 1

    for i, seg in enumerate(segments):
        orig = seg.original_chord or seg.chord
        risk = 0.0
        reasons: list[str] = []

        # 1. 他区間（特に後半）での修正傾向との矛盾チェック（差し戻し・維持実績で抑止済みは除外）
        orig_map = rep_counts.get(orig, {})
        alt_items = [
            (cand, cnt)
            for cand, cnt in orig_map.items()
            if cand != orig
            and not _is_prediction_suppressed_by_feedback(orig, cand, rep_counts, reject_counts)
        ]
        if seg.chord == orig and alt_items:
            best_alt, alt_cnt = max(alt_items, key=lambda x: x[1])
            keep_cnt = orig_map.get(orig, 0)
            if alt_cnt >= 1 and alt_cnt >= keep_cnt * 0.5:
                risk += 0.55 if alt_cnt >= 2 or keep_cnt <= 1 else 0.35
                reasons.append(f"他区間では「{best_alt}」へ修正されています ({alt_cnt}回)")

        # 2. 音響検出候補との乖離チェック（純粋な初回音響スコア base_detected_candidates 基準）
        raw_cands = seg.base_detected_candidates or seg.detected_candidates
        if raw_cands:
            top_cand = raw_cands[0]
            audio_map = {c.chord: float(c.score) for c in raw_cands}
            cur_score = audio_map.get(seg.chord, 0.0)
            gap = float(top_cand.score) - cur_score
            if gap >= 0.14 or cur_score == 0.0:
                # 未修正のまま残っている場合はより強く警告
                risk += 0.45 if seg.chord == orig else 0.20
                reasons.append(f"音響候補トップ「{top_cand.chord}」と乖離があります")

        # 3. 調（ダイアトニック）からの孤立チェック（転調区間に対応）
        seg_kname, seg_kr, seg_km = result.key_at_beat(seg.start_beat)
        r_pc, suf, _ = parse_chord_full(seg.chord)
        is_in_key = _is_diatonic_chord(r_pc, suf, seg_kr, seg_km) or _is_secondary_dominant(
            r_pc, suf, seg_kr, seg_km
        )
        if not is_in_key:
            prev_ok = i > 0 and bigram_total.get((segments[i - 1].chord, seg.chord), 0) >= 2
            next_ok = (
                i + 1 < len(segments)
                and bigram_total.get((seg.chord, segments[i + 1].chord), 0) >= 2
            )
            if not prev_ok and not next_ok:
                risk += 0.30
                reasons.append(f"調 ({seg_kname}) のダイアトニック外の孤立コードです")

        if risk >= 0.50:
            seg.suspect_level = 2
        elif risk >= 0.28:
            seg.suspect_level = 1
        else:
            seg.suspect_level = 0
        seg.suspect_reason = " / ".join(reasons)


def refresh_all_candidates_with_context(result: ChordAnalysisResult) -> None:
    """全体の編集実績・前後進行傾向を反映し、全区間の候補リスト (Detected 含む) を最新化する。"""
    segments = result.segments
    if not segments:
        return

    rep_counts, reject_counts = _collect_confirmed_edit_stats(
        segments, keep_max_index=result.edited_until_index, include_right_overrides=True
    )
    bigram: dict[str, dict[str, int]] = {}
    trigram: dict[tuple[str, str], dict[str, int]] = {}

    for i, seg in enumerate(segments):
        if seg.predicted_by_edit:
            continue
        if i >= 1 and not segments[i - 1].predicted_by_edit:
            p1 = segments[i - 1].chord
            bigram.setdefault(p1, {})
            bigram[p1][seg.chord] = bigram[p1].get(seg.chord, 0) + 1
        if (
            i >= 2
            and not segments[i - 1].predicted_by_edit
            and not segments[i - 2].predicted_by_edit
        ):
            key2 = (segments[i - 2].chord, segments[i - 1].chord)
            trigram.setdefault(key2, {})
            trigram[key2][seg.chord] = trigram[key2].get(seg.chord, 0) + 1

    for i, seg in enumerate(segments):
        orig = seg.original_chord or seg.chord
        base_cands = seg.base_detected_candidates or seg.detected_candidates
        if not seg.base_detected_candidates and base_cands:
            seg.base_detected_candidates = list(base_cands)

        score_map: dict[str, float] = {c.chord: float(c.score) for c in base_cands}

        # 他区間での修正実績がある候補のみ加点（維持・差し戻し実績がある場合は嵩上げしない）
        orig_map = rep_counts.get(orig, {})
        orig_total = sum(orig_map.values())
        if orig_total > 0:
            for alt_chord, cnt in orig_map.items():
                if alt_chord == orig or _is_prediction_suppressed_by_feedback(
                    orig, alt_chord, rep_counts, reject_counts
                ):
                    continue
                ratio = cnt / float(orig_total)
                base_sc = score_map.get(alt_chord, 0.80)
                score_map[alt_chord] = min(1.0, max(base_sc, 0.80) + 0.18 * ratio)

        # 前後コードからの 2-gram / 3-gram 進行候補を注入・加点
        p1 = segments[i - 1].chord if i >= 1 else None
        p2 = segments[i - 2].chord if i >= 2 else None
        if p1 and p1 in bigram:
            bi_map = bigram[p1]
            bi_tot = sum(bi_map.values())
            for cand, cnt in bi_map.items():
                if cnt >= 1 and not _is_prediction_suppressed_by_feedback(
                    orig, cand, rep_counts, reject_counts
                ):
                    base_sc = score_map.get(cand, 0.72)
                    score_map[cand] = min(1.0, base_sc + 0.08 * (cnt / float(bi_tot)))
        if p1 and p2 and (p2, p1) in trigram:
            tri_map = trigram[(p2, p1)]
            tri_tot = sum(tri_map.values())
            for cand, cnt in tri_map.items():
                if cnt >= 1 and not _is_prediction_suppressed_by_feedback(
                    orig, cand, rep_counts, reject_counts
                ):
                    base_sc = score_map.get(cand, 0.76)
                    score_map[cand] = min(1.0, base_sc + 0.14 * (cnt / float(tri_tot)))

        ranked = sorted(score_map.items(), key=lambda x: x[1], reverse=True)[:10]
        seg.detected_candidates = [
            ChordCandidate(chord=cname, score=round(sc, 3), category="detected")
            for cname, sc in ranked
        ]

    refresh_segment_candidates(segments, result.key_root_pc, result.key_mode)


def refine_detected_chords_initially(result: ChordAnalysisResult) -> None:
    """コード検出直後に結合・分割・文脈多数決・一般的な進行で自動見直しを行う。"""
    segments = result.segments
    if len(segments) < 2:
        return

    bpb = max(1, result.beats_per_bar)
    k_root = result.key_root_pc
    k_mode = result.key_mode

    def _in_key(cname: str) -> bool:
        rpc, suf, _ = parse_chord_full(cname)
        return _is_diatonic_chord(rpc, suf, k_root, k_mode) or _is_secondary_dominant(
            rpc, suf, k_root, k_mode
        )

    # 1. 結合見直し: 弱拍の 1 拍だけの短い区間が隣接区間と同一ルートなら統合する
    idx = 0
    while idx < len(segments):
        seg = segments[idx]
        span = seg.end_beat - seg.start_beat
        if span == 1 and seg.start_beat % bpb != 0:
            r_cur = parse_chord_full(seg.chord)[0]
            if idx > 0 and parse_chord_full(segments[idx - 1].chord)[0] == r_cur:
                prev_s = segments[idx - 1]
                prev_s.end_sec = seg.end_sec
                prev_s.end_beat = seg.end_beat
                prev_s.detected_candidates = _candidates_from_beat_scores(
                    result.beat_top_scores,
                    prev_s.start_beat,
                    prev_s.end_beat,
                    prev_s.detected_candidates,
                )
                prev_s.base_detected_candidates = list(prev_s.detected_candidates)
                del segments[idx]
                continue
            if idx + 1 < len(segments) and parse_chord_full(segments[idx + 1].chord)[0] == r_cur:
                nxt_s = segments[idx + 1]
                nxt_s.start_sec = seg.start_sec
                nxt_s.start_beat = seg.start_beat
                nxt_s.detected_candidates = _candidates_from_beat_scores(
                    result.beat_top_scores,
                    nxt_s.start_beat,
                    nxt_s.end_beat,
                    nxt_s.detected_candidates,
                )
                nxt_s.base_detected_candidates = list(nxt_s.detected_candidates)
                del segments[idx]
                continue
        idx += 1

    # 2. 分割見直し: 1小節以上の区間で前半と後半の音響トップ候補が明確に異なる場合は分割する
    if result.beat_top_scores:
        idx = 0
        while idx < len(segments):
            seg = segments[idx]
            span = seg.end_beat - seg.start_beat
            if span >= bpb:
                mid_beat = seg.start_beat + (bpb if span >= bpb * 2 else span // 2)
                if seg.start_beat < mid_beat < seg.end_beat:
                    l_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, seg.start_beat, mid_beat, seg.detected_candidates
                    )
                    r_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, mid_beat, seg.end_beat, seg.detected_candidates
                    )
                    if l_cands and r_cands:
                        c1, c2 = l_cands[0].chord, r_cands[0].chord
                        r_map = {c.chord: c.score for c in r_cands}
                        l_map = {c.chord: c.score for c in l_cands}
                        if (
                            c1 != c2
                            and _in_key(c1)
                            and _in_key(c2)
                            and (l_cands[0].score - l_map.get(c2, 0.0) >= 0.12)
                            and (r_cands[0].score - r_map.get(c1, 0.0) >= 0.12)
                        ):
                            mid_sec = beat_to_sec(result.beat_times, mid_beat, result.duration_sec)
                            left_seg = ChordSegment(
                                start_sec=seg.start_sec,
                                end_sec=mid_sec,
                                start_beat=seg.start_beat,
                                end_beat=mid_beat,
                                chord=c1,
                                confidence=l_cands[0].score,
                                detected_candidates=l_cands,
                            )
                            right_seg = ChordSegment(
                                start_sec=mid_sec,
                                end_sec=seg.end_sec,
                                start_beat=mid_beat,
                                end_beat=seg.end_beat,
                                chord=c2,
                                confidence=r_cands[0].score,
                                detected_candidates=r_cands,
                            )
                            segments[idx : idx + 1] = [left_seg, right_seg]
                            idx += 2
                            continue
            idx += 1

    # 3. 文脈多数決: 同じ (前コード, 次コード) に挟まれた区間の多数派コードへ揃える
    ctx_counts: dict[tuple[str, str], dict[str, int]] = {}
    for i in range(1, len(segments) - 1):
        key = (segments[i - 1].chord, segments[i + 1].chord)
        ctx_counts.setdefault(key, {})
        ctx_counts[key][segments[i].chord] = ctx_counts[key].get(segments[i].chord, 0) + 1

    for i in range(1, len(segments) - 1):
        key = (segments[i - 1].chord, segments[i + 1].chord)
        cmap = ctx_counts.get(key, {})
        tot = sum(cmap.values())
        if tot >= 3:
            maj_chord, maj_cnt = max(cmap.items(), key=lambda x: x[1])
            if maj_chord != segments[i].chord and maj_cnt > tot / 2.0:
                audio_map = {c.chord: c.score for c in segments[i].detected_candidates}
                if audio_map.get(maj_chord, 0.0) >= 0.84:
                    segments[i].chord = maj_chord
                    segments[i].original_chord = maj_chord
                    segments[i].pre_predict_chord = maj_chord

    # 4. 見直し推奨区間の一般的なコード進行による自動修正
    compute_chord_suspect_scores(result)
    for i, seg in enumerate(segments):
        if seg.suspect_level == 0:
            continue
        prev_r = parse_chord_full(segments[i - 1].chord)[0] if i > 0 else None
        next_r = parse_chord_full(segments[i + 1].chord)[0] if i + 1 < len(segments) else None
        best_alt = seg.chord
        best_val = -1.0
        for cand in seg.detected_candidates[:5]:
            if cand.score < 0.85:
                continue
            val = float(cand.score)
            if _in_key(cand.chord):
                val += 0.14
            cr = parse_chord_full(cand.chord)[0]
            if prev_r is not None and (cr - prev_r) % 12 == 5:
                val += 0.08
            if next_r is not None and (next_r - cr) % 12 == 5:
                val += 0.10
            if val > best_val:
                best_val = val
                best_alt = cand.chord
        if best_alt != seg.chord:
            seg.chord = best_alt
            seg.original_chord = best_alt
            seg.pre_predict_chord = best_alt

    # 5. 最終結合: 修正後に同一コードが小節境界内で連続していれば統合する
    idx = 0
    while idx + 1 < len(segments):
        s1 = segments[idx]
        s2 = segments[idx + 1]
        if (
            s1.chord == s2.chord
            and (s1.end_beat - s1.start_beat) + (s2.end_beat - s2.start_beat) <= bpb
        ):
            s1.end_sec = s2.end_sec
            s1.end_beat = s2.end_beat
            s1.detected_candidates = _candidates_from_beat_scores(
                result.beat_top_scores, s1.start_beat, s1.end_beat, s1.detected_candidates
            )
            s1.base_detected_candidates = list(s1.detected_candidates)
            del segments[idx + 1]
            continue
        idx += 1


EDITOR_ROOTS: list[str] = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]
EDITOR_TYPES: list[str] = ["maj", "min", "dim", "sus4", "sus2", "aug"]
EDITOR_TENSIONS: list[str] = ["7", "j7", "b9", "9", "#9", "11", "b5/#11", "#5/b13", "6/13"]


def _pc_to_editor_name(pc: int) -> str:
    return EDITOR_ROOTS[int(pc) % 12]


def _transpose_chord_name(chord_name: str, semitones: int) -> str:
    """コード名（オンベース含む）を指定半音数だけ移調したコード名を返す。"""
    clean = str(chord_name).strip()
    if not clean:
        return ""
    shift = int(semitones) % 12
    if shift == 0:
        return clean
    root_pc, suffix, bass_pc = parse_chord_full(clean)
    new_root = _pc_to_editor_name(root_pc + shift)
    base_chord = f"{new_root}{suffix}"
    if bass_pc is not None and (bass_pc % 12) != (root_pc % 12):
        new_bass = _pc_to_editor_name(bass_pc + shift)
        return f"{base_chord}/{new_bass}"
    return base_chord


def _canon_chord_key(chord_name: str, *, include_bass: bool = True) -> tuple[int, str, int | None]:
    """異名同音（D#m vs Ebm 等）を吸収した比較用の正規化キーを返す。"""
    root_pc, suffix, bass_pc = parse_chord_full(chord_name)
    norm_bass = (bass_pc % 12) if (include_bass and bass_pc is not None) else None
    return (root_pc % 12, suffix, norm_bass)


def _canon_transposed_match(
    ref_chord: str,
    cur_chord: str,
    semitones: int,
    *,
    include_bass: bool = True,
) -> bool:
    """参照コードを semitones 移調した和音が cur_chord と等価か判定する。"""
    shifted = _transpose_chord_name(ref_chord, semitones)
    return _canon_chord_key(shifted, include_bass=include_bass) == _canon_chord_key(
        cur_chord, include_bass=include_bass
    )


def build_chord_name_from_parts(
    root: str,
    chord_type: str,
    tensions: list[str],
    bass: str = "",
) -> str:
    """Cubase Chord Editor の 4 列選択状態から自然なコード名文字列を構築する。"""
    r = root.strip() or "C"
    t = chord_type.strip() or "maj"
    tens = list(tensions)

    has_7 = "7" in tens
    has_j7 = "j7" in tens
    has_6 = "6/13" in tens
    has_b5 = "b5/#11" in tens

    base_suffix = ""
    if t == "maj":
        if has_j7:
            base_suffix = "maj7"
        elif has_7:
            base_suffix = "7"
        elif has_6 and "9" not in tens and "b9" not in tens and "#9" not in tens:
            base_suffix = "6"
    elif t == "min":
        if has_j7:
            base_suffix = "mmaj7"
        elif has_7 and has_b5:
            base_suffix = "m7b5"
        elif has_7:
            base_suffix = "m7"
        elif has_6:
            base_suffix = "m6"
        else:
            base_suffix = "m"
    elif t == "dim":
        base_suffix = "dim7" if has_7 else "dim"
    elif t == "aug":
        if has_j7:
            base_suffix = "augmaj7"
        elif has_7:
            base_suffix = "aug7"
        else:
            base_suffix = "aug"
    elif t in {"sus4", "sus2"}:
        base_suffix = f"7{t}" if has_7 else t

    ext_parts: list[str] = []
    if "9" in tens:
        if not has_7 and not has_j7 and t in {"maj", "min"}:
            ext_parts.append("add9")
        else:
            ext_parts.append("9")
    if "b9" in tens:
        ext_parts.append("b9")
    if "#9" in tens:
        ext_parts.append("#9")
    if "11" in tens:
        ext_parts.append("11")
    if has_b5 and not (t == "min" and has_7):
        ext_parts.append("b5" if not (has_7 or has_j7) else "#11")
    if "#5/b13" in tens:
        ext_parts.append("#5" if not (has_7 or has_j7) else "b13")
    if has_6 and (has_7 or has_j7 or "9" in tens or "b9" in tens or "#9" in tens):
        ext_parts.append("13")

    name = f"{r}{base_suffix}{''.join(ext_parts)}"
    clean_bass = bass.strip()
    if clean_bass and parse_chord_full(clean_bass)[0] != parse_chord_full(r)[0]:
        name = f"{name}/{clean_bass}"
    return name


def parse_chord_to_editor_parts(chord_name: str) -> dict[str, Any]:
    """既存コード名を Cubase Chord Editor 用の選択状態辞書へ分解する。"""
    root_pc, suffix, bass_pc = parse_chord_full(chord_name)
    root_idx = root_pc % 12
    bass_idx = (bass_pc % 12) if bass_pc is not None else root_idx

    s = suffix.strip()
    type_idx = 0  # maj
    if "dim" in s:
        type_idx = 2
    elif "sus4" in s:
        type_idx = 3
    elif "sus2" in s:
        type_idx = 4
    elif "aug" in s:
        type_idx = 5
    elif s.startswith("m") and not s.startswith("maj"):
        type_idx = 1

    tens: list[str] = []
    if "maj7" in s or "M7" in s:
        tens.append("j7")
    elif "7" in s:
        tens.append("7")
    if "b9" in s:
        tens.append("b9")
    elif "#9" in s:
        tens.append("#9")
    elif "9" in s:
        tens.append("9")
    if "#11" in s or "b5" in s:
        tens.append("b5/#11")
    elif "11" in s:
        tens.append("11")
    if "b13" in s or "#5" in s:
        tens.append("#5/b13")
    if "13" in s or ("6" in s and "13" not in s):
        tens.append("6/13")

    return {
        "rootIndex": root_idx,
        "typeIndex": type_idx,
        "tensions": tens,
        "bassIndex": bass_idx,
    }


def chord_preview_midi_notes(chord_name: str) -> list[int]:
    """鍵盤ビジュアル用に、コード構成音の MIDI ノート番号（C3=48 〜 B4=71 中心）を返す。"""
    root_pc, suffix, bass_pc = parse_chord_full(chord_name)
    s = suffix.strip()
    intervals = [0, 4, 7]
    if "dim7" in s:
        intervals = [0, 3, 6, 9]
    elif "dim" in s:
        intervals = [0, 3, 6]
    elif "aug" in s:
        intervals = [0, 4, 8]
    elif "sus4" in s:
        intervals = [0, 5, 7]
    elif "sus2" in s:
        intervals = [0, 2, 7]
    elif s.startswith("m") and not s.startswith("maj"):
        intervals = [0, 3, 7]

    if "maj7" in s or "M7" in s:
        intervals.append(11)
    elif "7" in s:
        intervals.append(10)
    if "b5" in s and 7 in intervals:
        intervals[intervals.index(7)] = 6
    if "#5" in s and 7 in intervals:
        intervals[intervals.index(7)] = 8
    if "6" in s and 9 not in intervals:
        intervals.append(9)
    if "b9" in s:
        intervals.append(13)
    elif "#9" in s:
        intervals.append(15)
    elif "9" in s:
        intervals.append(14)
    if "#11" in s:
        intervals.append(18)
    elif "11" in s:
        intervals.append(17)
    if "b13" in s:
        intervals.append(20)
    elif "13" in s:
        intervals.append(21)

    notes: list[int] = []
    if bass_pc is not None and (bass_pc % 12) != (root_pc % 12):
        notes.append(48 + (bass_pc % 12))
    base_root = 48 + (root_pc % 12)
    for iv in intervals:
        n = base_root + iv
        while n > 71:
            n -= 12
        if n not in notes:
            notes.append(n)
    return sorted(notes)


def recommend_next_chords_from_context(
    result: ChordAnalysisResult,
    seg_index: int,
    *,
    max_items: int = 16,
) -> list[ChordCandidate]:
    """前方の確定コード進行・キー・既出パターン・音響スコアから次のコード候補を理論根拠付きで推測する。"""
    segments = result.segments
    if not (0 <= seg_index < len(segments)):
        return []

    seg = segments[seg_index]
    _, key_pc, key_mode = result.key_at_beat(seg.start_beat)
    audio_map = {c.chord: float(c.score) for c in seg.detected_candidates}

    prev1 = segments[seg_index - 1].chord if seg_index >= 1 else None
    prev2 = segments[seg_index - 2].chord if seg_index >= 2 else None
    next1 = segments[seg_index + 1].chord if seg_index + 1 < len(segments) else None

    suggestions: dict[str, tuple[float, str]] = {}

    def _add(chord: str, score: float, reason: str) -> None:
        blended = min(1.0, score * 0.78 + audio_map.get(chord, 0.35) * 0.22)
        cur = suggestions.get(chord)
        if cur is None or blended > cur[0]:
            suggestions[chord] = (round(blended, 3), reason)

    # 1. ダイアトニック基礎進行（現在の調）
    if key_mode == "major":
        diatonic = [
            (0, "maj7", "I (トニック)"),
            (0, "", "I (トニック)"),
            (2, "m7", "ii (サブドミナント代理)"),
            (4, "m7", "iii (トニック代理)"),
            (5, "maj7", "IV (サブドミナント)"),
            (5, "", "IV (サブドミナント)"),
            (7, "7", "V7 (ドミナント)"),
            (7, "sus4", "Vsus4 (解決前)"),
            (9, "m7", "vi (トニック代理)"),
            (11, "m7b5", "vii° (導音)"),
        ]
    else:
        diatonic = [
            (0, "m7", "i (トニック)"),
            (2, "m7b5", "ii° (サブドミナント)"),
            (3, "maj7", "bIII (平行長調)"),
            (5, "m7", "iv (サブドミナント)"),
            (7, "7", "V7 (和声短音階ドミナント)"),
            (7, "m7", "v (自然的短音階)"),
            (8, "maj7", "bVI (代理)"),
            (10, "7", "bVII7 (バックドア)"),
        ]

    for off, suf, role in diatonic:
        cname = f"{_pc_to_editor_name(key_pc + off)}{suf}"
        _add(cname, 0.72, role)

    # 2. 前方コードからの機能遷移・ドミナント解決・II-V・ベース順次進行
    if prev1:
        p1_root, p1_suf, p1_bass = parse_chord_full(prev1)
        p1_eff_bass = p1_bass if p1_bass is not None else p1_root
        deg = (p1_root - key_pc) % 12

        # 強進行 (4度上 / 5度下解決)
        res_pc = (p1_root + 5) % 12
        res_deg = (res_pc - key_pc) % 12
        if "7" in p1_suf or "sus4" in p1_suf:
            is_minor_target = (key_mode == "major" and res_deg in {2, 4, 9}) or (
                key_mode == "minor" and res_deg in {0, 5}
            )
            _add(
                f"{_pc_to_editor_name(res_pc)}{'m7' if is_minor_target else ''}",
                0.95,
                f"{prev1} からのドミナント解決",
            )
            _add(
                f"{_pc_to_editor_name(res_pc)}{'m' if is_minor_target else 'maj7'}",
                0.90,
                f"{prev1} からのトニック着地",
            )
            # 偽終止 (V -> vi / bVI)
            decep_pc = (res_pc + 9) % 12
            _add(f"{_pc_to_editor_name(decep_pc)}m7", 0.84, "偽終止 (V→vi)")
        elif "m" in p1_suf and not p1_suf.startswith("maj"):
            # II -> V7 への進行
            _add(f"{_pc_to_editor_name(res_pc)}7", 0.92, f"II-V 進行 ({prev1}→V7)")
            _add(f"{_pc_to_editor_name(res_pc)}7sus4", 0.87, f"II-Vsus4 ({prev1}→Vsus4)")
        else:
            # I / IV 等からの定番進行
            if deg == 0:
                _add(f"{_pc_to_editor_name(key_pc + 5)}", 0.88, "定番 T→SD (I→IV)")
                _add(f"{_pc_to_editor_name(key_pc + 7)}", 0.86, "定番 T→D (I→V)")
                _add(f"{_pc_to_editor_name(key_pc + 9)}m7", 0.85, "カノン進行 (I→vi)")
            elif deg == 5:
                _add(f"{_pc_to_editor_name(key_pc + 7)}7", 0.91, "SD→D (IV→V7)")
                _add(f"{_pc_to_editor_name(key_pc + 5)}m", 0.83, "サブドミナントマイナー (IV→IVm)")
            elif deg == 9:
                _add(f"{_pc_to_editor_name(key_pc + 2)}m7", 0.89, "循環進行 (vi→ii)")
                _add(f"{_pc_to_editor_name(key_pc + 5)}", 0.88, "王道/小室進行 (vi→IV)")

        # トライトーン代理（裏コード bII7）
        if deg in {2, 5}:
            _add(f"{_pc_to_editor_name(key_pc + 1)}7", 0.81, "裏コード (bII7 代理ドミナント)")

        # ベース半音・全音下降オンコード（ベースライン滑らか接続）
        down1 = _pc_to_editor_name(p1_eff_bass - 1)
        down2 = _pc_to_editor_name(p1_eff_bass - 2)
        for root_cand, desc in [
            (key_pc + 7, f"ベース順次下降 (/{down1})"),
            (key_pc + 4, f"ベース順次下降 (/{down1})"),
            (key_pc + 5, f"ベース順次下降 (/{down2})"),
        ]:
            rc = _pc_to_editor_name(root_cand)
            if rc != down1:
                _add(f"{rc}/{down1}", 0.80, desc)

    # 3. 2つ前からの II-V-I 補完
    if prev2 and prev1:
        r2, s2, _ = parse_chord_full(prev2)
        r1, s1, _ = parse_chord_full(prev1)
        if "m" in s2 and (r1 - r2) % 12 == 5 and "7" in s1:
            t_pc = (r1 + 5) % 12
            _add(f"{_pc_to_editor_name(t_pc)}maj7", 0.97, f"II-V-I 解決 ({prev2}→{prev1})")

    # 4. 次の確定区間（右側）へつながるセカンダリードミナント
    if next1:
        nr, _, _ = parse_chord_full(next1)
        sec_dom = _pc_to_editor_name((nr + 7) % 12)
        _add(f"{sec_dom}7", 0.85, f"次区間 {next1} へのセカンダリードミナント")

    # 5. 同じ曲の左側に出現した実コード進行パターン（転調前後の移調換算対応）
    if prev1:
        _, prev1_kpc, _ = result.key_at_beat(segments[seg_index - 1].start_beat)
        _, prev2_kpc, _ = (
            result.key_at_beat(segments[seg_index - 2].start_beat)
            if prev2 and seg_index >= 2
            else ("", 0, "major")
        )
        direct_freq: dict[str, int] = {}
        transposed_stats: dict[str, tuple[float, int, str]] = {}
        for i in range(1, seg_index):
            if segments[i].predicted_by_edit:
                continue
            ref_prev = segments[i - 1]
            ref_cur = segments[i]
            _, ref_prev_kpc, _ = result.key_at_beat(ref_prev.start_beat)
            ref_kname, ref_cur_kpc, _ = result.key_at_beat(ref_cur.start_beat)
            shift_cur = (key_pc - ref_cur_kpc) % 12
            shift_prev = (prev1_kpc - ref_prev_kpc) % 12

            if (
                shift_cur == 0
                and shift_prev == 0
                and _canon_transposed_match(ref_prev.chord, prev1, 0)
            ):
                nxt_c = ref_cur.chord
                direct_freq[nxt_c] = direct_freq.get(nxt_c, 0) + 1
                continue

            exact_prev = _canon_transposed_match(
                ref_prev.chord, prev1, shift_prev, include_bass=True
            )
            triad_prev = (
                False
                if exact_prev
                else _canon_transposed_match(ref_prev.chord, prev1, shift_prev, include_bass=False)
            )
            if not (exact_prev or triad_prev):
                continue

            shifted_nxt = _transpose_chord_name(ref_cur.chord, shift_cur)
            if not shifted_nxt:
                continue

            prev2_matched = False
            if prev2 and i >= 2:
                _, ref_prev2_kpc, _ = result.key_at_beat(segments[i - 2].start_beat)
                shift_prev2 = (prev2_kpc - ref_prev2_kpc) % 12
                prev2_matched = _canon_transposed_match(
                    segments[i - 2].chord, prev2, shift_prev2, include_bass=False
                )

            w = (1.5 if prev2_matched else 1.0) if exact_prev else 0.7
            prev_w, prev_cnt, sample_note = transposed_stats.get(
                shifted_nxt, (0.0, 0, f"{ref_prev.chord}→{ref_cur.chord}")
            )
            transposed_stats[shifted_nxt] = (
                prev_w + w,
                prev_cnt + 1,
                f"{ref_prev.chord}→{ref_cur.chord} / 元:{ref_kname} +{shift_cur}半音",
            )

        for cname, cnt in sorted(direct_freq.items(), key=lambda x: x[1], reverse=True)[:4]:
            _add(
                cname,
                min(0.96, 0.84 + 0.04 * cnt),
                f"曲内既出パターン ({prev1}→{cname} ×{cnt})",
            )
        for cname, (w, cnt, note) in sorted(
            transposed_stats.items(), key=lambda x: x[1][0], reverse=True
        )[:6]:
            _add(
                cname,
                min(0.96, 0.83 + 0.03 * w),
                f"転調換算・既出進行 ({note} ×{cnt})",
            )

    ranked = sorted(suggestions.items(), key=lambda kv: kv[1][0], reverse=True)[:max_items]
    return [
        ChordCandidate(chord=cname, score=sc, category="assistant", reason=rsn)
        for cname, (sc, rsn) in ranked
    ]


def _parse_key_label(label: str) -> tuple[str, int, str]:
    """'Key: C# major' や 'Am' 等のキー表記から (key_name, root_pc, mode) を復元する。"""
    text = label.strip()
    if text.lower().startswith("key:"):
        text = text[4:].strip()
    if not text:
        return "C major", 0, "major"

    lower = text.lower()
    mode = (
        "minor"
        if ("minor" in lower or (lower.endswith("m") and not lower.endswith("dim")))
        else "major"
    )
    token = text.split()[0]
    if token.lower().endswith("m") and len(token) > 1 and not token.lower().endswith("dim"):
        token = token[:-1]
    root_pc = NOTE_TO_PC.get(token, 0)
    canon_name = f"{NOTE_NAMES_SHARP[root_pc]} {mode}"
    return canon_name, root_pc, mode


def restore_chords_from_soundcraft(
    client: SoundCraftClient,
    *,
    audio_path: str = "",
    tempo_events: list[tuple[float, float]] | None = None,
    beats_per_bar: int = 4,
    ruler: int = 2,
    key_ruler: int = 3,
) -> ChordAnalysisResult:
    """SoundCraft の Markers 2 (コード) / Markers 3 (キー) からコード編集状態を復元する。"""
    client.ensure_connected()
    session = client.session_inspect("full")
    sample_rate = max(1, int(session.get("sample_rate", 48000)))

    # 拍子とテンポイベントの取得
    meter_list = session.get("meter", [])
    if meter_list and isinstance(meter_list[0], dict):
        beats_per_bar = max(
            1, int(meter_list[0].get("numerator") or meter_list[0].get("num") or beats_per_bar)
        )

    if not tempo_events:
        raw_tempo = session.get("tempo", [])
        parsed_tempo: list[tuple[float, float]] = []
        for te in raw_tempo:
            if isinstance(te, dict):
                at_s = float(te.get("at", 0)) / float(sample_rate)
                bpm_v = float(te.get("bpm", 120.0))
                parsed_tempo.append((at_s, bpm_v))
        tempo_events = sorted(parsed_tempo, key=lambda x: x[0]) if parsed_tempo else [(0.0, 120.0)]

    first_bpm = float(tempo_events[0][1]) if tempo_events else 120.0

    # マーカー抽出 (Markers 2: コード, Markers 3: キー)
    all_markers = [m for m in session.get("markers", []) if isinstance(m, dict)]
    chord_markers = sorted(
        (m for m in all_markers if int(m.get("ruler", 1)) == int(ruler)),
        key=lambda m: float(m.get("at", 0)),
    )
    if not chord_markers:
        raise ValueError(f"SoundCraft の Markers {ruler} に復元できるコードマーカーがありません。")

    key_markers = sorted(
        (m for m in all_markers if int(m.get("ruler", 1)) == int(key_ruler)),
        key=lambda m: float(m.get("at", 0)),
    )

    # 音声波形・長さの取得
    duration_sec = 0.0
    waveform_peaks: list[float] = []
    if audio_path and Path(audio_path).is_file():
        with contextlib.suppress(Exception):
            y, sr = librosa.load(audio_path, sr=22050, mono=True)
            duration_sec = float(len(y) / max(1, sr))
            waveform_peaks = _extract_waveform_peaks(y)

    last_marker_sec = float(chord_markers[-1].get("at", 0)) / float(sample_rate)
    if duration_sec <= last_marker_sec:
        duration_sec = last_marker_sec + max(1.0, (60.0 / max(20.0, first_bpm)) * beats_per_bar)

    # テンポイベントから beat_times 列を構築
    beat_times: list[float] = []
    cur_t = 0.0
    t_idx = 0
    while cur_t <= duration_sec + 1e-4:
        beat_times.append(round(cur_t, 4))
        while t_idx + 1 < len(tempo_events) and tempo_events[t_idx + 1][0] <= cur_t + 1e-4:
            t_idx += 1
        cur_bpm = max(20.0, float(tempo_events[t_idx][1]))
        cur_t += 60.0 / cur_bpm

    # キー区間の復元
    key_segments: list[KeySegment] = []
    if key_markers:
        for ki, km in enumerate(key_markers):
            ks_sec = max(0.0, float(km.get("at", 0)) / float(sample_rate))
            ke_sec = (
                float(key_markers[ki + 1].get("at", 0)) / float(sample_rate)
                if ki + 1 < len(key_markers)
                else duration_sec
            )
            k_name, k_pc, k_mode = _parse_key_label(str(km.get("name", "C major")))
            key_segments.append(
                KeySegment(
                    start_sec=ks_sec,
                    end_sec=max(ks_sec + 0.1, ke_sec),
                    start_beat=int(round(sec_to_beat(beat_times, ks_sec))),
                    end_beat=int(round(sec_to_beat(beat_times, max(ks_sec + 0.1, ke_sec)))),
                    key_name=k_name,
                    key_root_pc=k_pc,
                    key_mode=k_mode,
                )
            )
    else:
        key_segments.append(
            KeySegment(
                start_sec=0.0,
                end_sec=duration_sec,
                start_beat=0,
                end_beat=max(1, len(beat_times) - 1),
                key_name="C major",
                key_root_pc=0,
                key_mode="major",
            )
        )

    main_k = key_segments[0]

    # コード区間の復元
    segments: list[ChordSegment] = []
    for ci, cm in enumerate(chord_markers):
        cs_sec = max(0.0, float(cm.get("at", 0)) / float(sample_rate))
        ce_sec = (
            float(chord_markers[ci + 1].get("at", 0)) / float(sample_rate)
            if ci + 1 < len(chord_markers)
            else duration_sec
        )
        if ce_sec <= cs_sec:
            ce_sec = cs_sec + 0.25
        cs_beat = round(sec_to_beat(beat_times, cs_sec) * 12.0) / 12.0
        ce_beat = round(sec_to_beat(beat_times, ce_sec) * 12.0) / 12.0
        if ce_beat <= cs_beat:
            ce_beat = cs_beat + 0.25
        cname = str(cm.get("name", "")).strip() or "C"
        segments.append(
            ChordSegment(
                start_sec=cs_sec,
                end_sec=ce_sec,
                start_beat=cs_beat,
                end_beat=ce_beat,
                chord=cname,
                confidence=1.0,
                original_chord=cname,
                predicted_by_edit=False,
            )
        )

    res = ChordAnalysisResult(
        audio_path=audio_path,
        duration_sec=duration_sec,
        key_name=main_k.key_name,
        key_root_pc=main_k.key_root_pc,
        key_mode=main_k.key_mode,
        bpm=first_bpm,
        beats_per_bar=beats_per_bar,
        beat_times=beat_times,
        waveform_peaks=waveform_peaks,
        segments=segments,
        edited_until_index=-1,
        key_segments=key_segments,
    )
    refresh_all_candidates_with_context(res)
    compute_chord_suspect_scores(res)
    return res


def _format_segment_bar_label(start_beat: float, beats_per_bar: int) -> str:
    bpb = max(1, int(beats_per_bar))
    bar_num = int(start_beat // bpb) + 1
    beat_in_bar = (start_beat % bpb) + 1.0
    if abs(beat_in_bar - round(beat_in_bar)) < 0.05:
        return f"{bar_num}.{int(round(beat_in_bar))}"
    return f"{bar_num}.{beat_in_bar:.2f}"


def _aggregate_beat_score_vector(
    beat_top_scores: list[dict[str, float]],
    start_beat: float,
    end_beat: float,
) -> dict[str, float]:
    """拍範囲 [start_beat, end_beat) のコードスコア分布を重み付き集計する。"""
    if not beat_top_scores or end_beat <= start_beat:
        return {}
    n_beats = len(beat_top_scores)
    lo = max(0, int(math.floor(start_beat)))
    hi = min(n_beats, int(math.ceil(end_beat)))
    if hi <= lo:
        return {}
    acc: dict[str, float] = {}
    weight_sum = 0.0
    for b in range(lo, hi):
        overlap = min(end_beat, float(b + 1)) - max(start_beat, float(b))
        if overlap <= 1e-6:
            continue
        weight_sum += overlap
        for cname, sc in beat_top_scores[b].items():
            acc[cname] = acc.get(cname, 0.0) + float(sc) * overlap
    if weight_sum <= 1e-6:
        return {}
    return {k: v / weight_sum for k, v in acc.items()}


def _cosine_dict_similarity(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na <= 1e-9 or nb <= 1e-9:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def find_similar_confirmed_chords(
    result: ChordAnalysisResult,
    seg_index: int,
    *,
    max_results: int = 6,
) -> list[SimilarConfirmedProposal]:
    """選択区間と音響特徴・長さが類似する既出確定済み区間からコード＆長さ提案を抽出する。"""
    segments = result.segments
    if not segments or not (0 <= seg_index < len(segments)):
        return []
    bound = result.edited_until_index
    if bound < 0:
        return []

    cur = segments[seg_index]
    cur_dur = max(0.25, float(cur.end_beat - cur.start_beat))
    bpb = max(1, int(result.beats_per_bar))
    total_beats = max(float(s.end_beat) for s in segments)
    _, cur_kpc, _ = result.key_at_beat(cur.start_beat)
    cur_cand_map = {c.chord: float(c.score) for c in cur.detected_candidates}
    cur_canon_scores: dict[tuple[int, str, int | None], float] = {}
    for cname, sc in cur_cand_map.items():
        ck = _canon_chord_key(cname, include_bass=True)
        cur_canon_scores[ck] = max(cur_canon_scores.get(ck, 0.0), sc)

    best_by_key: dict[tuple[str, int], SimilarConfirmedProposal] = {}

    for i in range(min(bound + 1, len(segments))):
        if i == seg_index:
            continue
        ref = segments[i]
        if ref.predicted_by_edit:
            continue
        ref_dur = max(0.25, float(ref.end_beat - ref.start_beat))
        _, ref_kpc, _ = result.key_at_beat(ref.start_beat)
        shift = (cur_kpc - ref_kpc) % 12
        prop_chord = ref.chord if shift == 0 else _transpose_chord_name(ref.chord, shift)
        if not prop_chord:
            continue

        # 1. 長さの類似度（同程度長、または現在区間から切り出し可能な場合＋小節内拍位置一致）
        direct_len_sim = max(0.0, 1.0 - abs(cur_dur - ref_dur) / max(cur_dur, ref_dur, 0.5))
        len_sim = direct_len_sim
        if cur_dur > ref_dur + 0.1 and direct_len_sim < 0.72:
            len_sim = 0.72
        if abs((cur.start_beat % bpb) - (ref.start_beat % bpb)) < 0.15:
            len_sim = min(1.0, len_sim + 0.12)

        # 2. 音響特徴の類似度（転調時は参照側スコア分布を移調して照合）
        audio_sim = 0.0
        prop_cand_score = max(
            cur_cand_map.get(prop_chord, 0.0),
            cur_canon_scores.get(_canon_chord_key(prop_chord, include_bass=True), 0.0),
        )
        if result.beat_top_scores:
            vec_ref = _aggregate_beat_score_vector(
                result.beat_top_scores, ref.start_beat, ref.end_beat
            )
            if shift != 0 and vec_ref:
                transposed_vec: dict[str, float] = {}
                for k_name, v_sc in vec_ref.items():
                    tk = _transpose_chord_name(k_name, shift)
                    if tk:
                        transposed_vec[tk] = max(transposed_vec.get(tk, 0.0), v_sc)
                vec_ref = transposed_vec
            win_end = min(total_beats, cur.start_beat + ref_dur)
            vec_cur = _aggregate_beat_score_vector(result.beat_top_scores, cur.start_beat, win_end)
            audio_sim = _cosine_dict_similarity(vec_ref, vec_cur)
        if audio_sim <= 0.0:
            if prop_cand_score > 0.0:
                audio_sim = prop_cand_score
            elif cur.original_chord and _canon_transposed_match(
                ref.original_chord, cur.original_chord, shift
            ):
                audio_sim = 0.85

        if prop_cand_score > 0.0:
            audio_sim = min(1.0, 0.75 * audio_sim + 0.25 * prop_cand_score)

        # 3. 前方コード進行文脈の一致（転調差を加味して判定）
        ctx_sim = 0.0
        if i >= 1 and seg_index >= 1:
            _, ref_prev_kpc, _ = result.key_at_beat(segments[i - 1].start_beat)
            _, cur_prev_kpc, _ = result.key_at_beat(segments[seg_index - 1].start_beat)
            prev_shift = (cur_prev_kpc - ref_prev_kpc) % 12
            if _canon_transposed_match(
                segments[i - 1].chord, segments[seg_index - 1].chord, prev_shift
            ):
                ctx_sim = 0.75
                if i >= 2 and seg_index >= 2:
                    _, ref_prev2_kpc, _ = result.key_at_beat(segments[i - 2].start_beat)
                    _, cur_prev2_kpc, _ = result.key_at_beat(segments[seg_index - 2].start_beat)
                    prev2_shift = (cur_prev2_kpc - ref_prev2_kpc) % 12
                    if _canon_transposed_match(
                        segments[i - 2].chord, segments[seg_index - 2].chord, prev2_shift
                    ):
                        ctx_sim = 1.0

        total_score = min(1.0, 0.45 * audio_sim + 0.35 * len_sim + 0.20 * ctx_sim)
        if total_score < 0.35:
            continue

        bar_lbl = _format_segment_bar_label(ref.start_beat, bpb)
        reasons = [f"小節 {bar_lbl}", f"{ref_dur:.2f}拍"]
        if shift != 0:
            reasons.append(f"転調換算({ref.chord} +{shift}半音)")
        if ctx_sim >= 0.75:
            reasons.append("前進行一致")
        elif abs(cur_dur - ref_dur) <= 0.15:
            reasons.append("同長")
        if audio_sim >= 0.75:
            reasons.append("音響類似")

        prop = SimilarConfirmedProposal(
            chord=prop_chord,
            duration_beats=round(ref_dur, 4),
            ref_segment_index=i,
            ref_bar_label=bar_lbl,
            score=round(total_score, 3),
            reason=" / ".join(reasons),
        )
        dedup_key = (prop_chord, round(ref_dur * 100))
        prev = best_by_key.get(dedup_key)
        if prev is None or prop.score > prev.score:
            best_by_key[dedup_key] = prop

    proposals = sorted(best_by_key.values(), key=lambda p: p.score, reverse=True)
    return proposals[:max_results]


def apply_confirmed_chord_and_length(
    result: ChordAnalysisResult,
    seg_index: int,
    chord_name: str,
    target_duration_beats: float,
    *,
    auto_predict_ahead: bool = True,
) -> dict[str, Any]:
    """既出確定コードと長さを同時に選択区間へ反映し、必要に応じ分割または後続境界を調整する。"""
    segments = result.segments
    if not segments or not (0 <= seg_index < len(segments)):
        raise IndexError("指定されたコード区間インデックスが範囲外です。")

    clean = str(chord_name).strip()
    if not clean:
        raise ValueError("コード名が空です。")

    cur = segments[seg_index]
    cur.record_prediction_feedback(clean)
    total_beats = max(float(s.end_beat) for s in segments)
    dur_beats = max(0.25, float(target_duration_beats))
    target_end = min(total_beats, round(float(cur.start_beat) + dur_beats, 4))
    diff = target_end - float(cur.end_beat)

    action = "exact"
    absorbed = 0

    if diff < -0.05 and (target_end - float(cur.start_beat)) >= 0.2:
        # 参照長の方が短いため、余剰分を後ろの未確定区間として分割する
        mid_sec = beat_to_sec(result.beat_times, target_end, result.duration_sec)
        left_cands = _candidates_from_beat_scores(
            result.beat_top_scores, cur.start_beat, target_end, cur.detected_candidates
        )
        right_cands = _candidates_from_beat_scores(
            result.beat_top_scores, target_end, cur.end_beat, cur.detected_candidates
        )
        left = ChordSegment(
            start_sec=cur.start_sec,
            end_sec=mid_sec,
            start_beat=cur.start_beat,
            end_beat=target_end,
            chord=clean,
            confidence=1.0,
            original_chord=cur.original_chord,
            predicted_by_edit=False,
            was_split=True,
            rejected_predictions=list(cur.rejected_predictions),
            detected_candidates=left_cands,
        )
        right = ChordSegment(
            start_sec=mid_sec,
            end_sec=cur.end_sec,
            start_beat=target_end,
            end_beat=cur.end_beat,
            chord=right_cands[0].chord if right_cands else cur.chord,
            confidence=cur.confidence,
            original_chord=cur.original_chord,
            predicted_by_edit=False,
            was_split=True,
            detected_candidates=right_cands,
        )
        segments[seg_index : seg_index + 1] = [left, right]
        if seg_index <= result.edited_until_index:
            result.edited_until_index += 1
        action = "split"

    elif diff > 0.05 and seg_index + 1 < len(segments):
        # 参照長の方が長いため、target_end に達するまで後続区間を吸収・境界調整する
        new_end_sec = beat_to_sec(result.beat_times, target_end, result.duration_sec)
        j = seg_index + 1
        while j < len(segments) and float(segments[j].end_beat) <= target_end + 0.05:
            absorbed += 1
            j += 1
        if absorbed > 0:
            del segments[seg_index + 1 : seg_index + 1 + absorbed]
            if result.edited_until_index > seg_index:
                result.edited_until_index = max(seg_index, result.edited_until_index - absorbed)

        # target_end を跨いで残った後続区間があれば開始位置を target_end へ詰める
        if seg_index + 1 < len(segments):
            nxt = segments[seg_index + 1]
            if float(nxt.start_beat) < target_end - 1e-4:
                nxt.start_beat = target_end
                nxt.start_sec = new_end_sec
                nxt.was_split = True
                nxt.detected_candidates = _candidates_from_beat_scores(
                    result.beat_top_scores,
                    nxt.start_beat,
                    nxt.end_beat,
                    nxt.detected_candidates,
                )

        cur.chord = clean
        cur.end_beat = target_end
        cur.end_sec = new_end_sec
        cur.confidence = 1.0
        cur.mark_confirmed()
        cur.was_merged = absorbed > 0
        action = "extend"
    else:
        cur.chord = clean
        cur.confidence = 1.0
        cur.mark_confirmed()

    result.edited_until_index = max(result.edited_until_index, seg_index)
    predicted_count = 0
    if auto_predict_ahead:
        predicted_count = len(apply_edit_trend_ahead(result))
    refresh_all_candidates_with_context(result)
    compute_chord_suspect_scores(result)

    applied_len = round(
        float(segments[seg_index].end_beat) - float(segments[seg_index].start_beat), 4
    )
    return {
        "action": action,
        "absorbed": absorbed,
        "predicted_count": predicted_count,
        "applied_duration_beats": applied_len,
    }
