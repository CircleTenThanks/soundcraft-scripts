"""ビート同期クロマ解析＋ビタビ平滑化によるコード検出・候補ランキングモジュール。"""

from __future__ import annotations

import contextlib
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import librosa
import numpy as np

from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.logic import pick_distinct_color
from scripts.project_importer.tempo_analyzer import _extract_waveform_peaks
from scripts.project_importer.track_sync import _beats_to_sample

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
    """コード候補（名前・スコア・カテゴリ）。"""

    chord: str
    score: float
    category: str  # "detected" | "proximity" | "circle_of_fifths" | "cadence"


@dataclass
class ChordSegment:
    """タイムライン上の 1 つのコード区間。"""

    start_sec: float
    end_sec: float
    start_beat: int
    end_beat: int
    chord: str
    confidence: float
    original_chord: str = ""
    predicted_by_edit: bool = False
    was_split: bool = False
    was_merged: bool = False
    original_span_beats: int = 0
    merged_from_originals: list[str] = field(default_factory=list)
    suspect_level: int = 0  # 0: 正常, 1: やや注意, 2: 要確認
    suspect_reason: str = ""
    detected_candidates: list[ChordCandidate] = field(default_factory=list)
    base_detected_candidates: list[ChordCandidate] = field(default_factory=list)
    proximity_candidates: list[ChordCandidate] = field(default_factory=list)
    cof_candidates: list[ChordCandidate] = field(default_factory=list)
    cadence_candidates: list[ChordCandidate] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.original_chord:
            self.original_chord = self.chord
        if self.original_span_beats <= 0:
            self.original_span_beats = max(1, self.end_beat - self.start_beat)
        if not self.base_detected_candidates and self.detected_candidates:
            self.base_detected_candidates = list(self.detected_candidates)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "start_beat": self.start_beat,
            "end_beat": self.end_beat,
            "chord": self.chord,
            "original_chord": self.original_chord,
            "predicted_by_edit": self.predicted_by_edit,
            "confidence": round(self.confidence, 4),
            "detected_candidates": [asdict(c) for c in self.detected_candidates],
            "proximity_candidates": [asdict(c) for c in self.proximity_candidates],
            "cof_candidates": [asdict(c) for c in self.cof_candidates],
            "cadence_candidates": [asdict(c) for c in self.cadence_candidates],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChordSegment:
        def _cands(key: str) -> list[ChordCandidate]:
            return [ChordCandidate(**c) for c in data.get(key, [])]

        chord_val = str(data["chord"])
        return cls(
            start_sec=float(data["start_sec"]),
            end_sec=float(data["end_sec"]),
            start_beat=int(data.get("start_beat", 0)),
            end_beat=int(data.get("end_beat", 0)),
            chord=chord_val,
            original_chord=str(data.get("original_chord") or chord_val),
            predicted_by_edit=bool(data.get("predicted_by_edit", False)),
            confidence=float(data.get("confidence", 1.0)),
            detected_candidates=_cands("detected_candidates"),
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

    def key_at_beat(self, beat: int) -> tuple[str, int, str]:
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
            "segments": [s.to_dict() for s in self.segments],
        }
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return out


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


def analyze_audio_chords(
    audio_path: str | Path,
    *,
    tempo_events: list[tuple[int, float]] | None = None,
    session_sample_rate: int = 48000,
    beats_per_bar: int = 4,
    bars_per_segment: int = 1,
) -> ChordAnalysisResult:
    """音声ファイルからビート同期クロマ解析＋ビタビ平滑化でコード進行を検出する。"""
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
    )
    refine_detected_chords_initially(result)
    refresh_all_candidates_with_context(result)
    compute_chord_suspect_scores(result)
    return result


def _candidates_from_beat_scores(
    beat_top_scores: list[dict[str, float]],
    start_beat: int,
    end_beat: int,
    fallback: list[ChordCandidate],
) -> list[ChordCandidate]:
    """拍別スコア辞書から指定拍範囲の Detected 候補を再集計する。"""
    if not beat_top_scores or start_beat >= end_beat:
        return list(fallback)
    agg: dict[str, float] = {}
    count = 0
    for b in range(max(0, start_beat), min(len(beat_top_scores), end_beat)):
        for cname, sc in beat_top_scores[b].items():
            agg[cname] = agg.get(cname, 0.0) + float(sc)
        count += 1
    if count == 0 or not agg:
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


