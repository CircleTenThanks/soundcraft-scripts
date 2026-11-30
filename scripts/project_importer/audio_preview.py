"""楽曲（FLAC）とクリック音（メトロノーム）を個別音量でリアルタイム試聴するプレーヤー。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QIODevice, QObject, QTimer, Signal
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
        self._cursor = 0
        self._music_volume = 0.75
        self._click_volume = 0.85
        self._music_muted = False
        self._click_muted = False
        self._playing = False

        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(20)
        self._pump_timer.timeout.connect(self._on_pump)

    def load_audio(self, audio_path: str | Path, beat_times: list[float]) -> None:
        """FLAC 等の音声ファイルを読み込み、拍位置に合わせてクリック音を生成する。"""
        self.stop()
        data, sr = sf.read(str(Path(audio_path).expanduser().resolve()), dtype="float32")
        if data.ndim > 1:
            data = np.mean(data, axis=1)
        self._sample_rate = int(sr)
        self._music = data.astype(np.float32)
        self._click = _build_click_track(len(self._music), self._sample_rate, beat_times)
        self._cursor = 0
        if self._sink is not None:
            self._sink.deleteLater()
            self._sink = None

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
        """再生を停止する。"""
        self._pump_timer.stop()
        if self._sink is not None:
            self._sink.stop()
        self._io = None
        if self._playing:
            self._playing = False
            self.playingChanged.emit(False)

    def seek(self, seconds: float) -> None:
        """再生位置を移動する。"""
        if len(self._music) == 0:
            return
        target = int(max(0.0, seconds) * self._sample_rate)
        self._cursor = min(target, len(self._music))
        self.positionChanged.emit(self._cursor / float(self._sample_rate))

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
            pcm = np.clip(mixed, -1.0, 1.0).astype(np.float32).tobytes()
            written = self._io.write(pcm)
            if written > 0:
                self._cursor += written // 4

        self.positionChanged.emit(self._cursor / float(self._sample_rate))
        if self._cursor >= len(self._music) and self._sink.bytesFree() >= self._sink.bufferSize():
            self.stop()
