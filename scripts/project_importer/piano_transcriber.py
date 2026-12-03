"""ピアノ演奏オーディオ (FLAC/WAV 等) をセッション拍グリッド同期 MIDI へ変換するモジュール。"""

from __future__ import annotations

import shutil
import urllib.request
from pathlib import Path
from typing import Any

import librosa
import mido
import numpy as np
import pretty_midi
import torch
from piano_transcription_inference import PianoTranscription
from piano_transcription_inference import sample_rate as AMT_SAMPLE_RATE

TICKS_PER_QUARTER = 960
AMT_WEIGHT_URL = (
    "https://zenodo.org/record/4034264/files/CRNN_note_F1%3D0.9677_pedal_F1%3D0.9186.pth?download=1"
)
DEFAULT_AMT_CHECKPOINT = (
    Path.home() / "piano_transcription_inference_data" / "note_F1=0.9677_pedal_F1=0.9186.pth"
)
_MIN_CHECKPOINT_BYTES = 160_000_000

# モジュール内でモデルインスタンスをキャッシュ（再ロードコストを回避）
_TRANSCRIPTOR_CACHE: dict[tuple[str, str], PianoTranscription] = {}


def ensure_amt_checkpoint(
    checkpoint_path: str | Path | None = None,
    *,
    log_cb: Any = None,
) -> Path:
    """AMT モデル重みファイルが未配置なら urllib で直接ダウンロードして返す（wget 非依存）。"""
    target = (
        Path(checkpoint_path).expanduser().resolve() if checkpoint_path else DEFAULT_AMT_CHECKPOINT
    )
    if target.is_file() and target.stat().st_size >= _MIN_CHECKPOINT_BYTES:
        return target

    if log_cb is not None:
        log_cb(f"PianoTranscription のモデル重み (~165MB) を取得中: {target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.part")
    req = urllib.request.Request(AMT_WEIGHT_URL, headers={"User-Agent": "soundcraft-scripts/1.0"})
    with urllib.request.urlopen(req, timeout=300) as resp, tmp_path.open("wb") as out_fh:
        shutil.copyfileobj(resp, out_fh, length=1024 * 256)
    if not tmp_path.is_file() or tmp_path.stat().st_size < _MIN_CHECKPOINT_BYTES:
        raise RuntimeError(f"モデル重みのダウンロードが不完全です: {tmp_path}")
    tmp_path.replace(target)
    if log_cb is not None:
        log_cb(f"モデル重みのダウンロードが完了しました: {target}")
    return target


def resolve_torch_device(preferred: str = "auto") -> str:
    """利用可能な PyTorch 演算デバイス ('cuda' / 'mps' / 'cpu') を返す。"""
    pref = preferred.strip().lower()
    if pref in {"cuda", "mps", "cpu"}:
        return pref
    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def get_transcriptor(
    *,
    device: str = "auto",
    checkpoint_path: str | Path | None = None,
    log_cb: Any = None,
) -> PianoTranscription:
    """PianoTranscription インスタンスを取得する（初回はチェックポイントをロード）。"""
    resolved_dev = resolve_torch_device(device)
    resolved_ckpt = ensure_amt_checkpoint(checkpoint_path, log_cb=log_cb)
    ckpt = str(resolved_ckpt)
    key = (resolved_dev, ckpt)
    if key not in _TRANSCRIPTOR_CACHE:
        kwargs: dict[str, Any] = {"device": resolved_dev, "checkpoint_path": ckpt}
        try:
            _TRANSCRIPTOR_CACHE[key] = PianoTranscription(**kwargs)
        except Exception:
            if resolved_dev != "cpu":
                kwargs["device"] = "cpu"
                _TRANSCRIPTOR_CACHE[("cpu", ckpt)] = PianoTranscription(**kwargs)
                return _TRANSCRIPTOR_CACHE[("cpu", ckpt)]
            raise
    return _TRANSCRIPTOR_CACHE[key]


