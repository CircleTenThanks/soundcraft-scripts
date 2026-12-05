"""1拍ごとの音声類似度計測によるトラック同期・2倍スケーリング・欠落検出モジュール。"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import soundfile as sf

from scripts.common.midi_utils import (
    CACHE_DIR,
    parse_tempo_events_from_session,
    scale_midi_tracks_via_smf,
)
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.logic import assign_unique_track_colors


@dataclass(frozen=True)
class BeatSyncEntry:
    """1 拍ごとの類似度解析結果。"""

    beat_index: int
    bar: int
    beat_in_bar: int
    ref_time_sec: float
    target_time_sec: float | None
    offset_ms: float | None
    similarity: float
    status: str  # "matched" | "missing" | "silence"


@dataclass(frozen=True)
class SyncBlock:
    """分割・移動の単位となる連続同期ブロック。"""

    start_beat: int
    end_beat: int
    target_start_sample: int
    ref_start_sample: int
    offset_samples: int


@dataclass
class SyncPlan:
    """Dry-Run レポートおよび SoundCraft 反映用同期計画。"""

    ref_track_id: int
    ref_track_name: str
    target_track_ids: list[int]
    target_track_names: list[str]
    sample_rate: int
    bpm: float
    beats_per_bar: int
    entries: list[BeatSyncEntry]
    blocks: list[SyncBlock]
    missing_ranges: list[tuple[int, int]]
    summary_text: str
    ref_audio_path: str = ""


def scale_tracks_midi_notes(
    client: SoundCraftClient,
    track_ids: list[int],
    factor: float = 2.0,
    *,
    mute_source: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """指定複数トラックを SMF 経由で factor 倍変換し、クリップ長と CC#64 を保持して反映する。"""
    return scale_midi_tracks_via_smf(
        client,
        track_ids,
        factor=factor,
        work_dir=CACHE_DIR,
        assign_colors_cb=assign_unique_track_colors,
        mute_source=mute_source,
        log_cb=log_cb,
    )


BOUNCE_TIMEOUT_SEC = 180.0
TICKS_PER_QUARTER = 960


def _bounce_single_track(
    client: SoundCraftClient,
    track_id: int,
    out_wav: Path,
    session: dict[str, Any],
    *,
    log_cb: Callable[[str], None] | None = None,
) -> Path:
    """他トラックを非アクティブ (inactive) にして 1 トラックだけを安全に書き出す。

    注: SoundCraft の MixEngine::render は mute=True のトラックでも並列にプラグイン
    process() を実行するため、グローバルロックを持つ VST3 (例: Ivory) が複数トラックにあると
    並列実行でデッドロックする。track.make_inactive で対象外を除外して回避する。
    """

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tracks = session.get("tracks", [])
    target_tracks = [t for t in tracks if "id" in t and t.get("kind") not in {"master", "vca"}]
    orig_mutes = {int(t["id"]): bool(t.get("mute", False)) for t in target_tracks}
    orig_inactives = {int(t["id"]): bool(t.get("inactive", False)) for t in target_tracks}
    log(
        f"[bounce] 単一書き出し開始: track={track_id}, 出力={out_wav.name}, "
        f"初期inactive={orig_inactives}, 初期mute={orig_mutes}"
    )

    primary_error: BaseException | None = None
    try:
        for tid in orig_inactives:
            want_inactive = tid != track_id
            if orig_inactives[tid] != want_inactive:
                client.execute(
                    "track.make_inactive",
                    {"tracks": [tid], "inactive": want_inactive},
                )
        if orig_mutes.get(track_id, False):
            client.execute("mix.mute", {"tracks": [track_id], "value": False})

        t_bounce = time.monotonic()
        log(
            f"[bounce] file.bounce_mix 開始 "
            f"(track={track_id}, timeout={BOUNCE_TIMEOUT_SEC:.0f}s): {out_wav.resolve()}"
        )
        res = client.execute(
            "file.bounce_mix",
            {"path": str(out_wav.resolve()), "format": "wav"},
            timeout=BOUNCE_TIMEOUT_SEC,
        )
        elapsed = time.monotonic() - t_bounce
        log(f"[bounce] file.bounce_mix 完了 (track={track_id}, {elapsed:.2f}s): {res}")
    except BaseException as exc:
        primary_error = exc
        log(f"[bounce] 書き出し中にエラー発生 (track={track_id}): {type(exc).__name__}: {exc}")
        raise
    finally:
        for tid, was_inactive in orig_inactives.items():
            try:
                if (tid != track_id) != was_inactive:
                    client.execute(
                        "track.make_inactive",
                        {"tracks": [tid], "inactive": was_inactive},
                    )
            except BaseException as restore_exc:
                log(
                    f"[bounce] inactive 復元失敗 (track={tid}): "
                    f"{type(restore_exc).__name__}: {restore_exc}"
                )
                if primary_error is None:
                    raise
                break
        if orig_mutes.get(track_id, False):
            try:
                client.execute("mix.mute", {"tracks": [track_id], "value": True})
            except BaseException as restore_exc:
                log(
                    f"[bounce] mute 復元失敗 (track={track_id}): "
                    f"{type(restore_exc).__name__}: {restore_exc}"
                )
                if primary_error is None:
                    raise

    if not out_wav.is_file():
        raise FileNotFoundError(f"ミックス書き出しファイルが見つかりません: {out_wav}")
    return out_wav


def _mix_wav_files(
    part_paths: list[Path],
    out_wav: Path,
    *,
    log_cb: Callable[[str], None] | None = None,
) -> Path:
    """複数の WAV ファイルをサンプル加算で 1 本の WAV にミックスする。"""
    arrays: list[np.ndarray] = []
    sample_rate: int | None = None
    max_frames = 0
    max_channels = 1

    for path in part_paths:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        if sample_rate is None:
            sample_rate = int(sr)
        elif int(sr) != sample_rate:
            raise ValueError(
                f"サンプルレートが一致しません: {path.name} ({sr}Hz != {sample_rate}Hz)"
            )
        max_frames = max(max_frames, data.shape[0])
        max_channels = max(max_channels, data.shape[1])
        arrays.append(data)

    assert sample_rate is not None
    mixed = np.zeros((max_frames, max_channels), dtype=np.float32)
    for data in arrays:
        frames, ch = data.shape
        if ch == 1 and max_channels > 1:
            mixed[:frames, :] += data
        else:
            mixed[:frames, :ch] += data

    peak = float(np.max(np.abs(mixed))) if mixed.size > 0 else 0.0
    if peak > 0.99:
        mixed = mixed * (0.99 / peak)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), mixed, sample_rate, subtype="PCM_24")
    if log_cb is not None:
        log_cb(
            f"[bounce] {len(part_paths)} トラックを Python 側でミックス完了: "
            f"{out_wav.name} ({max_frames} samples, {sample_rate}Hz)"
        )
    return out_wav