def apply_edit_trend_ahead(result: ChordAnalysisResult) -> list[int]:
    """編集済み境界 (edited_until_index) より左側は一切変更せず、右側のみ傾向を先読みして更新する。

    コードの置換・進行傾向に加え、境界左側の分割・結合パターンも学習して右側に反映する。

    Returns:
        先読みによってコードまたは境界が変更された右側区間インデックスのリスト。
    """
    segments = result.segments
    bound = result.edited_until_index
    if bound < 0 or bound >= len(segments) - 1:
        return []

    # 1. 編集済み領域 (0 .. bound) から置換・進行・分割・結合パターンを学習する
    rep_counts: dict[str, dict[str, int]] = {}
    bigram: dict[str, dict[str, int]] = {}
    trigram: dict[tuple[str, str], dict[str, int]] = {}
    vocab: dict[str, int] = {}
    merge_pairs: dict[tuple[str, str], str] = {}
    has_merge_history = False
    split_by_orig: dict[str, tuple[int, int, str, str]] = {}
    split_chord_pairs: set[tuple[str, str]] = set()

    for i in range(bound + 1):
        seg = segments[i]
        orig = seg.original_chord or seg.chord
        cur = seg.chord
        rep_counts.setdefault(orig, {})
        rep_counts[orig][cur] = rep_counts[orig].get(cur, 0) + 1
        vocab[cur] = vocab.get(cur, 0) + 1
        if i >= 1:
            p1 = segments[i - 1].chord
            bigram.setdefault(p1, {})
            bigram[p1][cur] = bigram[p1].get(cur, 0) + 1
        if i >= 2:
            key2 = (segments[i - 2].chord, segments[i - 1].chord)
            trigram.setdefault(key2, {})
            trigram[key2][cur] = trigram[key2].get(cur, 0) + 1

        if seg.was_merged:
            has_merge_history = True
            if len(seg.merged_from_originals) >= 2:
                pair = (seg.merged_from_originals[0], seg.merged_from_originals[1])
                merge_pairs[pair] = cur

        if i >= 1 and segments[i - 1].was_split and seg.was_split:
            prev_s = segments[i - 1]
            if prev_s.end_beat == seg.start_beat:
                l_span = max(1, prev_s.end_beat - prev_s.start_beat)
                r_span = max(1, seg.end_beat - seg.start_beat)
                s_orig = prev_s.original_chord or prev_s.chord
                split_by_orig[s_orig] = (l_span, r_span, prev_s.chord, cur)
                split_chord_pairs.add((prev_s.chord, cur))

    changed_indices: set[int] = set()

    # 2A. 結合先読み（厳密に bound + 1 以降のみ）
    if merge_pairs:
        j = bound + 1
        while j + 1 < len(segments):
            s1 = segments[j]
            s2 = segments[j + 1]
            pair = (s1.original_chord or s1.chord, s2.original_chord or s2.chord)
            if pair in merge_pairs and not s1.was_merged:
                target_chord = merge_pairs[pair]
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
                continue
            j += 1

    # 2B. 分割先読み（厳密に bound + 1 以降のみ）
    if split_by_orig or split_chord_pairs:
        j = bound + 1
        while j < len(segments):
            seg = segments[j]
            span = seg.end_beat - seg.start_beat
            orig = seg.original_chord or seg.chord
            if span >= 2 and not seg.was_split:
                split_info = split_by_orig.get(orig)
                mid_beat: int | None = None
                left_chord_hint: str | None = None
                right_chord_hint: str | None = None

                if split_info is not None:
                    l_span, r_span, c1, c2 = split_info
                    ratio = l_span / float(max(1, l_span + r_span))
                    cand_mid = seg.start_beat + max(1, min(span - 1, round(span * ratio)))
                    mid_beat = cand_mid
                    left_chord_hint = c1
                    right_chord_hint = c2
                elif split_chord_pairs and result.beat_top_scores:
                    cand_mid = seg.start_beat + span // 2
                    l_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, seg.start_beat, cand_mid, seg.detected_candidates
                    )
                    r_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, cand_mid, seg.end_beat, seg.detected_candidates
                    )
                    if (
                        l_cands
                        and r_cands
                        and (l_cands[0].chord, r_cands[0].chord) in split_chord_pairs
                    ):
                        mid_beat = cand_mid
                        left_chord_hint = l_cands[0].chord
                        right_chord_hint = r_cands[0].chord

                if mid_beat is not None and left_chord_hint and right_chord_hint:
                    if mid_beat < len(result.beat_times):
                        mid_sec = result.beat_times[mid_beat]
                    else:
                        mid_sec = 0.5 * (seg.start_sec + seg.end_sec)
                    left_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, seg.start_beat, mid_beat, seg.detected_candidates
                    )
                    right_cands = _candidates_from_beat_scores(
                        result.beat_top_scores, mid_beat, seg.end_beat, seg.detected_candidates
                    )
                    left_seg = ChordSegment(
                        start_sec=seg.start_sec,
                        end_sec=mid_sec,
                        start_beat=seg.start_beat,
                        end_beat=mid_beat,
                        chord=left_chord_hint,
                        confidence=seg.confidence,
                        original_chord=orig,
                        predicted_by_edit=True,
                        was_split=True,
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
                        predicted_by_edit=True,
                        was_split=True,
                        detected_candidates=right_cands,
                    )
                    segments[j : j + 1] = [left_seg, right_seg]
                    changed_indices.add(j)
                    changed_indices.add(j + 1)
                    j += 2
                    continue
            j += 1

    # 2C. コード置換・進行傾向の先読み（厳密に右側 bound + 1 .. end のみ）
    for j in range(bound + 1, len(segments)):
        seg = segments[j]
        if seg.was_split:
            continue
        orig = seg.original_chord or seg.chord
        audio_scores: dict[str, float] = {c.chord: float(c.score) for c in seg.detected_candidates}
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

        best_chord = seg.chord
        best_score = -1.0

        for cand in cand_set:
            score = audio_scores.get(cand, 0.72)

            if orig_total > 0 and cand in orig_map:
                ratio = orig_map[cand] / float(orig_total)
                if cand != orig:
                    score += 0.28 * ratio
                else:
                    score += 0.05 * ratio

            if tri_total > 0 and cand in tri_map:
                score += 0.18 * (tri_map[cand] / float(tri_total))

            if bi_total > 0 and cand in bi_map:
                score += 0.10 * (bi_map[cand] / float(bi_total))

            if cand in vocab:
                score += 0.03

            if score > best_score:
                best_score = score
                best_chord = cand

        if seg.chord != best_chord:
            seg.chord = best_chord
            changed_indices.add(j)
        seg.predicted_by_edit = seg.predicted_by_edit or (best_chord != orig)

    # 2D. 事後結合: 結合履歴があり、右側で同一コードが小節境界内に連続している場合は統合する
    if has_merge_history:
        bpb = max(1, result.beats_per_bar)
        j = bound + 1
        while j + 1 < len(segments):
            s1 = segments[j]
            s2 = segments[j + 1]
            if (
                s1.chord == s2.chord
                and not s1.was_split
                and not s2.was_split
                and (s1.end_beat - s1.start_beat) + (s2.end_beat - s2.start_beat) <= bpb
            ):
                s1.end_sec = s2.end_sec
                s1.end_beat = s2.end_beat
                s1.predicted_by_edit = True
                s1.was_merged = True
                del segments[j + 1]
                changed_indices.add(j)
                continue
            j += 1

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
        existing = [
            m
            for m in session.get("markers", [])
            if isinstance(m, dict) and int(m.get("ruler", 1)) in {int(ruler), int(key_ruler)}
        ]
        removed_ids = {int(m["id"]) for m in existing if m.get("id") is not None}
        for mid in removed_ids:
            client.execute("markers.delete", {"id": mid})
        if existing:
            log(f"既存の Markers {ruler}/{key_ruler} マーカー {len(existing)} 件を削除しました。")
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
    if int(ruler) in {2, 3, 4, 5}:
        with contextlib.suppress(Exception):
            client.execute(f"view.ruler_markers{int(ruler)}", {"visible": True})
    if int(key_ruler) in {2, 3, 4, 5}:
        with contextlib.suppress(Exception):
            client.execute(f"view.ruler_markers{int(key_ruler)}", {"visible": True})
    with contextlib.suppress(Exception):
        client.execute("view.marker_ruler_lane_color", {"value": True})
    log(f"Markers {ruler} / {key_ruler} ルーラーを表示・色分け設定にしました。")
    return added


