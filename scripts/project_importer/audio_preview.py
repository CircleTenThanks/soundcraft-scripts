"""楽曲（FLAC）とクリック音（メトロノーム）を個別音量でリアルタイム試聴するプレーヤー。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices


def _build_click_track(
    num_samples: int,
    sample_rate: int,
    beat_times: list[float],
) -> np.ndarray:
    """拍位置配列からクリック音（メトロノーム）波形を生成する。"""
    click = np.zeros(num_samples, dtype=np.float32)
    dur = int(0.035 * sample_rate)
    t = np.arange(dur, dtype=np.float32) / float(sample_rate)
    env = np.exp(-t * 90.0)
    accent_pulse = (np.sin(2.0 * np.pi * 1100.0 * t) * env * 0.9).astype(np.float32)
    normal_pulse = (np.sin(2.0 * np.pi * 780.0 * t) * env * 0.65).astype(np.float32)

    for idx, beat_sec in enumerate(beat_times):
        start = int(beat_sec * sample_rate)
        if start < 0 or start >= num_samples:
            continue
        pulse = accent_pulse if (idx % 4 == 0) else normal_pulse
        end = min(start + dur, num_samples)
        click[start:end] += pulse[: end - start]

    return np.clip(click, -1.0, 1.0)


class AudioClickPreviewPlayer(QObject):
    """楽曲＋クリック音の個別音量調節付き試聴プレーヤー。"""

    positionChanged = Signal(float)
    playingChanged = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._sink: QAudioSink | None = None
        self._io: QIODevice | None = None
        self._sample_rate = 44100
        self._music = np.zeros(0, dtype=np.float32)
        self._click = np.zeros(0, dtype=np.float32)
        self._overlay = np.zeros(0, dtype=np.float32)
        self._cursor = 0
        self._last_emitted_sec = -1.0
        self._music_volume = 0.75
        self._click_volume = 0.85
        self._music_muted = False
        self._click_muted = False
        self._overlay_enabled = False
        self._overlay_volume = 0.75
        self._playing = False
        self._last_emitted_sec = -1.0

        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(20)
        self._pump_timer.timeout.connect(self._on_pump)

    def is_playing(self) -> bool:
        """現在再生中かどうかを返す。"""
        return self._playing

    @staticmethod
    def prepare_audio_buffers(
        audio_path: str | Path,
        beat_times: list[float],
        on_stage: Any = None,
    ) -> tuple[int, np.ndarray, np.ndarray]:
        """音声ファイルのデコードとクリック波形生成をスレッドセーフに事前実行する。"""
        if callable(on_stage):
            on_stage(0.05)
        resolved = str(Path(audio_path).expanduser().resolve())
        with sf.SoundFile(resolved) as f:
            sr = int(f.samplerate)
            total_frames = int(len(f))
            if total_frames <= 0:
                music = np.zeros(0, dtype=np.float32)
            else:
                chunk_frames = max(65536, total_frames // 8)
                chunks: list[np.ndarray] = []
                read_frames = 0
                while True:
                    block = f.read(frames=chunk_frames, dtype="float32", always_2d=True)
                    if len(block) == 0:
                        break
                    chunks.append(block)
                    read_frames += len(block)
                    if callable(on_stage):
                        on_stage(0.05 + 0.70 * min(1.0, read_frames / total_frames))
                if chunks:
                    data = np.concatenate(chunks, axis=0)
                    music = (
                        np.mean(data, axis=1).astype(np.float32)
                        if data.shape[1] > 1
                        else data[:, 0].astype(np.float32)
                    )
                else:
                    music = np.zeros(0, dtype=np.float32)
        if callable(on_stage):
            on_stage(0.80)
        click = _build_click_track(len(music), sr, beat_times)
        if callable(on_stage):
            on_stage(1.0)
        return sr, music, click

    def apply_preloaded_audio(self, sample_rate: int, music: np.ndarray, click: np.ndarray) -> None:
        """事前デコード済みの音声・クリック波形をプレイヤーへ適用する。"""
        self.stop()
        self._sample_rate = int(sample_rate)
        self._music = music
        self._click = click
        self._cursor = 0
        self._last_emitted_sec = -1.0
        if self._sink is not None:
            self._sink.deleteLater()
            self._sink = None

    def load_audio(self, audio_path: str | Path, beat_times: list[float]) -> None:
        """FLAC 等の音声ファイルを読み込み、拍位置に合わせてクリック音を生成する。"""
        sr, music, click = self.prepare_audio_buffers(audio_path, beat_times)
        self.apply_preloaded_audio(sr, music, click)

    def update_beats(self, beat_times: list[float]) -> None:
        """拍位置調整後にクリック音トラックだけを再生成する。"""
        if len(self._music) == 0:
            return
        self._click = _build_click_track(len(self._music), self._sample_rate, beat_times)

    def set_music_volume(self, volume: float, muted: bool) -> None:
        """楽曲側の音量とミュート状態を更新する。"""
        self._music_volume = max(0.0, min(1.0, volume))
        self._music_muted = muted

    def set_click_volume(self, volume: float, muted: bool) -> None:
        """クリック音側の音量とミュート状態を更新する。"""
        self._click_volume = max(0.0, min(1.0, volume))
        self._click_muted = muted

    @staticmethod
    def prepare_chord_overlay_buffer(
        num_samples: int,
        sample_rate: int,
        events: list[tuple[float, float, list[int]]],
        on_stage: Any = None,
    ) -> np.ndarray:
        """コード区間リストから和音オーバーレイ波形をスレッドセーフに構築する。"""
        if num_samples <= 0 or sample_rate <= 0:
            return np.zeros(0, dtype=np.float32)
        overlay = np.zeros(num_samples, dtype=np.float32)
        total = max(1, len(events))
        report_step = max(1, total // 10)
        for idx, (start_sec, end_sec, pitches) in enumerate(events):
            if pitches and end_sec > start_sec:
                s_idx = int(max(0.0, start_sec) * sample_rate)
                e_idx = int(min(num_samples / float(sample_rate), end_sec) * sample_rate)
                if e_idx > s_idx and s_idx < num_samples:
                    dur = min(2.5, max(0.15, (e_idx - s_idx) / float(sample_rate)))
                    wave = synthesize_piano_chord(
                        pitches, duration_sec=dur, sample_rate=sample_rate
                    )
                    copy_len = min(len(wave), e_idx - s_idx, num_samples - s_idx)
                    overlay[s_idx : s_idx + copy_len] += wave[:copy_len]
            if callable(on_stage) and ((idx + 1) % report_step == 0 or idx + 1 == total):
                on_stage((idx + 1) / total)
        return np.clip(overlay, -1.0, 1.0)

    def apply_preloaded_overlay(self, overlay: np.ndarray) -> None:
        """事前構築済みの和音オーバーレイ波形を適用する。"""
        self._overlay = overlay

    def set_chord_overlay(self, events: list[tuple[float, float, list[int]]]) -> None:
        """コード区間リストから同時再生用和音トラックを構築する。"""
        self._overlay = self.prepare_chord_overlay_buffer(
            len(self._music), self._sample_rate, events
        )

    def set_overlay_enabled(self, enabled: bool, volume: float | None = None) -> None:
        """コードプレビュー音の同時再生 ON/OFF と音量を切り替える。"""
        self._overlay_enabled = bool(enabled)
        if volume is not None:
            self._overlay_volume = max(0.0, min(1.0, float(volume)))

    def play(self, start_sec: float | None = None) -> None:
        """再生を開始する。"""
        if len(self._music) == 0:
            return
        if start_sec is not None:
            self.seek(start_sec)

        if self._sink is None:
            fmt = QAudioFormat()
            fmt.setSampleRate(self._sample_rate)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
            device = QMediaDevices.defaultAudioOutput()
            self._sink = QAudioSink(device, fmt, self)
            # バッファを約 100ms 程度に抑えて音量変更・シークの応答性を保つ
            self._sink.setBufferSize(int(self._sample_rate * 4 * 0.12))

        self._io = self._sink.start()
        if self._io is None:
            return

        self._playing = True
        self._on_pump()
        self._pump_timer.start()
        self.playingChanged.emit(True)

    def stop(self) -> None:
        """再生を一時停止・停止する（再生カーソルは保持）。"""
        self._pump_timer.stop()
        if self._sink is not None:
            self._sink.stop()
        self._io = None
        if self._playing:
            self._playing = False
            self.playingChanged.emit(False)
        self._last_emitted_sec = -1.0

    def pause(self) -> None:
        """再生を一時停止する（stop と同等に現在位置を保持）。"""
        self.stop()

    def seek(self, seconds: float) -> None:
        """再生位置を移動する。"""
        if len(self._music) == 0:
            return
        target = int(max(0.0, seconds) * self._sample_rate)
        self._cursor = min(target, len(self._music))
        cur_sec = self._cursor / float(self._sample_rate)
        self._last_emitted_sec = cur_sec
        self.positionChanged.emit(cur_sec)

    def _on_pump(self) -> None:
        if self._sink is None or self._io is None:
            return

        free_bytes = self._sink.bytesFree()
        frames = free_bytes // 4
        if frames > 0 and self._cursor < len(self._music):
            end = min(self._cursor + frames, len(self._music))
            m_gain = 0.0 if self._music_muted else self._music_volume
            c_gain = 0.0 if self._click_muted else self._click_volume
            mixed = self._music[self._cursor : end] * m_gain
            if len(self._click) >= end:
                mixed = mixed + self._click[self._cursor : end] * c_gain
            if self._overlay_enabled and len(self._overlay) >= end:
                mixed = mixed + self._overlay[self._cursor : end] * self._overlay_volume
            pcm = np.clip(mixed, -1.0, 1.0).astype(np.float32).tobytes()
            written = self._io.write(pcm)
            if written > 0:
                self._cursor += written // 4

        cur_sec = self._cursor / float(self._sample_rate)
        self._last_emitted_sec = cur_sec
        self.positionChanged.emit(cur_sec)
        if self._cursor >= len(self._music) and self._sink.bytesFree() >= self._sink.bufferSize():
            self.stop()


def synthesize_piano_chord(
    midi_pitches: list[int],
    duration_sec: float = 1.25,
    sample_rate: int = 44100,
) -> np.ndarray:
    """MIDI ピッチ列からピアノ風の倍音付き和音波形 (float32) を合成する。"""
    n_samples = max(1, int(duration_sec * sample_rate))
    mix = np.zeros(n_samples, dtype=np.float32)
    if not midi_pitches:
        return mix

    t_all = np.arange(n_samples, dtype=np.float32) / float(sample_rate)
    harmonics = ((1.0, 1.0), (2.0, 0.42), (3.0, 0.18), (4.0, 0.07))

    for idx, pitch in enumerate(midi_pitches):
        # わずかなアルペジオ感 (12ms ずつ) で弾いたときの聴き分けやすさを向上
        onset = int(idx * 0.012 * sample_rate)
        if onset >= n_samples:
            continue
        t = t_all[: n_samples - onset]
        freq = 440.0 * (2.0 ** ((float(pitch) - 69.0) / 12.0))
        attack = np.minimum(1.0, t / 0.008)
        decay = np.exp(-t * 3.4)
        tone = np.zeros_like(t)
        for mult, amp in harmonics:
            if freq * mult < sample_rate * 0.45:
                tone += amp * np.sin(2.0 * np.pi * freq * mult * t)
        mix[onset:] += tone * attack * decay

    peak = float(np.max(np.abs(mix))) if mix.size > 0 else 0.0
    if peak > 0.0:
        mix = (mix / peak) * 0.45
    return np.clip(mix, -1.0, 1.0).astype(np.float32)


class ChordPreviewPlayer(QObject):
    """コードクリック時の即時ピアノ和音試聴プレーヤー。"""

    def __init__(self, parent: QObject | None = None, sample_rate: int = 44100) -> None:
        super().__init__(parent)
        self._sample_rate = sample_rate
        self._sink: QAudioSink | None = None
        self._buffer: QBuffer | None = None
        self._byte_array: QByteArray | None = None

    def play_pitches(self, midi_pitches: list[int], duration_sec: float = 1.25) -> None:
        """指定された MIDI ピッチ群の和音を即座に再生する。"""
        self.stop()
        if not midi_pitches:
            return

        wave = synthesize_piano_chord(
            midi_pitches, duration_sec=duration_sec, sample_rate=self._sample_rate
        )
        self._byte_array = QByteArray(wave.tobytes())
        self._buffer = QBuffer(self._byte_array, self)
        self._buffer.open(QIODevice.OpenModeFlag.ReadOnly)

        if self._sink is None:
            fmt = QAudioFormat()
            fmt.setSampleRate(self._sample_rate)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
            device = QMediaDevices.defaultAudioOutput()
            self._sink = QAudioSink(device, fmt, self)
            self._sink.setBufferSize(int(self._sample_rate * 4 * 0.15))

        self._sink.start(self._buffer)

    def stop(self) -> None:
        """再生中の和音プレビューを停止する。"""
        if self._sink is not None:
            self._sink.stop()
        if self._buffer is not None:
            self._buffer.close()
            self._buffer.deleteLater()
            self._buffer = None
        self._byte_array = None
