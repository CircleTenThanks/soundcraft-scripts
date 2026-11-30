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

from scripts.common.soundcraft_client import SoundCraftClient

WORK_DIR = Path(__file__).resolve().parents[2] / "work"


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


def scale_tracks_midi_notes(
    client: SoundCraftClient,
    track_ids: list[int],
    factor: float = 2.0,
    *,
    log_cb: Callable[[str], None] | None = None,
) -> int:
    """指定された複数トラック内の全 MIDI クリップのノート開始位置・長さを factor 倍にする。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if factor <= 0:
        raise ValueError("倍率は 0 より大きい値を指定してください。")
    if not track_ids:
        raise ValueError("調整対象トラックが選択されていません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    total_edited = 0
    for track_id in track_ids:
        tr = client.track_inspect(track_id)
        if tr.get("kind") not in {"instrument", "midi"}:
            log(f"スキップ: トラック {track_id} は MIDI トラックではありません。")
            continue

        clips = tr.get("clips", [])
        track_edited = 0
        for clip in clips:
            clip_id = int(clip["id"])
            notes_res = client.execute("midi.notes", {"clip": clip_id})
            notes = notes_res if isinstance(notes_res, list) else notes_res.get("notes", [])
            indexed_notes = list(enumerate(notes))
            if factor >= 1.0:
                indexed_notes.reverse()
            for idx, note in indexed_notes:
                start_val = note.get("start", note.get("start_ticks", 0))
                length_val = note.get("length", note.get("length_ticks", 1))
                new_start = round(int(start_val) * factor)
                new_len = max(1, round(int(length_val) * factor))
                client.execute(
                    "midi.note_edit",
                    {
                        "clip": clip_id,
                        "index": idx,
                        "start_ticks": new_start,
                        "length_ticks": new_len,
                    },
                )
                track_edited += 1
        total_edited += track_edited
        log(f"トラック {track_id} の MIDI ノート {track_edited} 個を {factor} 倍に変換しました。")

    return total_edited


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
    raw = session.get("tempo", [])
    events: list[tuple[int, float]] = []
    for item in raw:
        at = int(item.get("at", 0))
        bpm = max(10.0, float(item.get("bpm", 120.0)))
        events.append((at, bpm))
    if not events:
        return [(0, 120.0)]
    events.sort(key=lambda x: x[0])
    if events[0][0] > 0:
        events.insert(0, (0, events[0][1]))
    return events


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
    base_work = (work_dir or WORK_DIR).resolve()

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
    search_beats: float = 4.0,
    similarity_threshold: float = 0.55,
    merge_tolerance_ms: float = 35.0,
    work_dir: Path | None = None,
) -> SyncPlan:
    """1 拍ごとの類似度を計測し、各拍のズレ量と欠落区間・同期ブロックを算出する。"""
    sr = 22050
    hop_length = 512
    y_ref, _ = librosa.load(str(ref_audio_path), sr=sr, mono=True)
    y_tgt, _ = librosa.load(str(target_audio_path), sr=sr, mono=True)

    feat_ref, rms_ref = _extract_beat_features(y_ref, sr, hop_length)
    feat_tgt, rms_tgt = _extract_beat_features(y_tgt, sr, hop_length)

    beat_sec = 60.0 / max(20.0, bpm)
    frames_per_beat = max(4, round(beat_sec * sr / hop_length))
    search_frames = max(frames_per_beat, round(search_beats * frames_per_beat))

    n_ref_frames = feat_ref.shape[1]
    n_tgt_frames = feat_tgt.shape[1]
    num_beats = n_ref_frames // frames_per_beat
    rms_silence_thresh = float(np.max(rms_ref) * 0.03) if len(rms_ref) > 0 else 0.0

    # DP（動的計画法）による区分的定数オフセット検出
    offset_step = 2
    offsets = np.arange(-search_frames, search_frames + 1, offset_step, dtype=np.int32)
    n_off = len(offsets)
    scores = np.full((num_beats, n_off), -0.5, dtype=np.float32)
    is_silent = np.zeros(num_beats, dtype=bool)

    for b in range(num_beats):
        f_start = b * frames_per_beat
        f_end = min(f_start + frames_per_beat, n_ref_frames)
        win_len = f_end - f_start
        if win_len < 4 or float(np.mean(rms_ref[f_start:f_end])) < rms_silence_thresh:
            is_silent[b] = True
            continue

        v_ref = feat_ref[:, f_start:f_end].reshape(-1)
        norm_ref = float(np.linalg.norm(v_ref))
        if norm_ref <= 1e-8:
            is_silent[b] = True
            continue
        v_ref = v_ref / norm_ref

        for oi, off in enumerate(offsets):
            pos = int(f_start + off)
            if pos < 0 or pos + win_len > n_tgt_frames:
                scores[b, oi] = -1.0
                continue
            if float(np.mean(rms_tgt[pos : pos + win_len])) < rms_silence_thresh * 0.5:
                scores[b, oi] = -0.3
                continue
            v_tgt = feat_tgt[:, pos : pos + win_len].reshape(-1)
            norm_tgt = float(np.linalg.norm(v_tgt))
            if norm_tgt <= 1e-8:
                scores[b, oi] = -0.3
                continue
            scores[b, oi] = float(np.dot(v_ref, v_tgt) / norm_tgt)

    dp = np.full((num_beats, n_off), -1e9, dtype=np.float64)
    prev = np.zeros((num_beats, n_off), dtype=np.int32)
    if num_beats > 0:
        if is_silent[0]:
            dp[0, :] = 0.0
        else:
            dp[0, :] = scores[0, :]

    # オフセットの急なジャンプにペナルティを課し、局所的な誤マッチによる細切れを防ぐ
    jump_penalty = 3.5
    for b in range(1, num_beats):
        if is_silent[b]:
            dp[b, :] = dp[b - 1, :]
            prev[b, :] = np.arange(n_off, dtype=np.int32)
            continue

        best_prev_idx = int(np.argmax(dp[b - 1]))
        best_prev_val = float(dp[b - 1, best_prev_idx])
        jump_base = best_prev_val - jump_penalty
        for oi in range(n_off):
            stay_val = float(dp[b - 1, oi])
            if stay_val >= jump_base:
                dp[b, oi] = stay_val + float(scores[b, oi])
                prev[b, oi] = oi
            else:
                dp[b, oi] = jump_base + float(scores[b, oi])
                prev[b, oi] = best_prev_idx

    path_oi = np.zeros(num_beats, dtype=np.int32)
    if num_beats > 0:
        path_oi[-1] = int(np.argmax(dp[-1]))
        for b in range(num_beats - 2, -1, -1):
            path_oi[b] = prev[b + 1, path_oi[b + 1]]

    entries: list[BeatSyncEntry] = []
    raw_statuses: list[str] = []
    for b in range(num_beats):
        bar = b // beats_per_bar + 1
        beat_in_bar = b % beats_per_bar + 1
        ref_sec = round(b * beat_sec, 4)

        if is_silent[b]:
            raw_statuses.append("silence")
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

        oi = int(path_oi[b])
        off_frames = int(offsets[oi])
        sim = float(scores[b, oi])
        off_sec = off_frames * hop_length / sr
        tgt_sec = round(max(0.0, ref_sec + off_sec), 4)
        offset_ms = round((tgt_sec - ref_sec) * 1000.0, 1)
        status = "missing" if sim < similarity_threshold else "matched"
        raw_statuses.append(status)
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

    # 連続した同オフセット区間を大きなブロックに統合する（単発の欠落ノイズで分断しない）
    blocks: list[SyncBlock] = []
    missing_ranges: list[tuple[int, int]] = []
    cur_missing_start: int | None = None
    cur_block: SyncBlock | None = None

    for idx, ent in enumerate(entries):
        is_isolated_missing = (
            ent.status == "missing"
            and (idx == 0 or raw_statuses[idx - 1] != "missing")
            and (idx + 1 >= len(entries) or raw_statuses[idx + 1] != "missing")
        )
        if ent.status == "missing" and not is_isolated_missing:
            if cur_missing_start is None:
                cur_missing_start = ent.beat_index
            if cur_block is not None:
                blocks.append(cur_block)
                cur_block = None
            continue

        if cur_missing_start is not None:
            missing_ranges.append((cur_missing_start, ent.beat_index - 1))
            cur_missing_start = None

        if ent.status == "silence":
            continue

        oi = int(path_oi[ent.beat_index])
        off_frames = int(offsets[oi])
        off_sample = round((off_frames * hop_length / sr) * sample_rate)
        ref_sample = round(ent.ref_time_sec * sample_rate)
        tgt_sample = max(0, ref_sample + off_sample)
        off_ms_exact = (off_sample / sample_rate) * 1000.0

        if cur_block is None:
            cur_block = SyncBlock(
                start_beat=ent.beat_index,
                end_beat=ent.beat_index,
                target_start_sample=tgt_sample,
                ref_start_sample=ref_sample,
                offset_samples=off_sample,
            )
        else:
            prev_off_ms = (cur_block.offset_samples / sample_rate) * 1000.0
            if abs(off_ms_exact - prev_off_ms) <= merge_tolerance_ms and (
                ent.beat_index == cur_block.end_beat + 1 or is_isolated_missing
            ):
                cur_block = SyncBlock(
                    start_beat=cur_block.start_beat,
                    end_beat=ent.beat_index,
                    target_start_sample=cur_block.target_start_sample,
                    ref_start_sample=cur_block.ref_start_sample,
                    offset_samples=cur_block.offset_samples,
                )
            else:
                blocks.append(cur_block)
                cur_block = SyncBlock(
                    start_beat=ent.beat_index,
                    end_beat=ent.beat_index,
                    target_start_sample=tgt_sample,
                    ref_start_sample=ref_sample,
                    offset_samples=off_sample,
                )

    if cur_missing_start is not None and entries:
        missing_ranges.append((cur_missing_start, entries[-1].beat_index))
    if cur_block is not None:
        blocks.append(cur_block)

    # 同じオフセットのまま途中で低類似度区間を挟んで分断されたブロック同士を統合する
    merged_blocks: list[SyncBlock] = []
    for blk in blocks:
        if merged_blocks:
            prev_blk = merged_blocks[-1]
            prev_ms = (prev_blk.offset_samples / sample_rate) * 1000.0
            cur_ms = (blk.offset_samples / sample_rate) * 1000.0
            if abs(cur_ms - prev_ms) <= merge_tolerance_ms:
                merged_blocks[-1] = SyncBlock(
                    start_beat=prev_blk.start_beat,
                    end_beat=blk.end_beat,
                    target_start_sample=prev_blk.target_start_sample,
                    ref_start_sample=prev_blk.ref_start_sample,
                    offset_samples=prev_blk.offset_samples,
                )
                continue
        merged_blocks.append(blk)
    # 1小節未満の短い孤立ブロックや開始位置が逆転したブロックを除去し、単調増加を保証する
    filtered_blocks: list[SyncBlock] = []
    for blk in merged_blocks:
        beat_len = blk.end_beat - blk.start_beat + 1
        if len(merged_blocks) > 1 and beat_len < beats_per_bar:
            continue
        if filtered_blocks and blk.target_start_sample <= filtered_blocks[-1].target_start_sample:
            continue
        filtered_blocks.append(blk)
    blocks = filtered_blocks if filtered_blocks else merged_blocks

    # 各ブロック全体のオンセット強度同士で精密相互相関(fine_hop=128 ≒ 5.8ms)を行い量子化誤差を解消
    if blocks:
        fine_hop = 128
        fine_onset_ref = librosa.onset.onset_strength(y=y_ref, sr=sr, hop_length=fine_hop)
        fine_onset_tgt = librosa.onset.onset_strength(y=y_tgt, sr=sr, hop_length=fine_hop)
        fine_search = round(0.08 * sr / fine_hop)  # ±80ms
        refined_blocks: list[SyncBlock] = []
        for blk in blocks:
            r_s0 = round((blk.ref_start_sample / sample_rate) * sr / fine_hop)
            blk_len_sec = (blk.end_beat - blk.start_beat + 1) * beat_sec
            r_len = max(16, round(blk_len_sec * sr / fine_hop))
            r_s1 = min(len(fine_onset_ref), r_s0 + r_len)
            seg_len = r_s1 - r_s0
            if seg_len >= 16:
                ref_seg = fine_onset_ref[r_s0:r_s1]
                rough_off_fine = round((blk.offset_samples / sample_rate) * sr / fine_hop)
                best_off_fine = rough_off_fine
                best_corr = -1.0
                ref_norm = float(np.linalg.norm(ref_seg))
                if ref_norm > 1e-8:
                    for off_f in range(
                        rough_off_fine - fine_search, rough_off_fine + fine_search + 1
                    ):
                        t_s0 = r_s0 + off_f
                        t_s1 = t_s0 + seg_len
                        if t_s0 < 0 or t_s1 > len(fine_onset_tgt):
                            continue
                        tgt_seg = fine_onset_tgt[t_s0:t_s1]
                        t_norm = float(np.linalg.norm(tgt_seg))
                        if t_norm <= 1e-8:
                            continue
                        corr = float(np.dot(ref_seg, tgt_seg) / (ref_norm * t_norm))
                        if corr > best_corr:
                            best_corr = corr
                            best_off_fine = off_f
                new_off_sample = round((best_off_fine * fine_hop / sr) * sample_rate)
                new_tgt_start = max(0, blk.ref_start_sample + new_off_sample)
                if not refined_blocks or new_tgt_start > refined_blocks[-1].target_start_sample:
                    refined_blocks.append(
                        SyncBlock(
                            start_beat=blk.start_beat,
                            end_beat=blk.end_beat,
                            target_start_sample=new_tgt_start,
                            ref_start_sample=blk.ref_start_sample,
                            offset_samples=new_off_sample,
                        )
                    )
                    continue
            refined_blocks.append(blk)
        blocks = refined_blocks

    # 1小節(beats_per_bar)以上の連続欠落のみを欠落区間として報告する
    missing_ranges = [(s_b, e_b) for s_b, e_b in missing_ranges if (e_b - s_b + 1) >= beats_per_bar]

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
    )

    out_json = (work_dir or WORK_DIR).resolve() / "sync_plan.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps(
            {
                "ref_track_id": plan.ref_track_id,
                "target_track_ids": plan.target_track_ids,
                "bpm": plan.bpm,
                "sample_rate": plan.sample_rate,
                "blocks": [asdict(b) for b in plan.blocks],
                "missing_ranges": plan.missing_ranges,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return plan


def _estimate_beat_grid_error_ticks(abs_beats_list: list[float]) -> tuple[float, int]:
    """ノートの絶対拍位置から外れ値を除いた拍ズレ平均(ticks)と採用ノート数を返す。"""
    if not abs_beats_list:
        return 0.0, 0
    # 裏拍や半拍ズレを除外し、拍頭付近(±120 ticks ≒ ±0.125拍)のノートだけを対象にする
    near_beat_ticks = [
        (b - round(b)) * TICKS_PER_QUARTER
        for b in abs_beats_list
        if abs(b - round(b)) * TICKS_PER_QUARTER <= 120.0
    ]
    if len(near_beat_ticks) < 3:
        return 0.0, len(near_beat_ticks)

    arr = np.asarray(near_beat_ticks, dtype=np.float64)
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    cutoff = max(35.0, 2.0 * 1.4826 * mad)
    inliers = arr[np.abs(arr - med) <= cutoff]
    if len(inliers) == 0:
        return 0.0, 0
    return float(np.mean(inliers)), int(len(inliers))


def refine_sync_by_beat_average(
    client: SoundCraftClient,
    plan: SyncPlan,
    *,
    log_cb: Callable[[str], None] | None = None,
) -> int:
    """同期後の各ブロックについて拍からのズレ(外れ値除外平均)分だけ全体位置を微調整する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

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
            clip_start_beats = _sample_to_beats(c_start, tempo_events, sr)
            notes_res = client.execute("midi.notes", {"clip": cid})
            notes = notes_res if isinstance(notes_res, list) else notes_res.get("notes", [])
            for note in notes:
                start_ticks = int(note.get("start", note.get("start_ticks", 0)))
                abs_beats_list.append(clip_start_beats + start_ticks / TICKS_PER_QUARTER)

        mean_err_ticks, inlier_count = _estimate_beat_grid_error_ticks(abs_beats_list)
        if not (5.0 <= abs(mean_err_ticks) <= 100.0) or inlier_count == 0:
            continue

        # ブロック先頭付近のテンポでサンプル補正量を算出
        local_bpm = tempo_events[0][1]
        for at_s, t_bpm in tempo_events:
            if at_s <= r_start:
                local_bpm = t_bpm
            else:
                break
        err_sec = (mean_err_ticks / TICKS_PER_QUARTER) * (60.0 / local_bpm)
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
            f"拍ズレ平均 {err_sec * 1000.0:+.1f} ms ({mean_err_ticks:+.1f} ticks, "
            f"有効ノート {inlier_count} 個) → {-err_sec * 1000.0:+.1f} ms 補正"
        )

    return adjusted_clips


def apply_sync_plan(
    client: SoundCraftClient,
    plan: SyncPlan,
    *,
    refine_to_beat: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> int:
    """Dry-Run で作成した同期計画に基づき、全対象トラックへ同期編集を適用する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not plan.blocks:
        raise ValueError("反映する同期ブロックがありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    split_points = sorted(
        {blk.target_start_sample for blk in plan.blocks if blk.target_start_sample > 0}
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

    if refine_to_beat:
        refine_sync_by_beat_average(client, plan, log_cb=log_cb)

    client.execute("edit.select", {"clips": [], "tracks": [], "start": 0, "end": 0})
    log(
        f"同期反映完了: 計 {len(plan.target_track_ids)} トラック "
        f"({total_moved} クリップ) を同期しました。"
    )
    return total_moved
