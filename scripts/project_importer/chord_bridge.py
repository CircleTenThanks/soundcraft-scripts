"""コード検出・コードトラック編集・コードアシスタント風試聴 UI 用ブリッジ。"""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR, WORK_DIR
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.project_importer.audio_preview import (
    AudioClickPreviewPlayer,
    ChordPreviewPlayer,
)
from scripts.project_importer.chord_analyzer import (
    EDITOR_ROOTS,
    EDITOR_TENSIONS,
    EDITOR_TYPES,
    ChordAnalysisResult,
    ChordSegment,
    _candidates_from_beat_scores,
    analyze_audio_chords,
    apply_chords_to_soundcraft_markers,
    apply_confirmed_chord_and_length,
    apply_edit_trend_ahead,
    beat_to_sec,
    build_chord_name_from_parts,
    chord_name_to_midi_pitches,
    chord_preview_midi_notes,
    compute_chord_suspect_scores,
    find_similar_confirmed_chords,
    parse_chord_to_editor_parts,
    recommend_next_chords_from_context,
    refresh_all_candidates_with_context,
    restore_chords_from_soundcraft,
    sec_to_beat,
)
from scripts.project_importer.track_sync import _bounce_single_track, _parse_tempo_events


def _candidate_bar_color(score: float) -> str:
    """Cubase Chord Assistant 風にスコアに応じたバー色を返す。"""
    if score >= 0.80:
        return "#a8c957"
    if score >= 0.65:
        return "#d8cf57"
    if score >= 0.50:
        return "#e5b869"
    return "#e29878"


