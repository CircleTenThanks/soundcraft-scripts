"""主旋律・ベース骨格抽出＆検証画面用 QObject ブリッジ。"""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import (
    CACHE_DIR,
    DEFAULT_TICKS_PER_QUARTER,
    WORK_DIR,
    render_midi_file_to_wav,
)
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.chord_analyzer import ChordAnalysisResult
from scripts.project_importer.hand_splitter import pitch_to_note_name
from scripts.project_importer.melody_bass_extractor import (
    MelodyBassPlan,
    SkeletonNote,
    _write_skeleton_smf,
    apply_melody_bass_to_soundcraft,
    build_melody_bass_plan_from_tracks,
    build_skeleton_summary,
    extract_melody_and_bass,
    validate_skeleton_coverage,
)


class MelodyBassBridge(QObject):
    """主旋律・ベース骨格抽出＆検証の UI ブリッジ。"""

    tracksChanged = Signal()
    paramsChanged = Signal()
    previewChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _planLoaded = Signal(object)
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
        self._pre_extract_snapshot: dict[str, Any] | None = None

        self._tracks: list[dict[str, Any]] = []
        self._track_items: list[dict[str, Any]] = []

        saved = get_ui_section("melody_bass")
        self._restoring = True
        self._restored_checked_ids: set[int] = {
            int(x) for x in saved.get("checked_track_ids", []) if isinstance(x, (int, float, str))
        }
        self._has_restored_checked = "checked_track_ids" in saved
        self._melody_min_pitch = int(saved.get("melody_min_pitch", 60))
        self._bass_max_pitch = int(saved.get("bass_max_pitch", 59))
        self._chord_json_path = str(saved.get("chord_json_path", ""))
        self._click_role_mode = str(saved.get("click_role_mode", "cycle"))
        self._melody_track_name = str(saved.get("melody_track_name", "Melody Skeleton"))
        self._bass_track_name = str(saved.get("bass_track_name", "Bass Skeleton"))
        self._export_melody = bool(saved.get("export_melody", True))
        self._export_bass = bool(saved.get("export_bass", True))
        self._mute_source = bool(saved.get("mute_source", False))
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

        self._plan: MelodyBassPlan | None = None
        self._preview_notes: list[dict[str, Any]] = []
        self._summary_text = (
            "「トラック一覧を更新」後、抽出元の MIDI トラックをチェックして"
            "「ノート読込 & 骨格抽出」を押してください。"
        )
        self._busy = False

        autosave_raw = str(saved.get("autosave_json_path", "")).strip()
        if autosave_raw and Path(autosave_raw).is_file():
            try:
                raw = json.loads(Path(autosave_raw).read_text(encoding="utf-8"))
                notes_list = [
                    SkeletonNote(**n) for n in raw.get("notes", []) if isinstance(n, dict)
                ]
                self._plan = MelodyBassPlan(
                    source_track_ids=[int(x) for x in raw.get("source_track_ids", [])],
                    source_track_label=str(raw.get("source_track_label", "Piano")),
                    bpm=float(raw.get("bpm", 120.0)),
                    beats_per_bar=int(raw.get("beats_per_bar", 4)),
                    total_ticks=int(raw.get("total_ticks", 0)),
                    melody_min_pitch=int(raw.get("melody_min_pitch", self._melody_min_pitch)),
                    bass_max_pitch=int(raw.get("bass_max_pitch", self._bass_max_pitch)),
                    notes=notes_list,
                    missing_melody_bars=[int(x) for x in raw.get("missing_melody_bars", [])],
                    missing_bass_bars=[int(x) for x in raw.get("missing_bass_bars", [])],
                    bar_count=int(raw.get("bar_count", 1)),
                    summary_text=str(raw.get("summary_text", self._summary_text)),
                )
                self._sync_preview_from_plan()
            except Exception:
                self._plan = None

        self._restoring = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._planLoaded.connect(self._on_plan_loaded)
        self._taskFinished.connect(self._on_task_finished)
        self.tracksChanged.connect(self._save_state)
        self.paramsChanged.connect(self._save_state)
        self.previewChanged.connect(self._save_state)

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("主旋律・ベース骨格抽出", control, detail)

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        autosave_path = ""
        if self._plan is not None:
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                target = CACHE_DIR / "melody_bass_autosave.json"
                payload = {
                    "source_track_ids": self._plan.source_track_ids,
                    "source_track_label": self._plan.source_track_label,
                    "bpm": self._plan.bpm,
                    "beats_per_bar": self._plan.beats_per_bar,
                    "total_ticks": self._plan.total_ticks,
                    "melody_min_pitch": self._plan.melody_min_pitch,
                    "bass_max_pitch": self._plan.bass_max_pitch,
                    "missing_melody_bars": self._plan.missing_melody_bars,
                    "missing_bass_bars": self._plan.missing_bass_bars,
                    "bar_count": self._plan.bar_count,
                    "summary_text": self._plan.summary_text,
                    "notes": [asdict(n) for n in self._plan.notes],
                }
                target.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                autosave_path = str(target)
            except Exception:
                autosave_path = ""
        checked_ids = (
            [int(it["id"]) for it in self._track_items if it.get("checked")]
            if self._track_items
            else sorted(self._restored_checked_ids)
        )
        update_ui_section(
            "melody_bass",
            {
                "checked_track_ids": checked_ids,
                "melody_min_pitch": self._melody_min_pitch,
                "bass_max_pitch": self._bass_max_pitch,
                "chord_json_path": self._chord_json_path,
                "click_role_mode": self._click_role_mode,
                "melody_track_name": self._melody_track_name,
                "bass_track_name": self._bass_track_name,
                "export_melody": self._export_melody,
                "export_bass": self._export_bass,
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

    @Property(str, constant=True)
    def workDirUrl(self) -> str:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(WORK_DIR)).toString()

    @Property("QVariantList", notify=tracksChanged)
    def trackItems(self) -> list[dict[str, Any]]:
        return self._track_items

    def _capture_undo_state(self) -> dict[str, Any]:
        return {
            "melody_min_pitch": int(self._melody_min_pitch),
            "bass_max_pitch": int(self._bass_max_pitch),
            "click_role_mode": str(self._click_role_mode),
            "export_melody": bool(self._export_melody),
            "export_bass": bool(self._export_bass),
            "mute_source": bool(self._mute_source),
            "checked_ids": [int(it["id"]) for it in self._track_items if it.get("checked")],
            "plan": copy.deepcopy(self._plan),
        }

    def _restore_undo_state(self, snap: dict[str, Any]) -> None:
        self._melody_min_pitch = int(snap.get("melody_min_pitch", 60))
        self._bass_max_pitch = int(snap.get("bass_max_pitch", 59))
        self._click_role_mode = str(snap.get("click_role_mode", "cycle"))
        self._export_melody = bool(snap.get("export_melody", True))
        self._export_bass = bool(snap.get("export_bass", True))
        self._mute_source = bool(snap.get("mute_source", False))
        cset = set(int(x) for x in snap.get("checked_ids", []))
        for it in self._track_items:
            it["checked"] = int(it["id"]) in cset
        self._plan = copy.deepcopy(snap.get("plan"))
        self.tracksChanged.emit()
        self.paramsChanged.emit()
        if self._plan is not None:
            self._sync_preview_from_plan()
        else:
            self.previewChanged.emit()
        self._save_state()

    @Slot(int, bool)
    def setTrackChecked(self, index: int, checked: bool) -> None:
        if 0 <= index < len(self._track_items):
            with undo_scope(
                self._undo_manager,
                "melody_bass",
                f"対象トラック選択変更 ({index + 1})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._track_items[index]["checked"] = bool(checked)
            self._log_ui("setTrackChecked", f"idx={index},checked={checked}")
            self.tracksChanged.emit()

    @Property(int, notify=paramsChanged)
    def melodyMinPitch(self) -> int:
        return self._melody_min_pitch

    @melodyMinPitch.setter
    def melodyMinPitch(self, value: int) -> None:
        val = max(21, min(108, int(value)))
        if self._melody_min_pitch != val:
            with undo_scope(
                self._undo_manager,
                "melody_bass",
                f"主旋律下限変更 ({pitch_to_note_name(val)})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._melody_min_pitch = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def melodyMinPitchLabel(self) -> str:
        return pitch_to_note_name(self._melody_min_pitch)

    @Property(int, notify=paramsChanged)
    def bassMaxPitch(self) -> int:
        return self._bass_max_pitch

    @bassMaxPitch.setter
    def bassMaxPitch(self, value: int) -> None:
        val = max(21, min(108, int(value)))
        if self._bass_max_pitch != val:
            with undo_scope(
                self._undo_manager,
                "melody_bass",
                f"ベース上限変更 ({pitch_to_note_name(val)})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._bass_max_pitch = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def bassMaxPitchLabel(self) -> str:
        return pitch_to_note_name(self._bass_max_pitch)

    @Property(str, notify=paramsChanged)
    def chordJsonPath(self) -> str:
        return self._chord_json_path

    @chordJsonPath.setter
    def chordJsonPath(self, value: str) -> None:
        val = str(value).strip()
        if self._chord_json_path != val:
            self._chord_json_path = val
            self.paramsChanged.emit()

    @Slot(str)
    def setChordJsonUrl(self, url_or_path: str) -> None:
        raw = str(url_or_path).strip()
        local = QUrl(raw).toLocalFile() if raw.startswith("file:") else raw
        if local:
            self.chordJsonPath = local

    @Property(str, notify=paramsChanged)
    def clickRoleMode(self) -> str:
        return self._click_role_mode

    @clickRoleMode.setter
    def clickRoleMode(self, value: str) -> None:
        val = str(value)
        if val in {"cycle", "melody", "bass", "exclude"} and self._click_role_mode != val:
            self._click_role_mode = val
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def melodyTrackName(self) -> str:
        return self._melody_track_name

    @melodyTrackName.setter
    def melodyTrackName(self, value: str) -> None:
        val = str(value)
        if self._melody_track_name != val:
            self._melody_track_name = val
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def bassTrackName(self) -> str:
        return self._bass_track_name

    @bassTrackName.setter
    def bassTrackName(self, value: str) -> None:
        val = str(value)
        if self._bass_track_name != val:
            self._bass_track_name = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def exportMelody(self) -> bool:
        return self._export_melody

    @exportMelody.setter
    def exportMelody(self, value: bool) -> None:
        val = bool(value)
        if self._export_melody != val:
            self._export_melody = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def exportBass(self) -> bool:
        return self._export_bass

    @exportBass.setter
    def exportBass(self, value: bool) -> None:
        val = bool(value)
        if self._export_bass != val:
            self._export_bass = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def muteSource(self) -> bool:
        return self._mute_source

    @muteSource.setter
    def muteSource(self, value: bool) -> None:
        val = bool(value)
        if self._mute_source != val:
            self._mute_source = val
            self.paramsChanged.emit()

    @Property(float, notify=paramsChanged)
    def zoom(self) -> float:
        return self._zoom

    @zoom.setter
    def zoom(self, value: float) -> None:
        val = max(1.0, min(80.0, float(value)))
        if abs(self._zoom - val) > 1e-4:
            self._zoom = val
            self.paramsChanged.emit()

    @Property(float, notify=playbackChanged)
    def playheadSec(self) -> float:
        return self._playhead_sec

    @playheadSec.setter
    def playheadSec(self, value: float) -> None:
        val = max(0.0, float(value))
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
        if val in {"both", "melody", "bass", "all"} and self._preview_filter_mode != val:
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
        if mode == "melody":
            target_notes = [n for n in self._plan.notes if n.role == "melody"]
        elif mode == "bass":
            target_notes = [n for n in self._plan.notes if n.role == "bass"]
        elif mode == "both":
            target_notes = [n for n in self._plan.notes if n.role in {"melody", "bass"}]
        else:
            target_notes = list(self._plan.notes)
        if not target_notes:
            self._log_cb("試聴対象のノートがありません（該当役割のノートが空です）。")
            return False

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        mid_out = CACHE_DIR / "melody_bass_preview.mid"
        wav_out = CACHE_DIR / "melody_bass_preview.wav"
        _write_skeleton_smf(
            mid_out,
            target_notes,
            bpm=self._plan.bpm,
            beats_per_bar=self._plan.beats_per_bar,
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
            self._log_ui("togglePlayback", "pause")
            return
        if self._preview_dirty and not self._prepare_preview_audio():
            return
        self._player.seek(self._playhead_sec)
        self._player.play()
        self._log_ui(
            "togglePlayback", f"play@{self._playhead_sec:.2f}s,mode={self._preview_filter_mode}"
        )

    @Slot()
    def stopPlayback(self) -> None:
        self._player.stop()
        self._playhead_sec = 0.0
        self.playbackChanged.emit()
        self._log_ui("stopPlayback")

    @Slot()
    def seekToStart(self) -> None:
        self.playheadSec = 0.0
        self._log_ui("seekToStart")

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
        self._log_ui("stepBar", str(delta))

    @Property(float, notify=previewChanged)
    def durationSec(self) -> float:
        if not self._plan or self._plan.bpm <= 0:
            return 0.0
        beats = float(self._plan.total_ticks) / float(DEFAULT_TICKS_PER_QUARTER)
        return beats * (60.0 / float(self._plan.bpm))

    @Property(int, notify=previewChanged)
    def totalTicks(self) -> int:
        return self._plan.total_ticks if self._plan else DEFAULT_TICKS_PER_QUARTER * 16

    @Property(int, notify=previewChanged)
    def beatsPerBar(self) -> int:
        return self._plan.beats_per_bar if self._plan else 4

    @Property(int, notify=previewChanged)
    def barCount(self) -> int:
        return self._plan.bar_count if self._plan else 4

    @Property(int, notify=previewChanged)
    def minPitch(self) -> int:
        if not self._plan or not self._plan.notes:
            return 36
        return max(21, min(n.pitch for n in self._plan.notes) - 2)

    @Property(int, notify=previewChanged)
    def maxPitch(self) -> int:
        if not self._plan or not self._plan.notes:
            return 84
        return min(108, max(n.pitch for n in self._plan.notes) + 2)

    @Property("QVariantList", notify=previewChanged)
    def previewNotes(self) -> list[dict[str, Any]]:
        return self._preview_notes

    @Property("QVariantList", notify=previewChanged)
    def missingMelodyBars(self) -> list[int]:
        return self._plan.missing_melody_bars if self._plan else []

    @Property("QVariantList", notify=previewChanged)
    def missingBassBars(self) -> list[int]:
        return self._plan.missing_bass_bars if self._plan else []

    @Property(str, notify=previewChanged)
    def summaryText(self) -> str:
        return self._summary_text

    @Property(bool, notify=previewChanged)
    def hasPlan(self) -> bool:
        return self._plan is not None and len(self._plan.notes) > 0

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    def _sync_preview_from_plan(self) -> None:
        if self._plan is None:
            self._preview_notes = []
            self.previewChanged.emit()
            return
        self._preview_notes = [
            {
                "noteId": n.note_id,
                "absTicks": n.abs_ticks,
                "lengthTicks": n.length_ticks,
                "pitch": n.pitch,
                "role": n.role,
                "overridden": n.overridden,
            }
            for n in self._plan.notes
        ]
        self._preview_dirty = True
        self._summary_text = self._plan.summary_text
        self.previewChanged.emit()

    def _recompute_local(self) -> None:
        if self._plan is None or not self._plan.notes:
            return
        chord_res = None
        if self._chord_json_path and Path(self._chord_json_path).is_file():
            try:
                chord_res = ChordAnalysisResult.load_json(self._chord_json_path)
            except Exception:
                chord_res = None
        extracted, m_mel, m_bass, bar_cnt = extract_melody_and_bass(
            self._plan.notes,
            melody_min_pitch=self._melody_min_pitch,
            bass_max_pitch=self._bass_max_pitch,
            chord_result=chord_res,
            beats_per_bar=self._plan.beats_per_bar,
        )
        self._plan.notes = extracted
        self._plan.missing_melody_bars = m_mel
        self._plan.missing_bass_bars = m_bass
        self._plan.bar_count = bar_cnt
        self._plan.melody_min_pitch = self._melody_min_pitch
        self._plan.bass_max_pitch = self._bass_max_pitch
        self._plan.summary_text = build_skeleton_summary(
            self._plan.source_track_label,
            extracted,
            m_mel,
            m_bass,
            bar_cnt,
            melody_min_pitch=self._melody_min_pitch,
            bass_max_pitch=self._bass_max_pitch,
        )
        self._sync_preview_from_plan()

    def _refresh_validation_after_edit(self) -> None:
        if self._plan is None:
            return
        m_mel, m_bass, bar_cnt = validate_skeleton_coverage(
            self._plan.notes, beats_per_bar=self._plan.beats_per_bar
        )
        self._plan.missing_melody_bars = m_mel
        self._plan.missing_bass_bars = m_bass
        self._plan.bar_count = bar_cnt
        self._plan.summary_text = build_skeleton_summary(
            self._plan.source_track_label,
            self._plan.notes,
            m_mel,
            m_bass,
            bar_cnt,
            melody_min_pitch=self._melody_min_pitch,
            bass_max_pitch=self._bass_max_pitch,
        )
        self._sync_preview_from_plan()

    @Slot(list)
    def _on_tracks_loaded(self, tracks: list[dict[str, Any]]) -> None:
        had_prev = len(self._tracks) > 0
        prev_checked = (
            {int(it["id"]) for it in self._track_items if it.get("checked")}
            if had_prev
            else self._restored_checked_ids
        )
        self._tracks = tracks
        self._track_items = [
            {
                "id": int(t["id"]),
                "name": str(t.get("name", f"Track {t['id']}")),
                "kind": str(t.get("kind", "instrument")),
                "checked": (
                    (int(t["id"]) in prev_checked)
                    if (had_prev or self._has_restored_checked)
                    else (i == 0)
                ),
            }
            for i, t in enumerate(tracks)
        ]
        self.tracksChanged.emit()
        self._log_cb(f"骨格抽出用 MIDI トラック一覧を取得しました（{len(tracks)} 件）。")

    @Slot(object)
    def _on_plan_loaded(self, plan: Any) -> None:
        self._busy = False
        self.busyChanged.emit()
        before_snap = self._pre_extract_snapshot
        self._pre_extract_snapshot = None
        if isinstance(plan, MelodyBassPlan):
            self._plan = plan
            self._sync_preview_from_plan()
            if before_snap is not None:
                self._undo_manager.push_snapshot(
                    "melody_bass",
                    "主旋律・ベースを再抽出",
                    before_snap,
                    self._capture_undo_state(),
                    self._restore_undo_state,
                )
            self._log_cb("主旋律・ベース骨格抽出プレビューの準備が完了しました。")

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Slot()
    def refreshTracks(self) -> None:
        if self._busy:
            return
        self._log_ui("refreshTracks")
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                client.ensure_connected()
                session = client.session_inspect("full")
                tracks = [
                    t
                    for t in session.get("tracks", [])
                    if isinstance(t, dict)
                    and "id" in t
                    and str(t.get("kind", "")) in {"instrument", "midi"}
                ]
                self._tracksLoaded.emit(tracks)
            except Exception as exc:
                self._log_cb(f"トラック取得エラー: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def loadAndExtract(self) -> None:
        if self._busy:
            return
        selected_ids = [int(it["id"]) for it in self._track_items if it.get("checked")]
        if not selected_ids:
            self._log_cb("エラー: 抽出対象の MIDI トラックを 1 つ以上選択してください。")
            return
        self._log_ui("loadAndExtract", f"tracks={selected_ids}")
        self._pre_extract_snapshot = self._capture_undo_state() if self._plan is not None else None
        port = int(self._get_port())
        mel_min = self._melody_min_pitch
        bass_max = self._bass_max_pitch
        cjson = self._chord_json_path
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                plan = build_melody_bass_plan_from_tracks(
                    client,
                    selected_ids,
                    melody_min_pitch=mel_min,
                    bass_max_pitch=bass_max,
                    chord_json_path=cjson,
                    log_cb=self._log_cb,
                )
                self._planLoaded.emit(plan)
            except (SoundCraftError, Exception) as exc:
                self._log_cb(f"骨格抽出エラー: {exc}")
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot(int)
    def handleNoteClick(self, note_id: int) -> None:
        """ピアノロール上のノートクリックで役割を変更する。"""
        if not self._plan:
            return
        order = ["melody", "bass", "exclude"]
        for n in self._plan.notes:
            if n.note_id == note_id:
                new_role = (
                    order[(order.index(n.role) + 1) % len(order)]
                    if (self._click_role_mode == "cycle" and n.role in order)
                    else (order[0] if self._click_role_mode == "cycle" else self._click_role_mode)
                )
                with undo_scope(
                    self._undo_manager,
                    "melody_bass",
                    f"ノート役割変更 ({new_role})",
                    self._capture_undo_state,
                    self._restore_undo_state,
                ):
                    n.role = new_role
                    n.overridden = True
                    self._refresh_validation_after_edit()
                self._log_ui("handleNoteClick", f"id={note_id},role={n.role}")
                return

    @Slot(int, int, str)
    def assignBarRangeRole(self, start_bar: int, end_bar: int, role: str) -> None:
        """指定小節範囲内のノート役割を一括割り当てする。"""
        if not self._plan or role not in {"melody", "bass", "exclude"}:
            return
        bpb = max(1, self._plan.beats_per_bar)
        tpb = DEFAULT_TICKS_PER_QUARTER * bpb
        lo = (max(1, int(start_bar)) - 1) * tpb
        hi = max(int(start_bar), int(end_bar)) * tpb
        changed = 0
        with undo_scope(
            self._undo_manager,
            "melody_bass",
            f"小節 {start_bar}〜{end_bar} の役割一括変更 ({role})",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            for n in self._plan.notes:
                if lo <= n.abs_ticks < hi:
                    n.role = role
                    n.overridden = True
                    changed += 1
            self._refresh_validation_after_edit()
        self._log_ui("assignBarRangeRole", f"bars={start_bar}-{end_bar},role={role},cnt={changed}")

    @Slot()
    def resetManualOverrides(self) -> None:
        """手動役割変更を解除して自動再抽出する。"""
        if not self._plan:
            return
        with undo_scope(
            self._undo_manager,
            "melody_bass",
            "手動役割変更をリセット",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            for n in self._plan.notes:
                n.overridden = False
            self._recompute_local()
        self._log_ui("resetManualOverrides")

    @Slot()
    def applyToSoundCraft(self) -> None:
        if self._busy or not self._plan:
            return
        self._log_ui("applyToSoundCraft")
        port = int(self._get_port())
        plan = self._plan
        mel_name = self._melody_track_name
        bass_name = self._bass_track_name
        exp_mel = self._export_melody
        exp_bass = self._export_bass
        mute_src = self._mute_source
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                created = apply_melody_bass_to_soundcraft(
                    client,
                    plan,
                    melody_track_name=mel_name,
                    bass_track_name=bass_name,
                    export_melody=exp_mel,
                    export_bass=exp_bass,
                    mute_source=mute_src,
                    log_cb=self._log_cb,
                )
                self._log_cb(f"主旋律・ベース骨格トラックを出力しました: ids={created}")
            except (SoundCraftError, Exception) as exc:
                self._log_cb(f"出力エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