def rewrite_midi_with_beat_tempo_map(
    source_midi_path: str | Path,
    beat_times: list[float] | np.ndarray,
    output_midi_path: str | Path,
    *,
    ticks_per_beat: int = TICKS_PER_QUARTER,
) -> Path:
    """採譜された実時間 MIDI を SoundCraft 拍グリッド (beat_times) に整列した SMF へ変換する。"""
    src = Path(source_midi_path).expanduser().resolve()
    out = Path(output_midi_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    beats = np.asarray(beat_times, dtype=np.float64)
    if len(beats) < 2:
        raise ValueError("拍グリッド変換には 2 つ以上の拍時刻が必要です。")

    pm = pretty_midi.PrettyMIDI(str(src))
    first_beat_sec = float(beats[0])
    beat_durs = np.diff(beats)
    tempo_us_list = [
        max(100_000, min(2_000_000, int(round(float(d) * 1_000_000)))) for d in beat_durs
    ]

    lead_measures = 1 if first_beat_sec > 0.005 else 0
    if lead_measures > 0:
        lead_beat_us = max(10_000, int(round((first_beat_sec / 4.0) * 1_000_000)))
        all_tempo_us = [lead_beat_us] * 4 + tempo_us_list
    else:
        all_tempo_us = tempo_us_list

    exact_beat_times = np.zeros(len(all_tempo_us) + 1, dtype=np.float64)
    if lead_measures == 0:
        exact_beat_times[0] = first_beat_sec
    for i, t_us in enumerate(all_tempo_us):
        exact_beat_times[i + 1] = exact_beat_times[i] + (t_us / 1_000_000.0)

    def time_to_tick(t_sec: float) -> int:
        if t_sec <= exact_beat_times[0]:
            return 0
        b_idx = int(np.searchsorted(exact_beat_times, t_sec, side="right")) - 1
        b_idx = max(0, min(b_idx, len(all_tempo_us) - 1))
        b_start = exact_beat_times[b_idx]
        b_dur = all_tempo_us[b_idx] / 1_000_000.0
        frac = (t_sec - b_start) / max(b_dur, 1e-6)
        return int(round((b_idx + frac) * ticks_per_beat))

    mid = mido.MidiFile(type=1, ticks_per_beat=ticks_per_beat)
    tempo_track = mido.MidiTrack()
    mid.tracks.append(tempo_track)
    tempo_track.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))

    prev_tick = 0
    prev_tempo = None
    for b_idx, tempo_us in enumerate(all_tempo_us):
        tick_pos = b_idx * ticks_per_beat
        if prev_tempo is None or abs(tempo_us - prev_tempo) >= 100:
            tempo_track.append(
                mido.MetaMessage("set_tempo", tempo=tempo_us, time=tick_pos - prev_tick)
            )
            prev_tick = tick_pos
            prev_tempo = tempo_us
    tempo_track.append(mido.MetaMessage("end_of_track", time=0))

    note_track = mido.MidiTrack()
    mid.tracks.append(note_track)
    note_track.append(mido.Message("program_change", program=0, channel=0, time=0))

    raw_events: list[tuple[int, int, str, int, int]] = []
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for cc in inst.control_changes:
            t_tick = time_to_tick(cc.time)
            raw_events.append((t_tick, 0, "control_change", int(cc.number), int(cc.value)))
        for note in inst.notes:
            s_tick = time_to_tick(note.start)
            e_tick = max(s_tick + 1, time_to_tick(note.end))
            pitch = int(np.clip(note.pitch, 0, 127))
            vel = int(np.clip(note.velocity, 1, 127))
            raw_events.append((s_tick, 2, "note_on", pitch, vel))
            raw_events.append((e_tick, 1, "note_off", pitch, 0))

    raw_events.sort(key=lambda x: (x[0], x[1], x[3]))
    prev_tick = 0
    for tick_pos, _, ev_type, p1, p2 in raw_events:
        delta = max(0, tick_pos - prev_tick)
        if ev_type == "control_change":
            note_track.append(
                mido.Message("control_change", channel=0, control=p1, value=p2, time=delta)
            )
        elif ev_type == "note_on":
            note_track.append(mido.Message("note_on", channel=0, note=p1, velocity=p2, time=delta))
        else:
            note_track.append(mido.Message("note_off", channel=0, note=p1, velocity=0, time=delta))
        prev_tick = tick_pos

    note_track.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(str(out))
    return out


def transcribe_piano_audio_to_midi(
    audio_path: str | Path,
    output_midi_path: str | Path,
    *,
    beat_times: list[float] | np.ndarray | None = None,
    checkpoint_path: str | Path | None = None,
    device: str = "auto",
    log_cb: Any = None,
) -> Path:
    """ピアノ演奏オーディオを AMT 採譜し、必要に応じて拍グリッド整列 MIDI を生成する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    src = Path(audio_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"採譜対象の音声ファイルが見つかりません: {src}")

    out = Path(output_midi_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    raw_out = out.with_name(f"{out.stem}_raw.mid") if beat_times is not None else out

    log(f"ピアノ音声を読み込み中 (AMT {AMT_SAMPLE_RATE}Hz): {src.name}")
    y, _ = librosa.load(str(src), sr=AMT_SAMPLE_RATE, mono=True)

    dev = resolve_torch_device(device)
    log(f"PianoTranscription 採譜を実行中 (device={dev})...")
    transcriptor = get_transcriptor(device=dev, checkpoint_path=checkpoint_path, log_cb=log)
    transcriptor.transcribe(y, str(raw_out))

    if beat_times is not None and len(beat_times) >= 2:
        log("採譜済み MIDI をセッションの拍グリッドへ整列中...")
        rewrite_midi_with_beat_tempo_map(raw_out, beat_times, out)
        log(f"拍整列済み MIDI を保存しました: {out.name}")
        return out

    log(f"採譜済み MIDI を保存しました: {raw_out.name}")
    return raw_out


def load_midi_notes_for_hand_split(midi_path: str | Path) -> list[dict[str, Any]]:
    """SMF (mido) から既存 hand_splitter.py 互換のノート辞書リストを読み込む。"""
    mid = mido.MidiFile(str(Path(midi_path).expanduser().resolve()))
    tpb = max(1, int(mid.ticks_per_beat))
    scale = float(TICKS_PER_QUARTER) / float(tpb)

    notes: list[dict[str, Any]] = []
    for tr in mid.tracks:
        abs_tick = 0
        active: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for msg in tr:
            abs_tick += int(msg.time)
            if msg.type == "note_on" and msg.velocity > 0:
                active.setdefault((msg.channel, msg.note), []).append((abs_tick, int(msg.velocity)))
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                key = (msg.channel, msg.note)
                if active.get(key):
                    s_t, vel = active[key].pop(0)
                    s_q = int(round(s_t * scale))
                    l_q = max(60, int(round((abs_tick - s_t) * scale)))
                    notes.append(
                        {
                            "abs_ticks": s_q,
                            "length_ticks": l_q,
                            "pitch": int(msg.note),
                            "velocity": vel,
                        }
                    )
    notes.sort(key=lambda n: (n["abs_ticks"], n["pitch"]))
    return notes