def _format_beat_label(beat_pos: float, bpb: int) -> str:
    """小数拍位置から小節.拍ラベル（例: '8.3', '8.3.5'）を生成する。"""
    safe_bpb = max(1, int(bpb))
    rounded = round(float(beat_pos) * 12.0) / 12.0
    bar_num = int(rounded // safe_bpb) + 1
    rem = rounded - int(rounded // safe_bpb) * safe_bpb
    whole_b = int(rem + 1e-4)
    frac = rem - whole_b
    beat_in_bar = whole_b + 1
    if frac > 0.05:
        frac_str = f"{frac:.2f}".lstrip("0").rstrip("0")
        return f"{bar_num}.{beat_in_bar}{frac_str}"
    return f"{bar_num}.{beat_in_bar}"


class ChordAnalysisBridge(QObject):
    """コード検出・共通ルーラー連動コードトラック・候補試聴を仲介するブリッジ。"""

    tracksChanged = Signal()
    selectedAudioTrackChanged = Signal()
    analysisChanged = Signal()
    segmentsChanged = Signal()
    selectionChanged = Signal()
    assistantTabChanged = Signal()
    splitModeChanged = Signal()
    editorChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _analysisDone = Signal(object, str)
    _taskFinished = Signal()
    _deferredRestoreReady = Signal(object, object)
    _deferredRestoreFinished = Signal()

    def __init__(
        self,
        log_callback: Any,
        get_port_callback: Any,
        get_flac_callback: Any,
        ui_log_callback: Any = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._get_port = get_port_callback
        self._get_flac = get_flac_callback
        self._log_ui_cb = ui_log_callback

        self._audio_tracks: list[dict[str, Any]] = []
        self._audio_track_labels: list[str] = ["(オーディオトラック未取得)"]
        self._selected_audio_track_index = 0

        saved = get_ui_section("chord")
        self._restoring = True
        self._result: ChordAnalysisResult | None = None
        self._selected_segment_index = int(saved.get("selected_segment_index", -1))
        self._restored_audio_track_id: int | None = (
            int(saved["selected_audio_track_id"])
            if saved.get("selected_audio_track_id") is not None
            else None
        )
        self._assistant_tab_index = int(saved.get("assistant_tab_index", 0))
        if self._assistant_tab_index not in {0, 1, 2}:
            self._assistant_tab_index = 0
        self._auto_predict_ahead = bool(saved.get("auto_predict_ahead", True))

        self._split_mode = False
        self._split_snap_div = int(saved.get("split_snap_div", 2))

        self._editor_root_index = 0
        self._editor_type_index = 0
        self._editor_tensions: list[str] = []
        self._editor_bass_index = 0
        self._copied_chord: str = str(saved.get("copied_chord", ""))
        self._undo_stack: list[tuple[list[ChordSegment], int, int]] = []
        self._editor_history: list[dict[str, Any]] = []
        self._editor_history_pos = -1

        self._playhead_sec = 0.0
        self._playing = False
        self._music_volume = float(saved.get("music_volume", 0.8))
        self._music_muted = bool(saved.get("music_muted", False))
        self._click_volume = float(saved.get("click_volume", 0.0))
        self._click_muted = bool(saved.get("click_muted", True))
        self._play_with_chords = bool(saved.get("play_with_chords", True))
        self._chord_overlay_volume = float(saved.get("chord_overlay_volume", 0.75))
        self._busy = False

        self._audio_player = AudioClickPreviewPlayer(self)
        self._audio_player.set_music_volume(self._music_volume, self._music_muted)
        self._audio_player.set_click_volume(self._click_volume, self._click_muted)
        self._audio_player.set_overlay_enabled(self._play_with_chords, self._chord_overlay_volume)
        self._audio_player.positionChanged.connect(self._on_audio_pos)
        self._audio_player.playingChanged.connect(self._on_audio_state)

        self._chord_player = ChordPreviewPlayer(self)

        self._pending_autosave_path = str(saved.get("autosave_json_path", "")).strip()
        self._deferred_done_cb: Any = None
        self._restoring = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._analysisDone.connect(self._on_analysis_done)
        self._taskFinished.connect(self._on_task_finished)
        self._deferredRestoreReady.connect(self._on_deferred_restore_ready)
        self._deferredRestoreFinished.connect(self._on_deferred_restore_finished)
        self.analysisChanged.connect(self._save_state)
        self.segmentsChanged.connect(self._save_state)
        self.selectionChanged.connect(self._save_state)
        self.assistantTabChanged.connect(self._save_state)
        self.splitModeChanged.connect(self._save_state)
        self.selectedAudioTrackChanged.connect(self._save_state)

    def restoreDeferredState(self, on_done: Any = None, on_progress: Any = None) -> None:
        """起動表示後に大容量 autosave JSON・音声・和音オーバーレイをバックグラウンドで復元する。"""
        self._deferred_done_cb = on_done
        autosave_raw = self._pending_autosave_path
        if not autosave_raw:
            self._on_deferred_restore_finished()
            return

        def worker() -> None:
            try:
                if not Path(autosave_raw).is_file():
                    return
                if callable(on_progress):
                    on_progress(0.05, "コード解析 JSON を読み込み中...")
                res = ChordAnalysisResult.load_json(autosave_raw)
                audio_payload: tuple[int, Any, Any, Any] | None = None
                if res.audio_path and Path(res.audio_path).is_file():

                    def on_audio_stage(frac: float) -> None:
                        if callable(on_progress):
                            msg = (
                                "コード試聴用の音声をデコード中..."
                                if frac < 0.7
                                else "コード試聴用のクリック波形を生成中..."
                            )
                            on_progress(0.15 + frac * 0.35, msg)

                    sr, music, click = AudioClickPreviewPlayer.prepare_audio_buffers(
                        res.audio_path, res.beat_times, on_stage=on_audio_stage
                    )
                    events = [
                        (seg.start_sec, seg.end_sec, chord_name_to_midi_pitches(seg.chord))
                        for seg in res.segments
                    ]

                    def on_overlay_stage(frac: float) -> None:
                        if callable(on_progress):
                            on_progress(
                                0.50 + frac * 0.48,
                                f"和音オーバーレイを構築中 ({round(frac * 100)}%)...",
                            )

                    overlay = AudioClickPreviewPlayer.prepare_chord_overlay_buffer(
                        len(music), sr, events, on_stage=on_overlay_stage
                    )
                    audio_payload = (sr, music, click, overlay)
                self._deferredRestoreReady.emit(res, audio_payload)
            except Exception:
                pass
            finally:
                self._deferredRestoreFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot(object, object)
    def _on_deferred_restore_ready(self, res: Any, audio_payload: Any) -> None:
        self._restoring = True
        try:
            self._result = res
            if res.segments:
                if not (0 <= self._selected_segment_index < len(res.segments)):
                    self._selected_segment_index = 0
                self._sync_editor_from_chord(res.segments[self._selected_segment_index].chord)
            else:
                self._selected_segment_index = -1
            if audio_payload is not None:
                sr, music, click, overlay = audio_payload
                self._audio_player.apply_preloaded_audio(sr, music, click)
                self._audio_player.apply_preloaded_overlay(overlay)
                self._audio_player.set_overlay_enabled(
                    self._play_with_chords, self._chord_overlay_volume
                )
        finally:
            self._restoring = False
        self.analysisChanged.emit()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()

    @Slot()
    def _on_deferred_restore_finished(self) -> None:
        cb = self._deferred_done_cb
        self._deferred_done_cb = None
        if callable(cb):
            cb()

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        autosave_path = ""
        if self._result is not None:
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                target = CACHE_DIR / "chord_autosave.json"
                self._result.save_json(target)
                autosave_path = str(target)
            except Exception:
                autosave_path = ""
        sel_tid: int | None = None
        if 0 <= self._selected_audio_track_index < len(self._audio_tracks):
            sel_tid = int(self._audio_tracks[self._selected_audio_track_index]["id"])
        elif self._restored_audio_track_id is not None:
            sel_tid = self._restored_audio_track_id
        update_ui_section(
            "chord",
            {
                "auto_predict_ahead": self._auto_predict_ahead,
                "split_snap_div": self._split_snap_div,
                "music_volume": self._music_volume,
                "music_muted": self._music_muted,
                "click_volume": self._click_volume,
                "click_muted": self._click_muted,
                "play_with_chords": self._play_with_chords,
                "chord_overlay_volume": self._chord_overlay_volume,
                "selected_audio_track_id": sel_tid,
                "selected_segment_index": self._selected_segment_index,
                "assistant_tab_index": self._assistant_tab_index,
                "copied_chord": self._copied_chord,
                "autosave_json_path": autosave_path,
            },
        )

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Slot(float)
    def _on_audio_pos(self, sec: float) -> None:
        self._playhead_sec = sec
        self.playbackChanged.emit()

    @Slot(bool)
    def _on_audio_state(self, playing: bool) -> None:
        self._playing = playing
        self.playbackChanged.emit()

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
        self._log_cb(f"コード検出タブ用オーディオトラック一覧を取得しました（{len(tracks)} 件）。")

    @Slot(object, str)
    def _on_analysis_done(self, result: ChordAnalysisResult | None, target_path: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        if result is None:
            return

        self._result = result
        self._selected_segment_index = 0 if result.segments else -1
        if result.segments:
            self._sync_editor_from_chord(result.segments[0].chord)
        try:
            if target_path and Path(target_path).is_file():
                self._audio_player.load_audio(target_path, result.beat_times)
                self._rebuild_chord_overlay()
        except Exception as exc:
            self._log_cb(f"警告: 試聴用オーディオ読み込みに失敗しました: {exc}")

        self._playhead_sec = 0.0
        self.analysisChanged.emit()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        self.playbackChanged.emit()
        self._log_cb(
            f"コード検出が完了しました: 推定キー={result.key_name} "
            f"(キー区間数={len(result.key_segments)}), "
            f"コード区間数={len(result.segments)}, BPM={result.bpm:.1f}"
        )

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

    @Property(float, notify=analysisChanged)
    def durationSec(self) -> float:
        return self._result.duration_sec if self._result else 0.0

    @Property(str, notify=analysisChanged)
    def keyName(self) -> str:
        return self._result.key_name if self._result else "-"

    @Property("QVariantList", notify=analysisChanged)
    def keySegments(self) -> list[dict[str, Any]]:
        if not self._result:
            return []
        bpb = max(1, self._result.beats_per_bar)
        items: list[dict[str, Any]] = []
        for idx, ks in enumerate(self._result.key_segments):
            bar_num = (ks.start_beat // bpb) + 1
            items.append(
                {
                    "index": idx,
                    "startSec": ks.start_sec,
                    "endSec": ks.end_sec,
                    "keyName": ks.key_name,
                    "barLabel": f"{bar_num}小節〜",
                }
            )
        return items

    @Property(float, notify=analysisChanged)
    def bpm(self) -> float:
        return self._result.bpm if self._result else 120.0

    @Property(int, notify=analysisChanged)
    def beatsPerBar(self) -> int:
        return self._result.beats_per_bar if self._result else 4

    @Property("QVariantList", notify=analysisChanged)
    def waveformPeaks(self) -> list[float]:
        return self._result.waveform_peaks if self._result else []

    @Property("QVariantList", notify=analysisChanged)
    def beatTimes(self) -> list[float]:
        return self._result.beat_times if self._result else []

    @Property("QVariantList", notify=segmentsChanged)
    def segments(self) -> list[dict[str, Any]]:
        if not self._result:
            return []
        bpb = max(1, self._result.beats_per_bar)
        bound = self._result.edited_until_index
        items: list[dict[str, Any]] = []
        for idx, seg in enumerate(self._result.segments):
            items.append(
                {
                    "index": idx,
                    "startSec": seg.start_sec,
                    "endSec": seg.end_sec,
                    "startBeat": seg.start_beat,
                    "endBeat": seg.end_beat,
                    "chord": seg.chord,
                    "confidence": seg.confidence,
                    "barLabel": _format_beat_label(seg.start_beat, bpb),
                    "isLocked": idx <= bound,
                    "isPredicted": bool(seg.predicted_by_edit and idx > bound),
                    "suspectLevel": int(seg.suspect_level),
                    "suspectReason": str(seg.suspect_reason),
                }
            )
        return items

    @Property(int, notify=selectionChanged)
    def suspectCount(self) -> int:
        if not self._result:
            return 0
        return sum(1 for s in self._result.segments if s.suspect_level > 0)

    @Property(str, notify=selectionChanged)
    def selectedSegmentSuspectReason(self) -> str:
        seg = self._get_selected_segment()
        return seg.suspect_reason if seg else ""

    @Property(int, notify=selectionChanged)
    def editedUntilIndex(self) -> int:
        return self._result.edited_until_index if self._result else -1

    @Property(bool, notify=selectionChanged)
    def autoPredictAhead(self) -> bool:
        return self._auto_predict_ahead

    @autoPredictAhead.setter
    def autoPredictAhead(self, value: bool) -> None:
        val = bool(value)
        if self._auto_predict_ahead != val:
            self._auto_predict_ahead = val
            self.selectionChanged.emit()

    @Property(int, notify=selectionChanged)
    def selectedSegmentIndex(self) -> int:
        return self._selected_segment_index

    @Property(str, notify=selectionChanged)
    def selectedSegmentChord(self) -> str:
        seg = self._get_selected_segment()
        return seg.chord if seg else ""

    @Property(str, notify=selectionChanged)
    def selectedSegmentTimeLabel(self) -> str:
        seg = self._get_selected_segment()
        if seg is None or not self._result:
            return "区間未選択"
        bpb = max(1, self._result.beats_per_bar)
        start_lbl = _format_beat_label(seg.start_beat, bpb)
        return f"小節 {start_lbl} ({seg.start_sec:.2f}s 〜 {seg.end_sec:.2f}s)"

    @Property(bool, notify=splitModeChanged)
    def splitMode(self) -> bool:
        return self._split_mode

    @splitMode.setter
    def splitMode(self, value: bool) -> None:
        val = bool(value)
        if self._split_mode != val:
            self._split_mode = val
            self._log_ui("splitMode", f"enabled={val}")
            self.splitModeChanged.emit()

    @Property(int, notify=splitModeChanged)
    def splitSnapDiv(self) -> int:
        return self._split_snap_div

    @splitSnapDiv.setter
    def splitSnapDiv(self, value: int) -> None:
        v = int(value) if int(value) in {1, 2, 3, 4} else 2
        if self._split_snap_div != v:
            self._split_snap_div = v
            self._log_ui("splitSnapDiv", f"div={v}")
            self.splitModeChanged.emit()

    @Property(str, constant=True)
    def workDirUrl(self) -> str:
        """FileDialog 初期ディレクトリ用の work/ フォルダ URL を返す。"""
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(WORK_DIR)).toString()

    @Property("QStringList", constant=True)
    def editorRoots(self) -> list[str]:
        return list(EDITOR_ROOTS)

    @Property("QStringList", constant=True)
    def editorTypes(self) -> list[str]:
        return list(EDITOR_TYPES)

    @Property("QStringList", constant=True)
    def editorTensions(self) -> list[str]:
        return list(EDITOR_TENSIONS)

    @Property(int, notify=editorChanged)
    def editorRootIndex(self) -> int:
        return self._editor_root_index

    @Property(int, notify=editorChanged)
    def editorTypeIndex(self) -> int:
        return self._editor_type_index

    @Property("QStringList", notify=editorChanged)
    def editorTensionsSelection(self) -> list[str]:
        return list(self._editor_tensions)

    @Property(int, notify=editorChanged)
    def editorBassIndex(self) -> int:
        return self._editor_bass_index

    @Property(str, notify=editorChanged)
    def editorChordName(self) -> str:
        r = EDITOR_ROOTS[self._editor_root_index % len(EDITOR_ROOTS)]
        t = EDITOR_TYPES[self._editor_type_index % len(EDITOR_TYPES)]
        b = EDITOR_ROOTS[self._editor_bass_index % len(EDITOR_ROOTS)]
        return build_chord_name_from_parts(r, t, self._editor_tensions, b)

    @Property("QVariantList", notify=editorChanged)
    def editorPreviewNotes(self) -> list[int]:
        return chord_preview_midi_notes(self.editorChordName)

    @Property(bool, notify=editorChanged)
    def editorCanUndo(self) -> bool:
        return self._editor_history_pos > 0

    @Property(bool, notify=editorChanged)
    def editorCanRedo(self) -> bool:
        return 0 <= self._editor_history_pos < len(self._editor_history) - 1

    @Property(int, notify=assistantTabChanged)
    def assistantTabIndex(self) -> int:
        return self._assistant_tab_index

    @assistantTabIndex.setter
    def assistantTabIndex(self, value: int) -> None:
        if value in {0, 1, 2} and self._assistant_tab_index != value:
            self._assistant_tab_index = value
            self.assistantTabChanged.emit()

    @Property("QVariantList", notify=selectionChanged)
    def currentCandidates(self) -> list[dict[str, Any]]:
        """現在の選択区間・現在のタブに応じた候補リストを返す。"""
        seg = self._get_selected_segment()
        if seg is None or not self._result:
            return []
        if self._assistant_tab_index == 2:
            cands = recommend_next_chords_from_context(self._result, self._selected_segment_index)
        else:
            cands = seg.detected_candidates
        return [
            {
                "chord": c.chord,
                "score": c.score,
                "barColor": _candidate_bar_color(c.score),
                "reason": c.reason,
            }
            for c in cands
        ]

    @Property("QVariantList", notify=selectionChanged)
    def similarConfirmedProposals(self) -> list[dict[str, Any]]:
        """既出確定区間からの類似コード＆確定長さ同時提案リストを返す。"""
        if not self._result or self._selected_segment_index < 0:
            return []
        props = find_similar_confirmed_chords(self._result, self._selected_segment_index)
        return [
            {
                "chord": p.chord,
                "durationBeats": p.duration_beats,
                "refIndex": p.ref_segment_index,
                "refBarLabel": p.ref_bar_label,
                "score": p.score,
                "barColor": _candidate_bar_color(p.score),
                "reason": p.reason,
            }
            for p in props
        ]

    @Property(bool, notify=selectionChanged)
    def canUndoEdit(self) -> bool:
        """直前のコード・境界編集を取り消せるかどうかを返す。"""
        return bool(self._undo_stack)

    @Property(str, notify=selectionChanged)
    def copiedChord(self) -> str:
        """コンテキストメニューでコピー済みのコード名を返す。"""
        return self._copied_chord

    @Property(bool, notify=selectionChanged)
    def hasCopiedChord(self) -> bool:
        """貼り付け可能なコピー済みコードがあるかどうかを返す。"""
        return bool(self._copied_chord)

    @Slot(int)
    def copySegmentChord(self, seg_index: int) -> None:
        """指定区間のコード名をクリップボード（アプリ内バッファ）へコピーする。"""
        if not self._result or not (0 <= seg_index < len(self._result.segments)):
            return
        chord = str(self._result.segments[seg_index].chord).strip()
        if not chord:
            return
        self._copied_chord = chord
        self.selectionChanged.emit()
        self._log_ui("copySegmentChord", f"seg={seg_index + 1},chord={chord}")
        self._log_cb(f"区間 {seg_index + 1} のコード「{chord}」をコピーしました。")

    @Slot(int)
    def pasteChordToSegment(self, seg_index: int) -> None:
        """コピー済みのコードを指定区間へ貼り付け確定する。"""
        if not self._copied_chord or not self._result:
            return
        if not (0 <= seg_index < len(self._result.segments)):
            return
        self._selected_segment_index = seg_index
        self._log_ui("pasteChordToSegment", f"seg={seg_index + 1},chord={self._copied_chord}")
        self.applyChordToSelectedSegment(self._copied_chord)

    def _push_undo_snapshot(self) -> None:
        if not self._result:
            return
        self._undo_stack.append(
            (
                copy.deepcopy(self._result.segments),
                int(self._result.edited_until_index),
                int(self._selected_segment_index),
            )
        )
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)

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
        val = max(0.0, min(1.0, float(value)))
        if abs(self._music_volume - val) > 1e-6:
            self._music_volume = val
            self._audio_player.set_music_volume(val, self._music_muted)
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
            self._audio_player.set_music_volume(self._music_volume, val)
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
            self._audio_player.set_click_volume(val, self._click_muted)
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
            self._audio_player.set_click_volume(self._click_volume, val)
            self._save_state()
            self.playbackChanged.emit()

    @Property(bool, notify=playbackChanged)
    def playWithChords(self) -> bool:
        return self._play_with_chords

    @playWithChords.setter
    def playWithChords(self, value: bool) -> None:
        val = bool(value)
        if self._play_with_chords != val:
            self._play_with_chords = val
            self._audio_player.set_overlay_enabled(val, self._chord_overlay_volume)
            self._save_state()
            self.playbackChanged.emit()

    @Property(float, notify=playbackChanged)
    def chordOverlayVolume(self) -> float:
        return self._chord_overlay_volume

    @chordOverlayVolume.setter
    def chordOverlayVolume(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if abs(self._chord_overlay_volume - val) > 1e-6:
            self._chord_overlay_volume = val
            self._audio_player.set_overlay_enabled(self._play_with_chords, val)
            self._save_state()
            self.playbackChanged.emit()

    def _rebuild_chord_overlay(self) -> None:
        """現在の確定コード区間列から原曲同時再生用の和音トラックを再構築する。"""
        if not self._result:
            self._audio_player.set_chord_overlay([])
            return
        events = [
            (seg.start_sec, seg.end_sec, chord_name_to_midi_pitches(seg.chord))
            for seg in self._result.segments
        ]
        self._audio_player.set_chord_overlay(events)
        self._audio_player.set_overlay_enabled(self._play_with_chords, self._chord_overlay_volume)

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    def _get_selected_segment(self) -> ChordSegment | None:
        if not self._result:
            return None
        if 0 <= self._selected_segment_index < len(self._result.segments):
            return self._result.segments[self._selected_segment_index]
        return None

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft からオーディオトラック一覧を取得する。"""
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
            self._log_ui_cb("コード検出", control, detail)

    def _resolve_session_audio_for_chord(
        self,
        client: SoundCraftClient,
        selected_track: dict[str, Any] | None,
        fallback_path: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """対象オーディオトラックまたはローカル音声のパスを解決する。"""
        if selected_track is None:
            return fallback_path, None
        tid = int(selected_track["id"])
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
                CACHE_DIR / f"chord_track_{tid}.wav",
                session,
                log_cb=self._log_cb,
            )
        return str(resolved), session

    @Slot()
    def analyzeChords(self) -> None:
        """選択中オーディオトラック（またはローカル音声）のコードを自動検出する。"""
        if self._busy:
            return
        self._log_ui("analyzeChords")
        selected_track = (
            self._audio_tracks[self._selected_audio_track_index]
            if 0 <= self._selected_audio_track_index < len(self._audio_tracks)
            else None
        )
        fallback_path = str(self._get_flac()).strip()
        if selected_track is None and not fallback_path:
            self._log_cb(
                "エラー: 解析対象のオーディオトラックがありません。"
                "先に素材を取り込むか「トラック一覧を更新」してください。"
            )
            return

        self._audio_player.stop()
        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())

        def worker() -> None:
            target_path = fallback_path
            tempo_events: list[tuple[int, float]] | None = None
            sample_rate = 48000
            beats_per_bar = 4
            try:
                if selected_track is not None:
                    client = SoundCraftClient(port=port)
                    target_path, session = self._resolve_session_audio_for_chord(
                        client, selected_track, fallback_path
                    )
                    if session is not None:
                        sample_rate = int(session.get("sample_rate", 48000))
                        tempo_events = _parse_tempo_events(session)
                        meters = session.get("meter", [])
                        if meters:
                            beats_per_bar = int(meters[0].get("numerator", 4))

                self._log_cb(f"コード検出を実行中: {target_path}")
                res = analyze_audio_chords(
                    target_path,
                    tempo_events=tempo_events,
                    session_sample_rate=sample_rate,
                    beats_per_bar=beats_per_bar,
                )
                self._analysisDone.emit(res, target_path)
            except Exception as exc:
                self._log_cb(f"コード検出エラー: {exc}")
                self._analysisDone.emit(None, target_path)

        threading.Thread(target=worker, daemon=True).start()

    def _push_editor_history(self) -> None:
        snap = {
            "root": self._editor_root_index,
            "type": self._editor_type_index,
            "tensions": list(self._editor_tensions),
            "bass": self._editor_bass_index,
        }
        if self._editor_history_pos >= 0 and self._editor_history_pos < len(self._editor_history):
            self._editor_history = self._editor_history[: self._editor_history_pos + 1]
        self._editor_history.append(snap)
        if len(self._editor_history) > 30:
            self._editor_history = self._editor_history[-30:]
        self._editor_history_pos = len(self._editor_history) - 1

    def _sync_editor_from_chord(self, chord_name: str) -> None:
        parts = parse_chord_to_editor_parts(chord_name)
        self._editor_root_index = int(parts["rootIndex"])
        self._editor_type_index = int(parts["typeIndex"])
        self._editor_tensions = list(parts["tensions"])
        self._editor_bass_index = int(parts["bassIndex"])
        self._editor_history = []
        self._editor_history_pos = -1
        self._push_editor_history()
        self.editorChanged.emit()

    @Slot(int)
    def selectSegment(self, index: int) -> None:
        """コードトラック上の区間を選択し、現在のコードをプレビュー試聴する。"""
        if not self._result or not (0 <= index < len(self._result.segments)):
            return
        self._selected_segment_index = index
        seg = self._result.segments[index]
        self._log_ui("selectSegment", f"seg={index + 1},chord={seg.chord}")
        self._sync_editor_from_chord(seg.chord)
        self.selectionChanged.emit()
        self.previewChord(seg.chord)

    @Slot(int)
    def setAssistantTab(self, index: int) -> None:
        """右パネルタブ（0:Detected / 1:Editor / 2:Chord Assistant）を切り替える。"""
        if index in {0, 1, 2}:
            self._assistant_tab_index = index
            self._log_ui("setAssistantTab", f"tab={index}")
            self.assistantTabChanged.emit()
            self.selectionChanged.emit()

    @Slot(int)
    def setEditorRoot(self, idx: int) -> None:
        if 0 <= idx < len(EDITOR_ROOTS):
            if self._editor_bass_index == self._editor_root_index:
                self._editor_bass_index = idx
            self._editor_root_index = idx
            self._push_editor_history()
            self.editorChanged.emit()
            self._log_ui("editorSetRoot", self.editorChordName)
            self.previewChord(self.editorChordName)

    @Slot(int)
    def setEditorType(self, idx: int) -> None:
        if 0 <= idx < len(EDITOR_TYPES):
            self._editor_type_index = idx
            self._push_editor_history()
            self.editorChanged.emit()
            self._log_ui("editorSetType", self.editorChordName)
            self.previewChord(self.editorChordName)

    @Slot(str)
    def toggleEditorTension(self, tension: str) -> None:
        if tension not in EDITOR_TENSIONS:
            return
        if tension in self._editor_tensions:
            self._editor_tensions.remove(tension)
        else:
            if tension == "7" and "j7" in self._editor_tensions:
                self._editor_tensions.remove("j7")
            elif tension == "j7" and "7" in self._editor_tensions:
                self._editor_tensions.remove("7")
            self._editor_tensions.append(tension)
        self._push_editor_history()
        self.editorChanged.emit()
        self._log_ui("editorToggleTension", self.editorChordName)
        self.previewChord(self.editorChordName)

    @Slot(int)
    def setEditorBass(self, idx: int) -> None:
        if 0 <= idx < len(EDITOR_ROOTS):
            self._editor_bass_index = idx
            self._push_editor_history()
            self.editorChanged.emit()
            self._log_ui("editorSetBass", self.editorChordName)
            self.previewChord(self.editorChordName)

    @Slot()
    def editorUndo(self) -> None:
        if self._editor_history_pos > 0:
            self._editor_history_pos -= 1
            snap = self._editor_history[self._editor_history_pos]
            self._editor_root_index = int(snap["root"])
            self._editor_type_index = int(snap["type"])
            self._editor_tensions = list(snap["tensions"])
            self._editor_bass_index = int(snap["bass"])
            self.editorChanged.emit()
            self.previewChord(self.editorChordName)

    @Slot()
    def editorRedo(self) -> None:
        if 0 <= self._editor_history_pos < len(self._editor_history) - 1:
            self._editor_history_pos += 1
            snap = self._editor_history[self._editor_history_pos]
            self._editor_root_index = int(snap["root"])
            self._editor_type_index = int(snap["type"])
            self._editor_tensions = list(snap["tensions"])
            self._editor_bass_index = int(snap["bass"])
            self.editorChanged.emit()
            self.previewChord(self.editorChordName)

    @Slot()
    def applyEditorChord(self) -> None:
        """Chord Editor で組み立てたコードを選択区間へ確定適用する。"""
        self.applyChordToSelectedSegment(self.editorChordName)

    @Slot(str)
    def previewChord(self, chord_name: str) -> None:
        """指定コード名の構成音をピアノ音色で即時プレビュー再生する。"""
        clean = chord_name.strip()
        if not clean:
            return
        pitches = chord_name_to_midi_pitches(clean)
        self._chord_player.play_pitches(pitches)

    @Slot(str)
    def applyChordToSelectedSegment(self, chord_name: str) -> None:
        """選択中区間のコードを指定コードへ確定更新し、右側へ編集傾向を先読み反映する。"""
        seg = self._get_selected_segment()
        if seg is None or not self._result:
            return
        clean = chord_name.strip()
        if not clean:
            return
        self._log_ui(
            "applyChordToSelectedSegment",
            f"seg={self._selected_segment_index + 1},chord={clean}",
        )
        self._push_undo_snapshot()
        seg.chord = clean
        seg.confidence = 1.0
        seg.predicted_by_edit = False
        self._result.edited_until_index = max(
            self._result.edited_until_index, self._selected_segment_index
        )
        predicted_count = 0
        if self._auto_predict_ahead:
            predicted_count = len(apply_edit_trend_ahead(self._result))
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        self.previewChord(clean)
        msg = f"区間 {self._selected_segment_index + 1} のコードを「{clean}」に確定しました。"
        if predicted_count > 0:
            msg += f"（傾向から右側 {predicted_count} 区間を先読み更新）"
        self._log_cb(msg)
        for line in self._result.last_predict_trace:
            self._log_cb(f"  [先読み] {line}")

    @Slot(str, float, int)
    def applySimilarConfirmedProposal(
        self,
        chord_name: str,
        duration_beats: float,
        ref_index: int = -1,
    ) -> None:
        """既出確定区間のコード名と確定済み長さを選択区間へ同時に反映する。"""
        seg = self._get_selected_segment()
        if seg is None or not self._result:
            return
        clean = str(chord_name).strip()
        if not clean:
            return
        self._log_ui(
            "applySimilarConfirmedProposal",
            f"seg={self._selected_segment_index + 1},chord={clean},"
            f"dur={duration_beats:.3f},ref={ref_index + 1}",
        )
        self._push_undo_snapshot()
        info = apply_confirmed_chord_and_length(
            self._result,
            self._selected_segment_index,
            clean,
            duration_beats,
            auto_predict_ahead=self._auto_predict_ahead,
        )
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        self.previewChord(clean)
        msg = (
            f"区間 {self._selected_segment_index + 1} へ既出確定提案"
            f"「{clean} ({info['applied_duration_beats']:.2f}拍)」を適用しました"
            f"（処理={info['action']}"
        )
        if info["absorbed"] > 0:
            msg += f", 吸収={info['absorbed']}区間"
        if info["predicted_count"] > 0:
            msg += f", 先読み更新={info['predicted_count']}区間"
        msg += "）。"
        self._log_cb(msg)

    @Slot()
    def undoLastChordEdit(self) -> None:
        """直前のコード適用・長さ同時適用・分割を取り消す。"""
        if not self._result or not self._undo_stack:
            return
        prev_segs, prev_bound, prev_sel = self._undo_stack.pop()
        self._result.segments = prev_segs
        self._result.edited_until_index = prev_bound
        self._selected_segment_index = (
            prev_sel if 0 <= prev_sel < len(prev_segs) else min(0, len(prev_segs) - 1)
        )
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        self._log_ui("undoLastChordEdit", f"seg={self._selected_segment_index + 1}")
        self._log_cb("直前のコード編集・長さ変更を取り消しました。")

    @Slot()
    def confirmUpToSelected(self) -> None:
        """選択区間までを編集確定済み（保護境界）とし、右側へ傾向を先読み反映する。"""
        if not self._result or self._selected_segment_index < 0:
            return
        self._log_ui("confirmUpToSelected", f"seg={self._selected_segment_index + 1}")
        self._result.edited_until_index = max(
            self._result.edited_until_index, self._selected_segment_index
        )
        for i in range(self._result.edited_until_index + 1):
            self._result.segments[i].predicted_by_edit = False
        predicted_count = 0
        if self._auto_predict_ahead:
            predicted_count = len(apply_edit_trend_ahead(self._result))
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        msg = f"区間 {self._result.edited_until_index + 1} までを確定済みとして保護しました。"
        if predicted_count > 0:
            msg += f"（右側 {predicted_count} 区間を先読み更新）"
        self._log_cb(msg)
        for line in self._result.last_predict_trace:
            self._log_cb(f"  [先読み] {line}")

    def _split_segment_at_beat(self, idx: int, mid_beat: float, *, source: str) -> None:
        """指定インデックスの区間を任意の小数拍 mid_beat で 2 分割する共通処理。"""
        if not self._result or not (0 <= idx < len(self._result.segments)):
            return
        seg = self._result.segments[idx]
        if mid_beat <= seg.start_beat + 0.1 or mid_beat >= seg.end_beat - 0.1:
            self._log_cb("分割位置が区間端に近すぎるため分割をスキップしました。")
            return
        mid_sec = beat_to_sec(self._result.beat_times, mid_beat, self._result.duration_sec)
        if mid_sec - seg.start_sec < 0.08 or seg.end_sec - mid_sec < 0.08:
            self._log_cb("分割後の区間が短すぎるため分割できません。")
            return

        left_cands = _candidates_from_beat_scores(
            self._result.beat_top_scores, seg.start_beat, mid_beat, seg.detected_candidates
        )
        right_cands = _candidates_from_beat_scores(
            self._result.beat_top_scores, mid_beat, seg.end_beat, seg.detected_candidates
        )
        left = ChordSegment(
            start_sec=seg.start_sec,
            end_sec=mid_sec,
            start_beat=seg.start_beat,
            end_beat=mid_beat,
            chord=seg.chord,
            confidence=seg.confidence,
            original_chord=seg.original_chord,
            predicted_by_edit=False,
            was_split=True,
            detected_candidates=left_cands,
        )
        right = ChordSegment(
            start_sec=mid_sec,
            end_sec=seg.end_sec,
            start_beat=mid_beat,
            end_beat=seg.end_beat,
            chord=right_cands[0].chord if right_cands else seg.chord,
            confidence=seg.confidence,
            original_chord=seg.original_chord,
            predicted_by_edit=False,
            was_split=True,
            detected_candidates=right_cands,
        )
        self._result.segments[idx : idx + 1] = [left, right]
        if idx <= self._result.edited_until_index:
            self._result.edited_until_index += 1
        else:
            self._result.edited_until_index = idx + 1
        self._selected_segment_index = idx
        predicted_count = 0
        if self._auto_predict_ahead:
            predicted_count = len(apply_edit_trend_ahead(self._result))
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()

        self._log_ui(
            source,
            f"seg={idx + 1},split_beat={mid_beat:.3f},split_sec={mid_sec:.3f}",
        )
        msg = (
            f"区間 {idx + 1} ({seg.start_beat:.2f}→{seg.end_beat:.2f}拍) を "
            f"{mid_beat:.2f}拍 ({mid_sec:.2f}s) で 2 分割しました。"
        )
        if predicted_count > 0:
            msg += f"（分割傾向から右側 {predicted_count} 区間を先読み更新）"
        self._log_cb(msg)
        for line in self._result.last_predict_trace:
            self._log_cb(f"  [先読み] {line}")

    @Slot()
    def splitSelectedSegment(self) -> None:
        """選択中のコード区間を中央（スナップ単位対応）で 2 分割する。"""
        seg = self._get_selected_segment()
        if seg is None or not self._result:
            return
        span = float(seg.end_beat - seg.start_beat)
        if span < 0.25 or seg.end_sec - seg.start_sec < 0.16:
            self._log_cb("区間が短すぎるため分割できません。")
            return
        div = max(1, int(self._split_snap_div))
        raw_mid = 0.5 * (seg.start_beat + seg.end_beat)
        mid_beat = round(raw_mid * div) / float(div)
        if mid_beat <= seg.start_beat + 0.05 or mid_beat >= seg.end_beat - 0.05:
            mid_beat = round(raw_mid * 4.0) / 4.0
        self._split_segment_at_beat(self._selected_segment_index, mid_beat, source="splitSelected")

    @Slot(int, float)
    def splitSegmentAtSec(self, seg_index: int, split_sec: float) -> None:
        """タイムライン上のホバークリック位置（秒）をスナップ拍へ丸めて一発分割する。"""
        if not self._result or not (0 <= seg_index < len(self._result.segments)):
            return
        raw_beat = sec_to_beat(self._result.beat_times, float(split_sec))
        div = max(1, int(self._split_snap_div))
        snapped_beat = round(raw_beat * div) / float(div)
        self._split_segment_at_beat(seg_index, snapped_beat, source="splitAtHoverGrid")

    def _merge_segment_with_next(self, idx: int, *, source: str) -> None:
        """指定インデックスの区間を直後の区間と結合する共通処理。"""
        if not self._result or idx < 0 or idx + 1 >= len(self._result.segments):
            return
        self._push_undo_snapshot()
        cur = self._result.segments[idx]
        nxt = self._result.segments[idx + 1]
        prev_range = (
            f"[{cur.start_beat:.2f}→{cur.end_beat:.2f}拍]"
            f"+[{nxt.start_beat:.2f}→{nxt.end_beat:.2f}拍]"
        )
        cur_orig = cur.original_chord or cur.chord
        nxt_orig = nxt.original_chord or nxt.chord
        cur.end_sec = nxt.end_sec
        cur.end_beat = nxt.end_beat
        cur.was_merged = True
        cur.predicted_by_edit = False
        cur.merged_from_originals = [cur_orig, nxt_orig]
        cur.detected_candidates = _candidates_from_beat_scores(
            self._result.beat_top_scores, cur.start_beat, cur.end_beat, cur.detected_candidates
        )
        del self._result.segments[idx + 1]
        if idx + 1 <= self._result.edited_until_index:
            self._result.edited_until_index = max(idx, self._result.edited_until_index - 1)
        else:
            self._result.edited_until_index = max(self._result.edited_until_index, idx)
        self._selected_segment_index = idx
        predicted_count = 0
        if self._auto_predict_ahead:
            predicted_count = len(apply_edit_trend_ahead(self._result))
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        self._log_ui(
            source,
            f"seg={idx + 1},range={cur.start_beat:.2f}-{cur.end_beat:.2f}",
        )
        msg = f"区間 {idx + 1} と {idx + 2} ({prev_range}) を結合しました。"
        if predicted_count > 0:
            msg += f"（結合傾向から右側 {predicted_count} 区間を先読み更新）"
        self._log_cb(msg)
        for line in self._result.last_predict_trace:
            self._log_cb(f"  [先読み] {line}")

    @Slot()
    def mergeSelectedWithNext(self) -> None:
        """選択中の区間を次の区間と結合する。"""
        self._merge_segment_with_next(self._selected_segment_index, source="mergeSelectedWithNext")

    @Slot(float, float)
    def mergeBoundaryAtSec(self, click_sec: float, tolerance_sec: float = 0.15) -> None:
        """右クリック位置付近に既存境界線がある場合のみ隣接区間を結合し、なければ無視する。"""
        if not self._result or len(self._result.segments) < 2:
            return
        tol = max(0.05, float(tolerance_sec))
        best_idx = -1
        best_dist = tol + 1.0
        for idx in range(len(self._result.segments) - 1):
            dist = abs(float(self._result.segments[idx].end_sec) - float(click_sec))
            if dist <= tol and dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx < 0:
            return
        self._merge_segment_with_next(best_idx, source="mergeAtHoverRightClick")

    @Slot()
    def jumpToNextSuspect(self) -> None:
        """要確認 (⚠) と判定された次の区間へ移動し、再生位置も合わせて試聴する。"""
        if not self._result or not self._result.segments:
            return
        self._log_ui("jumpToNextSuspect")
        n = len(self._result.segments)
        start = self._selected_segment_index + 1
        for offset in range(n):
            idx = (start + offset) % n
            if self._result.segments[idx].suspect_level > 0:
                self.selectSegment(idx)
                self.seekTo(self._result.segments[idx].start_sec)
                return
        self._log_cb("要確認と判定された区間はありません。")

    @Slot(float)
    def seekTo(self, sec: float) -> None:
        """再生ヘッドを指定秒へ移動する。"""
        if not self._result:
            return
        target = max(0.0, min(self._result.duration_sec, float(sec)))
        self._audio_player.seek(target)

    @Slot()
    def togglePlayback(self) -> None:
        """対象オーディオの再生／一時停止を切り替える。"""
        if not self._result:
            return
        self._log_ui("togglePlayback", f"playing={not self._playing},sec={self._playhead_sec:.2f}")
        if self._playing:
            self._audio_player.stop()
        else:
            self._audio_player.play(self._playhead_sec)

    @Slot()
    def stopPlayback(self) -> None:
        """対象オーディオの再生を停止し、先頭へ戻る。"""
        if not self._result:
            return
        self._log_ui("stopPlayback")
        if self._playing:
            self._audio_player.stop()
        self.seekTo(0.0)

    @Slot()
    def seekToStart(self) -> None:
        """再生位置を先頭（0.0s）へ戻す。"""
        if not self._result:
            return
        self._log_ui("seekToStart")
        self.seekTo(0.0)

    @Slot(int)
    def stepBar(self, delta: int) -> None:
        """現在位置から指定小節数（+1 / -1 等）だけ前後へ移動する。"""
        if not self._result:
            return
        self._log_ui("stepBar", f"delta={delta}")
        bpb = max(1, int(self._result.beats_per_bar))
        beats = self._result.beat_times
        if beats:
            downbeats = [beats[i] for i in range(0, len(beats), bpb)]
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

    @Slot()
    def saveChordJson(self) -> None:
        """確定済みコード進行を cache/ 配下へ JSON 保存する。"""
        if not self._result:
            self._log_cb("エラー: 先にコード検出を実行してください。")
            return
        self._log_ui("saveChordJson")
        stem = Path(self._result.audio_path).stem if self._result.audio_path else "restored"
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        out_path = CACHE_DIR / f"chords_{stem}.json"
        saved = self._result.save_json(out_path)
        self._log_cb(f"確定コード進行を保存しました: {saved}")

    @Slot(str)
    def loadChordJson(self, file_url_or_path: str) -> None:
        """保存済みのコード進行 JSON を読み込み、編集状態・波形を再開する。"""
        if self._busy:
            return
        raw = str(file_url_or_path).strip()
        local = QUrl(raw).toLocalFile() if raw.startswith("file:") else raw
        if not local:
            return
        self._log_ui("loadChordJson", Path(local).name)
        self._audio_player.stop()
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                res = ChordAnalysisResult.load_json(local)
                self._log_cb(
                    f"保存済みコード JSON を読み込みました: {local} "
                    f"(区間数={len(res.segments)}, 確定境界={res.edited_until_index + 1})"
                )
                self._analysisDone.emit(res, res.audio_path)
            except Exception as exc:
                self._log_cb(f"JSON 読込エラー: {exc}")
                self._analysisDone.emit(None, "")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def restoreFromSoundCraftMarkers(self) -> None:
        """SoundCraft の Markers 2 (コード) / Markers 3 (キー) から編集状態を復元する。"""
        if self._busy:
            return
        self._log_ui("restoreFromSoundCraftMarkers")
        selected_track = (
            self._audio_tracks[self._selected_audio_track_index]
            if 0 <= self._selected_audio_track_index < len(self._audio_tracks)
            else None
        )
        fallback_path = str(self._get_flac()).strip()
        port = int(self._get_port())

        self._audio_player.stop()
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                target_path = fallback_path
                if selected_track is not None:
                    target_path, _ = self._resolve_session_audio_for_chord(
                        client, selected_track, fallback_path
                    )
                res = restore_chords_from_soundcraft(client, audio_path=target_path)
                self._log_cb(
                    f"SoundCraft のマーカートラックから {len(res.segments)} 個の"
                    "コード区間を復元しました。"
                )
                self._analysisDone.emit(res, target_path)
            except Exception as exc:
                self._log_cb(f"マーカー復元エラー: {exc}")
                self._analysisDone.emit(None, "")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def applyToSoundCraftMarkers(self) -> None:
        """確定コード進行を SoundCraft のマーカールーラー (Markers 2) へ反映する。"""
        if self._busy or not self._result:
            return
        result = self._result
        port = int(self._get_port())
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_chords_to_soundcraft_markers(
                    client,
                    result,
                    ruler=2,
                    clear_existing=True,
                    log_cb=self._log_cb,
                )
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"マーカー反映エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
