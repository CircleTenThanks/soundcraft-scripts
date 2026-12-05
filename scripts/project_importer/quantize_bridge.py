"""Cubase 同等クオンタイズ調整＆MIDI クリーンアップタブ用の QObject ブリッジ。"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.midi_quantizer import (
    MidiCCEvent,
    MidiTrackData,
    QuantizeNote,
    QuantizeParams,
    apply_cubase_quantize,
    apply_quantized_midi_to_soundcraft,
    build_grid_preview_positions,
    build_session_chord_lookup,
    deduplicate_same_pitch_notes,
    export_track_midi_data,
    fold_octave_and_limit_polyphony,
    optimize_sustain_and_note_lengths,
)

GRID_TYPES = ["1/1", "1/2", "1/4", "1/8", "1/16", "1/32", "1/64"]


class MidiQuantizeBridge(QObject):
    """Cubase 風クオンタイズ＆重複/サステイン/オクターブ/5音整理 UI ブリッジ。"""

    tracksChanged = Signal()
    selectedTrackChanged = Signal()
    paramsChanged = Signal()
    reportChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _previewDone = Signal(object, object, object, str)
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

        self._tracks: list[dict[str, Any]] = []
        self._track_labels: list[str] = ["(MIDI トラック未取得)"]
        self._selected_track_index = 0

        saved = get_ui_section("quantize")
        self._grid_index = int(saved.get("grid_index", 4))  # 1/16
        self._dotted = bool(saved.get("dotted", False))
        self._tuplet_n = int(saved.get("tuplet_n", 0))
        self._soft_quantize = bool(saved.get("soft_quantize", False))
        self._strength_pct = float(saved.get("strength_pct", 60.0))
        self._swing_pct = float(saved.get("swing_pct", 0.0))
        self._catch_range_ticks = int(saved.get("catch_range_ticks", 0))
        self._safe_range_ticks = int(saved.get("safe_range_ticks", 0))
        self._rough_ticks = int(saved.get("rough_ticks", 0))
        self._length_quantize = bool(saved.get("length_quantize", False))

        self._enable_quantize = bool(saved.get("enable_quantize", True))
        self._enable_dedup = bool(saved.get("enable_dedup", True))
        self._enable_sustain = bool(saved.get("enable_sustain", True))
        self._enable_octave_5voice = bool(saved.get("enable_octave_5voice", True))
        self._mute_source = bool(saved.get("mute_source", True))
        self._output_track_name = ""

        self._src_data: MidiTrackData | None = None
        self._preview_notes: list[QuantizeNote] = []
        self._preview_cc: list[MidiCCEvent] = []
        self._report_text = (
            "対象 MIDI トラックを選び、「プレビュー解析 (Dry-Run)」を実行してください。"
        )
        self._busy = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._previewDone.connect(self._on_preview_done)
        self._taskFinished.connect(self._on_task_finished)
        self.paramsChanged.connect(self._save_state)

    def _save_state(self) -> None:
        update_ui_section(
            "quantize",
            {
                "grid_index": self._grid_index,
                "dotted": self._dotted,
                "tuplet_n": self._tuplet_n,
                "soft_quantize": self._soft_quantize,
                "strength_pct": self._strength_pct,
                "swing_pct": self._swing_pct,
                "catch_range_ticks": self._catch_range_ticks,
                "safe_range_ticks": self._safe_range_ticks,
                "rough_ticks": self._rough_ticks,
                "length_quantize": self._length_quantize,
                "enable_quantize": self._enable_quantize,
                "enable_dedup": self._enable_dedup,
                "enable_sustain": self._enable_sustain,
                "enable_octave_5voice": self._enable_octave_5voice,
                "mute_source": self._mute_source,
            },
        )

    def _current_params(self) -> QuantizeParams:
        return QuantizeParams(
            grid_type=GRID_TYPES[self._grid_index],
            dotted=self._dotted,
            tuplet_n=self._tuplet_n,
            soft_quantize=self._soft_quantize,
            strength_pct=self._strength_pct,
            swing_pct=self._swing_pct,
            catch_range_ticks=self._catch_range_ticks,
            safe_range_ticks=self._safe_range_ticks,
            rough_ticks=self._rough_ticks,
            length_quantize=self._length_quantize,
        )

    @Slot(list)
    def _on_tracks_loaded(self, tracks: list[dict[str, Any]]) -> None:
        prev_tid = (
            int(self._tracks[self._selected_track_index]["id"])
            if 0 <= self._selected_track_index < len(self._tracks)
            else None
        )
        self._tracks = tracks
        if tracks:
            self._track_labels = [f"{t['name']} ({t['kind']}, id:{t['id']})" for t in tracks]
            keep_idx = (
                next((i for i, t in enumerate(tracks) if int(t["id"]) == prev_tid), 0)
                if prev_tid is not None
                else 0
            )
            self._selected_track_index = keep_idx
            self._output_track_name = f"{tracks[keep_idx]['name']} (Quantized)"
        else:
            self._track_labels = ["(MIDI トラックなし)"]
            self._selected_track_index = 0
            self._output_track_name = ""
        self.tracksChanged.emit()
        self.selectedTrackChanged.emit()

    @Slot(object, object, object, str)
    def _on_preview_done(
        self,
        src_data: MidiTrackData | None,
        notes: list[QuantizeNote] | None,
        cc_events: list[MidiCCEvent] | None,
        report: str,
    ) -> None:
        self._busy = False
        self.busyChanged.emit()
        if src_data is not None and notes is not None and cc_events is not None:
            self._src_data = src_data
            self._preview_notes = notes
            self._preview_cc = cc_events
        self._report_text = report
        self.reportChanged.emit()

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Property("QStringList", notify=tracksChanged)
    def trackLabels(self) -> list[str]:
        return self._track_labels

    @Property(int, notify=selectedTrackChanged)
    def selectedTrackIndex(self) -> int:
        return self._selected_track_index

    @selectedTrackIndex.setter
    def selectedTrackIndex(self, value: int) -> None:
        if 0 <= value < len(self._tracks) and self._selected_track_index != value:
            self._selected_track_index = value
            self._output_track_name = f"{self._tracks[value]['name']} (Quantized)"
            self.selectedTrackChanged.emit()

    @Property("QStringList", constant=True)
    def gridTypeLabels(self) -> list[str]:
        return GRID_TYPES

    @Property(int, notify=paramsChanged)
    def gridIndex(self) -> int:
        return self._grid_index

    def _capture_undo_state(self) -> dict[str, Any]:
        return {
            "grid_index": int(self._grid_index),
            "dotted": bool(self._dotted),
            "tuplet_n": int(self._tuplet_n),
            "soft_quantize": bool(self._soft_quantize),
            "strength_pct": float(self._strength_pct),
            "swing_pct": float(self._swing_pct),
            "catch_range_ticks": int(self._catch_range_ticks),
            "safe_range_ticks": int(self._safe_range_ticks),
            "rough_ticks": int(self._rough_ticks),
            "length_quantize": bool(self._length_quantize),
            "enable_quantize": bool(self._enable_quantize),
            "enable_dedup": bool(self._enable_dedup),
            "enable_sustain": bool(self._enable_sustain),
            "enable_octave_5voice": bool(self._enable_octave_5voice),
            "mute_source": bool(self._mute_source),
        }

    def _restore_undo_state(self, snap: dict[str, Any]) -> None:
        self._grid_index = int(snap.get("grid_index", 4))
        self._dotted = bool(snap.get("dotted", False))
        self._tuplet_n = int(snap.get("tuplet_n", 0))
        self._soft_quantize = bool(snap.get("soft_quantize", False))
        self._strength_pct = float(snap.get("strength_pct", 60.0))
        self._swing_pct = float(snap.get("swing_pct", 0.0))
        self._catch_range_ticks = int(snap.get("catch_range_ticks", 0))
        self._safe_range_ticks = int(snap.get("safe_range_ticks", 0))
        self._rough_ticks = int(snap.get("rough_ticks", 0))
        self._length_quantize = bool(snap.get("length_quantize", False))
        self._enable_quantize = bool(snap.get("enable_quantize", True))
        self._enable_dedup = bool(snap.get("enable_dedup", True))
        self._enable_sustain = bool(snap.get("enable_sustain", True))
        self._enable_octave_5voice = bool(snap.get("enable_octave_5voice", True))
        self._mute_source = bool(snap.get("mute_source", True))
        self.paramsChanged.emit()
        self._save_state()

    @gridIndex.setter
    def gridIndex(self, value: int) -> None:
        if 0 <= value < len(GRID_TYPES) and self._grid_index != value:
            with undo_scope(
                self._undo_manager,
                "quantize",
                f"グリッド変更 ({GRID_TYPES[value]})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._grid_index = value
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def dotted(self) -> bool:
        return self._dotted

    @dotted.setter
    def dotted(self, value: bool) -> None:
        val = bool(value)
        if self._dotted != val:
            with undo_scope(
                self._undo_manager,
                "quantize",
                "付点設定変更",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._dotted = val
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def tupletN(self) -> int:
        return self._tuplet_n

    @tupletN.setter
    def tupletN(self, value: int) -> None:
        val = max(0, min(11, int(value)))
        if self._tuplet_n != val:
            with undo_scope(
                self._undo_manager,
                "quantize",
                f"連符設定変更 ({val})",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._tuplet_n = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def softQuantize(self) -> bool:
        return self._soft_quantize

    @softQuantize.setter
    def softQuantize(self, value: bool) -> None:
        val = bool(value)
        if self._soft_quantize != val:
            with undo_scope(
                self._undo_manager,
                "quantize",
                "ソフトクオンタイズ変更",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._soft_quantize = val
            self.paramsChanged.emit()

    @Property(float, notify=paramsChanged)
    def strengthPct(self) -> float:
        return self._strength_pct

    @strengthPct.setter
    def strengthPct(self, value: float) -> None:
        val = max(0.0, min(100.0, float(value)))
        if abs(self._strength_pct - val) > 1e-6:
            with undo_scope(
                self._undo_manager,
                "quantize",
                f"クオンタイズ強度変更 ({val:.0f}%)",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._strength_pct = val
            self.paramsChanged.emit()

    @Property(float, notify=paramsChanged)
    def swingPct(self) -> float:
        return self._swing_pct

    @swingPct.setter
    def swingPct(self, value: float) -> None:
        val = max(0.0, min(100.0, float(value)))
        if abs(self._swing_pct - val) > 1e-6:
            with undo_scope(
                self._undo_manager,
                "quantize",
                f"スイング変更 ({val:.0f}%)",
                self._capture_undo_state,
                self._restore_undo_state,
            ):
                self._swing_pct = val
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def catchRangeTicks(self) -> int:
        return self._catch_range_ticks

    @catchRangeTicks.setter
    def catchRangeTicks(self, value: int) -> None:
        val = max(0, min(960, int(value)))
        if self._catch_range_ticks != val:
            self._catch_range_ticks = val
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def safeRangeTicks(self) -> int:
        return self._safe_range_ticks

    @safeRangeTicks.setter
    def safeRangeTicks(self, value: int) -> None:
        val = max(0, min(480, int(value)))
        if self._safe_range_ticks != val:
            self._safe_range_ticks = val
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def roughTicks(self) -> int:
        return self._rough_ticks

    @roughTicks.setter
    def roughTicks(self, value: int) -> None:
        val = max(0, min(240, int(value)))
        if self._rough_ticks != val:
            self._rough_ticks = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def lengthQuantize(self) -> bool:
        return self._length_quantize

    @lengthQuantize.setter
    def lengthQuantize(self, value: bool) -> None:
        val = bool(value)
        if self._length_quantize != val:
            self._length_quantize = val
            self.paramsChanged.emit()

    @Property("QVariantList", notify=paramsChanged)
    def gridPreviewPositions(self) -> list[float]:
        return build_grid_preview_positions(4, self._current_params())

    @Property(bool, notify=paramsChanged)
    def enableQuantize(self) -> bool:
        return self._enable_quantize

    @enableQuantize.setter
    def enableQuantize(self, value: bool) -> None:
        val = bool(value)
        if self._enable_quantize != val:
            self._enable_quantize = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def enableDedup(self) -> bool:
        return self._enable_dedup

    @enableDedup.setter
    def enableDedup(self, value: bool) -> None:
        val = bool(value)
        if self._enable_dedup != val:
            self._enable_dedup = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def enableSustain(self) -> bool:
        return self._enable_sustain

    @enableSustain.setter
    def enableSustain(self, value: bool) -> None:
        val = bool(value)
        if self._enable_sustain != val:
            self._enable_sustain = val
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def enableOctaveAnd5Voice(self) -> bool:
        return self._enable_octave_5voice

    @enableOctaveAnd5Voice.setter
    def enableOctaveAnd5Voice(self, value: bool) -> None:
        val = bool(value)
        if self._enable_octave_5voice != val:
            self._enable_octave_5voice = val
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

    @Property(str, notify=selectedTrackChanged)
    def outputTrackName(self) -> str:
        return self._output_track_name

    @outputTrackName.setter
    def outputTrackName(self, value: str) -> None:
        if self._output_track_name != value:
            self._output_track_name = value
            self.selectedTrackChanged.emit()

    @Property(str, notify=reportChanged)
    def reportText(self) -> str:
        return self._report_text

    @Property(bool, notify=reportChanged)
    def hasPreview(self) -> bool:
        return self._src_data is not None

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft から MIDI / Instrument トラック一覧を取得する。"""
        if self._busy:
            return
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    client.launch()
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
                    f"クオンタイズタブ用 MIDI トラック一覧を取得しました（{len(midi_tracks)} 件）。"
                )
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"MIDI トラック一覧の取得に失敗しました: {exc}")
                self._tracksLoaded.emit([])

        threading.Thread(target=worker, daemon=True).start()

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("MIDI クオンタイズ", control, detail)

    @Slot()
    def resetParams(self) -> None:
        """クオンタイズ設定を既定値へリセットする。"""
        self._log_ui("resetParams")
        with undo_scope(
            self._undo_manager,
            "quantize",
            "クオンタイズ設定をリセット",
            self._capture_undo_state,
            self._restore_undo_state,
        ):
            self._grid_index = 4
            self._dotted = False
            self._tuplet_n = 0
            self._soft_quantize = False
            self._strength_pct = 60.0
            self._swing_pct = 0.0
            self._catch_range_ticks = 0
            self._safe_range_ticks = 0
            self._rough_ticks = 0
            self._length_quantize = False
        self.paramsChanged.emit()
        self._log_cb("クオンタイズパラメータをリセットしました。")

    @Slot()
    def previewDryRun(self) -> None:
        """選択トラックの MIDI を読み込み、各整理処理の結果をシミュレーションする。"""
        if self._busy or not self._tracks:
            return
        self._log_ui("previewDryRun", f"grid={self._current_params().grid_type}")
        tr = self._tracks[self._selected_track_index]
        tid = int(tr["id"])
        port = int(self._get_port())
        params = self._current_params()
        do_q = self._enable_quantize
        do_dedup = self._enable_dedup
        do_sustain = self._enable_sustain
        do_oct = self._enable_octave_5voice

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                src = export_track_midi_data(client, tid)
                notes = list(src.notes)
                cc = list(src.cc_events)

                lines = [
                    f"=== MIDI クオンタイズ & 整理 Dry-Run ({src.track_name}, id:{tid}) ===",
                    f"元ノート数: {len(notes)} / 元 CC イベント数: {len(cc)}",
                ]

                if do_q:
                    notes = apply_cubase_quantize(notes, params)
                    lines.append(
                        f"1. Cubase クオンタイズ ({params.grid_type}, "
                        f"Swing={params.swing_pct:.0f}%, Soft={params.soft_quantize} "
                        f"{params.strength_pct:.0f}%): 適用後 {len(notes)} notes"
                    )

                if do_dedup:
                    notes, dedup_cnt = deduplicate_same_pitch_notes(notes)
                    lines.append(
                        f"2. 同一ピッチ重複整理: {dedup_cnt} ノート削除 -> 残り {len(notes)}"
                    )

                if do_sustain:
                    notes, cc, short_cnt = optimize_sustain_and_note_lengths(notes, cc)
                    cc64_cnt = sum(1 for e in cc if e.control == 64)
                    lines.append(
                        f"3. サステイン併用短縮 (16分音符限度): {short_cnt} ノート短縮"
                        f" / CC#64={cc64_cnt} 件"
                    )

                if do_oct:
                    chord_lookup = build_session_chord_lookup(client)
                    notes, oct_moved, poly_del = fold_octave_and_limit_polyphony(
                        notes, chord_at_tick=chord_lookup, max_voices=5
                    )
                    lines.append(
                        f"4. オクターブ折り畳み & 5音制限: 移動={oct_moved},"
                        f" 削除={poly_del} -> 最終 {len(notes)} notes"
                    )

                self._previewDone.emit(src, notes, cc, "\n".join(lines))
                self._log_cb("MIDI クオンタイズ & 整理の Dry-Run が完了しました。")
            except Exception as exc:
                self._log_cb(f"クオンタイズ Dry-Run エラー: {exc}")
                self._previewDone.emit(None, None, None, f"エラー: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def applyToSoundCraft(self) -> None:
        """プレビュー結果を新規 MIDI トラック (CC#64 含む) として SoundCraft へ反映する。"""
        if self._busy or self._src_data is None:
            return
        self._log_ui("applyToSoundCraft")
        src = self._src_data
        notes = list(self._preview_notes)
        cc = list(self._preview_cc)
        out_name = self._output_track_name
        mute_src = self._mute_source
        port = int(self._get_port())

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_quantized_midi_to_soundcraft(
                    client,
                    src,
                    notes,
                    cc,
                    new_track_name=out_name,
                    mute_source=mute_src,
                    log_cb=self._log_cb,
                )
            except Exception as exc:
                self._log_cb(f"クオンタイズ反映エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
