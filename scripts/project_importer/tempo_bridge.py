"""FLAC テンポ解析・テンポトラック・拍子トラック・クリック試聴用ブリッジ。"""

from __future__ import annotations

import contextlib
import copy
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.tempo_analyzer import (
    AudioAnalysisResult,
    TempoMarker,
    analyze_flac_tempo,
    apply_tempo_markers_to_soundcraft,
    detect_segment_average_bpm,
    rebuild_grid_from_markers,
)
from scripts.project_importer.track_sync import _bounce_single_track


class TempoAnalysisBridge(QObject):
    """音声テンポ解析・テンポトラック・1拍目ベース調整 UI を管理するブリッジ。"""

    tracksChanged = Signal()
    selectedAudioTrackChanged = Signal()
    analysisChanged = Signal()
    markersChanged = Signal()
    selectedMarkerChanged = Signal()
    timeSignatureChanged = Signal()
    playbackChanged = Signal()
    volumeChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _analysisDone = Signal(object, str)
    _applyFinished = Signal()
    _deferredAudioReady = Signal(int, object, object)
    _deferredRestoreFinished = Signal()

    def __init__(
        self,
        log_callback: Any,
        get_port_callback: Any,
        get_flac_callback: Any,
        ui_log_callback: Any = None,
        undo_manager: UndoRedoManager | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._get_port = get_port_callback
        self._get_flac = get_flac_callback
        self._log_ui_cb = ui_log_callback
        self._undo_manager: UndoRedoManager = undo_manager or UndoRedoManager()
        self._drag_before_snapshot: dict[str, Any] | None = None
        self._pre_analysis_snapshot: dict[str, Any] | None = None

        self._audio_tracks: list[dict[str, Any]] = []
        self._audio_track_labels: list[str] = ["(オーディオトラック未取得)"]
        self._selected_audio_track_index = 0

        saved = get_ui_section("tempo")
        self._restoring = True
        self._restored_audio_track_id: int | None = (
            int(saved["selected_audio_track_id"])
            if saved.get("selected_audio_track_id") is not None
            else None
        )
        self._audio_path: str = str(saved.get("audio_path", ""))

        self._duration_sec = float(saved.get("duration_sec", 0.0))
        self._waveform_peaks: list[float] = [
            float(x) for x in saved.get("waveform_peaks", []) if isinstance(x, (int, float))
        ]
        self._raw_beat_times: list[float] = [
            float(x) for x in saved.get("raw_beat_times", []) if isinstance(x, (int, float))
        ]
        self._beat_times: list[float] = [
            float(x) for x in saved.get("beat_times", []) if isinstance(x, (int, float))
        ]

        self._ts_numerator = int(saved.get("ts_numerator", 4))
        self._ts_denominator = int(saved.get("ts_denominator", 4))

        restored_markers: list[TempoMarker] = []
        for m in saved.get("markers", []):
            if isinstance(m, dict):
                restored_markers.append(
                    TempoMarker(
                        bar_index=int(m.get("bar_index", 0)),
                        time_sec=float(m.get("time_sec", 0.0)),
                        bpm=float(m.get("bpm", 120.0)),
                        gradual_transition=bool(m.get("gradual_transition", False)),
                        is_locked=bool(m.get("is_locked", False)),
                    )
                )
        # 初期状態: 一番左に削除不可の四角マーカーを 1 つ設置
        self._markers: list[TempoMarker] = restored_markers or [
            TempoMarker(
                bar_index=0, time_sec=0.0, bpm=120.0, gradual_transition=False, is_locked=True
            )
        ]
        sel_m = int(saved.get("selected_marker_index", 0))
        self._selected_marker_index = sel_m if 0 <= sel_m < len(self._markers) else 0

        self._music_volume = float(saved.get("music_volume", 0.75))
        self._music_muted = bool(saved.get("music_muted", False))
        self._click_volume = float(saved.get("click_volume", 0.85))
        self._click_muted = bool(saved.get("click_muted", False))
        self._playhead_sec = 0.0
        self._playing = False
        self._busy = False

        self._player = AudioClickPreviewPlayer(self)
        self._player.positionChanged.connect(self._on_player_pos)
        self._player.playingChanged.connect(self._on_player_state)
        self._player.set_music_volume(self._music_volume, self._music_muted)
        self._player.set_click_volume(self._click_volume, self._click_muted)

        self._restoring = False
        self._deferred_done_cb: Any = None

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._analysisDone.connect(self._on_analysis_done)
        self._applyFinished.connect(self._on_apply_finished)
        self._deferredAudioReady.connect(self._on_deferred_audio_ready)
        self._deferredRestoreFinished.connect(self._on_deferred_restore_finished)
        self.analysisChanged.connect(self._save_state)
        self.markersChanged.connect(self._save_state)
        self.selectedMarkerChanged.connect(self._save_state)
        self.timeSignatureChanged.connect(self._save_state)
        self.volumeChanged.connect(self._save_state)
        self.selectedAudioTrackChanged.connect(self._save_state)

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        sel_tid: int | None = None
        if 0 <= self._selected_audio_track_index < len(self._audio_tracks):
            sel_tid = int(self._audio_tracks[self._selected_audio_track_index]["id"])
        elif self._restored_audio_track_id is not None:
            sel_tid = self._restored_audio_track_id
        update_ui_section(
            "tempo",
            {
                "selected_audio_track_id": sel_tid,
                "audio_path": self._audio_path,
                "duration_sec": self._duration_sec,
                "waveform_peaks": self._waveform_peaks,
                "raw_beat_times": self._raw_beat_times,
                "beat_times": self._beat_times,
                "ts_numerator": self._ts_numerator,
                "ts_denominator": self._ts_denominator,
                "markers": [
                    {
                        "bar_index": m.bar_index,
                        "time_sec": m.time_sec,
                        "bpm": m.bpm,
                        "gradual_transition": m.gradual_transition,
                        "is_locked": m.is_locked,
                    }
                    for m in self._markers
                ],
                "selected_marker_index": self._selected_marker_index,
                "music_volume": self._music_volume,
                "music_muted": self._music_muted,
                "click_volume": self._click_volume,
                "click_muted": self._click_muted,
            },
        )

    def restoreDeferredState(self, on_done: Any = None, on_progress: Any = None) -> None:
        """起動表示後に重い音声デコードとクリック波形生成をバックグラウンドで復元する。"""
        self._deferred_done_cb = on_done
        audio_path = self._audio_path
        beat_times = list(self._beat_times)
        if not (audio_path and beat_times):
            self._on_deferred_restore_finished()
            return

        def worker() -> None:
            try:
                if Path(audio_path).is_file():

                    def on_stage(frac: float) -> None:
                        if callable(on_progress):
                            pct = round(min(1.0, frac / 0.75) * 100)
                            msg = (
                                f"テンポ解析の音声をデコード中 ({pct}%)..."
                                if frac < 0.78
                                else "テンポクリック波形を生成中..."
                            )
                            on_progress(frac * 0.95, msg)

                    sr, music, click = AudioClickPreviewPlayer.prepare_audio_buffers(
                        audio_path, beat_times, on_stage=on_stage
                    )
                    self._deferredAudioReady.emit(sr, music, click)
            except Exception:
                pass
            finally:
                self._deferredRestoreFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot(int, object, object)
    def _on_deferred_audio_ready(self, sr: int, music: Any, click: Any) -> None:
        self._player.apply_preloaded_audio(sr, music, click)

    @Slot()
    def _on_deferred_restore_finished(self) -> None:
        cb = self._deferred_done_cb
        self._deferred_done_cb = None
        if callable(cb):
            cb()

    @Slot(list)
    def _on_tracks_loaded(self, tracks: list[dict[str, Any]]) -> None:
        prev_tid: int | None = None
        if 0 <= self._selected_audio_track_index < len(self._audio_tracks):
            prev_tid = int(self._audio_tracks[self._selected_audio_track_index]["id"])
        elif self._restored_audio_track_id is not None:
            prev_tid = self._restored_audio_track_id

        self._audio_tracks = tracks
        if tracks:
            self._audio_track_labels = [f"{t['name']} (id:{t['id']})" for t in tracks]
            keep_idx = (
                next((i for i, t in enumerate(tracks) if int(t["id"]) == prev_tid), 0)
                if prev_tid is not None
                else 0
            )
            self._selected_audio_track_index = keep_idx
        else:
            fallback_flac = str(self._get_flac()).strip()
            if fallback_flac:
                self._audio_track_labels = [f"[ローカル] {Path(fallback_flac).name}"]
            else:
                self._audio_track_labels = ["(オーディオトラックなし)"]
            self._selected_audio_track_index = 0
        self.tracksChanged.emit()
        self.selectedAudioTrackChanged.emit()
        self._log_cb(f"テンポ解析タブ用オーディオトラック一覧を取得しました（{len(tracks)} 件）。")

    @Slot(float)
    def _on_player_pos(self, sec: float) -> None:
        self._playhead_sec = sec
        self.playbackChanged.emit()

    @Slot(bool)
    def _on_player_state(self, playing: bool) -> None:
        self._playing = playing
        self.playbackChanged.emit()

    def _capture_undo_state(self) -> dict[str, Any]:
        return {
            "ts_numerator": int(self._ts_numerator),
            "ts_denominator": int(self._ts_denominator),
            "markers": copy.deepcopy(self._markers),
            "selected_marker_index": int(self._selected_marker_index),
            "duration_sec": float(self._duration_sec),
            "waveform_peaks": list(self._waveform_peaks),
            "raw_beat_times": list(self._raw_beat_times),
            "beat_times": list(self._beat_times),
            "audio_path": str(self._audio_path),
        }

    def _restore_undo_state(self, snap: dict[str, Any]) -> None:
        prev_path = str(self._audio_path)
        self._ts_numerator = int(snap.get("ts_numerator", 4))
        self._ts_denominator = int(snap.get("ts_denominator", 4))
        self._markers = copy.deepcopy(snap.get("markers") or [])
        n = len(self._markers)
        sel = int(snap.get("selected_marker_index", 0))
        self._selected_marker_index = sel if 0 <= sel < n else (0 if n > 0 else -1)
        self._duration_sec = float(snap.get("duration_sec", 0.0))
        self._waveform_peaks = list(snap.get("waveform_peaks") or [])
        self._raw_beat_times = list(snap.get("raw_beat_times") or [])
        self._beat_times = list(snap.get("beat_times") or [])
        self._audio_path = str(snap.get("audio_path", ""))
        if self._audio_path and Path(self._audio_path).is_file():
            if self._audio_path != prev_path:
                with contextlib.suppress(Exception):
                    self._player.load_audio(self._audio_path, self._beat_times)
            else:
                self._player.update_beats(self._beat_times)
        self.timeSignatureChanged.emit()
        self.markersChanged.emit()
        self.selectedMarkerChanged.emit()
        self.analysisChanged.emit()
        self._save_state()

    @Slot(object, str)
    def _on_analysis_done(self, result: AudioAnalysisResult | None, flac_path: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        if result is None:
            self._pre_analysis_snapshot = None
            return

        before_snap = self._pre_analysis_snapshot
        self._pre_analysis_snapshot = None

        self._audio_path = flac_path
        self._duration_sec = result.duration_sec
        self._waveform_peaks = result.waveform_peaks
        self._raw_beat_times = list(result.raw_beat_times or result.beat_times)

        start_sec = self._raw_beat_times[0] if self._raw_beat_times else 0.0
        avg_bpm = float(
            detect_segment_average_bpm(self._raw_beat_times, start_sec, self._duration_sec)
        )
        self._markers = [
            TempoMarker(
                bar_index=0,
                time_sec=round(start_sec, 4),
                bpm=avg_bpm,
                gradual_transition=False,
                is_locked=True,
            )
        ]
        self._selected_marker_index = 0
        self._rebuild_grid(update_audio=False)

        try:
            self._player.load_audio(flac_path, self._beat_times)
        except Exception as exc:
            self._log_cb(f"試聴用音声の読み込みに失敗しました: {exc}")

        if before_snap is not None:
            self._undo_manager.push_snapshot(
                "tempo",
                "音声テンポ再解析",
                before_snap,
                self._capture_undo_state(),
                self._restore_undo_state,
            )
        self._log_cb(f"FLAC 解析完了: 基準テンポ {avg_bpm:.0f} BPM / {len(self._beat_times)} 拍")

    @Slot()
    def _on_apply_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    def _sync_marker_times(self) -> None:
        """各マーカーの小節位置を保ったまま、前区間のテンポに応じて時刻を再計算する。"""
        if not self._markers:
            return
        self._markers.sort(key=lambda m: m.bar_index)
        for i in range(1, len(self._markers)):
            prev = self._markers[i - 1]
            cur = self._markers[i]
            beats_diff = max(1, (cur.bar_index - prev.bar_index) * self._ts_numerator)
            if prev.gradual_transition:
                avg_bpm = max(20.0, (prev.bpm + cur.bpm) * 0.5)
                span = beats_diff * (60.0 / avg_bpm)
            else:
                span = beats_diff * (60.0 / max(20.0, prev.bpm))
            cur.time_sec = round(prev.time_sec + span, 4)

    def _rebuild_grid(self, *, update_audio: bool = True) -> None:
        """マーカー列から全拍位置を再構築し、QML とクリック音へ反映する。"""
        if self._duration_sec > 0:
            self._beat_times = rebuild_grid_from_markers(
                self._markers,
                self._duration_sec,
                beats_per_bar=self._ts_numerator,
            )
        self.markersChanged.emit()
        self.selectedMarkerChanged.emit()
        self.analysisChanged.emit()
        if update_audio:
            self._player.update_beats(self._beat_times)

    # --- Properties ---
    @Property(float, notify=analysisChanged)
    def durationSec(self) -> float:
        return self._duration_sec

    @Property("QVariantList", notify=analysisChanged)
    def waveformPeaks(self) -> list[float]:
        return self._waveform_peaks

    @Property("QVariantList", notify=analysisChanged)
    def beatTimes(self) -> list[float]:
        return self._beat_times

    @Property("QStringList", notify=tracksChanged)
    def audioTrackLabels(self) -> list[str]:
        return self._audio_track_labels

    @Property(int, notify=selectedAudioTrackChanged)
    def selectedAudioTrackIndex(self) -> int:
        return self._selected_audio_track_index

    @selectedAudioTrackIndex.setter
    def selectedAudioTrackIndex(self, value: int) -> None:
        if 0 <= value < len(self._audio_track_labels) and self._selected_audio_track_index != value:
            self._selected_audio_track_index = value
            self.selectedAudioTrackChanged.emit()

    @Property(int, notify=timeSignatureChanged)
    def timeSignatureNumerator(self) -> int:
        return self._ts_numerator

    @Property(int, notify=timeSignatureChanged)
    def timeSignatureDenominator(self) -> int:
        return self._ts_denominator

    @Property(str, notify=timeSignatureChanged)
    def timeSignatureText(self) -> str:
        return f"{self._ts_numerator}/{self._ts_denominator}"

    @Property("QVariantList", notify=markersChanged)
    def tempoMarkers(self) -> list[dict[str, Any]]:
        return [
            {
                "barIndex": m.bar_index,
                "timeSec": m.time_sec,
                "bpm": m.bpm,
                "gradual": m.gradual_transition,
                "isLocked": m.is_locked,
            }
            for m in self._markers
        ]

    @Property(int, notify=selectedMarkerChanged)
    def selectedMarkerIndex(self) -> int:
        return self._selected_marker_index

    @Property(int, notify=selectedMarkerChanged)
    def selectedMarkerBar(self) -> int:
        if 0 <= self._selected_marker_index < len(self._markers):
            return self._markers[self._selected_marker_index].bar_index + 1
        return 1

    @Property(str, notify=selectedMarkerChanged)
    def selectedMarkerTimeText(self) -> str:
        if 0 <= self._selected_marker_index < len(self._markers):
            sec = self._markers[self._selected_marker_index].time_sec
            return f"{int(sec // 60):02d}:{sec % 60.0:05.2f}"
        return "00:00.00"

    @Property(str, notify=selectedMarkerChanged)
    def selectedMarkerBpmText(self) -> str:
        if 0 <= self._selected_marker_index < len(self._markers):
            bpm = self._markers[self._selected_marker_index].bpm
            return f"{int(bpm)}" if float(bpm).is_integer() else f"{bpm:.2f}"
        return "120"

    @Property(bool, notify=selectedMarkerChanged)
    def selectedMarkerGradual(self) -> bool:
        if 0 <= self._selected_marker_index < len(self._markers):
            return self._markers[self._selected_marker_index].gradual_transition
        return False

    @Property(bool, notify=selectedMarkerChanged)
    def selectedMarkerHasNext(self) -> bool:
        return 0 <= self._selected_marker_index < len(self._markers) - 1

    @Property(str, notify=selectedMarkerChanged)
    def selectedMarkerTargetBpmText(self) -> str:
        nxt = self._selected_marker_index + 1
        if 0 <= nxt < len(self._markers):
            bpm = self._markers[nxt].bpm
            return f"{int(bpm)}" if float(bpm).is_integer() else f"{bpm:.2f}"
        return "-"

    @Property(bool, notify=selectedMarkerChanged)
    def canDeleteSelectedMarker(self) -> bool:
        return (
            0 < self._selected_marker_index < len(self._markers)
            and not self._markers[self._selected_marker_index].is_locked
        )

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

    # --- Slots ---
    @Slot(int, int)
    def setTimeSignature(self, numerator: int, denominator: int) -> None:
        """拍子を変更して拍グリッドを再構築する。"""
        num = max(1, min(16, int(numerator)))
        den = int(denominator) if denominator in {2, 4, 8, 16} else 4
        if self._ts_numerator == num and self._ts_denominator == den:
            return
        with undo_scope(
            self._undo_manager,
            "tempo",
            f"拍子変更 ({num}/{den})",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            self._ts_numerator = num
            self._ts_denominator = den
            self.timeSignatureChanged.emit()
            self._sync_marker_times()
            self._rebuild_grid()

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft から現在のセッションのオーディオトラック一覧を取得する。"""
        if self._busy:
            return
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    self._log_cb("SoundCraft が未起動のため起動します...")
                    client.launch()
                session = client.session_inspect("summary")
                audio_tracks = [
                    {
                        "id": int(t["id"]),
                        "name": str(t.get("name", f"Track {t['id']}")),
                        "kind": str(t.get("kind", "")),
                    }
                    for t in session.get("tracks", [])
                    if "id" in t and t.get("kind") == "audio"
                ]
                self._tracksLoaded.emit(audio_tracks)
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"オーディオトラック一覧の取得に失敗しました: {exc}")
                self._tracksLoaded.emit([])

        threading.Thread(target=worker, daemon=True).start()

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("音声テンポ解析", control, detail)

    @Slot()
    def analyzeFlac(self) -> None:
        """選択中のオーディオトラック（またはローカル音声ファイル）からテンポ・波形を解析する。"""
        if self._busy:
            return
        self._log_ui("analyzeFlac")
        self._pre_analysis_snapshot = (
            self._capture_undo_state() if self._beat_times or self._markers else None
        )

        selected_track = (
            self._audio_tracks[self._selected_audio_track_index]
            if 0 <= self._selected_audio_track_index < len(self._audio_tracks)
            else None
        )
        fallback_path = str(self._get_flac()).strip()
        if selected_track is None and not fallback_path:
            self._log_cb(
                "エラー: 解析対象のオーディオトラックがないため、"
                "先に素材を取り込むか「トラック一覧を更新」してください。"
            )
            return

        self._player.stop()
        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())

        def worker() -> None:
            target_path = fallback_path
            try:
                if selected_track is not None:
                    tid = int(selected_track["id"])
                    tname = str(selected_track["name"])
                    self._log_cb(f"オーディオトラック「{tname}」(id:{tid}) の音声を準備中...")
                    client = SoundCraftClient(port=port)
                    client.ensure_connected()
                    session = client.session_inspect("full")
                    tracks = {int(t["id"]): t for t in session.get("tracks", []) if "id" in t}
                    sources = {int(s["id"]): s for s in session.get("sources", []) if "id" in s}
                    tr = tracks.get(tid)
                    resolved: Path | None = None
                    if tr is not None:
                        clips = tr.get("clips", [])
                        if (
                            len(clips) == 1
                            and int(clips[0].get("start", 0)) == 0
                            and int(clips[0].get("offset", 0)) == 0
                        ):
                            src_id = clips[0].get("source")
                            if src_id is not None and int(src_id) in sources:
                                cand = Path(str(sources[int(src_id)]["path"]))
                                if cand.is_file():
                                    resolved = cand
                    if resolved is None:
                        resolved = _bounce_single_track(
                            client,
                            tid,
                            CACHE_DIR / f"tempo_track_{tid}.wav",
                            session,
                            log_cb=self._log_cb,
                        )
                    target_path = str(resolved)

                self._log_cb(f"音声テンポ解析を開始します: {target_path}")
                res = analyze_flac_tempo(target_path)
                self._analysisDone.emit(res, target_path)
            except Exception as exc:
                self._log_cb(f"テンポ解析エラー: {exc}")
                self._analysisDone.emit(None, target_path)

        threading.Thread(target=worker, daemon=True).start()

    @Slot(int)
    def selectMarker(self, index: int) -> None:
        """指定した四角マーカーを選択する。"""
        if 0 <= index < len(self._markers) and self._selected_marker_index != index:
            self._selected_marker_index = index
            self.selectedMarkerChanged.emit()

    @Slot()
    def addMarkerAtPlayhead(self) -> None:
        """シーク位置に最も近い 1 拍目へ新しい四角マーカーを追加する。"""
        if not self._beat_times:
            self._log_cb("エラー: 先に FLAC の読み込み／テンポ解析を行ってください。")
            return
        self._log_ui("addMarkerAtPlayhead", f"sec={self._playhead_sec:.2f}")

        downbeat_indices = list(range(0, len(self._beat_times), self._ts_numerator))
        if not downbeat_indices:
            return

        nearest_beat_idx = min(
            downbeat_indices,
            key=lambda bi: abs(self._beat_times[bi] - self._playhead_sec),
        )
        bar_idx = nearest_beat_idx // self._ts_numerator
        snap_sec = self._beat_times[nearest_beat_idx]

        # 先頭（bar_idx == 0）または既存小節なら選択のみ行う
        for idx, m in enumerate(self._markers):
            if m.bar_index == bar_idx:
                self._selected_marker_index = idx
                self.selectedMarkerChanged.emit()
                return

        # 挿入位置の直前マーカーのテンポまたは区間平均テンポを初期値にする
        end_sec = self._duration_sec
        for m in self._markers:
            if m.bar_index > bar_idx:
                end_sec = m.time_sec
                break
        detected_bpm = float(detect_segment_average_bpm(self._raw_beat_times, snap_sec, end_sec))

        with undo_scope(
            self._undo_manager,
            "tempo",
            f"小節 {bar_idx + 1} へマーカー追加",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            new_marker = TempoMarker(
                bar_index=bar_idx,
                time_sec=snap_sec,
                bpm=detected_bpm,
                gradual_transition=False,
                is_locked=False,
            )
            self._markers.append(new_marker)
            self._markers.sort(key=lambda m: m.bar_index)
            self._selected_marker_index = self._markers.index(new_marker)
            self._rebuild_grid()
        self._log_cb(
            f"小節 {bar_idx + 1} ({snap_sec:.2f}s) に"
            f"テンポマーカーを追加しました ({detected_bpm:.0f} BPM)"
        )

    @Slot()
    def removeSelectedMarker(self) -> None:
        """選択中の四角マーカーを削除する（先頭マーカーは削除不可）。"""
        idx = self._selected_marker_index
        if idx <= 0 or idx >= len(self._markers) or self._markers[idx].is_locked:
            return
        self._log_ui("removeSelectedMarker", f"idx={idx}")
        with undo_scope(
            self._undo_manager,
            "tempo",
            f"マーカー削除 (小節 {self._markers[idx].bar_index + 1})",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            removed = self._markers.pop(idx)
            self._selected_marker_index = max(0, idx - 1)
            self._sync_marker_times()
            self._rebuild_grid()
        self._log_cb(f"小節 {removed.bar_index + 1} のテンポマーカーを削除しました")

    @Slot(int, float)
    def moveMarker(self, index: int, new_sec: float) -> None:
        """四角マーカーを左右にドラッグ移動し、前区間のテンポと後続拍を連動更新する。"""
        if not (0 <= index < len(self._markers)) or self._duration_sec <= 0:
            return
        if self._drag_before_snapshot is None and not self._undo_manager.is_restoring("tempo"):
            self._drag_before_snapshot = self._capture_undo_state()

        if index == 0:
            clamped = round(max(0.0, min(self._duration_sec - 0.5, float(new_sec))), 4)
            delta = clamped - self._markers[0].time_sec
            for m in self._markers:
                m.time_sec = round(max(0.0, min(self._duration_sec, m.time_sec + delta)), 4)
            self._rebuild_grid(update_audio=False)
            return

        prev_m = self._markers[index - 1]
        cur_m = self._markers[index]
        beats_diff = max(1, (cur_m.bar_index - prev_m.bar_index) * self._ts_numerator)
        min_sec = prev_m.time_sec + beats_diff * (60.0 / 300.0)
        max_sec = min(self._duration_sec, prev_m.time_sec + beats_diff * (60.0 / 20.0))
        clamped = round(max(min_sec, min(max_sec, float(new_sec))), 4)

        delta = clamped - cur_m.time_sec
        if delta == 0.0:
            return

        span = max(0.05, clamped - prev_m.time_sec)
        # 前区間のテンポを新しい区間長に連動して更新する
        prev_m.bpm = round(60.0 * beats_diff / span, 2)
        cur_m.time_sec = clamped

        # 後続のマーカーも同じ delta だけ連動シフトする
        for j in range(index + 1, len(self._markers)):
            self._markers[j].time_sec = round(
                max(0.0, min(self._duration_sec, self._markers[j].time_sec + delta)), 4
            )

        self._rebuild_grid(update_audio=False)

    @Slot(int, float)
    def moveDownbeat(self, beat_index: int, new_sec: float) -> None:
        """波形上の 1 拍目（小節頭）を左右にドラッグし、直前マーカーのテンポを連動更新する。"""
        if not (0 <= beat_index < len(self._beat_times)) or self._duration_sec <= 0:
            return
        if beat_index % self._ts_numerator != 0:
            return
        if self._drag_before_snapshot is None and not self._undo_manager.is_restoring("tempo"):
            self._drag_before_snapshot = self._capture_undo_state()

        bar_idx = beat_index // self._ts_numerator
        if bar_idx == 0:
            self.moveMarker(0, new_sec)
            return

        # この小節と一致するマーカーがあればマーカー移動として処理する
        for m_idx, m in enumerate(self._markers):
            if m.bar_index == bar_idx:
                self.moveMarker(m_idx, new_sec)
                return

        # 直前のマーカーを探して、その区間のテンポを再計算する
        owner_idx = 0
        for m_idx, m in enumerate(self._markers):
            if m.bar_index < bar_idx:
                owner_idx = m_idx
        owner = self._markers[owner_idx]
        beats_from_owner = max(1, (bar_idx - owner.bar_index) * self._ts_numerator)
        min_sec = owner.time_sec + beats_from_owner * (60.0 / 300.0)
        max_sec = min(self._duration_sec, owner.time_sec + beats_from_owner * (60.0 / 20.0))
        clamped = max(min_sec, min(max_sec, float(new_sec)))

        owner.bpm = round(60.0 * beats_from_owner / (clamped - owner.time_sec), 2)
        self._sync_marker_times()
        self._rebuild_grid(update_audio=False)

    @Slot()
    def commitBeatEdits(self) -> None:
        """ドラッグ完了時にクリック音トラックを最新の拍位置で再生成し Undo 履歴へ記録する。"""
        self._player.update_beats(self._beat_times)
        if self._drag_before_snapshot is not None:
            before = self._drag_before_snapshot
            self._drag_before_snapshot = None
            self._undo_manager.push_snapshot(
                "tempo",
                "拍・マーカー位置ドラッグ調整",
                before,
                self._capture_undo_state(),
                self._restore_undo_state,
            )

    @Slot(str)
    def setSelectedMarkerBpm(self, bpm_text: str) -> None:
        """選択中マーカーのテンポを手動値（小数点対応）で更新する。"""
        idx = self._selected_marker_index
        if not (0 <= idx < len(self._markers)):
            return
        try:
            val = round(float(bpm_text.strip()), 2)
        except ValueError:
            return
        if not (20.0 <= val <= 300.0):
            return
        with undo_scope(
            self._undo_manager,
            "tempo",
            f"マーカー BPM 変更 ({val:.2f})",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            self._markers[idx].bpm = val
            self._sync_marker_times()
            self._rebuild_grid()

    @Slot(bool)
    def setSelectedMarkerGradual(self, enabled: bool) -> None:
        """選択中マーカーの加減速（次の四角を目標テンポ）オプションを切り替える。"""
        idx = self._selected_marker_index
        if not (0 <= idx < len(self._markers)):
            return
        with undo_scope(
            self._undo_manager,
            "tempo",
            "加減速オプション切替",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            self._markers[idx].gradual_transition = bool(enabled)
            self._sync_marker_times()
            self._rebuild_grid()

    @Slot()
    def detectSelectedMarkerTempo(self) -> None:
        """選択中マーカー〜次のマーカー区間の平均テンポ（外れ値除外・整数）を自動検出する。"""
        idx = self._selected_marker_index
        if not (0 <= idx < len(self._markers)):
            return
        self._log_ui("detectSelectedMarkerTempo", f"marker={idx}")
        if not self._raw_beat_times:
            self._log_cb("エラー: 先に FLAC 解析を実行してください。")
            return

        start_sec = self._markers[idx].time_sec
        end_sec = (
            self._markers[idx + 1].time_sec if idx + 1 < len(self._markers) else self._duration_sec
        )
        detected = float(detect_segment_average_bpm(self._raw_beat_times, start_sec, end_sec))
        with undo_scope(
            self._undo_manager,
            "tempo",
            f"区間平均テンポ自動検出 ({detected:.0f} BPM)",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            self._markers[idx].bpm = detected
            self._sync_marker_times()
            self._rebuild_grid()
        self._log_cb(
            f"小節 {self._markers[idx].bar_index + 1} の"
            f"区間平均テンポを {detected:.0f} BPM と検出しました"
        )

    @Slot()
    def togglePlayback(self) -> None:
        """クリック音付き試聴の再生・一時停止を切り替える。"""
        self._log_ui("togglePlayback", f"playing={not self._playing},sec={self._playhead_sec:.2f}")
        if self._playing:
            self._player.stop()
        else:
            self._player.play()

    @Slot()
    def stopPlayback(self) -> None:
        """試聴を停止し、再生位置を先頭へ戻す。"""
        self._log_ui("stopPlayback")
        if self._playing:
            self._player.stop()
        self.seekTo(0.0)

    @Slot()
    def seekToStart(self) -> None:
        """再生位置を先頭（0.0s）へ戻す。"""
        self._log_ui("seekToStart")
        self.seekTo(0.0)

    @Slot(int)
    def stepBar(self, delta: int) -> None:
        """現在位置から指定小節数（+1 / -1 等）だけ前後へ移動する。"""
        self._log_ui("stepBar", f"delta={delta}")
        bpb = max(1, int(self._ts_numerator))
        if self._beat_times:
            downbeats = [self._beat_times[i] for i in range(0, len(self._beat_times), bpb)]
            if downbeats:
                cur_bar = 0
                for bi, t in enumerate(downbeats):
                    if t <= self._playhead_sec + 0.08:
                        cur_bar = bi
                    else:
                        break
                target_bar = max(0, min(len(downbeats) - 1, cur_bar + int(delta)))
                self.seekTo(downbeats[target_bar])
                return
        self.seekTo(self._playhead_sec + float(delta) * 2.0)

    @Slot(float)
    def seekTo(self, sec: float) -> None:
        """試聴再生位置をシークする。"""
        self._playhead_sec = max(0.0, min(self._duration_sec, float(sec)))
        self._player.seek(self._playhead_sec)
        self.playbackChanged.emit()

    @Slot()
    def applyTempoTrackToSoundCraft(self) -> None:
        """テンポマーカー列を SoundCraft のテンポトラックへ反映する。"""
        if self._busy:
            return
        self._log_ui("applyTempoTrackToSoundCraft", f"markers={len(self._markers)}")
        if not self._markers:
            self._log_cb("エラー: 反映するテンポマーカーがありません。")
            return

        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())
        markers_copy = [
            TempoMarker(
                bar_index=m.bar_index,
                time_sec=m.time_sec,
                bpm=m.bpm,
                gradual_transition=m.gradual_transition,
                is_locked=m.is_locked,
            )
            for m in self._markers
        ]
        dur = self._duration_sec
        num = self._ts_numerator
        den = self._ts_denominator

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_tempo_markers_to_soundcraft(
                    client,
                    markers_copy,
                    dur,
                    beats_per_bar=num,
                    numerator=num,
                    denominator=den,
                    log_cb=self._log_cb,
                )
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"テンポトラック反映エラー: {exc}")
            finally:
                self._applyFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