def _parse_tempo_events(session: dict[str, Any]) -> list[tuple[int, float]]:
    """セッションのテンポマップを (sample_pos, bpm) の昇順リストとして返す。"""
    return parse_tempo_events_from_session(session)


def _sample_to_beats(sample: int, tempo_events: list[tuple[int, float]], sample_rate: int) -> float:
    """サンプル位置を通算拍数 (quarter notes) に変換する。"""
    if sample <= 0:
        return 0.0
    beats = 0.0
    for idx, (at_i, bpm_i) in enumerate(tempo_events):
        next_at = tempo_events[idx + 1][0] if idx + 1 < len(tempo_events) else sample
        end_pos = min(sample, next_at)
        if end_pos > at_i:
            beats += ((end_pos - at_i) / sample_rate) * (bpm_i / 60.0)
        if sample <= next_at:
            break
    return beats


def _beats_to_sample(
    target_beats: float, tempo_events: list[tuple[int, float]], sample_rate: int
) -> int:
    """通算拍数 (quarter notes) をサンプル位置に変換する。"""
    if target_beats <= 0.0:
        return 0
    rem_beats = target_beats
    for idx, (at_i, bpm_i) in enumerate(tempo_events):
        sec_per_beat = 60.0 / bpm_i
        if idx + 1 < len(tempo_events):
            next_at = tempo_events[idx + 1][0]
            seg_beats = ((next_at - at_i) / sample_rate) / sec_per_beat
            if rem_beats <= seg_beats:
                return round(at_i + rem_beats * sec_per_beat * sample_rate)
            rem_beats -= seg_beats
        else:
            return round(at_i + rem_beats * sec_per_beat * sample_rate)
    return 0


def _render_midi_track_wav(
    client: SoundCraftClient,
    track: dict[str, Any],
    out_wav: Path,
    session: dict[str, Any],
    *,
    log_cb: Callable[[str], None] | None = None,
) -> Path:
    """MIDI/Instrument トラックのノートから Python 側で解析用 WAV を高速合成する。

    Ivory 等の VST3 プラグインがオフラインバウンスでデッドロックする問題を回避しつつ、
    クロマ・オンセット検出に適した倍音付き減衰ピアノ音でレンダリングする。
    """
    t0 = time.monotonic()
    track_id = int(track["id"])
    sr = int(session.get("sample_rate", 48000))
    tempo_events = _parse_tempo_events(session)

    rendered_notes: list[tuple[int, int, int, int]] = []
    max_end_sample = int(session.get("length_samples", 0))

    for clip in track.get("clips", []):
        if clip.get("muted", False):
            continue
        clip_id = int(clip["id"])
        clip_start_sample = int(clip.get("start", 0))
        clip_start_beats = _sample_to_beats(clip_start_sample, tempo_events, sr)

        notes_res = client.execute("midi.notes", {"clip": clip_id})
        notes = notes_res if isinstance(notes_res, list) else notes_res.get("notes", [])
        for note in notes:
            pitch = int(note.get("pitch", 60))
            vel = max(1, min(127, int(note.get("velocity", 80))))
            start_ticks = int(note.get("start", note.get("start_ticks", 0)))
            len_ticks = max(1, int(note.get("length", note.get("length_ticks", 240))))

            s_beats = clip_start_beats + start_ticks / TICKS_PER_QUARTER
            e_beats = clip_start_beats + (start_ticks + len_ticks) / TICKS_PER_QUARTER
            s_samp = max(0, _beats_to_sample(s_beats, tempo_events, sr))
            e_samp = max(s_samp + int(0.03 * sr), _beats_to_sample(e_beats, tempo_events, sr))
            # 余韻（最大 0.08 秒）を付加
            e_samp += int(0.05 * sr)
            max_end_sample = max(max_end_sample, e_samp)
            rendered_notes.append((s_samp, e_samp, pitch, vel))

    total_samples = max(sr, max_end_sample + int(0.1 * sr))
    buf = np.zeros(total_samples, dtype=np.float32)

    attack_len = max(1, int(0.005 * sr))
    release_len = max(1, int(0.03 * sr))

    for s_samp, e_samp, pitch, vel in rendered_notes:
        dur = e_samp - s_samp
        if dur <= 0:
            continue
        t_arr = np.arange(dur, dtype=np.float32) / float(sr)
        freq = 440.0 * (2.0 ** ((pitch - 69) / 12.0))
        omega = 2.0 * np.pi * freq

        wave = (
            np.sin(omega * t_arr)
            + 0.45 * np.sin(2.0 * omega * t_arr)
            + 0.20 * np.sin(3.0 * omega * t_arr)
        )
        env = np.exp(-t_arr * 3.5).astype(np.float32)
        if dur > attack_len:
            env[:attack_len] *= np.linspace(0.0, 1.0, attack_len, dtype=np.float32)
        rel = min(release_len, dur)
        env[-rel:] *= np.linspace(1.0, 0.0, rel, dtype=np.float32)

        amp = (vel / 127.0) * 0.25
        buf[s_samp:e_samp] += (amp * env * wave).astype(np.float32)

    peak = float(np.max(np.abs(buf))) if buf.size > 0 else 0.0
    if peak > 0.9:
        buf = buf * (0.9 / peak)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), buf[:, np.newaxis], sr, subtype="PCM_24")
    if log_cb is not None:
        log_cb(
            f"[synth] track={track_id} の MIDI ノート {len(rendered_notes)} 個を "
            f"Python 側で合成完了 ({time.monotonic() - t0:.2f}s): {out_wav.name}"
        )
    return out_wav


