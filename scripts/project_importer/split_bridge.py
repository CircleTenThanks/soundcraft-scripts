"""単一トラック MIDI の左右手分離（フェーズ 6）用の QObject ブリッジ。"""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR, render_midi_file_to_wav, write_simple_notes_smf
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.hand_splitter import (
    HandNote,
    HandSplitPlan,
    SplitWarning,
    apply_hand_split_to_soundcraft,
    build_hand_split_plan,
    build_split_summary,
    evaluate_split_warnings,
    fetch_track_notes_for_split,
    pitch_to_note_name,
    split_notes_two_hands,
)
from scripts.project_importer.track_sync import TICKS_PER_QUARTER


class HandSplitBridge(QObject):
    """SoundCraft の統合 MIDI トラックを左右手へ分離・プレビュー・微調整するブリッジ。"""

    tracksChanged = Signal()
    paramsChanged = Signal()
    previewChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _notesLoaded = Signal(object, object, object)
    _taskFinished = Signal()

    def __init__(
        self,
        log_callback: Any,
        get_port_callback: Any,
        ui_log_callback: Any = None,
        undo_manager: UndoRedoManager | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._get_port = get_port_callback
        self._log_ui_cb = ui_log_callback
        self._undo_manager: UndoRedoManager = undo_manager or UndoRedoManager()
        self._pre_load_snapshot: dict[str, Any] | None = None

        self._tracks: list[dict[str, Any]] = []
        self._track_labels: list[str] = ["(MIDIトラック未取得)"]
        self._selected_track_index = 0

        saved = get_ui_section("split")
        self._restoring = True
        self._restored_track_id: int | None = (
            int(saved["selected_track_id"]) if saved.get("selected_track_id") is not None else None
        )
        self._split_pitch = int(saved.get("split_pitch", 60))
        self._max_span = int(saved.get("max_span", 14))
        self._max_fingers = int(saved.get("max_fingers", 5))
        self._rh_track_name = str(saved.get("rh_track_name", "Right Hand"))
        self._lh_track_name = str(saved.get("lh_track_name", "Left Hand"))
        self._mute_source = bool(saved.get("mute_source", True))
        self._zoom = float(saved.get("zoom", 1.0))
        self._preview_filter_mode = str(saved.get("preview_filter_mode", "both"))
        self._playhead_sec = 0.0
        self._playing = False
        self._music_volume = float(saved.get("music_volume", 0.85))
        self._music_muted = bool(saved.get("music_muted", False))
        self._click_volume = float(saved.get("click_volume", 0.40))
        self._click_muted = bool(saved.get("click_muted", True))
        self._preview_dirty = True

        self._player = AudioClickPreviewPlayer(self)
        self._player.set_music_volume(self._music_volume, self._music_muted)
        self._player.set_click_volume(self._click_volume, self._click_muted)
        self._player.positionChanged.connect(self._on_audio_pos)
        self._player.playingChanged.connect(self._on_audio_state)

        self._session: dict[str, Any] = {}
        self._source_track: dict[str, Any] = {}
        self._plan: HandSplitPlan | None = None
        self._preview_notes: list[dict[str, Any]] = []
        self._preview_warnings: list[dict[str, Any]] = []
        self._summary_text = (
            "「トラック一覧を更新」後、分離対象の MIDI トラックを選んで"
            "「ノート読込 & 分離プレビュー」を押してください。"
        )
        self._busy = False

        autosave_raw = str(saved.get("autosave_json_path", "")).strip()
        if autosave_raw and Path(autosave_raw).is_file():
            try:
                raw = json.loads(Path(autosave_raw).read_text(encoding="utf-8"))
                notes_list = [HandNote(**n) for n in raw.get("notes", []) if isinstance(n, dict)]
                warnings_list = [
                    SplitWarning(**w) for w in raw.get("warnings", []) if isinstance(w, dict)
                ]
                self._plan = HandSplitPlan(
                    source_track_id=int(raw.get("source_track_id", 0)),
                    source_track_name=str(raw.get("source_track_name", "Piano")),
                    sample_rate=int(raw.get("sample_rate", 48000)),
                    bpm=float(raw.get("bpm", 120.0)),
                    beats_per_bar=int(raw.get("beats_per_bar", 4)),
                    split_pitch=int(raw.get("split_pitch", self._split_pitch)),
                    max_span=int(raw.get("max_span", self._max_span)),
                    max_fingers=int(raw.get("max_fingers", self._max_fingers)),
                    notes=notes_list,
                    warnings=warnings_list,
                    total_ticks=int(raw.get("total_ticks", 0)),
                    summary_text=str(raw.get("summary_text", self._summary_text)),
                )
                self._sync_preview_from_plan()
            except Exception:
                self._plan = None

        self._restoring = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._notesLoaded.connect(self._on_notes_loaded)
        self._taskFinished.connect(self._on_task_finished)
        self.tracksChanged.connect(self._save_state)
        self.paramsChanged.connect(self._save_state)
        self.previewChanged.connect(self._save_state)

    @Property(list, notify=tracksChanged)
    def trackLabels(self) -> list[str]:
        """MIDI/Instrument トラック一覧表示用ラベル。"""
        return self._track_labels

    @Property(int, notify=tracksChanged)
    def selectedTrackIndex(self) -> int:
        """選択中の対象トラックインデックス。"""
        return self._selected_track_index

    @selectedTrackIndex.setter
    def selectedTrackIndex(self, value: int) -> None:
        if self._tracks and 0 <= value < len(self._tracks) and self._selected_track_index != value:
            self._selected_track_index = value
            name = str(self._tracks[value].get("name", "Piano"))
            self._rh_track_name = f"{name} (RH)"
            self._lh_track_name = f"{name} (LH)"
            self.tracksChanged.emit()
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def splitPitch(self) -> int:
        """基準スプリット境界 MIDI ノート番号。"""
        return self._split_pitch

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        autosave_path = ""
        if self._plan is not None:
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                target = CACHE_DIR / "split_autosave.json"
                payload = {
                    "source_track_id": self._plan.source_track_id,
                    "source_track_name": self._plan.source_track_name,
                    "sample_rate": self._plan.sample_rate,
                    "bpm": self._plan.bpm,
                    "beats_per_bar": self._plan.beats_per_bar,
                    "split_pitch": self._plan.split_pitch,
                    "max_span": self._plan.max_span,
                    "max_fingers": self._plan.max_fingers,
                    "total_ticks": self._plan.total_ticks,
                    "summary_text": self._plan.summary_text,
                    "notes": [asdict(n) for n in self._plan.notes],
                    "warnings": [asdict(w) for w in self._plan.warnings],
                }
                target.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                autosave_path = str(target)
            except Exception:
                autosave_path = ""
        sel_tid: int | None = None
        if 0 <= self._selected_track_index < len(self._tracks):
            sel_tid = int(self._tracks[self._selected_track_index]["id"])
        elif self._restored_track_id is not None:
            sel_tid = self._restored_track_id
        update_ui_section(
            "split",
            {
                "selected_track_id": sel_tid,
                "split_pitch": self._split_pitch,
                "max_span": self._max_span,
                "max_fingers": self._max_fingers,
                "rh_track_name": self._rh_track_name,
                "lh_track_name": self._lh_track_name,
                "mute_source": self._mute_source,
                "zoom": self._zoom,
                "preview_filter_mode": self._preview_filter_mode,
                "music_volume": self._music_volume,
                "music_muted": self._music_muted,
                "click_volume": self._click_volume,
                "click_muted": self._click_muted,
                "autosave_json_path": autosave_path,
            },
        )

    def _capture_undo_state(self) -> dict[str, Any]:
        return {
            "split_pitch": int(self._split_pitch),
            "max_span": int(self._max_span),
            "max_fingers": int(self._max_fingers),
            "rh_track_name": str(self._rh_track_name),
            "lh_track_name": str(self._lh_track_name),
            "mute_source": bool(self._mute_source),
            "plan": copy.deepcopy(self._plan),
        }

    def _restore_undo_state(self, snap: dict[str, Any]) -> None:
        self._split_pitch = int(snap.get("split_pitch", 60))
        self._max_span = int(snap.get("max_span", 14))
        self._max_fingers = int(snap.get("max_fingers", 5))
        self._rh_track_name = str(snap.get("rh_track_name", "Right Hand"))
        self._lh_track_name = str(snap.get("lh_track_name", "Left Hand"))
        self._mute_source = bool(snap.get("mute_source", True))
        self._plan = copy.deepcopy(snap.get("plan"))
        self.paramsChanged.emit()
        if self._plan is not None:
            self._sync_preview_from_plan()
        else:
            self._preview_notes = []
            self._preview_warnings = []
            self.previewChanged.emit()
        self._save_state()

    @splitPitch.setter
    def splitPitch(self, value: int) -> None:
        val = max(21, min(108, int(value)))
        if self._split_pitch != val:
            with undo_scope(
                self._undo_manager,
                "split",
                f"境界音高変更 ({pitch_to_note_name(val)})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._split_pitch = val
                self._recompute_local()
            self.paramsChanged.emit()
            self._save_state()

    @Property(str, notify=paramsChanged)
    def splitPitchLabel(self) -> str:
        """基準スプリット境界の音名表記（例: C4 (60)）。"""
        return f"{pitch_to_note_name(self._split_pitch)} ({self._split_pitch})"

    @Property(int, notify=paramsChanged)
    def maxSpan(self) -> int:
        """片手の最大音域幅（半音）。"""
        return self._max_span

    @maxSpan.setter
    def maxSpan(self, value: int) -> None:
        val = max(7, min(24, int(value)))
        if self._max_span != val:
            with undo_scope(
                self._undo_manager,
                "split",
                f"最大音域幅変更 ({val}半音)",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._max_span = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def maxFingers(self) -> int:
        """片手の同時発音指上限。"""
        return self._max_fingers

    @maxFingers.setter
    def maxFingers(self, value: int) -> None:
        val = max(1, min(5, int(value)))
        if self._max_fingers != val:
            with undo_scope(
                self._undo_manager,
                "split",
                f"同時発音指上限変更 ({val}本)",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._max_fingers = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def rhTrackName(self) -> str:
        """作成する右手トラック名。"""
        return self._rh_track_name

    @rhTrackName.setter
    def rhTrackName(self, value: str) -> None:
        if self._rh_track_name != value:
            self._rh_track_name = value
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def lhTrackName(self) -> str:
        """作成する左手トラック名。"""
        return self._lh_track_name

    @lhTrackName.setter
    def lhTrackName(self, value: str) -> None:
        if self._lh_track_name != value:
            self._lh_track_name = value
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def muteSource(self) -> bool:
        """分離反映後に元トラックをミュートするかどうか。"""
        return self._mute_source

    @muteSource.setter
    def muteSource(self, value: bool) -> None:
        val = bool(value)
        if self._mute_source != val:
            self._mute_source = val
            self.paramsChanged.emit()

    @Property(float, notify=paramsChanged)
    def zoom(self) -> float:
        """プレビュータイムラインの横ズーム倍率。"""
        return self._zoom

    @zoom.setter
    def zoom(self, value: float) -> None:
        val = max(1.0, min(80.0, float(value)))
        if abs(self._zoom - val) > 1e-4:
            self._zoom = val
            self.paramsChanged.emit()

    @Property(float, notify=playbackChanged)
    def playheadSec(self) -> float:
        """ルーラー上のシーク位置（秒）。"""
        return self._playhead_sec

    @playheadSec.setter
    def playheadSec(self, value: float) -> None:
        val = max(0.0, min(self.durationSec, float(value)))
        if abs(self._playhead_sec - val) > 1e-4:
            self._playhead_sec = val
            self._player.seek(val)
            self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def playing(self) -> bool:
        return self._playing

    @Property(float, notify=playbackChanged)
    def musicVolume(self) -> float:
        return self._music_volume

    @musicVolume.setter
    def musicVolume(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if abs(self._music_volume - val) > 1e-6:
            self._music_volume = val
            self._player.set_music_volume(val, self._music_muted)
            self._save_state()
            self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def musicMuted(self) -> bool:
        return self._music_muted

    @musicMuted.setter
    def musicMuted(self, value: bool) -> None:
        val = bool(value)
        if self._music_muted != val:
            self._music_muted = val
            self._player.set_music_volume(self._music_volume, val)
            self._save_state()
            self.playbackChanged.emit()

    @Property(float, notify=playbackChanged)
    def clickVolume(self) -> float:
        return self._click_volume

    @clickVolume.setter
    def clickVolume(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if abs(self._click_volume - val) > 1e-6:
            self._click_volume = val
            self._player.set_click_volume(val, self._click_muted)
            self._save_state()
            self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def clickMuted(self) -> bool:
        return self._click_muted

    @clickMuted.setter
    def clickMuted(self, value: bool) -> None:
        val = bool(value)
        if self._click_muted != val:
            self._click_muted = val
            self._player.set_click_volume(self._click_volume, val)
            self._save_state()
            self.playbackChanged.emit()

    @Property(str, notify=paramsChanged)
    def previewFilterMode(self) -> str:
        return self._preview_filter_mode

    @previewFilterMode.setter
    def previewFilterMode(self, value: str) -> None:
        val = str(value)
        if val in {"both", "RH", "LH"} and self._preview_filter_mode != val:
            self._preview_filter_mode = val
            self._preview_dirty = True
            self.paramsChanged.emit()
            if self._playing:
                self._player.stop()
                self._prepare_preview_audio()
                self._player.seek(self._playhead_sec)
                self._player.play()

    @Slot(float)
    def _on_audio_pos(self, sec: float) -> None:
        self._playhead_sec = float(sec)
        self.playbackChanged.emit()

    @Slot(bool)
    def _on_audio_state(self, playing: bool) -> None:
        self._playing = bool(playing)
        self.playbackChanged.emit()

    def _prepare_preview_audio(self) -> bool:
        if not self._plan or not self._plan.notes:
            return False
        mode = self._preview_filter_mode
        if mode == "RH":
            target_notes = [n for n in self._plan.notes if n.hand == "RH"]
        elif mode == "LH":
            target_notes = [n for n in self._plan.notes if n.hand == "LH"]
        else:
            target_notes = list(self._plan.notes)
        if not target_notes:
            self._log_cb("試聴対象のノートがありません。")
            return False

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        mid_out = CACHE_DIR / "hand_split_preview.mid"
        wav_out = CACHE_DIR / "hand_split_preview.wav"
        write_simple_notes_smf(
            mid_out,
            target_notes,
            bpm=self._plan.bpm,
            beats_per_bar=self._plan.beats_per_bar,
            ticks_per_beat=TICKS_PER_QUARTER,
        )
        render_midi_file_to_wav(mid_out, wav_out, trim_leading_silence_sec=None)
        beat_sec = 60.0 / max(10.0, float(self._plan.bpm))
        num_beats = max(1, int(self.durationSec / beat_sec) + 2)
        beat_times = [i * beat_sec for i in range(num_beats)]
        self._player.load_audio(wav_out, beat_times)
        self._preview_dirty = False
        return True

    @Slot()
    def togglePlayback(self) -> None:
        if not self.hasPlan:
            return
        if self._playing:
            self._player.stop()
            return
        if self._preview_dirty and not self._prepare_preview_audio():
            return
        self._player.seek(self._playhead_sec)
        self._player.play()

    @Slot()
    def stopPlayback(self) -> None:
        self._player.stop()
        self._playhead_sec = 0.0
        self.playbackChanged.emit()

    @Slot()
    def seekToStart(self) -> None:
        self.playheadSec = 0.0

    @Slot(int)
    def stepBar(self, delta: int) -> None:
        if not self._plan:
            return
        bar_sec = float(max(1, self._plan.beats_per_bar)) * (
            60.0 / max(10.0, float(self._plan.bpm))
        )
        self.playheadSec = max(
            0.0, min(self.durationSec, self._playhead_sec + float(delta) * bar_sec)
        )

    @Property(float, notify=previewChanged)
    def durationSec(self) -> float:
        """プレビュー全体の長さ（秒）。"""
        if not self._plan:
            return 0.0
        bpm = max(20.0, float(self._plan.bpm))
        return (self._plan.total_ticks / float(TICKS_PER_QUARTER)) * (60.0 / bpm)

    @Property(list, notify=previewChanged)
    def previewNotes(self) -> list[dict[str, Any]]:
        """QML プレビュー描画用のノート辞書リスト。"""
        return self._preview_notes

    @Property(list, notify=previewChanged)
    def previewWarnings(self) -> list[dict[str, Any]]:
        """QML プレビュー描画用の警告位置リスト。"""
        return self._preview_warnings

    @Property(int, notify=previewChanged)
    def totalTicks(self) -> int:
        """プレビュー全体の総ティック数。"""
        return self._plan.total_ticks if self._plan else TICKS_PER_QUARTER * 16

    @Property(int, notify=previewChanged)
    def beatsPerBar(self) -> int:
        """プレビューの 1 小節あたりの拍数。"""
        return self._plan.beats_per_bar if self._plan else 4

    @Property(int, notify=previewChanged)
    def minPitch(self) -> int:
        """プレビュー縦軸の最小ピッチ。"""
        if not self._preview_notes:
            return 36
        return max(21, min(n["pitch"] for n in self._preview_notes) - 3)

    @Property(int, notify=previewChanged)
    def maxPitch(self) -> int:
        """プレビュー縦軸の最大ピッチ。"""
        if not self._preview_notes:
            return 96
        return min(108, max(n["pitch"] for n in self._preview_notes) + 3)

    @Property(str, notify=previewChanged)
    def summaryText(self) -> str:
        """分離結果のサマリー・警告テキスト。"""
        return self._summary_text

    @Property(bool, notify=previewChanged)
    def hasPlan(self) -> bool:
        """分離プレビュー済みプランが存在するかどうか。"""
        return self._plan is not None and len(self._plan.notes) > 0

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        """処理中フラグ。"""
        return self._busy

    @Slot(list)
    def _on_tracks_loaded(self, tracks: list[dict[str, Any]]) -> None:
        prev_tid: int | None = None
        if 0 <= self._selected_track_index < len(self._tracks):
            prev_tid = int(self._tracks[self._selected_track_index]["id"])
        elif self._restored_track_id is not None:
            prev_tid = self._restored_track_id
        self._tracks = tracks
        if tracks:
            self._track_labels = [f"{t['name']} ({t['kind']}, id:{t['id']})" for t in tracks]
            keep_idx = (
                next((i for i, t in enumerate(tracks) if int(t["id"]) == prev_tid), 0)
                if prev_tid is not None
                else 0
            )
            self._selected_track_index = keep_idx
            name = str(tracks[keep_idx].get("name", "Piano"))
            if not self._rh_track_name or self._rh_track_name == "Right Hand":
                self._rh_track_name = f"{name} (RH)"
            if not self._lh_track_name or self._lh_track_name == "Left Hand":
                self._lh_track_name = f"{name} (LH)"
        else:
            self._track_labels = ["(MIDIトラックなし)"]
            self._selected_track_index = 0
        self.tracksChanged.emit()
        self.paramsChanged.emit()

    @Slot(object, object, object)
    def _on_notes_loaded(self, session: Any, track: Any, notes: Any) -> None:
        self._busy = False
        self.busyChanged.emit()
        before_snap = self._pre_load_snapshot
        self._pre_load_snapshot = None
        if session is not None and track is not None and notes is not None:
            self._session = session
            self._source_track = track
            self._plan = build_hand_split_plan(
                session,
                track,
                notes,
                split_pitch=self._split_pitch,
                max_span=self._max_span,
                max_fingers=self._max_fingers,
            )
            self._sync_preview_from_plan()
            if before_snap is not None:
                self._undo_manager.push_snapshot(
                    "split",
                    "左右手分離を再解析",
                    before_snap,
                    self._capture_undo_state(),
                    self._restore_undo_state,
                )

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    def _sync_preview_from_plan(self) -> None:
        if self._plan is None:
            self._preview_notes = []
            self._preview_warnings = []
            self.previewChanged.emit()
            return

        self._preview_notes = [
            {
                "noteId": n.note_id,
                "absTicks": n.abs_ticks,
                "lengthTicks": n.length_ticks,
                "pitch": n.pitch,
                "hand": n.hand,
                "overridden": n.overridden,
            }
            for n in self._plan.notes
        ]
        self._preview_warnings = [
            {
                "absTicks": w.abs_ticks,
                "bar": w.bar,
                "beat": w.beat,
                "hand": w.hand,
                "reason": w.reason,
            }
            for w in self._plan.warnings
        ]
        self._preview_dirty = True
        self._summary_text = self._plan.summary_text
        self.previewChanged.emit()

    def _recompute_local(self) -> None:
        """パラメータ変更時に、現在保持中のノートに対して手動指定を保ったまま再分離する。"""
        if self._plan is None or not self._plan.notes:
            return
        assigned, warnings = split_notes_two_hands(
            self._plan.notes,
            split_pitch=self._split_pitch,
            max_span=self._max_span,
            max_fingers=self._max_fingers,
            beats_per_bar=self._plan.beats_per_bar,
        )
        self._plan.notes = assigned
        self._plan.warnings = warnings
        self._plan.split_pitch = self._split_pitch
        self._plan.max_span = self._max_span
        self._plan.max_fingers = self._max_fingers
        self._plan.summary_text = build_split_summary(
            self._plan.source_track_name,
            assigned,
            warnings,
            split_pitch=self._split_pitch,
            max_span=self._max_span,
            max_fingers=self._max_fingers,
        )
        self._sync_preview_from_plan()

    def _refresh_warnings_and_summary(self) -> None:
        if self._plan is None:
            return
        self._plan.warnings = evaluate_split_warnings(
            self._plan.notes,
            max_span=self._max_span,
            max_fingers=self._max_fingers,
            beats_per_bar=self._plan.beats_per_bar,
        )
        self._plan.summary_text = build_split_summary(
            self._plan.source_track_name,
            self._plan.notes,
            self._plan.warnings,
            split_pitch=self._split_pitch,
            max_span=self._max_span,
            max_fingers=self._max_fingers,
        )
        self._sync_preview_from_plan()

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft から MIDI/Instrument トラック一覧を取得する。"""
        if self._busy:
            return
        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if client.ensure_connected():
                    self._log_cb(f"SoundCraft を起動しました (port={port})")
                session = client.session_inspect("summary")
                midi_tracks = [
                    {
                        "id": int(t["id"]),
                        "name": str(t.get("name", f"Track {t['id']}")),
                        "kind": str(t.get("kind", "")),
                    }
                    for t in session.get("tracks", [])
                    if "id" in t and t.get("kind") in {"instrument", "midi"}
                ]
                self._tracksLoaded.emit(midi_tracks)
                self._log_cb(
                    f"左右手分離タブ用 MIDI トラック一覧を取得しました（{len(midi_tracks)} 件）。"
                )
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"トラック一覧取得エラー: {exc}")
                self._tracksLoaded.emit([])
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("左右手分離", control, detail)

    @Slot()
    def loadAndAnalyze(self) -> None:
        """選択トラックのノートを SoundCraft から読み込み、左右手分離を実行する。"""
        if self._busy:
            return
        self._log_ui("loadAndAnalyze")
        self._pre_load_snapshot = self._capture_undo_state() if self._plan is not None else None
        if not self._tracks:
            self._log_cb("エラー: 先に「トラック一覧を更新」で MIDI トラックを取得してください。")
            return

        target_tr = self._tracks[self._selected_track_index]
        tid = int(target_tr["id"])
        port = int(self._get_port())

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                session, tr, notes = fetch_track_notes_for_split(client, tid, log_cb=self._log_cb)
                self._notesLoaded.emit(session, tr, notes)
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"左右手分離読込エラー: {exc}")
                self._notesLoaded.emit(None, None, None)

        threading.Thread(target=worker, daemon=True).start()

    @Slot(float, int)
    def toggleNoteAt(self, abs_ticks: float, pitch: int) -> None:
        """プレビュー上のクリック位置に最も近いノートの右手/左手を反転する。"""
        if self._plan is None or not self._plan.notes:
            return

        # クリックされた範囲にあるノートを優先検索、なければ最近傍
        candidates = [
            n
            for n in self._plan.notes
            if abs(n.pitch - pitch) <= 1
            and (n.abs_ticks - 120) <= abs_ticks <= (n.abs_ticks + n.length_ticks + 120)
        ]
        if not candidates:
            return
        target = min(
            candidates,
            key=lambda n: abs(n.pitch - pitch) * 400 + abs(n.abs_ticks - abs_ticks),
        )
        new_hand = "LH" if target.hand == "RH" else "RH"
        with undo_scope(
            self._undo_manager,
            "split",
            f"ノート ({pitch_to_note_name(target.pitch)}) を {new_hand} へ変更",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            target.hand = new_hand
            target.overridden = True
            self._refresh_warnings_and_summary()
        self._log_ui("toggleNoteAt", f"pitch={target.pitch},hand={new_hand}")

    @Slot(int, int, str)
    def assignBarRange(self, start_bar: int, end_bar: int, target_hand: str) -> None:
        """指定小節範囲（1始まり）のノートを指定の手（RH/LH）へ一括変更する。"""
        if self._plan is None or not self._plan.notes:
            return
        bpb = max(1, self._plan.beats_per_bar)
        s_tick = max(0, (start_bar - 1) * bpb * TICKS_PER_QUARTER)
        e_tick = max(s_tick, end_bar * bpb * TICKS_PER_QUARTER)
        hand_val = "RH" if target_hand == "RH" else "LH"
        changed = 0
        with undo_scope(
            self._undo_manager,
            "split",
            f"小節 {start_bar}〜{end_bar} を {hand_val} へ一括割り当て",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            for n in self._plan.notes:
                if s_tick <= n.abs_ticks < e_tick:
                    n.hand = hand_val
                    n.overridden = True
                    changed += 1
            self._refresh_warnings_and_summary()
        self._log_ui("assignBarRange", f"bars={start_bar}-{end_bar},hand={hand_val}")
        self._log_cb(
            f"小節 {start_bar}〜{end_bar} の {changed} ノートを {hand_val} に変更しました。"
        )

    @Slot()
    def resetOverrides(self) -> None:
        """手動修正をすべて解除し、アルゴリズムによる自動分離へ戻す。"""
        if self._plan is None or not self._plan.notes:
            return
        self._log_ui("resetOverrides")
        with undo_scope(
            self._undo_manager,
            "split",
            "手動の左右手変更をリセット",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            self._plan.notes = [replace(n, overridden=False) for n in self._plan.notes]
            self._recompute_local()
        self._log_cb("手動の左右手変更をリセットして自動再分離しました。")

    @Slot()
    def applySplitToSoundCraft(self) -> None:
        """分離結果を RH / LH の 2 トラックとして SoundCraft へ反映する。"""
        if self._busy or self._plan is None:
            return
        self._log_ui("applySplitToSoundCraft")

        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())
        plan = self._plan
        rh_name = self._rh_track_name
        lh_name = self._lh_track_name
        mute_src = self._mute_source

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_hand_split_to_soundcraft(
                    client,
                    plan,
                    rh_track_name=rh_name,
                    lh_track_name=lh_name,
                    mute_source=mute_src,
                    log_cb=self._log_cb,
                )
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"左右手分離反映エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
