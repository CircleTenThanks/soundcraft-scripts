"""FLAC 音声からのビート検出・チャタリング抑制・漸減追従テンポ解析モジュール。"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import librosa
import numpy as np
from scipy.ndimage import median_filter

from scripts.common.midi_utils import clear_session_tempos
from scripts.common.soundcraft_client import SoundCraftClient


@dataclass(frozen=True)
class TempoEvent:
    """タイムライン上のテンポ変更イベント。"""

    time_sec: float
    bpm: float
    beat_index: int
    is_trend: bool = False


@dataclass
class TempoMarker:
    """テンポトラック上の四角マーカー。"""

    bar_index: int
    time_sec: float
    bpm: float
    gradual_transition: bool = False
    is_locked: bool = False


@dataclass(frozen=True)
class AudioAnalysisResult:
    """FLAC 解析結果（波形ピーク・拍位置・テンポイベント）。"""

    duration_sec: float
    waveform_peaks: list[float]
    beat_times: list[float]
    tempo_events: list[TempoEvent]
    sample_rate: int = 22050
    hop_length: int = 256
    onset_env: np.ndarray | None = None
    raw_beat_times: list[float] = ()  # type: ignore[assignment]


def _extract_waveform_peaks(y: np.ndarray, num_bins: int = 2000) -> list[float]:
    """QML 波形表示用に 0.0〜1.0 に正規化したピーク配列を生成する。"""
    if len(y) == 0:
        return []
    bins = min(num_bins, len(y))
    splits = np.array_split(np.abs(y), bins)
    peaks = np.array([float(np.max(chunk)) if len(chunk) > 0 else 0.0 for chunk in splits])
    max_val = float(np.max(peaks))
    if max_val > 0:
        peaks = peaks / max_val
    return [round(float(v), 4) for v in peaks]


def suppress_outlier_beats(beat_times: list[float]) -> list[float]:
    """倍テンポ・半テンポ等の単発外れ値拍間隔を検出し、間引き・補間を行う。"""
    sorted_beats = sorted(t for t in beat_times if t >= 0.0)
    if len(sorted_beats) < 5:
        return sorted_beats

    ibis = np.diff(np.array(sorted_beats, dtype=np.float64))
    local_med = median_filter(ibis, size=min(7, len(ibis)), mode="nearest")

    cleaned: list[float] = [round(sorted_beats[0], 4)]
    i = 0
    while i < len(ibis):
        cur_ibi = sorted_beats[i + 1] - cleaned[-1]
        med = max(0.15, float(local_med[i]))
        if cur_ibi < med * 0.65 and i + 1 < len(ibis):
            # 短すぎる単発拍（倍テンポ誤検出）はスキップして次拍と結合
            i += 1
            continue
        if cur_ibi > med * 1.65:
            # 長すぎる拍間隔（拍抜け）は等分割して補間
            n_sub = max(2, round(cur_ibi / med))
            step = cur_ibi / n_sub
            for _k in range(1, n_sub):
                cleaned.append(round(cleaned[-1] + step, 4))
        cleaned.append(round(sorted_beats[i + 1], 4))
        i += 1

    return cleaned


def quantize_beats_to_tempo_events(
    beat_times: list[float],
    tempo_events: list[TempoEvent],
    duration_sec: float,
) -> list[float]:
    """確定テンポイベントに基づき、定常区間の拍位置を等間隔グリッドへ再構築する。"""
    if not beat_times or not tempo_events:
        return beat_times

    quantized: list[float] = []
    for idx, ev in enumerate(tempo_events):
        next_time = tempo_events[idx + 1].time_sec if idx + 1 < len(tempo_events) else duration_sec
        next_is_trend = idx + 1 < len(tempo_events) and tempo_events[idx + 1].is_trend

        if ev.is_trend or next_is_trend:
            # 加減速トレンド区間は元の拍位置を保持する
            segment_beats = [
                round(t, 4) for t in beat_times if ev.time_sec - 1e-4 <= t < next_time - 1e-4
            ]
            quantized.extend(segment_beats)
        else:
            # 定常区間は確定 BPM で等間隔グリッドを生成してクリックのヨレを防ぐ
            beat_dur = 60.0 / max(20.0, ev.bpm)
            t = ev.time_sec
            while t < next_time - beat_dur * 0.25 and t <= duration_sec:
                quantized.append(round(t, 4))
                t += beat_dur

    return sorted(set(quantized)) if quantized else list(beat_times)


def compute_tempo_events(
    beat_times: list[float],
    *,
    change_threshold_bpm: float = 2.0,
    min_stable_beats: int = 4,
    smooth_window: int = 5,
    enable_trend_tracking: bool = True,
    trend_step_bpm: float = 1.5,
) -> list[TempoEvent]:
    """拍位置リストからチャタリングを抑制しつつ漸減区間にも追従するテンポイベント列を算出する。"""
    sorted_beats = sorted(t for t in beat_times if t >= 0.0)
    if len(sorted_beats) < 2:
        return [TempoEvent(time_sec=0.0, bpm=120.0, beat_index=0)]

    ibis = np.diff(np.array(sorted_beats, dtype=np.float64))
    ibis = np.clip(ibis, 0.15, 3.0)  # 20〜400 BPM の範囲に安全制限
    raw_bpms = 60.0 / ibis

    win = max(1, smooth_window | 1)  # 奇数に揃える
    smoothed = median_filter(raw_bpms, size=min(win, len(raw_bpms)), mode="nearest")

    # 最初のテンポイベント（先頭数拍の中央値）
    head_len = min(max(4, min_stable_beats), len(smoothed))
    initial_bpm = round(float(np.median(smoothed[:head_len])), 2)
    events: list[TempoEvent] = [
        TempoEvent(time_sec=round(sorted_beats[0], 4), bpm=initial_bpm, beat_index=0)
    ]

    current_bpm = initial_bpm
    n = len(smoothed)
    i = 1
    while i < n:
        # 1. 加減速トレンド（アウトロのテンポダウン等）の検出
        if enable_trend_tracking and i + 3 < n:
            seg = smoothed[i : i + 4]
            diffs = np.diff(seg)
            is_rit = bool(np.all(diffs <= -0.25) and (seg[0] - seg[-1]) >= trend_step_bpm)
            is_accel = bool(np.all(diffs >= 0.25) and (seg[-1] - seg[0]) >= trend_step_bpm)
            if is_rit or is_accel:
                cand_bpm = round(float(smoothed[i]), 2)
                if abs(cand_bpm - current_bpm) >= trend_step_bpm:
                    events.append(
                        TempoEvent(
                            time_sec=round(sorted_beats[i], 4),
                            bpm=cand_bpm,
                            beat_index=i,
                            is_trend=True,
                        )
                    )
                    current_bpm = cand_bpm
                i += 1
                continue

        # 2. 定常区間のチャタリング抑制（閾値以上の変化が min_stable_beats 連続した場合のみ変更）
        if abs(float(smoothed[i]) - current_bpm) >= change_threshold_bpm:
            end_idx = min(i + min_stable_beats, n)
            window_vals = smoothed[i:end_idx]
            if len(window_vals) >= min_stable_beats and bool(
                np.all(np.abs(window_vals - current_bpm) >= change_threshold_bpm)
            ):
                new_bpm = round(float(np.median(window_vals)), 2)
                if abs(new_bpm - current_bpm) >= change_threshold_bpm:
                    events.append(
                        TempoEvent(
                            time_sec=round(sorted_beats[i], 4),
                            bpm=new_bpm,
                            beat_index=i,
                            is_trend=False,
                        )
                    )
                    current_bpm = new_bpm
                    i = end_idx
                    continue

        i += 1

    return events


def analyze_flac_tempo(
    flac_path: str | Path,
    *,
    change_threshold_bpm: float = 2.0,
    min_stable_beats: int = 4,
    smooth_window: int = 5,
    enable_trend_tracking: bool = True,
) -> AudioAnalysisResult:
    """FLAC ファイルを解析し、波形ピーク・拍位置・テンポイベント列を返す。"""
    path = Path(flac_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"FLAC ファイルが見つかりません: {path}")

    y, sr = librosa.load(str(path), sr=22050, mono=True)
    duration_sec = float(len(y) / sr)
    hop_length = 256
    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop_length)
    _, beats = librosa.beat.beat_track(
        onset_envelope=onset_env,
        sr=sr,
        hop_length=hop_length,
        tightness=100,
    )
    raw_beats = [
        round(float(t), 4) for t in librosa.frames_to_time(beats, sr=sr, hop_length=hop_length)
    ]
    cleaned_beats = suppress_outlier_beats(raw_beats)
    waveform_peaks = _extract_waveform_peaks(y)
    tempo_events = compute_tempo_events(
        cleaned_beats,
        change_threshold_bpm=change_threshold_bpm,
        min_stable_beats=min_stable_beats,
        smooth_window=smooth_window,
        enable_trend_tracking=enable_trend_tracking,
    )
    beat_times = quantize_beats_to_tempo_events(cleaned_beats, tempo_events, duration_sec)

    return AudioAnalysisResult(
        duration_sec=duration_sec,
        waveform_peaks=waveform_peaks,
        beat_times=beat_times,
        tempo_events=tempo_events,
        sample_rate=int(sr),
        hop_length=hop_length,
        onset_env=onset_env,
        raw_beat_times=cleaned_beats,
    )


def detect_segment_average_bpm(
    raw_beat_times: list[float],
    start_sec: float,
    end_sec: float,
) -> int:
    """指定時間範囲内の生ビート間隔から外れ値を除外した平均 BPM（整数）を算出する。"""
    in_range = [t for t in raw_beat_times if start_sec - 0.05 <= t <= end_sec + 0.05]
    if len(in_range) < 2:
        return 120

    ibis = np.diff(np.array(in_range, dtype=np.float64))
    ibis = ibis[(ibis >= 0.15) & (ibis <= 3.0)]
    if len(ibis) == 0:
        return 120

    bpms = 60.0 / ibis
    med = float(np.median(bpms))
    # 中央値から ±20% を超える外れ値テンポは平均から除外する
    filtered = bpms[np.abs(bpms - med) <= med * 0.20]
    target = filtered if len(filtered) > 0 else bpms
    return max(20, min(300, round(float(np.mean(target)))))


def rebuild_grid_from_markers(
    markers: list[TempoMarker],
    duration_sec: float,
    beats_per_bar: int = 4,
) -> list[float]:
    """テンポマーカー列と拍子から、全区間の拍位置グリッドを再構築する。"""
    if not markers or duration_sec <= 0:
        return []

    ordered = sorted(markers, key=lambda m: m.bar_index)
    ordered[0].bar_index = 0
    beats: list[float] = []

    for idx, marker in enumerate(ordered):
        t = marker.time_sec
        if idx + 1 < len(ordered):
            next_marker = ordered[idx + 1]
            total_beats = max(1, (next_marker.bar_index - marker.bar_index) * beats_per_bar)
            if marker.gradual_transition:
                start_bpm = max(20.0, marker.bpm)
                end_bpm = max(20.0, next_marker.bpm)
                # 各拍の瞬間 BPM を線形補間しながら配置し、終端が次のマーカー位置に一致させる
                raw_steps = []
                for b in range(total_beats):
                    ratio = b / float(total_beats)
                    cur_bpm = start_bpm + (end_bpm - start_bpm) * ratio
                    raw_steps.append(60.0 / cur_bpm)
                span = max(0.05, next_marker.time_sec - marker.time_sec)
                scale = span / sum(raw_steps)
                cur_t = marker.time_sec
                for step in raw_steps:
                    beats.append(round(cur_t, 4))
                    cur_t += step * scale
            else:
                step = (next_marker.time_sec - marker.time_sec) / float(total_beats)
                step = max(0.05, step)
                for b in range(total_beats):
                    beats.append(round(marker.time_sec + b * step, 4))
        else:
            step = 60.0 / max(20.0, marker.bpm)
            cur_t = t
            while cur_t <= duration_sec:
                beats.append(round(cur_t, 4))
                cur_t += step

    return beats


def apply_tempo_markers_to_soundcraft(
    client: SoundCraftClient,
    markers: list[TempoMarker],
    duration_sec: float,
    *,
    beats_per_bar: int = 4,
    numerator: int = 4,
    denominator: int = 4,
    log_cb: Callable[[str], None] | None = None,
) -> None:
    """テンポマーカー列（加減速遷移含む）を SoundCraft のテンポトラックへ反映する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not markers:
        raise ValueError("反映するテンポマーカーがありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    ordered = sorted(markers, key=lambda m: m.bar_index)
    first = ordered[0]
    first_time_sec = max(0.0, float(first.time_sec))
    bar_sec = float(beats_per_bar) * (60.0 / max(10.0, float(first.bpm)))
    shift_sec = 0.0
    target_bar_num = 1

    if first_time_sec > 0.005:
        bars_needed = max(1, math.ceil(first_time_sec / bar_sec - 1e-6))
        target_bar_num = bars_needed + 1
        shift_sec = max(0.0, bars_needed * bar_sec - first_time_sec)

    clear_session_tempos(client, log_cb=log)
    # event.tempo_constant は start/end 省略時に現在の Edit Selection 位置へ設定するため、
    # タイムライン選択位置による tick > 0 への複製・重複を防ぐため明示的に at=0 へ設定する
    client.execute("event.tempo", {"bpm": float(first.bpm), "at": 0})
    client.execute(
        "event.meter",
        {"numerator": int(numerator), "denominator": int(denominator), "at": 0},
    )
    log(f"基準テンポを {first.bpm:.2f} BPM ({numerator}/{denominator}) に設定しました")

    # 先頭 1 拍目が 0 秒より後ろにある場合は、冒頭をカットせず次の小節(例: 2小節目)1拍目に合わせる
    if first_time_sec > 0.005:
        session = client.session_inspect("summary")
        sr = int(session.get("sample_rate", 48000))
        target_start_sample = round(shift_sec * sr)
        for tr in session.get("tracks", []):
            if tr.get("kind") != "audio":
                continue
            tid = int(tr["id"])
            clips = tr.get("clips", [])
            if len(clips) == 1 and int(clips[0].get("offset", 0)) == 0:
                clip_id = int(clips[0]["id"])
                client.execute(
                    "edit.move_clips",
                    {"clips": [clip_id], "to": target_start_sample},
                )
                client.execute(
                    "edit.select",
                    {"clips": [], "tracks": [], "start": 0, "end": 0},
                )
                log(
                    f"オーディオトラック {tid} の冒頭をカットせず +{shift_sec:.3f}s 移動し、"
                    f"先頭 1 拍目 ({first_time_sec:.3f}s) を "
                    f"{target_bar_num} 小節目 1 拍目に合わせました"
                )

    for idx, marker in enumerate(ordered):
        shifted_sec = max(0.0, float(marker.time_sec) + shift_sec)
        if idx > 0:
            client.execute(
                "event.tempo",
                {"bpm": float(marker.bpm), "at": {"seconds": shifted_sec}},
            )
            log(
                f"テンポ変更: 小節 {marker.bar_index + target_bar_num} "
                f"({shifted_sec:.2f}s) → {marker.bpm:.2f} BPM"
            )

        if marker.gradual_transition and idx + 1 < len(ordered):
            next_m = ordered[idx + 1]
            next_shifted_sec = max(shifted_sec, float(next_m.time_sec) + shift_sec)
            client.execute(
                "event.tempo_linear",
                {
                    "start": {"seconds": shifted_sec},
                    "end": {"seconds": next_shifted_sec},
                    "start_bpm": float(marker.bpm),
                    "end_bpm": float(next_m.bpm),
                },
            )
            log(
                f"加減速設定: {shifted_sec:.2f}s ({marker.bpm:.2f} BPM) → "
                f"{next_shifted_sec:.2f}s ({next_m.bpm:.2f} BPM)"
            )

    log(f"計 {len(ordered)} 個のテンポマーカーを SoundCraft へ反映しました。")


def retrack_beats_from_anchor(
    beat_times: list[float],
    anchor_index: int,
    anchor_sec: float,
    *,
    duration_sec: float,
    onset_env: np.ndarray | None,
    sample_rate: int = 22050,
    hop_length: int = 256,
) -> list[float]:
    """指定拍(anchor_index)を基準点として固定し、それ以降の拍を音響から再検出する。"""
    if not (0 <= anchor_index < len(beat_times)):
        return list(beat_times)

    prefix = list(beat_times[:anchor_index])
    clamped_anchor = round(max(0.0, min(duration_sec, float(anchor_sec))), 4)

    if onset_env is None or len(onset_env) == 0:
        # オンセット情報がない場合は従来の平行シフトへフォールバック
        delta = clamped_anchor - beat_times[anchor_index]
        suffix = [
            round(max(0.0, min(duration_sec, t + delta)), 4) for t in beat_times[anchor_index:]
        ]
        return sorted(prefix + suffix)

    # アンカー直前〜現在のテンポを推定して start_bpm のヒントにする
    start_bpm = 120.0
    if anchor_index >= 1:
        dt = max(0.15, clamped_anchor - beat_times[anchor_index - 1])
        start_bpm = float(np.clip(60.0 / dt, 40.0, 240.0))
    elif len(beat_times) >= 2:
        dt = max(0.15, beat_times[1] - beat_times[0])
        start_bpm = float(np.clip(60.0 / dt, 40.0, 240.0))

    anchor_frame = int(
        librosa.time_to_frames(clamped_anchor, sr=sample_rate, hop_length=hop_length)
    )
    anchor_frame = max(0, min(anchor_frame, len(onset_env) - 1))
    sub_env = onset_env[anchor_frame:]

    if len(sub_env) < 16:
        return sorted([*prefix, clamped_anchor])

    _, sub_beats = librosa.beat.beat_track(
        onset_envelope=sub_env,
        sr=sample_rate,
        hop_length=hop_length,
        start_bpm=start_bpm,
        tightness=100,
        trim=False,
    )
    rel_times = librosa.frames_to_time(sub_beats, sr=sample_rate, hop_length=hop_length)

    # アンカー点自体はユーザーの指定位置に固定し、直近の重複拍を除外して後続を結合する
    min_next_sec = clamped_anchor + (60.0 / max(start_bpm, 40.0)) * 0.45
    retracked_tail = [
        round(float(clamped_anchor + rt), 4)
        for rt in rel_times
        if (clamped_anchor + float(rt)) >= min_next_sec
        and (clamped_anchor + float(rt)) <= duration_sec
    ]
    return sorted([*prefix, clamped_anchor, *retracked_tail])


def apply_tempo_events_to_soundcraft(
    client: SoundCraftClient,
    events: list[TempoEvent],
    *,
    log_cb: Callable[[str], None] | None = None,
) -> None:
    """算出されたテンポイベント列を SoundCraft のテンポトラックへ反映する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not events:
        raise ValueError("反映するテンポイベントがありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    first = events[0]
    clear_session_tempos(client, log_cb=log)
    # 明示的に at=0 へ設定して Edit Selection 位置への重複マーカー生成を防ぐ
    client.execute("event.tempo", {"bpm": float(first.bpm), "at": 0})
    log(f"基準テンポを {first.bpm:.2f} BPM に設定しました")

    for ev in events[1:]:
        client.execute(
            "event.tempo",
            {"bpm": float(ev.bpm), "at": {"seconds": float(ev.time_sec)}},
        )
        kind = "漸減/加速" if ev.is_trend else "区間変更"
        log(f"テンポイベント追加 ({kind}): {ev.time_sec:.2f}s → {ev.bpm:.2f} BPM")

    log(f"計 {len(events)} 件のテンポイベントを SoundCraft へ反映しました。")
