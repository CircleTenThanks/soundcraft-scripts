"""FLAC テンポ解析・拍位置手動調整・クリック試聴用の QObject ブリッジ。"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.tempo_analyzer import (
    AudioAnalysisResult,
    TempoEvent,
    analyze_flac_tempo,
    apply_tempo_events_to_soundcraft,
    compute_tempo_events,
    retrack_beats_from_anchor,
)


class TempoAnalysisBridge(QObject):
    """FLAC テンポ解析と拍位置調整 UI を管理するブリッジ。"""

    analysisChanged = Signal()
    tempoEventsChanged = Signal()
    playbackChanged = Signal()
    volumeChanged = Signal()
    busyChanged = Signal()
    paramsChanged = Signal()

    _analysisDone = Signal(object, str)
    _applyFinished = Signal()

    def __init__(
        self,
        log_callback: Any,
        get_port_callback: Any,
        get_flac_callback: Any,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._get_port = get_port_callback
        self._get_flac = get_flac_callback

        self._duration_sec = 0.0
        self._waveform_peaks: list[float] = []
        self._beat_times: list[float] = []
        self._tempo_events: list[TempoEvent] = []
        self._tempo_event_labels: list[str] = []
        self._onset_env: Any = None
        self._sample_rate = 22050
        self._hop_length = 256
        self._last_drag_index = -1
        self._last_drag_sec = 0.0

        self._change_threshold_bpm = 2.0
        self._min_stable_beats = 4
        self._smooth_window = 5
        self._enable_trend_tracking = True

        self._music_volume = 0.75
        self._music_muted = False
        self._click_volume = 0.85
        self._click_muted = False
        self._playhead_sec = 0.0
        self._playing = False
        self._busy = False

        self._player = AudioClickPreviewPlayer(self)
        self._player.positionChanged.connect(self._on_player_pos)
        self._player.playingChanged.connect(self._on_player_state)
        self._player.set_music_volume(self._music_volume, self._music_muted)
        self._player.set_click_volume(self._click_volume, self._click_muted)

        self._analysisDone.connect(self._on_analysis_done)
        self._applyFinished.connect(self._on_apply_finished)

    @Slot(float)
    def _on_player_pos(self, sec: float) -> None:
        self._playhead_sec = sec
        self.playbackChanged.emit()

    @Slot(bool)
    def _on_player_state(self, playing: bool) -> None:
        self._playing = playing
        self.playbackChanged.emit()

    @Slot(object, str)
    def _on_analysis_done(self, result: AudioAnalysisResult | None, flac_path: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        if result is None:
            return

        self._duration_sec = result.duration_sec
        self._waveform_peaks = result.waveform_peaks
        self._beat_times = list(result.beat_times)
        self._tempo_events = list(result.tempo_events)
        self._onset_env = result.onset_env
        self._sample_rate = result.sample_rate
        self._hop_length = result.hop_length
        self._last_drag_index = -1
        self._rebuild_event_labels()
        self.analysisChanged.emit()
        self.tempoEventsChanged.emit()

        try:
            self._player.load_audio(flac_path, self._beat_times)
        except Exception as exc:
            self._log_cb(f"試聴用音声の読み込みに失敗しました: {exc}")

        self._log_cb(
            f"テンポ解析完了: 拍数 {len(self._beat_times)} 件 / "
            f"テンポイベント {len(self._tempo_events)} 件"
        )

    @Slot()
    def _on_apply_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    def _rebuild_event_labels(self) -> None:
        labels: list[str] = []
        for idx, ev in enumerate(self._tempo_events):
            tag = " [漸減/加速]" if ev.is_trend else ""
            mins = int(ev.time_sec // 60)
            secs = ev.time_sec % 60.0
            labels.append(
                f"{idx + 1}. {mins:02d}:{secs:05.2f} "
                f"(Beat {ev.beat_index + 1}) → {ev.bpm:.2f} BPM{tag}"
            )
        self._tempo_event_labels = labels

    def _recompute_events(self) -> None:
        if len(self._beat_times) < 2:
            return
        self._tempo_events = compute_tempo_events(
            self._beat_times,
            change_threshold_bpm=self._change_threshold_bpm,
            min_stable_beats=self._min_stable_beats,
            smooth_window=self._smooth_window,
            enable_trend_tracking=self._enable_trend_tracking,
        )
        self._rebuild_event_labels()
        self.tempoEventsChanged.emit()

    @Property(float, notify=analysisChanged)
    def durationSec(self) -> float:
        return self._duration_sec

    @Property("QVariantList", notify=analysisChanged)
    def waveformPeaks(self) -> list[float]:
        return self._waveform_peaks

    @Property("QVariantList", notify=analysisChanged)
    def beatTimes(self) -> list[float]:
        return self._beat_times

    @Property("QStringList", notify=tempoEventsChanged)
    def tempoEventLabels(self) -> list[str]:
        return self._tempo_event_labels

    @Property(float, notify=paramsChanged)
    def changeThresholdBpm(self) -> float:
        return self._change_threshold_bpm

    @changeThresholdBpm.setter
    def changeThresholdBpm(self, value: float) -> None:
        val = max(0.5, min(20.0, float(value)))
        if self._change_threshold_bpm != val:
            self._change_threshold_bpm = val
            self.paramsChanged.emit()
            self._recompute_events()

    @Property(int, notify=paramsChanged)
    def minStableBeats(self) -> int:
        return self._min_stable_beats

    @minStableBeats.setter
    def minStableBeats(self, value: int) -> None:
        val = max(1, min(32, int(value)))
        if self._min_stable_beats != val:
            self._min_stable_beats = val
            self.paramsChanged.emit()
            self._recompute_events()

    @Property(int, notify=paramsChanged)
    def smoothWindow(self) -> int:
        return self._smooth_window

    @smoothWindow.setter
    def smoothWindow(self, value: int) -> None:
        val = max(1, min(15, int(value)))
        if self._smooth_window != val:
            self._smooth_window = val
            self.paramsChanged.emit()
            self._recompute_events()

    @Property(bool, notify=paramsChanged)
    def enableTrendTracking(self) -> bool:
        return self._enable_trend_tracking

    @enableTrendTracking.setter
    def enableTrendTracking(self, value: bool) -> None:
        if self._enable_trend_tracking != value:
            self._enable_trend_tracking = value
            self.paramsChanged.emit()
            self._recompute_events()

    @Property(float, notify=volumeChanged)
    def musicVolume(self) -> float:
        return self._music_volume

    @musicVolume.setter
    def musicVolume(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if self._music_volume != val:
            self._music_volume = val
            self._player.set_music_volume(self._music_volume, self._music_muted)
            self.volumeChanged.emit()

    @Property(bool, notify=volumeChanged)
    def musicMuted(self) -> bool:
        return self._music_muted

    @musicMuted.setter
    def musicMuted(self, value: bool) -> None:
        if self._music_muted != value:
            self._music_muted = value
            self._player.set_music_volume(self._music_volume, self._music_muted)
            self.volumeChanged.emit()

    @Property(float, notify=volumeChanged)
    def clickVolume(self) -> float:
        return self._click_volume

    @clickVolume.setter
    def clickVolume(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if self._click_volume != val:
            self._click_volume = val
            self._player.set_click_volume(self._click_volume, self._click_muted)
            self.volumeChanged.emit()

    @Property(bool, notify=volumeChanged)
    def clickMuted(self) -> bool:
        return self._click_muted

    @clickMuted.setter
    def clickMuted(self, value: bool) -> None:
        if self._click_muted != value:
            self._click_muted = value
            self._player.set_click_volume(self._click_volume, self._click_muted)
            self.volumeChanged.emit()

    @Property(float, notify=playbackChanged)
    def playheadSec(self) -> float:
        return self._playhead_sec

    @Property(bool, notify=playbackChanged)
    def playing(self) -> bool:
        return self._playing

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Slot()
    def analyzeFlac(self) -> None:
        """FLAC ファイルを解析して拍位置とテンポイベントを算出する。"""
        if self._busy:
            return
        flac_path = str(self._get_flac()).strip()
        if not flac_path:
            self._log_cb("エラー: 先に「素材インポート」タブまたは FLAC パスを指定してください。")
            return

        self._player.stop()
        self._busy = True
        self.busyChanged.emit()
        self._log_cb(f"FLAC テンポ解析を開始します: {flac_path}")

        thresh = self._change_threshold_bpm
        min_beats = self._min_stable_beats
        win = self._smooth_window
        trend = self._enable_trend_tracking

        def worker() -> None:
            try:
                res = analyze_flac_tempo(
                    flac_path,
                    change_threshold_bpm=thresh,
                    min_stable_beats=min_beats,
                    smooth_window=win,
                    enable_trend_tracking=trend,
                )
                self._analysisDone.emit(res, flac_path)
            except Exception as exc:
                self._log_cb(f"テンポ解析エラー: {exc}")
                self._analysisDone.emit(None, flac_path)

        threading.Thread(target=worker, daemon=True).start()

    @Slot(int, float)
    def moveBeat(self, index: int, new_sec: float) -> None:
        """指定拍とそれ以降のすべての拍を連動してシフトし、テンポイベントを更新する。"""
        if not (0 <= index < len(self._beat_times)):
            return
        old_sec = self._beat_times[index]
        clamped = max(0.0, min(self._duration_sec, float(new_sec)))
        delta = clamped - old_sec
        if delta == 0.0:
            return

        for i in range(index, len(self._beat_times)):
            shifted = max(0.0, min(self._duration_sec, self._beat_times[i] + delta))
            self._beat_times[i] = round(shifted, 4)

        self._beat_times.sort()
        self._last_drag_index = index
        self._last_drag_sec = round(clamped, 4)
        self.analysisChanged.emit()
        self._recompute_events()

    @Slot()
    def commitBeatEdits(self) -> None:
        """ドラッグ完了時にアンカー拍以降を再ビート検出し、クリック音を更新する。"""
        if 0 <= self._last_drag_index < len(self._beat_times) and self._onset_env is not None:
            idx = self._last_drag_index
            self._beat_times = retrack_beats_from_anchor(
                self._beat_times,
                idx,
                self._last_drag_sec,
                duration_sec=self._duration_sec,
                onset_env=self._onset_env,
                sample_rate=self._sample_rate,
                hop_length=self._hop_length,
            )
            self._last_drag_index = -1
            self.analysisChanged.emit()
            self._recompute_events()
            self._log_cb(
                f"拍 {idx + 1} を基準に後続を再ビート検出しました（計 {len(self._beat_times)} 拍）"
            )
        self._player.update_beats(self._beat_times)

    @Slot(float)
    def addBeat(self, sec: float) -> None:
        """指定時刻に拍を追加する。"""
        if self._duration_sec <= 0:
            return
        clamped = round(max(0.0, min(self._duration_sec, float(sec))), 4)
        self._beat_times.append(clamped)
        self._beat_times.sort()
        self.analysisChanged.emit()
        self._recompute_events()
        self._player.update_beats(self._beat_times)

    @Slot(int)
    def removeBeat(self, index: int) -> None:
        """指定インデックスの拍を削除する。"""
        if not (0 <= index < len(self._beat_times)) or len(self._beat_times) <= 2:
            return
        self._beat_times.pop(index)
        self.analysisChanged.emit()
        self._recompute_events()
        self._player.update_beats(self._beat_times)

    @Slot()
    def togglePlayback(self) -> None:
        """クリック音付き試聴の再生・停止を切り替える。"""
        if self._playing:
            self._player.stop()
        else:
            self._player.play()

    @Slot(float)
    def seekTo(self, sec: float) -> None:
        """試聴再生位置をシークする。"""
        self._player.seek(sec)

    @Slot()
    def applyTempoTrackToSoundCraft(self) -> None:
        """調整済みテンポイベント列を SoundCraft のテンポトラックへ反映する。"""
        if self._busy:
            return
        if not self._tempo_events:
            self._log_cb("エラー: 先に FLAC のテンポ解析を実行してください。")
            return

        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())
        events = list(self._tempo_events)

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_tempo_events_to_soundcraft(client, events, log_cb=self._log_cb)
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"テンポトラック反映エラー: {exc}")
            finally:
                self._applyFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
