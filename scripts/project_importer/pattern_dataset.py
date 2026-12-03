"""ピアノアレンジパターン＆ベロシティ抑揚データセット収録・管理モジュール。"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import librosa
import numpy as np

from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.chord_analyzer import (
    ChordAnalysisResult,
    ChordSegment,
    parse_chord_full,
    restore_chords_from_soundcraft,
)
from scripts.project_importer.hand_splitter import HandNote, split_notes_two_hands
from scripts.project_importer.piano_transcriber import (
    load_midi_notes_for_hand_split,
    transcribe_piano_audio_to_midi,
)
from scripts.project_importer.track_sync import WORK_DIR, _bounce_single_track, _parse_tempo_events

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


@dataclass
class ArrangePatternRecord:
    """小節／コード区間単位のピアノアレンジパターン（音高・リズム・音響特徴）。"""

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
    audio_features: dict[str, float] = field(default_factory=dict)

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
            "audio_features": self.audio_features,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArrangePatternRecord:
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
            rh_notes=[NormalizedNoteEvent(**n) for n in data.get("rh_notes", [])],
            lh_notes=[NormalizedNoteEvent(**n) for n in data.get("lh_notes", [])],
            audio_features={k: float(v) for k, v in data.get("audio_features", {}).items()},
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
    rh_track_id: int | None = None,
    lh_track_id: int | None = None,
    chord_json_path: str | Path | None = None,
    use_piano_audio_input: bool = False,
    piano_audio_track_id: int | None = None,
    piano_audio_path: str | Path | None = None,
) -> PrerequisiteCheckResult:
    """収録前の必須準備（基準音声・ピアノ演奏 MIDI/音声・コード/キー情報）を検証する。"""
    tracks = [t for t in session.get("tracks", []) if isinstance(t, dict) and "id" in t]
    markers = [m for m in session.get("markers", []) if isinstance(m, dict)]

    audio_tracks = [t for t in tracks if t.get("kind") == "audio"]
    midi_tracks = [t for t in tracks if t.get("kind") in {"instrument", "midi"}]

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
            "label": "ピアノ演奏オーディオ (自動MIDI採譜→左右手分離)",
            "ok": piano_ok,
            "detail": (
                "音声ファイル指定済み"
                if has_piano_file
                else ("オーディオトラック選択済み" if has_piano_tr else "ピアノ音声が未指定")
            ),
        }
    else:
        has_rh = (
            any(int(t["id"]) == int(rh_track_id) for t in midi_tracks)
            if rh_track_id is not None
            else any(
                "(RH)" in str(t.get("name", "")) or "RH" in str(t.get("name", ""))
                for t in midi_tracks
            )
        )
        has_lh = (
            any(int(t["id"]) == int(lh_track_id) for t in midi_tracks)
            if lh_track_id is not None
            else any(
                "(LH)" in str(t.get("name", "")) or "LH" in str(t.get("name", ""))
                for t in midi_tracks
            )
        )
        has_rh_lh = (
            has_rh
            and has_lh
            and (rh_track_id is None or lh_track_id is None or rh_track_id != lh_track_id)
        )
        piano_item = {
            "label": "左右手分離済み RH / LH トラック",
            "ok": has_rh_lh,
            "detail": "RH・LH 揃い済み" if has_rh_lh else "RH/LH 分離済みトラックが不足",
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


def _normalize_notes_in_segment(
    notes: list[dict[str, Any]],
    seg: ChordSegment,
    chord_root_pc: int,
) -> list[NormalizedNoteEvent]:
    seg_start_tick = seg.start_beat * TICKS_PER_QUARTER
    seg_end_tick = seg.end_beat * TICKS_PER_QUARTER
    span_ticks = max(120.0, seg_end_tick - seg_start_tick)

    out: list[NormalizedNoteEvent] = []
    for n in notes:
        t = float(n["abs_ticks"])
        if seg_start_tick - 30.0 <= t < seg_end_tick - 15.0:
            norm_start = max(0.0, min(0.99, (t - seg_start_tick) / span_ticks))
            norm_dur = max(0.02, min(2.0, float(n["length_ticks"]) / span_ticks))
            rel_semi = int(n["pitch"]) - int(chord_root_pc)
            out.append(
                NormalizedNoteEvent(
                    rel_semi=rel_semi,
                    norm_start=round(norm_start, 4),
                    norm_dur=round(norm_dur, 4),
                    velocity=int(n["velocity"]),
                )
            )
    return out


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
        """指定曲のデータを両データセットから削除する。"""
        removed = False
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

    def list_songs(self) -> list[dict[str, Any]]:
        """登録済み楽曲一覧と各パターン数を返す。"""
        arr_idx = self._load_index(self.arrange_dir).get("songs", {})
        vel_idx = self._load_index(self.velocity_dir).get("songs", {})
        rows: list[dict[str, Any]] = []
        for sid, info in arr_idx.items():
            vinfo = vel_idx.get(sid, {})
            rows.append(
                {
                    "song_id": sid,
                    "song_title": info.get("song_title", sid),
                    "arrange_count": int(info.get("count", 0)),
                    "velocity_count": int(vinfo.get("count", 0)),
                    "qualities": info.get("qualities", {}),
                }
            )
        return rows

    def get_statistics(self) -> dict[str, Any]:
        """データセット全体の統計・コード品質別カバレッジを返す。"""
        songs = self.list_songs()
        total_arr = sum(s["arrange_count"] for s in songs)
        total_vel = sum(s["velocity_count"] for s in songs)
        qual_counter: Counter[str] = Counter()
        for s in songs:
            for q, cnt in s.get("qualities", {}).items():
                qual_counter[q] += int(cnt)
        return {
            "song_count": len(songs),
            "arrange_pattern_count": total_arr,
            "velocity_pattern_count": total_vel,
            "quality_coverage": dict(qual_counter.most_common()),
        }

    def load_all_arrange_patterns(self) -> list[ArrangePatternRecord]:
        """全登録済みアレンジパターンを読み込む。"""
        records: list[ArrangePatternRecord] = []
        for p in sorted((self.arrange_dir / "songs").glob("*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    records.append(ArrangePatternRecord.from_dict(json.loads(line)))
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
        WORK_DIR / bounce_filename,
        session,
        log_cb=log_cb,
    )


def record_session_to_datasets(
    client: SoundCraftClient,
    *,
    audio_track_id: int,
    rh_track_id: int | None = None,
    lh_track_id: int | None = None,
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
    """セッション内の準備済み素材（MIDI またはピアノ音声自動採譜＋左右手分離）から収録する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    client.ensure_connected()
    session = client.session_inspect("full")
    check = validate_recording_prerequisites(
        session,
        audio_track_id=audio_track_id,
        rh_track_id=rh_track_id,
        lh_track_id=lh_track_id,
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

    # コード・キー情報の読み込み（JSON 優先、なければ SoundCraft Markers 2/3）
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

        transcribed_mid = WORK_DIR / f"transcribed_{song_id}.mid"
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
        hand_notes = [
            HandNote(
                note_id=i,
                clip_index=0,
                clip_id=0,
                note_index_in_clip=i,
                abs_ticks=n["abs_ticks"],
                start_ticks=n["abs_ticks"],
                length_ticks=n["length_ticks"],
                pitch=n["pitch"],
                velocity=n["velocity"],
            )
            for i, n in enumerate(raw_notes)
        ]
        split_notes, _ = split_notes_two_hands(
            hand_notes,
            beats_per_bar=chord_res.beats_per_bar,
        )
        rh_raw = [
            {
                "abs_ticks": n.abs_ticks,
                "length_ticks": n.length_ticks,
                "pitch": n.pitch,
                "velocity": n.velocity,
            }
            for n in split_notes
            if n.hand == "RH"
        ]
        lh_raw = [
            {
                "abs_ticks": n.abs_ticks,
                "length_ticks": n.length_ticks,
                "pitch": n.pitch,
                "velocity": n.velocity,
            }
            for n in split_notes
            if n.hand == "LH"
        ]
        log(f"既存左右手分離 (DP) 完了: RH={len(rh_raw)} notes, LH={len(lh_raw)} notes")
    else:
        if rh_track_id is None or lh_track_id is None:
            raise ValueError("RH / LH トラック ID が指定されていません。")
        rh_raw = _collect_track_midi_notes(client, int(rh_track_id))
        lh_raw = _collect_track_midi_notes(client, int(lh_track_id))
        log(f"MIDI ノート取得完了: RH={len(rh_raw)} notes, LH={len(lh_raw)} notes")

    log(f"基準音声を解析中: {audio_path.name}")
    y, sr = librosa.load(str(audio_path), sr=22050, mono=True)
    arrange_records: list[ArrangePatternRecord] = []
    velocity_records: list[VelocityDynamicsRecord] = []

    for idx, seg in enumerate(chord_res.segments):
        root_pc, quality, _ = parse_chord_full(seg.chord)
        k_name, k_pc, k_mode = chord_res.key_at_beat(seg.start_beat)
        rh_norm = _normalize_notes_in_segment(rh_raw, seg, root_pc)
        lh_norm = _normalize_notes_in_segment(lh_raw, seg, root_pc)
        if not rh_norm and not lh_norm:
            continue

        feats = extract_segment_audio_features(y, sr, seg.start_sec, seg.end_sec)
        dur_beats = max(0.25, float(seg.end_beat - seg.start_beat))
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
                beats_per_bar=chord_res.beats_per_bar,
                rh_notes=rh_norm,
                lh_notes=lh_norm,
                audio_features=feats,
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
                rh_notes=rh_norm,
                lh_notes=lh_norm,
                audio_features=feats,
            )
        )

    if not arrange_records:
        raise ValueError("コード区間に対応する RH/LH ノートが 1 件も抽出できませんでした。")

    target_store = store or PatternDatasetStore()
    arr_cnt, vel_cnt = target_store.register_song_patterns(
        song_id,
        song_title or audio_path.stem,
        arrange_records,
        velocity_records,
    )
    log(
        f"データセット収録完了: 「{song_title or audio_path.stem}」"
        f" (アレンジ={arr_cnt} 件, 抑揚={vel_cnt} 件)"
    )
    return arr_cnt, vel_cnt