def compute_chord_suspect_scores(result: ChordAnalysisResult) -> None:
    """全体の編集統計・音響乖離・調逸脱から各区間の要確認レベル (0/1/2) と理由を更新する。"""
    segments = result.segments
    if not segments:
        return

    # 全体で「元の検出コード -> 変更後コード」の修正実績を集計する
    override_counts: dict[str, dict[str, int]] = {}
    unchanged_confirmed: dict[str, int] = {}
    bound = result.edited_until_index

    for i, seg in enumerate(segments):
        orig = seg.original_chord or seg.chord
        if seg.chord != orig and not seg.predicted_by_edit:
            override_counts.setdefault(orig, {})
            override_counts[orig][seg.chord] = override_counts[orig].get(seg.chord, 0) + 1
        elif i <= bound and seg.chord == orig:
            unchanged_confirmed[orig] = unchanged_confirmed.get(orig, 0) + 1

    # 進行の孤立判定用: 全体の (prev, cur) 出現回数
    bigram_total: dict[tuple[str, str], int] = {}
    for i in range(1, len(segments)):
        pair = (segments[i - 1].chord, segments[i].chord)
        bigram_total[pair] = bigram_total.get(pair, 0) + 1

    for i, seg in enumerate(segments):
        orig = seg.original_chord or seg.chord
        risk = 0.0
        reasons: list[str] = []

        # 1. 他区間（特に後半）での修正傾向との矛盾チェック
        if seg.chord == orig and orig in override_counts:
            best_alt, alt_cnt = max(override_counts[orig].items(), key=lambda x: x[1])
            keep_cnt = unchanged_confirmed.get(orig, 0)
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

    override_counts: dict[str, dict[str, int]] = {}
    bigram: dict[str, dict[str, int]] = {}
    trigram: dict[tuple[str, str], dict[str, int]] = {}

    for i, seg in enumerate(segments):
        orig = seg.original_chord or seg.chord
        if seg.chord != orig and not seg.predicted_by_edit:
            override_counts.setdefault(orig, {})
            override_counts[orig][seg.chord] = override_counts[orig].get(seg.chord, 0) + 1
        if i >= 1:
            p1 = segments[i - 1].chord
            bigram.setdefault(p1, {})
            bigram[p1][seg.chord] = bigram[p1].get(seg.chord, 0) + 1
        if i >= 2:
            key2 = (segments[i - 2].chord, segments[i - 1].chord)
            trigram.setdefault(key2, {})
            trigram[key2][seg.chord] = trigram[key2].get(seg.chord, 0) + 1

    for i, seg in enumerate(segments):
        orig = seg.original_chord or seg.chord
        base_cands = seg.base_detected_candidates or seg.detected_candidates
        if not seg.base_detected_candidates and base_cands:
            seg.base_detected_candidates = list(base_cands)

        score_map: dict[str, float] = {c.chord: float(c.score) for c in base_cands}

        # 他区間での修正実績があるコードを候補へ注入・加点
        ov_map = override_counts.get(orig, {})
        ov_total = sum(ov_map.values())
        if ov_total > 0:
            for alt_chord, cnt in ov_map.items():
                ratio = cnt / float(ov_total)
                base_sc = score_map.get(alt_chord, 0.80)
                score_map[alt_chord] = min(1.0, max(base_sc, 0.80) + 0.18 * ratio)

        # 前後コードからの 2-gram / 3-gram 進行候補を注入・加点
        p1 = segments[i - 1].chord if i >= 1 else None
        p2 = segments[i - 2].chord if i >= 2 else None
        if p1 and p1 in bigram:
            bi_map = bigram[p1]
            bi_tot = sum(bi_map.values())
            for cand, cnt in bi_map.items():
                if cnt >= 1:
                    base_sc = score_map.get(cand, 0.72)
                    score_map[cand] = min(1.0, base_sc + 0.08 * (cnt / float(bi_tot)))
        if p1 and p2 and (p2, p1) in trigram:
            tri_map = trigram[(p2, p1)]
            tri_tot = sum(tri_map.values())
            for cand, cnt in tri_map.items():
                if cnt >= 1:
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
                            mid_sec = (
                                result.beat_times[mid_beat]
                                if mid_beat < len(result.beat_times)
                                else 0.5 * (seg.start_sec + seg.end_sec)
                            )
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
