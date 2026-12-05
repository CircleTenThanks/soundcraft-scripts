"""ピアノアレンジ自動生成画面用 QObject ブリッジ。"""

from __future__ import annotations

import copy
import threading
from typing import Any

import numpy as np
import soundfile as sf
from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR, WORK_DIR, render_midi_file_to_wav
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.arrange_generator import (
    ArrangementPlan,
    apply_arrangement_to_soundcraft,
    generate_arrangement_plan,
    rebuild_arrangement_notes,
    validate_generation_prerequisites,
    write_notes_to_smf,
)
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.logic import InstrumentPlugin, list_instrument_plugins
from scripts.project_importer.pattern_dataset import PatternDatasetStore


class ArrangeGeneratorBridge(QObject):
    """ピアノアレンジ自動生成（前提検証・DP生成・候補差し替え・試聴・SoundCraft出力）ブリッジ。"""

    tracksChanged = Signal()
    selectionChanged = Signal()
    prereqChanged = Signal()
    planChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _sessionLoaded = Signal(object, list)
    _generationDone = Signal(object, str)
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
        self._pre_generate_snapshot: dict[str, Any] | None = None

        self._store = PatternDatasetStore()
        self._session: dict[str, Any] = {}
        self._audio_tracks: list[dict[str, Any]] = []
        self._midi_tracks: list[dict[str, Any]] = []
        self._audio_labels: list[str] = ["(オーディオトラック未取得)"]
        self._midi_labels: list[str] = ["(MIDI トラック未取得)"]
        self._instrument_options: list[InstrumentPlugin | None] = [None]
        self._instrument_labels: list[str] = ["既定 (subtractive_synth)"]

        saved = get_ui_section("arrange")
        self._restoring = True
        self._restored_audio_id: int | None = (
            int(saved["audio_track_id"]) if saved.get("audio_track_id") is not None else None
        )
        self._restored_melody_id: int | None = (
            int(saved["melody_track_id"]) if saved.get("melody_track_id") is not None else None
        )
        self._restored_bass_id: int | None = (
            int(saved["bass_track_id"]) if saved.get("bass_track_id") is not None else None
        )
        self._restored_instrument_label = str(saved.get("instrument_label", ""))
        self._sel_audio = 0
        self._sel_melody = 0
        self._sel_bass = 0
        self._sel_instrument = 0
        self._chord_json_path = str(saved.get("chord_json_path", ""))
        self._include_melody = bool(saved.get("include_melody", True))
        self._include_bass = bool(saved.get("include_bass", True))
        self._apply_cleanup = bool(saved.get("apply_cleanup", True))
        self._apply_hand_split = bool(saved.get("apply_hand_split", True))

        self._prereq_items: list[dict[str, Any]] = []
        self._prereq_ok = False
        self._plan: ArrangementPlan | None = None
        self._selected_segment_index = -1
        self._busy = False

        self._player = AudioClickPreviewPlayer(parent=self)
        self._playhead_sec = 0.0
        self._playing = False
        self._music_volume = float(saved.get("music_volume", 0.60))
        self._click_volume = float(saved.get("click_volume", 0.50))
        self._arrange_volume = float(saved.get("arrange_volume", 0.90))
        self._music_muted = bool(saved.get("music_muted", False))
        self._click_muted = bool(saved.get("click_muted", True))
        self._play_with_arrange = bool(saved.get("play_with_arrange", True))
        self._restoring = False

        self._player.positionChanged.connect(self._on_pos_changed)
        self._player.playingChanged.connect(self._on_playing_changed)
        self._sessionLoaded.connect(self._on_session_loaded)
        self._generationDone.connect(self._on_generation_done)
        self._taskFinished.connect(self._on_task_finished)
        self.selectionChanged.connect(self._save_state)

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("アレンジ自動生成", control, detail)

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        aud_id = (
            int(self._audio_tracks[self._sel_audio]["id"])
            if 0 <= self._sel_audio < len(self._audio_tracks)
            else self._restored_audio_id
        )
        mel_id = (
            int(self._midi_tracks[self._sel_melody]["id"])
            if 0 <= self._sel_melody < len(self._midi_tracks)
            else self._restored_melody_id
        )
        bas_id = (
            int(self._midi_tracks[self._sel_bass]["id"])
            if 0 <= self._sel_bass < len(self._midi_tracks)
            else self._restored_bass_id
        )
        inst_label = (
            self._instrument_labels[self._sel_instrument]
            if 0 <= self._sel_instrument < len(self._instrument_labels)
            else self._restored_instrument_label
        )
        update_ui_section(
            "arrange",
            {
                "chord_json_path": self._chord_json_path,
                "include_melody": self._include_melody,
                "include_bass": self._include_bass,
                "apply_cleanup": self._apply_cleanup,
                "apply_hand_split": self._apply_hand_split,
                "audio_track_id": aud_id,
                "melody_track_id": mel_id,
                "bass_track_id": bas_id,
                "instrument_label": inst_label,
                "music_volume": self._music_volume,
                "music_muted": self._music_muted,
                "click_volume": self._click_volume,
                "click_muted": self._click_muted,
                "arrange_volume": self._arrange_volume,
                "play_with_arrange": self._play_with_arrange,
            },
        )

    @Slot(float)
    def _on_pos_changed(self, sec: float) -> None:
        self._playhead_sec = float(sec)
        self.playbackChanged.emit()

    @Slot(bool)
    def _on_playing_changed(self, playing: bool) -> None:
        self._playing = bool(playing)
        self.playbackChanged.emit()

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Slot(object, list)
    def _on_session_loaded(self, session: Any, instruments: list[Any]) -> None:
        if isinstance(session, dict):
            self._session = session
            tracks = [t for t in session.get("tracks", []) if isinstance(t, dict) and "id" in t]
            prev_aud = (
                int(self._audio_tracks[self._sel_audio]["id"])
                if 0 <= self._sel_audio < len(self._audio_tracks)
                else self._restored_audio_id
            )
            prev_mel = (
                int(self._midi_tracks[self._sel_melody]["id"])
                if 0 <= self._sel_melody < len(self._midi_tracks)
                else self._restored_melody_id
            )
            prev_bas = (
                int(self._midi_tracks[self._sel_bass]["id"])
                if 0 <= self._sel_bass < len(self._midi_tracks)
                else self._restored_bass_id
            )
            self._audio_tracks = [t for t in tracks if t.get("kind") == "audio"]
            self._midi_tracks = [t for t in tracks if t.get("kind") in {"instrument", "midi"}]
            self._audio_labels = (
                [f"{t.get('name', 'Audio')} (id:{t['id']})" for t in self._audio_tracks]
                if self._audio_tracks
                else ["(オーディオトラックなし)"]
            )
            self._midi_labels = (
                [f"{t.get('name', 'MIDI')} (id:{t['id']})" for t in self._midi_tracks]
                if self._midi_tracks
                else ["(MIDI トラックなし)"]
            )
            self._sel_audio = (
                next(
                    (i for i, t in enumerate(self._audio_tracks) if int(t["id"]) == prev_aud),
                    0,
                )
                if prev_aud is not None
                else 0
            )
            default_mel = next(
                (
                    i
                    for i, t in enumerate(self._midi_tracks)
                    if any(
                        k in str(t.get("name", "")).lower() for k in ("melody", "主旋律", "vocal")
                    )
                ),
                0,
            )
            self._sel_melody = (
                next(
                    (i for i, t in enumerate(self._midi_tracks) if int(t["id"]) == prev_mel),
                    default_mel,
                )
                if prev_mel is not None
                else default_mel
            )
            default_bas = next(
                (
                    i
                    for i, t in enumerate(self._midi_tracks)
                    if any(k in str(t.get("name", "")).lower() for k in ("bass", "ベース"))
                ),
                min(1, max(0, len(self._midi_tracks) - 1)),
            )
            self._sel_bass = (
                next(
                    (i for i, t in enumerate(self._midi_tracks) if int(t["id"]) == prev_bas),
                    default_bas,
                )
                if prev_bas is not None
                else default_bas
            )

        if instruments:
            self._instrument_options = [None, *instruments]
            self._instrument_labels = [
                "既定 (subtractive_synth)",
                *[p.display_label for p in instruments],
            ]
            if self._restored_instrument_label in self._instrument_labels:
                self._sel_instrument = self._instrument_labels.index(
                    self._restored_instrument_label
                )
            elif self._sel_instrument >= len(self._instrument_options):
                self._sel_instrument = 0

        self.tracksChanged.emit()
        self.selectionChanged.emit()
        self._evaluate_prereq()

    def _evaluate_prereq(self) -> None:
        if not self._session:
            self._prereq_items = []
            self._prereq_ok = False
            self.prereqChanged.emit()
            return
        aid = (
            int(self._audio_tracks[self._sel_audio]["id"])
            if 0 <= self._sel_audio < len(self._audio_tracks)
            else None
        )
        mid = (
            int(self._midi_tracks[self._sel_melody]["id"])
            if 0 <= self._sel_melody < len(self._midi_tracks)
            else None
        )
        bid = (
            int(self._midi_tracks[self._sel_bass]["id"])
            if 0 <= self._sel_bass < len(self._midi_tracks)
            else None
        )
        res = validate_generation_prerequisites(
            self._session,
            audio_track_id=aid,
            melody_track_id=mid,
            bass_track_id=bid,
            chord_json_path=self._chord_json_path or None,
            store=self._store,
        )
        self._prereq_items = res.items
        self._prereq_ok = res.ok
        self.prereqChanged.emit()

    def _refresh_preview_audio(self) -> None:
        if not self._plan:
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        preview_mid = CACHE_DIR / "arrange_preview.mid"
        preview_wav = CACHE_DIR / "arrange_preview_midi.wav"
        write_notes_to_smf(
            preview_mid,
            self._plan.merged_notes,
            self._plan.cc64_events,
            bpm=self._plan.bpm,
            beats_per_bar=self._plan.beats_per_bar,
        )
        render_midi_file_to_wav(preview_mid, preview_wav, trim_leading_silence_sec=0.0)
        self._player.load_audio(self._plan.audio_path, self._plan.beat_times)

        # 生成アレンジ WAV を _overlay バッファとしてロードし、元音声と音量バランス試聴する
        arr_data, sr = sf.read(str(preview_wav), dtype="float32")
        if arr_data.ndim > 1:
            arr_data = np.mean(arr_data, axis=1)
        target_len = len(self._player._music)
        overlay = np.zeros(target_len, dtype=np.float32)
        copy_n = min(target_len, len(arr_data))
        if copy_n > 0:
            overlay[:copy_n] = arr_data[:copy_n]
        self._player._overlay = np.clip(overlay, -1.0, 1.0)
        self._player.set_music_volume(self._music_volume, self._music_muted)
        self._player.set_click_volume(self._click_volume, self._click_muted)
        self._player.set_overlay_enabled(self._play_with_arrange, self._arrange_volume)

    def _capture_undo_state(self) -> dict[str, Any]:
        return {
            "include_melody": bool(self._include_melody),
            "include_bass": bool(self._include_bass),
            "apply_cleanup": bool(self._apply_cleanup),
            "apply_hand_split": bool(self._apply_hand_split),
            "selected_segment_index": int(self._selected_segment_index),
            "plan": copy.deepcopy(self._plan),
        }

    def _restore_undo_state(self, snap: dict[str, Any]) -> None:
        self._include_melody = bool(snap.get("include_melody", True))
        self._include_bass = bool(snap.get("include_bass", True))
        self._apply_cleanup = bool(snap.get("apply_cleanup", True))
        self._apply_hand_split = bool(snap.get("apply_hand_split", True))
        self._plan = copy.deepcopy(snap.get("plan"))
        n = len(self._plan.segment_plans) if self._plan else 0
        sel = int(snap.get("selected_segment_index", 0))
        self._selected_segment_index = sel if 0 <= sel < n else (0 if n > 0 else -1)
        self._refresh_preview_audio()
        self.selectionChanged.emit()
        self.planChanged.emit()
        self.playbackChanged.emit()
        self._save_state()

    @Slot(object, str)
    def _on_generation_done(self, plan: Any, err: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        before_snap = self._pre_generate_snapshot
        self._pre_generate_snapshot = None
        if err:
            self._log_cb(f"アレンジ生成エラー: {err}")
            return
        if isinstance(plan, ArrangementPlan):
            self._plan = plan
            self._selected_segment_index = 0 if plan.segment_plans else -1
            self._refresh_preview_audio()
            if before_snap is not None:
                self._undo_manager.push_snapshot(
                    "arrange_gen",
                    "ピアノアレンジを再生成",
                    before_snap,
                    self._capture_undo_state(),
                    self._restore_undo_state,
                )
            self.planChanged.emit()
            self.selectionChanged.emit()
            self.playbackChanged.emit()

    @Property("QStringList", notify=tracksChanged)
    def audioTrackLabels(self) -> list[str]:
        return self._audio_labels

    @Property("QStringList", notify=tracksChanged)
    def midiTrackLabels(self) -> list[str]:
        return self._midi_labels

    @Property("QStringList", notify=tracksChanged)
    def instrumentLabels(self) -> list[str]:
        return self._instrument_labels

    @Property(int, notify=selectionChanged)
    def selectedAudioTrackIndex(self) -> int:
        return self._sel_audio

    @selectedAudioTrackIndex.setter
    def selectedAudioTrackIndex(self, value: int) -> None:
        if self._sel_audio != value:
            self._sel_audio = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    @Property(int, notify=selectionChanged)
    def selectedMelodyTrackIndex(self) -> int:
        return self._sel_melody

    @selectedMelodyTrackIndex.setter
    def selectedMelodyTrackIndex(self, value: int) -> None:
        if self._sel_melody != value:
            self._sel_melody = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    @Property(int, notify=selectionChanged)
    def selectedBassTrackIndex(self) -> int:
        return self._sel_bass

    @selectedBassTrackIndex.setter
    def selectedBassTrackIndex(self, value: int) -> None:
        if self._sel_bass != value:
            self._sel_bass = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    @Property(int, notify=selectionChanged)
    def selectedInstrumentIndex(self) -> int:
        return self._sel_instrument

    @selectedInstrumentIndex.setter
    def selectedInstrumentIndex(self, value: int) -> None:
        if self._sel_instrument != value:
            self._sel_instrument = value
            self.selectionChanged.emit()

    @Property(str, notify=selectionChanged)
    def chordJsonPath(self) -> str:
        return self._chord_json_path

    @chordJsonPath.setter
    def chordJsonPath(self, value: str) -> None:
        clean = value.strip()
        if self._chord_json_path != clean:
            self._chord_json_path = clean
            self.selectionChanged.emit()
            self._evaluate_prereq()
            self._save_state()

    @Property(bool, notify=selectionChanged)
    def includeMelodySkeleton(self) -> bool:
        return self._include_melody

    @includeMelodySkeleton.setter
    def includeMelodySkeleton(self, value: bool) -> None:
        v = bool(value)
        if self._include_melody != v:
            with undo_scope(
                self._undo_manager,
                "arrange_gen",
                "主旋律骨格オプション切替",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._include_melody = v
            self.selectionChanged.emit()
            self._save_state()

    @Property(bool, notify=selectionChanged)
    def includeBassSkeleton(self) -> bool:
        return self._include_bass

    @includeBassSkeleton.setter
    def includeBassSkeleton(self, value: bool) -> None:
        v = bool(value)
        if self._include_bass != v:
            with undo_scope(
                self._undo_manager,
                "arrange_gen",
                "ベース骨格オプション切替",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._include_bass = v
            self.selectionChanged.emit()
            self._save_state()

    @Property(bool, notify=selectionChanged)
    def applyCleanup(self) -> bool:
        return self._apply_cleanup

    @applyCleanup.setter
    def applyCleanup(self, value: bool) -> None:
        v = bool(value)
        if self._apply_cleanup != v:
            with undo_scope(
                self._undo_manager,
                "arrange_gen",
                "クリーンアップ自動適用切替",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._apply_cleanup = v
            self.selectionChanged.emit()
            self._save_state()

    @Property(bool, notify=selectionChanged)
    def applyHandSplit(self) -> bool:
        return self._apply_hand_split

    @applyHandSplit.setter
    def applyHandSplit(self, value: bool) -> None:
        v = bool(value)
        if self._apply_hand_split != v:
            with undo_scope(
                self._undo_manager,
                "arrange_gen",
                "左右手分離オプション切替",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._apply_hand_split = v
            self.selectionChanged.emit()
            self._save_state()

    @Property("QVariantList", notify=prereqChanged)
    def prereqItems(self) -> list[dict[str, Any]]:
        return self._prereq_items

    @Property(bool, notify=prereqChanged)
    def prereqOk(self) -> bool:
        return self._prereq_ok

    @Property(bool, notify=planChanged)
    def hasPlan(self) -> bool:
        return self._plan is not None and bool(self._plan.segment_plans)

    @Property("QVariantList", notify=planChanged)
    def segmentPlans(self) -> list[dict[str, Any]]:
        if not self._plan:
            return []
        bpb = max(1, int(self._plan.beats_per_bar))
        rows: list[dict[str, Any]] = []
        for sp in self._plan.segment_plans:
            pat = sp.selected_pattern
            bar_n = int(sp.start_beat // bpb) + 1
            beat_in = (sp.start_beat % bpb) + 1.0
            pos_lbl = f"{bar_n}.{int(round(beat_in))}"
            pat_lbl = (
                f"{pat.song_title}#{pat.segment_index + 1} ({pat.chord})"
                if pat is not None
                else "(なし)"
            )
            lead_lbl = f"+{pat.lead_in_beats:.2f}拍" if (pat and pat.lead_in_beats > 0.05) else ""
            rows.append(
                {
                    "index": sp.segment_index,
                    "barLabel": pos_lbl,
                    "chord": sp.chord,
                    "patternLabel": pat_lbl,
                    "leadLabel": lead_lbl,
                    "dynLabel": f"vel≈{sp.velocity_record.mean_velocity:.0f}"
                    if sp.velocity_record
                    else "-",
                }
            )
        return rows

    @Property(int, notify=selectionChanged)
    def selectedSegmentIndex(self) -> int:
        return self._selected_segment_index

    @Property("QVariantList", notify=selectionChanged)
    def selectedSegmentCandidates(self) -> list[dict[str, Any]]:
        if not self._plan or not (
            0 <= self._selected_segment_index < len(self._plan.segment_plans)
        ):
            return []
        sp = self._plan.segment_plans[self._selected_segment_index]
        return [
            {
                "index": i,
                "chord": c.pattern.chord,
                "reason": c.reason,
                "score": c.score,
                "selected": i == sp.selected_candidate_index,
            }
            for i, c in enumerate(sp.candidates)
        ]

    @Property(str, constant=True)
    def workDirUrl(self) -> str:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(WORK_DIR)).toString()

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(float, notify=playbackChanged)
    def durationSec(self) -> float:
        return self._plan.duration_sec if self._plan else 0.0

    @Property(float, notify=playbackChanged)
    def playheadSec(self) -> float:
        return self._playhead_sec

    @Property(bool, notify=playbackChanged)
    def playing(self) -> bool:
        return self._playing

    @Property(float, notify=playbackChanged)
    def musicVolume(self) -> float:
        return self._music_volume

    @musicVolume.setter
    def musicVolume(self, value: float) -> None:
        v = max(0.0, min(1.0, float(value)))
        self._music_volume = v
        self._player.set_music_volume(v, self._music_muted)
        self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def musicMuted(self) -> bool:
        return self._music_muted

    @musicMuted.setter
    def musicMuted(self, value: bool) -> None:
        self._music_muted = bool(value)
        self._player.set_music_volume(self._music_volume, self._music_muted)
        self.playbackChanged.emit()

    @Property(float, notify=playbackChanged)
    def clickVolume(self) -> float:
        return self._click_volume

    @clickVolume.setter
    def clickVolume(self, value: float) -> None:
        v = max(0.0, min(1.0, float(value)))
        self._click_volume = v
        self._player.set_click_volume(v, self._click_muted)
        self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def clickMuted(self) -> bool:
        return self._click_muted

    @clickMuted.setter
    def clickMuted(self, value: bool) -> None:
        self._click_muted = bool(value)
        self._player.set_click_volume(self._click_volume, self._click_muted)
        self.playbackChanged.emit()

    @Property(float, notify=playbackChanged)
    def arrangeVolume(self) -> float:
        return self._arrange_volume

    @arrangeVolume.setter
    def arrangeVolume(self, value: float) -> None:
        v = max(0.0, min(1.0, float(value)))
        self._arrange_volume = v
        self._player.set_overlay_enabled(self._play_with_arrange, v)
        self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def playWithArrange(self) -> bool:
        return self._play_with_arrange

    @playWithArrange.setter
    def playWithArrange(self, value: bool) -> None:
        self._play_with_arrange = bool(value)
        self._player.set_overlay_enabled(self._play_with_arrange, self._arrange_volume)
        self.playbackChanged.emit()

    @Slot(str)
    def setChordJsonUrl(self, url_or_path: str) -> None:
        raw = str(url_or_path).strip()
        self.chordJsonPath = QUrl(raw).toLocalFile() if raw.startswith("file:") else raw

    @Slot()
    def refreshSessionAndPresets(self) -> None:
        if self._busy:
            return
        self._log_ui("refreshSessionAndPresets")
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    client.launch()
                session = client.session_inspect("full")
                insts = list_instrument_plugins(client)
                self._sessionLoaded.emit(session, insts)
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"生成用セッション取得失敗: {exc}")
                self._sessionLoaded.emit(None, [])

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def generateArrangement(self) -> None:
        if self._busy or not self._prereq_ok:
            return
        self._log_ui("generateArrangement")
        self._pre_generate_snapshot = self._capture_undo_state() if self._plan is not None else None
        aid = int(self._audio_tracks[self._sel_audio]["id"])
        mid = int(self._midi_tracks[self._sel_melody]["id"])
        bid = int(self._midi_tracks[self._sel_bass]["id"])
        json_p = self._chord_json_path or None
        inc_mel = self._include_melody
        inc_bass = self._include_bass
        cleanup = self._apply_cleanup
        split = self._apply_hand_split
        port = int(self._get_port())

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                plan = generate_arrangement_plan(
                    client,
                    audio_track_id=aid,
                    melody_track_id=mid,
                    bass_track_id=bid,
                    chord_json_path=json_p,
                    include_melody_skeleton=inc_mel,
                    include_bass_skeleton=inc_bass,
                    apply_cleanup=cleanup,
                    apply_hand_split=split,
                    store=self._store,
                    log_cb=self._log_cb,
                )
                self._generationDone.emit(plan, "")
            except Exception as exc:
                self._generationDone.emit(None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    @Slot(int)
    def selectSegment(self, index: int) -> None:
        if self._plan and 0 <= index < len(self._plan.segment_plans):
            self._selected_segment_index = int(index)
            self.selectionChanged.emit()

    @Slot(int, int)
    def replaceSegmentCandidate(self, seg_index: int, cand_index: int) -> None:
        if not self._plan or not (0 <= seg_index < len(self._plan.segment_plans)):
            return
        sp = self._plan.segment_plans[seg_index]
        if not (0 <= cand_index < len(sp.candidates)):
            return
        with undo_scope(
            self._undo_manager,
            "arrange_gen",
            f"区間 {seg_index + 1} パターン変更",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            sp.selected_candidate_index = int(cand_index)
            rebuild_arrangement_notes(
                self._plan,
                include_melody_skeleton=self._include_melody,
                include_bass_skeleton=self._include_bass,
                apply_cleanup=self._apply_cleanup,
                apply_hand_split=self._apply_hand_split,
            )
            self._refresh_preview_audio()
        self.planChanged.emit()
        self.selectionChanged.emit()
        self._log_ui("replaceSegmentCandidate", f"seg={seg_index + 1},cand={cand_index + 1}")
        self._log_cb(
            f"区間 {seg_index + 1} ({sp.chord}) のパターンを"
            f"「{sp.candidates[cand_index].reason}」へ差し替えました。"
        )

    @Slot()
    def togglePlayback(self) -> None:
        if not self._plan:
            return
        if self._playing:
            self._player.stop()
        else:
            self._player.play(self._playhead_sec)

    @Slot()
    def stopPlayback(self) -> None:
        self._player.stop()
        self._playhead_sec = 0.0
        self.playbackChanged.emit()

    @Slot(float)
    def seekTo(self, sec: float) -> None:
        if not self._plan:
            return
        self._playhead_sec = max(0.0, min(self._plan.duration_sec, float(sec)))
        self._player.seek(self._playhead_sec)
        self.playbackChanged.emit()

    @Slot(int)
    def stepBar(self, delta: int) -> None:
        if not self._plan or not self._plan.beat_times:
            return
        bpb = max(1, int(self._plan.beats_per_bar))
        beats = self._plan.beat_times
        cur_b = 0
        for i, bt in enumerate(beats):
            if bt <= self._playhead_sec + 0.05:
                cur_b = i
        cur_bar = cur_b // bpb
        target_b = max(0, min(len(beats) - 1, (cur_bar + delta) * bpb))
        self.seekTo(beats[target_b])

    @Slot()
    def applyToSoundCraft(self) -> None:
        if self._busy or not self._plan:
            return
        self._log_ui("applyToSoundCraft")
        plan = self._plan
        split = self._apply_hand_split
        inst = (
            self._instrument_options[self._sel_instrument]
            if 0 <= self._sel_instrument < len(self._instrument_options)
            else None
        )
        port = int(self._get_port())

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_arrangement_to_soundcraft(
                    client,
                    plan,
                    split_hands=split,
                    instrument=inst,
                    log_cb=self._log_cb,
                )
            except Exception as exc:
                self._log_cb(f"SoundCraft 反映エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
