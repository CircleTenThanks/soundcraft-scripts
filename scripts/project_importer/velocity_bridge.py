"""ベロシティ・抑揚単独適用画面用 QObject ブリッジ。"""

from __future__ import annotations

import copy
import threading
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import (
    CACHE_DIR,
    DEFAULT_TICKS_PER_QUARTER,
    WORK_DIR,
    render_midi_file_to_wav,
    write_simple_notes_smf,
)
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.velocity_applicator import (
    TrackVelocityResult,
    VelocityApplyPlan,
    apply_dynamics_to_track_notes,
    apply_velocity_plan_to_soundcraft,
    build_velocity_apply_plan,
)


class VelocityApplyBridge(QObject):
    """既存ピアノ MIDI へのベロシティ抑揚単独適用 UI ブリッジ。"""

    tracksChanged = Signal()
    paramsChanged = Signal()
    previewChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _sessionLoaded = Signal(list, list)
    _planDone = Signal(object)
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
        self._pre_analyze_snapshot: dict[str, Any] | None = None

        self._audio_tracks: list[dict[str, Any]] = []
        self._audio_labels: list[str] = ["(基準音声なし / 均等特徴)"]
        self._midi_tracks: list[dict[str, Any]] = []
        self._midi_items: list[dict[str, Any]] = []

        saved = get_ui_section("velocity_apply")
        self._restoring = True
        self._restored_audio_id: int | None = (
            int(saved["audio_track_id"]) if saved.get("audio_track_id") is not None else None
        )
        self._restored_checked_ids: set[int] = {
            int(x) for x in saved.get("checked_midi_ids", []) if isinstance(x, (int, float, str))
        }
        self._has_restored_checked = "checked_midi_ids" in saved

        self._sel_audio = 0
        self._chord_json_path = str(saved.get("chord_json_path", ""))
        self._strength_pct = float(saved.get("strength_pct", 100.0))
        self._min_velocity = int(saved.get("min_velocity", 20))
        self._max_velocity = int(saved.get("max_velocity", 120))
        self._output_suffix = str(saved.get("output_suffix", " (Dynamics)"))
        self._mute_source = bool(saved.get("mute_source", True))
        self._preview_mode = str(saved.get("preview_mode", "after"))  # "after" | "before"
        self._zoom = float(saved.get("zoom", 1.0))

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

        self._plan: VelocityApplyPlan | None = None
        self._segment_items: list[dict[str, Any]] = []
        self._preview_notes: list[dict[str, Any]] = []
        self._total_ticks = DEFAULT_TICKS_PER_QUARTER * 16
        self._min_pitch = 36
        self._max_pitch = 84
        self._summary_text = (
            "「セッション再読込」後、対象 MIDI トラックと基準音声を選び、"
            "「抑揚を解析 & プレビュー」を押してください。"
        )
        self._busy = False
        self._restoring = False

        self._sessionLoaded.connect(self._on_session_loaded)
        self._planDone.connect(self._on_plan_done)
        self._taskFinished.connect(self._on_task_finished)
        self.tracksChanged.connect(self._save_state)
        self.paramsChanged.connect(self._save_state)

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("ベロシティ・抑揚単独適用", control, detail)

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        aud_id: int | None = None
        if 1 <= self._sel_audio <= len(self._audio_tracks):
            aud_id = int(self._audio_tracks[self._sel_audio - 1]["id"])
        elif self._sel_audio == 0:
            aud_id = None
        else:
            aud_id = self._restored_audio_id

        checked_ids = (
            [int(it["id"]) for it in self._midi_items if it.get("checked")]
            if self._midi_items
            else sorted(self._restored_checked_ids)
        )
        update_ui_section(
            "velocity_apply",
            {
                "audio_track_id": aud_id,
                "checked_midi_ids": checked_ids,
                "chord_json_path": self._chord_json_path,
                "strength_pct": self._strength_pct,
                "min_velocity": self._min_velocity,
                "max_velocity": self._max_velocity,
                "output_suffix": self._output_suffix,
                "mute_source": self._mute_source,
                "preview_mode": self._preview_mode,
                "zoom": self._zoom,
                "music_volume": self._music_volume,
                "music_muted": self._music_muted,
                "click_volume": self._click_volume,
                "click_muted": self._click_muted,
            },
        )

    @Property(str, constant=True)
    def workDirUrl(self) -> str:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(WORK_DIR)).toString()

    @Property("QStringList", notify=tracksChanged)
    def audioTrackLabels(self) -> list[str]:
        return self._audio_labels

    @Property(int, notify=tracksChanged)
    def selectedAudioIndex(self) -> int:
        return self._sel_audio

    @selectedAudioIndex.setter
    def selectedAudioIndex(self, value: int) -> None:
        if 0 <= value < len(self._audio_labels) and self._sel_audio != value:
            self._sel_audio = value
            self.tracksChanged.emit()

    @Property("QVariantList", notify=tracksChanged)
    def midiTrackItems(self) -> list[dict[str, Any]]:
        return self._midi_items

    def _capture_undo_state(self) -> dict[str, Any]:
        return {
            "checked_ids": [int(it["id"]) for it in self._midi_items if it.get("checked")],
            "strength_pct": float(self._strength_pct),
            "min_velocity": int(self._min_velocity),
            "max_velocity": int(self._max_velocity),
            "mute_source": bool(self._mute_source),
            "plan": copy.deepcopy(self._plan),
        }

    def _restore_undo_state(self, snap: dict[str, Any]) -> None:
        cset = set(int(x) for x in snap.get("checked_ids", []))
        for it in self._midi_items:
            it["checked"] = int(it["id"]) in cset
        self._strength_pct = float(snap.get("strength_pct", 100.0))
        self._min_velocity = int(snap.get("min_velocity", 20))
        self._max_velocity = int(snap.get("max_velocity", 120))
        self._mute_source = bool(snap.get("mute_source", True))
        self._plan = copy.deepcopy(snap.get("plan"))
        self._preview_dirty = True
        self.tracksChanged.emit()
        self.paramsChanged.emit()
        if self._plan is not None:
            self._sync_segment_items_from_plan()
        else:
            self.previewChanged.emit()
        self._save_state()

    @Slot(int, bool)
    def setMidiTrackChecked(self, index: int, checked: bool) -> None:
        if 0 <= index < len(self._midi_items):
            with undo_scope(
                self._undo_manager,
                "velocity_apply",
                f"抑揚対象トラック選択変更 ({index + 1})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._midi_items[index]["checked"] = bool(checked)
            self._log_ui("setMidiTrackChecked", f"idx={index},checked={checked}")
            self.tracksChanged.emit()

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

    @Property(float, notify=paramsChanged)
    def strengthPct(self) -> float:
        return self._strength_pct

    @strengthPct.setter
    def strengthPct(self, value: float) -> None:
        val = max(0.0, min(200.0, float(value)))
        if abs(self._strength_pct - val) > 1e-4:
            with undo_scope(
                self._undo_manager,
                "velocity_apply",
                f"抑揚強度変更 ({val:.0f}%)",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._strength_pct = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def minVelocity(self) -> int:
        return self._min_velocity

    @minVelocity.setter
    def minVelocity(self, value: int) -> None:
        val = max(1, min(127, int(value)))
        if self._min_velocity != val:
            with undo_scope(
                self._undo_manager,
                "velocity_apply",
                f"最小ベロシティ変更 ({val})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._min_velocity = val
                if self._max_velocity < val:
                    self._max_velocity = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def maxVelocity(self) -> int:
        return self._max_velocity

    @maxVelocity.setter
    def maxVelocity(self, value: int) -> None:
        val = max(self._min_velocity, min(127, int(value)))
        if self._max_velocity != val:
            with undo_scope(
                self._undo_manager,
                "velocity_apply",
                f"最大ベロシティ変更 ({val})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._max_velocity = val
                self._recompute_local()
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def outputSuffix(self) -> str:
        return self._output_suffix

    @outputSuffix.setter
    def outputSuffix(self, value: str) -> None:
        val = str(value)
        if self._output_suffix != val:
            self._output_suffix = val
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

    @Property(str, notify=paramsChanged)
    def previewMode(self) -> str:
        return self._preview_mode

    @previewMode.setter
    def previewMode(self, value: str) -> None:
        val = str(value)
        if val in {"after", "before"} and self._preview_mode != val:
            self._preview_mode = val
            self._preview_dirty = True
            self.paramsChanged.emit()
            if self._playing:
                self._player.stop()
                self._prepare_preview_audio()
                self._player.seek(self._playhead_sec)
                self._player.play()

    @Property(float, notify=playbackChanged)
    def playheadSec(self) -> float:
        return self._playhead_sec

    @playheadSec.setter
    def playheadSec(self, value: float) -> None:
        val = max(0.0, min(self.durationSec, float(value)))
        if abs(self._playhead_sec - val) > 1e-4:
            self._playhead_sec = val
            self._player.seek(val)
            self.playbackChanged.emit()

    @Property(float, notify=previewChanged)
    def durationSec(self) -> float:
        return self._plan.duration_sec if self._plan else 0.0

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

    @Property(float, notify=paramsChanged)
    def zoom(self) -> float:
        return self._zoom

    @zoom.setter
    def zoom(self, value: float) -> None:
        val = max(1.0, min(80.0, float(value)))
        if abs(self._zoom - val) > 1e-4:
            self._zoom = val
            self.paramsChanged.emit()

    @Property(int, notify=previewChanged)
    def totalTicks(self) -> int:
        return self._total_ticks

    @Property(int, notify=previewChanged)
    def beatsPerBar(self) -> int:
        return self._plan.beats_per_bar if self._plan else 4

    @Property(int, notify=previewChanged)
    def minPitch(self) -> int:
        return self._min_pitch

    @Property(int, notify=previewChanged)
    def maxPitch(self) -> int:
        return self._max_pitch

    @Property("QVariantList", notify=previewChanged)
    def previewNotes(self) -> list[dict[str, Any]]:
        return self._preview_notes

    @Property("QVariantList", notify=previewChanged)
    def segmentPreviews(self) -> list[dict[str, Any]]:
        return self._segment_items

    @Property(str, notify=previewChanged)
    def summaryText(self) -> str:
        return self._summary_text

    @Property(bool, notify=previewChanged)
    def hasPlan(self) -> bool:
        return self._plan is not None and bool(self._plan.track_results)

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Slot(float)
    def _on_audio_pos(self, sec: float) -> None:
        self._playhead_sec = float(sec)
        self.playbackChanged.emit()

    @Slot(bool)
    def _on_audio_state(self, playing: bool) -> None:
        self._playing = bool(playing)
        self.playbackChanged.emit()

    @Slot(list, list)
    def _on_session_loaded(
        self, audio_tracks: list[dict[str, Any]], midi_tracks: list[dict[str, Any]]
    ) -> None:
        had_prev = len(self._midi_tracks) > 0
        prev_aud_id = (
            int(self._audio_tracks[self._sel_audio - 1]["id"])
            if 1 <= self._sel_audio <= len(self._audio_tracks)
            else self._restored_audio_id
        )
        prev_checked = (
            {int(it["id"]) for it in self._midi_items if it.get("checked")}
            if had_prev
            else self._restored_checked_ids
        )
        self._audio_tracks = audio_tracks
        self._audio_labels = ["(基準音声なし / 均等特徴)"] + [
            f"{t.get('name', 'Audio')} (id:{t['id']})" for t in audio_tracks
        ]
        if prev_aud_id is not None:
            idx = next(
                (i + 1 for i, t in enumerate(audio_tracks) if int(t["id"]) == prev_aud_id), 0
            )
            self._sel_audio = idx
        elif audio_tracks:
            self._sel_audio = 1
        else:
            self._sel_audio = 0

        self._midi_tracks = midi_tracks
        self._midi_items = [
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
            for i, t in enumerate(midi_tracks)
        ]
        self.tracksChanged.emit()
        self._log_cb(
            f"抑揚適用用トラックを取得しました "
            f"(音声={len(audio_tracks)}件, MIDI={len(midi_tracks)}件)。"
        )

    def _sync_segment_items_from_plan(self) -> None:
        if not self._plan:
            self._segment_items = []
            self._preview_notes = []
            self._summary_text = ""
            self.previewChanged.emit()
            return
        items: list[dict[str, Any]] = []
        for s in self._plan.segment_previews:
            delta = round(s.after_mean_vel - s.before_mean_vel, 1)
            sign = "+" if delta > 0 else ""
            items.append(
                {
                    "index": s.segment_index,
                    "barLabel": s.bar_label,
                    "chord": s.chord,
                    "beatRange": f"{s.start_beat:.1f}-{s.end_beat:.1f}",
                    "startSec": float(s.start_sec),
                    "rmsMean": round(s.rms_mean, 4),
                    "beforeVel": s.before_mean_vel,
                    "afterVel": s.after_mean_vel,
                    "deltaVel": delta,
                    "deltaText": f"{sign}{delta:.1f}" if abs(delta) >= 0.05 else "±0.0",
                    "noteCount": s.note_count,
                    "source": s.curve_source,
                }
            )
        p_notes: list[dict[str, Any]] = []
        max_tick = DEFAULT_TICKS_PER_QUARTER * max(1, self._plan.beats_per_bar) * 4
        pitches: list[int] = []
        for tr in self._plan.track_results:
            tpb = max(1, int(tr.src_data.ticks_per_beat))
            scale = float(DEFAULT_TICKS_PER_QUARTER) / float(tpb)
            for bn, an in zip(tr.before_notes, tr.after_notes, strict=True):
                abs_t = int(round(bn.start_ticks * scale))
                len_t = max(1, int(round(bn.length_ticks * scale)))
                max_tick = max(max_tick, abs_t + len_t)
                pitches.append(int(bn.pitch))
                p_notes.append(
                    {
                        "absTicks": abs_t,
                        "lengthTicks": len_t,
                        "pitch": int(bn.pitch),
                        "beforeVel": int(bn.velocity),
                        "afterVel": int(an.velocity),
                        "deltaVel": int(an.velocity) - int(bn.velocity),
                    }
                )
        self._total_ticks = max_tick
        if pitches:
            self._min_pitch = max(21, min(pitches) - 2)
            self._max_pitch = min(108, max(pitches) + 2)
        self._preview_notes = p_notes
        self._segment_items = items
        self._summary_text = self._plan.summary_text
        self.previewChanged.emit()

    def _recompute_local(self) -> None:
        if not self._plan or not self._plan.segments or not self._plan.track_results:
            return
        new_results: list[TrackVelocityResult] = []
        all_previews = []
        for tr in self._plan.track_results:
            after_notes, previews = apply_dynamics_to_track_notes(
                tr.before_notes,
                self._plan.segments,
                self._plan.vel_records,
                self._plan.seg_features,
                strength_pct=self._strength_pct,
                min_velocity=self._min_velocity,
                max_velocity=self._max_velocity,
                beats_per_bar=self._plan.beats_per_bar,
                ticks_per_beat=tr.src_data.ticks_per_beat,
            )
            new_results.append(
                TrackVelocityResult(
                    src_data=tr.src_data,
                    before_notes=tr.before_notes,
                    after_notes=after_notes,
                    cc_events=tr.cc_events,
                )
            )
            if not all_previews:
                all_previews = previews
        self._plan.track_results = new_results
        self._plan.segment_previews = all_previews
        self._plan.strength_pct = self._strength_pct
        self._plan.min_velocity = self._min_velocity
        self._plan.max_velocity = self._max_velocity
        self._plan.summary_text = (
            f"対象トラック: {len(new_results)} 件 / "
            f"抑揚パターン参照数: {len(self._plan.vel_records)} 件 / "
            f"適用強度: {self._strength_pct:.0f}% "
            f"(Velocity {self._min_velocity}〜{self._max_velocity})"
        )
        self._preview_dirty = True
        self._sync_segment_items_from_plan()

    @Slot(float)
    def seekToSec(self, sec: float) -> None:
        self.playheadSec = float(sec)
        self._log_ui("seekToSec", f"{sec:.2f}s")

    @Slot(object)
    def _on_plan_done(self, plan: Any) -> None:
        self._busy = False
        self.busyChanged.emit()
        before_snap = self._pre_analyze_snapshot
        self._pre_analyze_snapshot = None
        if not isinstance(plan, VelocityApplyPlan):
            return
        self._plan = plan
        self._preview_dirty = True
        self._sync_segment_items_from_plan()
        if before_snap is not None:
            self._undo_manager.push_snapshot(
                "velocity_apply",
                "ベロシティ抑揚を再解析",
                before_snap,
                self._capture_undo_state(),
                self._restore_undo_state,
            )
        self._log_cb(f"抑揚適用プレビュー生成完了: {plan.summary_text}")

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
                session = client.session_inspect("summary")
                tracks = [t for t in session.get("tracks", []) if isinstance(t, dict) and "id" in t]
                auds = [t for t in tracks if t.get("kind") == "audio"]
                mids = [t for t in tracks if t.get("kind") in {"instrument", "midi"}]
                self._sessionLoaded.emit(auds, mids)
            except Exception as exc:
                self._log_cb(f"トラック取得エラー: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def analyzeAndPreview(self) -> None:
        if self._busy:
            return
        selected_ids = [int(it["id"]) for it in self._midi_items if it.get("checked")]
        if not selected_ids:
            self._log_cb("エラー: 抑揚を適用する MIDI トラックを 1 つ以上チェックしてください。")
            return
        aud_id = (
            int(self._audio_tracks[self._sel_audio - 1]["id"])
            if 1 <= self._sel_audio <= len(self._audio_tracks)
            else None
        )
        self._log_ui("analyzeAndPreview", f"midi={selected_ids},audio={aud_id}")
        self._pre_analyze_snapshot = self._capture_undo_state() if self._plan is not None else None
        port = int(self._get_port())
        cjson = self._chord_json_path
        strength = self._strength_pct
        min_v = self._min_velocity
        max_v = self._max_velocity
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                plan = build_velocity_apply_plan(
                    client,
                    midi_track_ids=selected_ids,
                    audio_track_id=aud_id,
                    chord_json_path=cjson,
                    strength_pct=strength,
                    min_velocity=min_v,
                    max_velocity=max_v,
                    log_cb=self._log_cb,
                )
                self._planDone.emit(plan)
            except (SoundCraftError, Exception) as exc:
                self._log_cb(f"抑揚解析エラー: {exc}")
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _prepare_preview_audio(self) -> bool:
        if not self._plan or not self._plan.track_results:
            return False
        merged_notes = []
        for tr in self._plan.track_results:
            merged_notes.extend(
                tr.before_notes if self._preview_mode == "before" else tr.after_notes
            )
        if not merged_notes:
            return False

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        mid_out = CACHE_DIR / "velocity_preview.mid"
        wav_out = CACHE_DIR / "velocity_preview.wav"
        write_simple_notes_smf(
            mid_out,
            merged_notes,
            bpm=self._plan.bpm,
            beats_per_bar=self._plan.beats_per_bar,
            ticks_per_beat=DEFAULT_TICKS_PER_QUARTER,
        )
        render_midi_file_to_wav(mid_out, wav_out, trim_leading_silence_sec=None)
        self._player.load_audio(wav_out, self._plan.beat_times)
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
        self._log_ui("togglePlayback", f"play@{self._playhead_sec:.2f}s,mode={self._preview_mode}")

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

    @Slot()
    def applyToSoundCraft(self) -> None:
        if self._busy or not self._plan:
            return
        self._log_ui("applyToSoundCraft")
        port = int(self._get_port())
        plan = self._plan
        suffix = self._output_suffix
        mute_src = self._mute_source
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                created = apply_velocity_plan_to_soundcraft(
                    client,
                    plan,
                    suffix=suffix,
                    mute_source=mute_src,
                    log_cb=self._log_cb,
                )
                self._log_cb(f"抑揚適用済みトラックを SoundCraft へ出力しました: ids={created}")
            except (SoundCraftError, Exception) as exc:
                self._log_cb(f"SoundCraft 出力エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