def _bounce_tracks_mix(
    client: SoundCraftClient,
    track_ids: list[int],
    out_wav: Path,
    session: dict[str, Any],
    *,
    log_cb: Callable[[str], None] | None = None,
) -> Path:
    """指定トラック群を 1 トラックずつ安全に書き出し（MIDIはPython合成）、合成して返す。"""
    tracks_by_id = {int(t["id"]): t for t in session.get("tracks", []) if "id" in t}

    def render_one(tid: int, dest: Path) -> Path:
        tr = tracks_by_id.get(tid)
        if tr is not None and tr.get("kind") in {"instrument", "midi"}:
            return _render_midi_track_wav(client, tr, dest, session, log_cb=log_cb)
        return _bounce_single_track(client, tid, dest, session, log_cb=log_cb)

    if len(track_ids) == 1:
        return render_one(track_ids[0], out_wav)

    part_paths: list[Path] = []
    for tid in track_ids:
        part_wav = out_wav.with_name(f"{out_wav.stem}_part_{tid}.wav")
        render_one(tid, part_wav)
        part_paths.append(part_wav)
    return _mix_wav_files(part_paths, out_wav, log_cb=log_cb)


def prepare_sync_audio_paths(
    client: SoundCraftClient,
    ref_track_id: int,
    target_track_ids: list[int],
    *,
    work_dir: Path | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """基準トラックと複数対象トラックのミックス音声ファイルパスを準備する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not target_track_ids:
        raise ValueError("調整対象トラックを 1 つ以上選択してください。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    session = client.session_inspect("full")
    sr = session.get("sample_rate")
    track_list = session.get("tracks", [])
    track_summary = [
        (
            f"{t.get('id')}:{t.get('name')}"
            f"({t.get('kind')},mute={t.get('mute')},clips={len(t.get('clips', []))})"
        )
        for t in track_list
    ]
    log(f"[sync] session.inspect(full): sample_rate={sr}, tracks={track_summary}")
    tracks = {int(t["id"]): t for t in track_list if "id" in t}
    sources = {int(s["id"]): s for s in session.get("sources", []) if "id" in s}
    base_work = (work_dir or CACHE_DIR).resolve()

    ref_tr = tracks.get(ref_track_id)
    if ref_tr is None:
        raise ValueError(f"基準トラック ID {ref_track_id} が見つかりません。")

    ref_path: Path | None = None
    ref_clips = ref_tr.get("clips", [])
    first_clip_info = (
        {
            "start": ref_clips[0].get("start"),
            "offset": ref_clips[0].get("offset"),
            "source": ref_clips[0].get("source"),
        }
        if ref_clips
        else None
    )
    log(
        f"[sync] 基準トラック詳細: id={ref_track_id}, "
        f"kind={ref_tr.get('kind')}, clips={len(ref_clips)}, first_clip={first_clip_info}"
    )
    if (
        ref_tr.get("kind") == "audio"
        and len(ref_clips) == 1
        and int(ref_clips[0].get("start", 0)) == 0
        and int(ref_clips[0].get("offset", 0)) == 0
    ):
        src_id = ref_clips[0].get("source")
        if src_id is not None and int(src_id) in sources:
            candidate = Path(str(sources[int(src_id)]["path"]))
            if candidate.is_file():
                log(f"基準トラックは元ファイルを直接読み込みます: {candidate.name}")
                ref_path = candidate

    if ref_path is None:
        log(f"基準トラックを書き出し中 (id={ref_track_id})...")
        ref_path = _bounce_tracks_mix(
            client, [ref_track_id], base_work / "sync_ref.wav", session, log_cb=log_cb
        )

    log(f"調整対象トラック群 {target_track_ids} のミックスを書き出し中...")
    target_path = _bounce_tracks_mix(
        client,
        target_track_ids,
        base_work / "sync_target_mix.wav",
        session,
        log_cb=log_cb,
    )
    return ref_path, target_path, session


def _extract_beat_features(
    y: np.ndarray, sr: int, hop_length: int
) -> tuple[np.ndarray, np.ndarray]:
    """フレームごとの結合特徴量（オンセット強度＋クロマ）と RMS エネルギーを抽出する。"""
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop_length)
    chroma = librosa.feature.chroma_stft(y=y, sr=sr, hop_length=hop_length)
    rms = librosa.feature.rms(y=y, hop_length=hop_length)[0]

    min_frames = min(len(onset), chroma.shape[1], len(rms))
    onset_n = onset[:min_frames]
    if np.max(onset_n) > 0:
        onset_n = onset_n / np.max(onset_n)
    feat = np.vstack([onset_n[np.newaxis, :] * 1.5, chroma[:, :min_frames]])
    return feat, rms[:min_frames]


def _segment_similarity(
    feat_ref: np.ndarray,
    feat_tgt: np.ndarray,
    s_f: int,
    e_f: int,
    lag: int,
) -> float:
    """参照区間 [s_f, e_f) と対象区間 [s_f+lag, e_f+lag) の有効重なり部分の類似度を返す。"""
    n_tgt = feat_tgt.shape[1]
    win = e_f - s_f
    if win <= 0:
        return -1.0
    eff_s = max(s_f, -lag)
    eff_e = min(e_f, n_tgt - lag)
    eff_win = eff_e - eff_s
    if eff_win < max(8, int(win * 0.5)):
        return -1.0
    vr = feat_ref[:, eff_s:eff_e]
    vt = feat_tgt[:, eff_s + lag : eff_e + lag]
    nr = float(np.linalg.norm(vr))
    nt = float(np.linalg.norm(vt))
    if nr <= 1e-8 or nt <= 1e-8:
        return 0.0
    return float(np.sum(vr * vt) / (nr * nt))


def _find_best_lag(
    feat_ref: np.ndarray,
    feat_tgt: np.ndarray,
    s_f: int,
    e_f: int,
    lag_min: int,
    lag_max: int,
) -> tuple[int, float]:
    """指定範囲で 4 フレーム粗探索 → 上位近傍 1 フレーム精密探索を行い最良 (lag, corr) を返す。"""
    if e_f <= s_f:
        return 0, 0.0

    coarse_scores: list[tuple[float, int]] = []
    for lag in range(lag_min, lag_max + 1, 4):
        sc = _segment_similarity(feat_ref, feat_tgt, s_f, e_f, lag)
        if sc > -0.5:
            coarse_scores.append((sc, lag))

    if not coarse_scores:
        return 0, 0.0

    coarse_scores.sort(key=lambda x: x[0], reverse=True)
    candidates: set[int] = set()
    for _, center_lag in coarse_scores[:3]:
        for lag in range(max(lag_min, center_lag - 4), min(lag_max, center_lag + 4) + 1):
            candidates.add(lag)

    best_lag = coarse_scores[0][1]
    best_corr = -1.0
    for lag in sorted(candidates):
        sc = _segment_similarity(feat_ref, feat_tgt, s_f, e_f, lag)
        if sc > best_corr:
            best_corr = sc
            best_lag = lag
    return best_lag, best_corr


def analyze_track_sync(
    ref_audio_path: str | Path,
    target_audio_path: str | Path,
    *,
    ref_track_id: int,
    ref_track_name: str,
    target_track_ids: list[int],
    target_track_names: list[str],
    sample_rate: int = 48000,
    bpm: float = 120.0,
    beats_per_bar: int = 4,
    search_beats: float = 16.0,
    similarity_threshold: float = 0.55,
    merge_tolerance_ms: float = 35.0,
    work_dir: Path | None = None,
) -> SyncPlan:
    """階層的アライメント(全体/大区間→小節単位→拍単位)でズレと欠落区間を算出する。"""
    sr = 22050
    hop_length = 128
    y_ref, _ = librosa.load(str(ref_audio_path), sr=sr, mono=True)
    y_tgt, _ = librosa.load(str(target_audio_path), sr=sr, mono=True)

    feat_ref, rms_ref = _extract_beat_features(y_ref, sr, hop_length)
    feat_tgt, _rms_tgt = _extract_beat_features(y_tgt, sr, hop_length)

    beat_sec = 60.0 / max(20.0, bpm)
    frames_per_beat = max(8, round(beat_sec * sr / hop_length))
    bar_frames = frames_per_beat * max(1, beats_per_bar)
    search_frames = max(frames_per_beat, round(search_beats * frames_per_beat))

    n_ref_frames = feat_ref.shape[1]
    num_beats = n_ref_frames // frames_per_beat
    num_bars = n_ref_frames // bar_frames
    rms_silence_thresh = float(np.max(rms_ref) * 0.03) if len(rms_ref) > 0 else 0.0

    # Step 1: 冒頭の有音まとまり区間（最大24小節）を切らずにスライドして初期オフセットを決定
    first_active_bar = 0
    for bar_idx in range(num_bars):
        bs = bar_idx * bar_frames
        be = min(n_ref_frames, bs + bar_frames)
        if float(np.mean(rms_ref[bs:be])) >= rms_silence_thresh:
            first_active_bar = bar_idx
            break

    init_start_f = first_active_bar * bar_frames
    init_end_f = min(
        n_ref_frames, max(init_start_f + bar_frames, (first_active_bar + 24) * bar_frames)
    )
    cur_lag, _ = _find_best_lag(
        feat_ref, feat_tgt, init_start_f, init_end_f, -search_frames, search_frames
    )

    # Step 2: 小節単位で追従し、先の数小節で明確に別オフセットが勝つ境界のみを抽出
    # (bar_start, bar_end_excl, lag_frames)
    raw_segments: list[tuple[int, int, int]] = []
    cur_start_bar = 0
    lag_diff_thresh = max(4, round(0.08 * sr / hop_length))  # 80ms 以上の変化のみ別区間
    min_seg_bars = 4
    bar_idx = first_active_bar + 1
    while bar_idx < num_bars:
        if bar_idx - cur_start_bar < min_seg_bars:
            bar_idx += 1
            continue

        win_end_bar = min(num_bars, bar_idx + 4)
        w_s = bar_idx * bar_frames
        w_e = win_end_bar * bar_frames
        if float(np.mean(rms_ref[w_s:w_e])) < rms_silence_thresh:
            bar_idx += 1
            continue

        cur_corr = _segment_similarity(feat_ref, feat_tgt, w_s, w_e, cur_lag)
        cand_lag, cand_corr = _find_best_lag(
            feat_ref, feat_tgt, w_s, w_e, -search_frames, search_frames
        )
        if abs(cand_lag - cur_lag) > lag_diff_thresh and (cand_corr - cur_corr) >= 0.08:
            # 次のまとまった区間（最大24小節、まず変化しない範囲）で新オフセットを精密再計算
            refine_end_bar = min(num_bars, bar_idx + 16)
            new_lag, _ = _find_best_lag(
                feat_ref,
                feat_tgt,
                w_s,
                refine_end_bar * bar_frames,
                cand_lag - 8,
                cand_lag + 8,
            )
            raw_segments.append((cur_start_bar, bar_idx, cur_lag))
            cur_start_bar = bar_idx
            cur_lag = new_lag
            bar_idx += min_seg_bars
            continue

        bar_idx += 1

    if num_bars > 0:
        raw_segments.append((cur_start_bar, num_bars, cur_lag))
    elif num_beats > 0:
        # 1小節未満の極短音声フォールバック
        only_lag, _ = _find_best_lag(
            feat_ref, feat_tgt, 0, n_ref_frames, -search_frames, search_frames
        )
        raw_segments.append((0, 1, only_lag))

    # Step 3: 拍単位での境界精密化（隣接ブロック間の境界 ±2小節を1拍ずつ評価）
    beat_lags = np.zeros(num_beats, dtype=np.int32)
    for b_s, b_e, lag in raw_segments:
        s_beat = min(num_beats, b_s * beats_per_bar)
        e_beat = min(num_beats, b_e * beats_per_bar)
        beat_lags[s_beat:e_beat] = lag

    refined_boundaries: list[int] = [0]
    for seg_i in range(1, len(raw_segments)):
        approx_beat = raw_segments[seg_i][0] * beats_per_bar
        lag_prev = raw_segments[seg_i - 1][2]
        lag_next = raw_segments[seg_i][2]
        search_span = min(2 * beats_per_bar, approx_beat)
        b_lo = max(refined_boundaries[-1] + beats_per_bar, approx_beat - search_span)
        b_hi = min(num_beats - beats_per_bar, approx_beat + search_span)
        best_split = approx_beat
        if b_lo < b_hi:
            best_gain = -1e9
            for split_b in range(b_lo, b_hi + 1):
                gain = 0.0
                for b in range(b_lo, b_hi + 1):
                    fs = b * frames_per_beat
                    fe = min(n_ref_frames, fs + frames_per_beat)
                    use_lag = lag_prev if b < split_b else lag_next
                    gain += _segment_similarity(feat_ref, feat_tgt, fs, fe, use_lag)
                if gain > best_gain:
                    best_gain = gain
                    best_split = split_b
        refined_boundaries.append(best_split)
    refined_boundaries.append(num_beats)

    # 拍ごとの確定オフセットを反映し、区間全体の精密相互相関で最終微調整
    final_segments: list[tuple[int, int, int]] = []
    for seg_i, (_, _, lag) in enumerate(raw_segments):
        sb = refined_boundaries[seg_i]
        eb = refined_boundaries[seg_i + 1]
        if eb <= sb:
            continue
        seg_sf = sb * frames_per_beat
        seg_ef = min(n_ref_frames, eb * frames_per_beat)
        # 冒頭無音小節をスキップして区間全体で精密再相関 (±100ms)
        active_sf = max(seg_sf, first_active_bar * bar_frames) if seg_i == 0 else seg_sf
        fine_span = round(0.10 * sr / hop_length)
        fine_lag, _ = _find_best_lag(
            feat_ref,
            feat_tgt,
            active_sf,
            seg_ef,
            lag - fine_span,
            lag + fine_span,
        )
        beat_lags[sb:eb] = fine_lag
        final_segments.append((sb, eb - 1, fine_lag))

    # 拍ごとのエントリと欠落区間を生成
    entries: list[BeatSyncEntry] = []
    missing_ranges: list[tuple[int, int]] = []
    cur_missing_start: int | None = None

    for b in range(num_beats):
        fs = b * frames_per_beat
        fe = min(n_ref_frames, fs + frames_per_beat)
        bar = b // beats_per_bar + 1
        beat_in_bar = b % beats_per_bar + 1
        ref_sec = round(b * beat_sec, 4)

        if fe - fs < 4 or float(np.mean(rms_ref[fs:fe])) < rms_silence_thresh:
            if cur_missing_start is not None:
                missing_ranges.append((cur_missing_start, b - 1))
                cur_missing_start = None
            entries.append(
                BeatSyncEntry(
                    beat_index=b,
                    bar=bar,
                    beat_in_bar=beat_in_bar,
                    ref_time_sec=ref_sec,
                    target_time_sec=None,
                    offset_ms=None,
                    similarity=0.0,
                    status="silence",
                )
            )
            continue

        lag_b = int(beat_lags[b])
        sim = _segment_similarity(feat_ref, feat_tgt, fs, fe, lag_b)
        off_sec = lag_b * hop_length / sr
        tgt_sec = round(max(0.0, ref_sec + off_sec), 4)
        offset_ms = round((tgt_sec - ref_sec) * 1000.0, 1)
        status = "missing" if sim < similarity_threshold else "matched"
        if status == "missing":
            if cur_missing_start is None:
                cur_missing_start = b
        else:
            if cur_missing_start is not None:
                missing_ranges.append((cur_missing_start, b - 1))
                cur_missing_start = None

        entries.append(
            BeatSyncEntry(
                beat_index=b,
                bar=bar,
                beat_in_bar=beat_in_bar,
                ref_time_sec=ref_sec,
                target_time_sec=None if status == "missing" else tgt_sec,
                offset_ms=None if status == "missing" else offset_ms,
                similarity=round(max(0.0, sim), 3),
                status=status,
            )
        )

    if cur_missing_start is not None:
        missing_ranges.append((cur_missing_start, num_beats - 1))
    missing_ranges = [(s_b, e_b) for s_b, e_b in missing_ranges if (e_b - s_b + 1) >= beats_per_bar]

    # Step 4: SyncBlock の構築（第1ブロックは先頭 0 から切らずに全体を移動）
    blocks: list[SyncBlock] = []
    for seg_i, (sb, eb, lag) in enumerate(final_segments):
        off_sample = round((lag * hop_length / sr) * sample_rate)
        if seg_i == 0:
            # 先頭ブロックはターゲット先頭(0)を切り離さずそのまま移動する
            if off_sample < 0:
                tgt_sample = 0
                ref_sample = -off_sample
            else:
                tgt_sample = off_sample
                ref_sample = 0
        else:
            ref_sample = round(sb * beat_sec * sample_rate)
            tgt_sample = max(0, ref_sample + off_sample)

        if blocks and tgt_sample <= blocks[-1].target_start_sample:
            continue
        blocks.append(
            SyncBlock(
                start_beat=sb,
                end_beat=eb,
                target_start_sample=tgt_sample,
                ref_start_sample=ref_sample,
                offset_samples=off_sample,
            )
        )

    matched_count = sum(1 for e in entries if e.status == "matched")
    missing_count = sum(1 for e in entries if e.status == "missing")
    targets_desc = ", ".join(
        f"{name}(id:{tid})" for tid, name in zip(target_track_ids, target_track_names, strict=True)
    )
    lines = [
        f"基準: {ref_track_name} (id:{ref_track_id}) / 対象セット: {targets_desc}",
        f"総拍数: {len(entries)} | マッチ: {matched_count} 拍 | 欠落候補: {missing_count} 拍",
        f"同期ブロック数: {len(blocks)} | 欠落区間数: {len(missing_ranges)}",
        "--- ブロック詳細 (小節.拍: ズレ量 -> 目標位置) ---",
    ]
    for blk in blocks[:30]:
        bar = blk.start_beat // beats_per_bar + 1
        beat = blk.start_beat % beats_per_bar + 1
        ms = round((blk.offset_samples / sample_rate) * 1000.0, 1)
        lines.append(
            f"  小節 {bar}.{beat} (Beat {blk.start_beat + 1}..{blk.end_beat + 1}): "
            f"ズレ {ms:+.1f} ms → sample {blk.ref_start_sample}"
        )
    if len(blocks) > 30:
        lines.append(f"  ... 他 {len(blocks) - 30} ブロック")
    if missing_ranges:
        lines.append("--- 欠落区間 ---")
        for s_b, e_b in missing_ranges[:10]:
            lines.append(
                f"  Beat {s_b + 1}..{e_b + 1} "
                f"(小節 {s_b // beats_per_bar + 1}.{s_b % beats_per_bar + 1} 〜 "
                f"{e_b // beats_per_bar + 1}.{e_b % beats_per_bar + 1})"
            )

    plan = SyncPlan(
        ref_track_id=ref_track_id,
        ref_track_name=ref_track_name,
        target_track_ids=list(target_track_ids),
        target_track_names=list(target_track_names),
        sample_rate=sample_rate,
        bpm=bpm,
        beats_per_bar=beats_per_bar,
        entries=entries,
        blocks=blocks,
        missing_ranges=missing_ranges,
        summary_text="\n".join(lines),
        ref_audio_path=str(ref_audio_path),
    )

    out_json = (work_dir or CACHE_DIR).resolve() / "sync_plan.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps(
            {
                "ref_track_id": plan.ref_track_id,
                "target_track_ids": plan.target_track_ids,
                "bpm": plan.bpm,
                "sample_rate": plan.sample_rate,
                "ref_audio_path": plan.ref_audio_path,
                "blocks": [asdict(b) for b in plan.blocks],
                "missing_ranges": plan.missing_ranges,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return plan


def _estimate_beat_grid_error_ticks(
    abs_beats_list: list[float], *, division: float = 1.0
) -> tuple[float, int]:
    """ノートの絶対拍位置から外れ値を除いたグリッドズレ平均(ticks)と採用ノート数を返す。"""
    if not abs_beats_list or division <= 0.0:
        return 0.0, 0
    step_ticks = TICKS_PER_QUARTER * division
    max_err_ticks = min(120.0, step_ticks * 0.25)
    near_grid_ticks = [
        (b - round(b / division) * division) * TICKS_PER_QUARTER
        for b in abs_beats_list
        if abs(b - round(b / division) * division) * TICKS_PER_QUARTER <= max_err_ticks
    ]
    if len(near_grid_ticks) < 3:
        return 0.0, len(near_grid_ticks)

    arr = np.asarray(near_grid_ticks, dtype=np.float64)
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    cutoff = max(25.0, 2.0 * 1.4826 * mad)
    inliers = arr[np.abs(arr - med) <= cutoff]
    if len(inliers) == 0:
        return 0.0, 0
    return float(np.mean(inliers)), int(len(inliers))


def _estimate_audio_onset_error_sec(
    note_times_sec: list[float], ref_onset_times: np.ndarray
) -> tuple[float, int]:
    """MIDI ノート時刻と基準オーディオのオンセット時刻の差(外れ値除外平均秒)を返す。"""
    if not note_times_sec or len(ref_onset_times) == 0:
        return 0.0, 0
    diffs: list[float] = []
    for nt in note_times_sec:
        idx = int(np.searchsorted(ref_onset_times, nt))
        best_d = 999.0
        for j in (idx - 1, idx):
            if 0 <= j < len(ref_onset_times):
                d = nt - float(ref_onset_times[j])
                if abs(d) < abs(best_d):
                    best_d = d
        if abs(best_d) <= 0.06:
            diffs.append(best_d)
    if len(diffs) < 3:
        return 0.0, len(diffs)

    arr = np.asarray(diffs, dtype=np.float64)
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    cutoff = max(0.015, 2.0 * 1.4826 * mad)
    inliers = arr[np.abs(arr - med) <= cutoff]
    if len(inliers) == 0:
        return 0.0, 0
    return float(np.mean(inliers)), int(len(inliers))


def refine_sync_by_beat_average(
    client: SoundCraftClient,
    plan: SyncPlan,
    *,
    refine_mode: str = "audio_onset",
    log_cb: Callable[[str], None] | None = None,
) -> int:
    """同期後の各ブロックについて、オーディオオンセット基準または拍グリッド平均で位置を微調整する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if refine_mode == "none":
        return 0

    ref_onset_times: np.ndarray | None = None
    if refine_mode == "audio_onset":
        cand_path = Path(plan.ref_audio_path) if plan.ref_audio_path else CACHE_DIR / "sync_ref.wav"
        if cand_path.is_file():
            y_ref, sr_onset = librosa.load(str(cand_path), sr=22050, mono=True)
            ref_onset_times = librosa.onset.onset_detect(
                y=y_ref, sr=sr_onset, hop_length=128, units="time", backtrack=True
            )
        else:
            log(
                "[微調整] 基準オーディオが見つからないため "
                "4分音符グリッド基準へフォールバックします。"
            )
            refine_mode = "grid_quarter"

    grid_divisions = {
        "grid_quarter": 1.0,
        "grid_eighth": 0.5,
        "grid_16th": 0.25,
    }

    session = client.session_inspect("summary")
    sr = int(session.get("sample_rate", plan.sample_rate))
    tempo_events = _parse_tempo_events(session)
    tracks_by_id = {int(t["id"]): t for t in session.get("tracks", []) if "id" in t}
    beat_samples = (60.0 / max(20.0, plan.bpm)) * sr

    # トラックごとのクリップ情報を取得
    track_clips: dict[int, list[dict[str, Any]]] = {}
    for tid in plan.target_track_ids:
        tr = tracks_by_id.get(tid) or client.track_inspect(tid)
        track_clips[tid] = tr.get("clips", [])

    adjusted_clips = 0
    used_per_track: dict[int, set[int]] = {tid: set() for tid in plan.target_track_ids}

    for blk_idx, blk in enumerate(sorted(plan.blocks, key=lambda b: b.ref_start_sample), start=1):
        r_start = blk.ref_start_sample
        r_end = r_start + max(1, round((blk.end_beat - blk.start_beat + 1) * beat_samples))

        blk_clips: list[tuple[int, dict[str, Any]]] = []
        abs_beats_list: list[float] = []

        for tid in plan.target_track_ids:
            candidates = [
                c for c in track_clips.get(tid, []) if int(c["id"]) not in used_per_track[tid]
            ]
            if not candidates:
                continue

            def _score(c: dict[str, Any], rs: int = r_start, re: int = r_end) -> tuple[int, int]:
                cs = int(c.get("start", 0))
                ce = int(c.get("end", cs + int(c.get("length", 0))))
                return (max(0, min(ce, re) - max(cs, rs)), -abs(cs - rs))

            matched = max(candidates, key=_score)
            cid = int(matched["id"])
            used_per_track[tid].add(cid)
            blk_clips.append((tid, matched))

            c_start = int(matched.get("start", 0))
            tr_kind = str((tracks_by_id.get(tid) or {}).get("kind", ""))
            if tr_kind in {"instrument", "midi"}:
                clip_start_beats = _sample_to_beats(c_start, tempo_events, sr)
                notes_res = client.execute("midi.notes", {"clip": cid})
                notes = notes_res if isinstance(notes_res, list) else notes_res.get("notes", [])
                for note in notes:
                    start_ticks = int(note.get("start", note.get("start_ticks", 0)))
                    abs_beats_list.append(clip_start_beats + start_ticks / TICKS_PER_QUARTER)

        err_sec = 0.0
        inlier_count = 0
        detail_label = ""
        if refine_mode == "audio_onset" and ref_onset_times is not None:
            note_times_sec = [
                _beats_to_sample(b, tempo_events, sr) / float(sr) for b in abs_beats_list
            ]
            err_sec, inlier_count = _estimate_audio_onset_error_sec(note_times_sec, ref_onset_times)
            if not (0.002 <= abs(err_sec) <= 0.050) or inlier_count == 0:
                continue
            detail_label = f"オーディオオンセット差 {err_sec * 1000.0:+.1f} ms"
        else:
            division = grid_divisions.get(refine_mode, 1.0)
            mean_err_ticks, inlier_count = _estimate_beat_grid_error_ticks(
                abs_beats_list, division=division
            )
            if not (5.0 <= abs(mean_err_ticks) <= 100.0) or inlier_count == 0:
                continue
            local_bpm = tempo_events[0][1]
            for at_s, t_bpm in tempo_events:
                if at_s <= r_start:
                    local_bpm = t_bpm
                else:
                    break
            err_sec = (mean_err_ticks / TICKS_PER_QUARTER) * (60.0 / local_bpm)
            detail_label = f"拍グリッド差 {err_sec * 1000.0:+.1f} ms ({mean_err_ticks:+.1f} ticks)"

        delta_samples = -round(err_sec * sr)
        if delta_samples == 0:
            continue

        for _tid, clip in blk_clips:
            cid = int(clip["id"])
            cur_start = int(clip.get("start", 0))
            new_to = max(0, cur_start + delta_samples)
            client.execute("edit.move_clips", {"clips": [cid], "to": int(new_to)})
            adjusted_clips += 1

        bar = blk.start_beat // plan.beats_per_bar + 1
        beat = blk.start_beat % plan.beats_per_bar + 1
        log(
            f"[微調整] ブロック {blk_idx} (小節 {bar}.{beat}): "
            f"{detail_label} (有効ノート {inlier_count} 個) → {-err_sec * 1000.0:+.1f} ms 補正"
        )

    return adjusted_clips


SYNC_UNDO_HISTORY_PATH = CACHE_DIR / "sync_undo_history.json"
MAX_SYNC_UNDO_HISTORY = 20


def load_sync_undo_history(
    history_path: Path = SYNC_UNDO_HISTORY_PATH,
) -> list[dict[str, Any]]:
    """保存済みのトラック同期 Undo 履歴リストを古い順で読み込む。"""
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [entry for entry in data if isinstance(entry, dict)]
    except (OSError, json.JSONDecodeError):
        return []
    return []


def _save_sync_undo_history(
    history: list[dict[str, Any]],
    history_path: Path = SYNC_UNDO_HISTORY_PATH,
) -> None:
    history_path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = history[-MAX_SYNC_UNDO_HISTORY:]
    history_path.write_text(
        json.dumps(trimmed, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def get_latest_sync_undo_summary(
    history_path: Path = SYNC_UNDO_HISTORY_PATH,
) -> tuple[bool, str]:
    """元に戻せる同期履歴の有無と、UI 表示用の要約文字列を返す。"""
    history = load_sync_undo_history(history_path)
    if not history:
        return False, ""
    latest = history[-1]
    tracks = latest.get("tracks", [])
    names = ", ".join(str(t.get("track_name", f"Track {t.get('track_id')}")) for t in tracks)
    ts = str(latest.get("timestamp", ""))
    return True, f"{names} ({ts} / 履歴 {len(history)}件)"


def _create_sync_undo_snapshot(
    client: SoundCraftClient,
    target_track_ids: list[int],
    *,
    history_path: Path = SYNC_UNDO_HISTORY_PATH,
    log_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """同期編集前に各対象トラックのプレイリストを複製バックアップして履歴へ記録する。"""
    history = load_sync_undo_history(history_path)
    stamp = time.strftime("%H:%M:%S")
    entry_seq = len(history) + 1
    track_entries: list[dict[str, Any]] = []

    for tid in target_track_ids:
        tr = client.track_inspect(tid)
        track_name = str(tr.get("name", f"Track {tid}"))
        pre_playlist = str(tr.get("playlist") or track_name)
        pre_clip_count = len(tr.get("clips", []))
        backup_name = f"同期前 ({stamp} #{entry_seq})"

        client.execute(
            "track.playlist_duplicate",
            {"tracks": [tid], "name": backup_name},
        )
        # duplicate 後は新しいバックアップ側がアクティブになるため、
        # 元のプレイリストへ戻してから同期編集を適用する
        client.execute(
            "track.playlist_select",
            {"tracks": [tid], "name": pre_playlist},
        )
        track_entries.append(
            {
                "track_id": int(tid),
                "track_name": track_name,
                "pre_playlist": pre_playlist,
                "backup_playlist": backup_name,
                "pre_clip_count": pre_clip_count,
            }
        )

    entry: dict[str, Any] = {
        "id": f"{time.strftime('%Y%m%d_%H%M%S')}_{entry_seq}",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "tracks": track_entries,
    }
    history.append(entry)
    _save_sync_undo_history(history, history_path)
    if log_cb is not None:
        names = ", ".join(str(t["track_name"]) for t in track_entries)
        log_cb(f"同期前の状態をバックアップしました（{names} / 元に戻す履歴 {len(history)} 件）。")
    return entry


def restore_last_sync(
    client: SoundCraftClient,
    *,
    history_path: Path = SYNC_UNDO_HISTORY_PATH,
    log_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """直前の同期反映で変更された対象トラックを、同期前プレイリストへ復元する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    history = load_sync_undo_history(history_path)
    if not history:
        raise ValueError(
            "元に戻せる同期履歴がありません。先に「SoundCraft に同期を反映」を"
            "実行した後に利用してください。"
        )

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    entry = history[-1]
    track_specs = entry.get("tracks", [])
    if not track_specs:
        raise ValueError(
            "同期バックアップ情報に復元対象トラックが含まれていません。"
            "手動で SoundCraft のプレイリストから「同期前 (...)」を選択してください。"
        )

    session = client.session_inspect("summary")
    existing_ids = {int(t["id"]) for t in session.get("tracks", []) if "id" in t}
    missing = [
        f"{t.get('track_name', '?')} (id:{t.get('track_id')})"
        for t in track_specs
        if int(t.get("track_id", -1)) not in existing_ids
    ]
    if missing:
        raise ValueError(
            "現在の SoundCraft セッションに対象トラックが見つからないため復元できません: "
            + ", ".join(missing)
            + "。\n別プロジェクトを開いている場合は、"
            "元のセッションを開き直してから再試行してください。"
        )

    restored: list[str] = []
    for spec in track_specs:
        tid = int(spec["track_id"])
        track_name = str(spec.get("track_name", f"Track {tid}"))
        backup_name = str(spec["backup_playlist"])
        pre_clips = int(spec.get("pre_clip_count", 0))
        try:
            client.execute(
                "track.playlist_select",
                {"tracks": [tid], "name": backup_name},
            )
        except Exception as exc:
            raise ValueError(
                f"トラック {track_name} (id:{tid}) のバックアッププレイリスト「{backup_name}」"
                f"への切り替えに失敗しました ({exc})。SoundCraft 上で対象トラックのプレイリストが"
                "削除されていないか確認してください。"
            ) from exc
        restored.append(track_name)
        log(
            f"トラック {tid} ({track_name}): 「{backup_name}」へ復元しました"
            f"（元のクリップ数: {pre_clips}）"
        )

    client.execute("edit.select", {"clips": [], "tracks": [], "start": 0, "end": 0})
    history.pop()
    _save_sync_undo_history(history, history_path)
    ts = str(entry.get("timestamp", ""))
    log(
        f"同期の復元完了: {', '.join(restored)} を {ts} 実行前の状態へ戻しました"
        f"（残りの元に戻す履歴: {len(history)} 件）。"
    )
    return {
        "restored_tracks": restored,
        "timestamp": ts,
        "remaining_count": len(history),
    }


def apply_sync_plan(
    client: SoundCraftClient,
    plan: SyncPlan,
    *,
    refine_to_beat: bool | None = None,
    refine_mode: str = "audio_onset",
    log_cb: Callable[[str], None] | None = None,
    history_path: Path = SYNC_UNDO_HISTORY_PATH,
) -> int:
    """Dry-Run で作成した同期計画に基づき、全対象トラックへ同期編集を適用する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not plan.blocks:
        raise ValueError("反映する同期ブロックがありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    _create_sync_undo_snapshot(
        client,
        plan.target_track_ids,
        history_path=history_path,
        log_cb=log_cb,
    )

    ordered_blocks = sorted(plan.blocks, key=lambda b: b.target_start_sample)
    # 先頭ブロックは先頭(0)を切り離さずにそのまま移動するため、2番目以降の境界のみ分割する
    split_points = sorted(
        {blk.target_start_sample for blk in ordered_blocks[1:] if blk.target_start_sample > 0}
    )
    total_moved = 0

    for target_tid in plan.target_track_ids:
        for pt in split_points:
            client.execute(
                "edit.separate",
                {"tracks": [target_tid], "at": int(pt)},
            )

        tr = client.track_inspect(target_tid)
        clips = tr.get("clips", [])
        used_clip_ids: set[int] = set()
        assignments: list[tuple[SyncBlock, int, int]] = []

        beat_samples = (60.0 / max(20.0, plan.bpm)) * plan.sample_rate
        for blk in sorted(plan.blocks, key=lambda b: b.target_start_sample):
            candidates = [c for c in clips if int(c["id"]) not in used_clip_ids]
            if not candidates:
                continue
            t_start = blk.target_start_sample
            t_end = t_start + max(1, round((blk.end_beat - blk.start_beat + 1) * beat_samples))

            def _clip_score(
                c: dict[str, Any], ts: int = t_start, te: int = t_end
            ) -> tuple[int, int]:
                c_start = int(c.get("start", 0))
                c_end = int(c.get("end", c_start + int(c.get("length", 0))))
                overlap = max(0, min(c_end, te) - max(c_start, ts))
                dist = abs(c_start - ts)
                return (overlap, -dist)

            matched_clip = max(candidates, key=_clip_score)
            cid = int(matched_clip["id"])
            used_clip_ids.add(cid)
            assignments.append((blk, cid, int(matched_clip.get("start", 0))))

        # 左へ詰めるブロックは先頭から、右へ送るブロックは末尾から移動して重なりを防ぐ
        left_moves = [
            (b, cid, c_start)
            for b, cid, c_start in assignments
            if b.offset_samples > int(plan.sample_rate * 0.005)
        ]
        right_moves = [
            (b, cid, c_start)
            for b, cid, c_start in reversed(assignments)
            if b.offset_samples < -int(plan.sample_rate * 0.005)
        ]

        moved_for_track = 0
        for blk, clip_id, c_start in left_moves + right_moves:
            delta = blk.ref_start_sample - blk.target_start_sample
            target_to = max(0, c_start + delta)
            client.execute(
                "edit.move_clips",
                {"clips": [clip_id], "to": int(target_to)},
            )
            moved_for_track += 1

        total_moved += moved_for_track
        log(f"トラック {target_tid}: {len(split_points)} 箇所分割 / {moved_for_track} クリップ移動")

    effective_mode = "none" if refine_to_beat is False else refine_mode
    if effective_mode != "none":
        refine_sync_by_beat_average(client, plan, refine_mode=effective_mode, log_cb=log_cb)

    client.execute("edit.select", {"clips": [], "tracks": [], "start": 0, "end": 0})
    log(
        f"同期反映完了: 計 {len(plan.target_track_ids)} トラック "
        f"({total_moved} クリップ) を同期しました。"
    )
    return total_moved
