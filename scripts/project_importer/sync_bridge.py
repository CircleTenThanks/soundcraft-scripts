"""1拍ごとのトラック同期タブ用の QObject ブリッジ。"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.midi_utils import get_session_effective_bpm, get_session_meter
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.project_importer.track_sync import (
    SyncPlan,
    analyze_track_sync,
    apply_sync_plan,
    prepare_sync_audio_paths,
    scale_tracks_midi_notes,
)


class TrackSyncBridge(QObject):
    """基準トラック・複数対象トラック選択・2倍スケーリング・類似度解析・同期反映ブリッジ。"""

    tracksChanged = Signal()
    selectionChanged = Signal()
    paramsChanged = Signal()
    reportChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _analysisDone = Signal(object)
    _taskFinished = Signal()

    def __init__(
        self,
        log_callback: Any,
        get_port_callback: Any,
        ui_log_callback: Any = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._get_port = get_port_callback
        self._log_ui_cb = ui_log_callback

        self._tracks: list[dict[str, Any]] = []
        self._track_labels: list[str] = ["(トラック未取得)"]
        self._ref_track_index = 0
        self._target_track_items: list[dict[str, Any]] = []
        saved = get_ui_section("sync")
        self._restoring = True
        self._restored_ref_track_id: int | None = (
            int(saved["ref_track_id"]) if saved.get("ref_track_id") is not None else None
        )
        self._restored_checked_ids: set[int] = {
            int(x) for x in saved.get("checked_track_ids", []) if isinstance(x, (int, float, str))
        }
        self._has_restored_checked = "checked_track_ids" in saved
        self._scale_mode_index = int(saved.get("scale_mode_index", 0))
        self._recorded_bpm = float(saved.get("recorded_bpm", 120.0))
        self._search_beats = float(saved.get("search_beats", 16.0))
        self._similarity_threshold = float(saved.get("similarity_threshold", 0.55))
        self._refine_mode_index = int(saved.get("refine_mode_index", 0))
        self._refine_modes = [
            "audio_onset",
            "grid_quarter",
            "grid_eighth",
            "grid_16th",
            "none",
        ]
        self._report_text = str(
            saved.get(
                "report_text",
                "「トラック一覧を更新」後、基準トラックと"
                "調整対象トラック(複数可)を選んで解析を実行してください。",
            )
        )
        self._plan: SyncPlan | None = None
        self._busy = False
        self._restoring = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._analysisDone.connect(self._on_analysis_done)
        self._taskFinished.connect(self._on_task_finished)
        self.selectionChanged.connect(self._save_state)
        self.reportChanged.connect(self._save_state)

    @Slot(list)
    def _on_tracks_loaded(self, tracks: list[dict[str, Any]]) -> None:
        prev_ref_id: int | None = None
        if 0 <= self._ref_track_index < len(self._tracks):
            prev_ref_id = int(self._tracks[self._ref_track_index]["id"])
        elif self._restored_ref_track_id is not None:
            prev_ref_id = self._restored_ref_track_id

        had_previous = len(self._tracks) > 0
        prev_checked_ids = (
            {int(item["id"]) for item in self._target_track_items if item.get("checked")}
            if had_previous
            else self._restored_checked_ids
        )

        self._tracks = tracks
        if tracks:
            self._track_labels = [f"{t['name']} ({t['kind']}, id:{t['id']})" for t in tracks]
            audio_idx = next((i for i, t in enumerate(tracks) if t.get("kind") == "audio"), 0)
            if prev_ref_id is not None:
                audio_idx = next(
                    (i for i, t in enumerate(tracks) if int(t["id"]) == prev_ref_id),
                    audio_idx,
                )
            self._ref_track_index = audio_idx
            self._target_track_items = [
                {
                    "id": int(t["id"]),
                    "name": str(t["name"]),
                    "kind": str(t["kind"]),
                    "checked": (
                        (int(t["id"]) in prev_checked_ids)
                        if (had_previous or self._has_restored_checked)
                        else (i != audio_idx and str(t.get("kind")) in {"instrument", "midi"})
                    ),
                }
                for i, t in enumerate(tracks)
            ]
        else:
            self._track_labels = ["(トラックなし)"]
            self._ref_track_index = 0
            self._target_track_items = []

        self.tracksChanged.emit()
        self.selectionChanged.emit()
        self._log_cb(f"同期タブ用トラック一覧を取得しました（{len(tracks)} 件）。")

    @Slot(object)
    def _on_analysis_done(self, plan: SyncPlan | None) -> None:
        self._busy = False
        self.busyChanged.emit()
        if plan is None:
            return
        self._plan = plan
        self._report_text = plan.summary_text
        self.reportChanged.emit()
        self._log_cb("トラック同期の解析 (Dry-Run) が完了しました。")

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Property("QStringList", notify=tracksChanged)
    def trackLabels(self) -> list[str]:
        return self._track_labels

    @Property(int, notify=selectionChanged)
    def refTrackIndex(self) -> int:
        return self._ref_track_index

    @refTrackIndex.setter
    def refTrackIndex(self, value: int) -> None:
        if 0 <= value < len(self._track_labels) and self._ref_track_index != value:
            self._ref_track_index = value
            self.selectionChanged.emit()

    @Property("QVariantList", notify=tracksChanged)
    def targetTrackItems(self) -> list[dict[str, Any]]:
        return self._target_track_items

    @Property(int, notify=paramsChanged)
    def scaleModeIndex(self) -> int:
        return self._scale_mode_index

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        ref_tid: int | None = None
        if 0 <= self._ref_track_index < len(self._tracks):
            ref_tid = int(self._tracks[self._ref_track_index]["id"])
        elif self._restored_ref_track_id is not None:
            ref_tid = self._restored_ref_track_id

        if self._target_track_items:
            checked_ids = [
                int(item["id"]) for item in self._target_track_items if item.get("checked")
            ]
        else:
            checked_ids = sorted(self._restored_checked_ids)

        update_ui_section(
            "sync",
            {
                "scale_mode_index": self._scale_mode_index,
                "recorded_bpm": self._recorded_bpm,
                "search_beats": self._search_beats,
                "similarity_threshold": self._similarity_threshold,
                "refine_mode_index": self._refine_mode_index,
                "ref_track_id": ref_tid,
                "checked_track_ids": checked_ids,
                "report_text": self._report_text,
            },
        )

    @scaleModeIndex.setter
    def scaleModeIndex(self, value: int) -> None:
        if value in {0, 1, 2, 3} and self._scale_mode_index != value:
            self._scale_mode_index = value
            self.paramsChanged.emit()
            self._save_state()

    @Property(float, notify=paramsChanged)
    def recordedBpm(self) -> float:
        return self._recorded_bpm

    @recordedBpm.setter
    def recordedBpm(self, value: float) -> None:
        val = max(20.0, min(400.0, float(value)))
        if abs(self._recorded_bpm - val) > 1e-6:
            self._recorded_bpm = val
            self.paramsChanged.emit()
            self._save_state()

    @Property(float, notify=paramsChanged)
    def searchBeats(self) -> float:
        return self._search_beats

    @searchBeats.setter
    def searchBeats(self, value: float) -> None:
        val = max(1.0, min(16.0, float(value)))
        if self._search_beats != val:
            self._search_beats = val
            self.paramsChanged.emit()
            self._save_state()

    @Property(float, notify=paramsChanged)
    def similarityThreshold(self) -> float:
        return self._similarity_threshold

    @similarityThreshold.setter
    def similarityThreshold(self, value: float) -> None:
        val = max(0.1, min(0.95, float(value)))
        if self._similarity_threshold != val:
            self._similarity_threshold = val
            self.paramsChanged.emit()
            self._save_state()

    @Property(str, notify=reportChanged)
    def reportText(self) -> str:
        return self._report_text

    @Property(bool, notify=reportChanged)
    def hasPlan(self) -> bool:
        return self._plan is not None and len(self._plan.blocks) > 0

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    def _selected_targets(self) -> list[dict[str, Any]]:
        return [item for item in self._target_track_items if item.get("checked")]

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("トラック同期", control, detail)

    @Slot(int, bool)
    def setTargetTrackChecked(self, index: int, checked: bool) -> None:
        """調整対象トラックのチェック状態を更新する。"""
        if 0 <= index < len(self._target_track_items):
            self._target_track_items[index]["checked"] = bool(checked)
            self._save_state()
            self._log_ui(
                "setTargetTrackChecked",
                f"track={self._target_track_items[index].get('name', index)},checked={checked}",
            )

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft から現在のセッションのトラック一覧を取得する。"""
        if self._busy:
            return
        self._log_ui("refreshTracks")
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    self._log_cb("SoundCraft が未起動のため起動します...")
                    client.launch()
                session = client.session_inspect("summary")
                tracks = [
                    {
                        "id": int(t["id"]),
                        "name": str(t.get("name", f"Track {t['id']}")),
                        "kind": str(t.get("kind", "unknown")),
                    }
                    for t in session.get("tracks", [])
                    if "id" in t
                ]
                self._tracksLoaded.emit(tracks)
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"トラック一覧の取得に失敗しました: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def scaleTargetNotes(self) -> None:
        """選択された調整対象トラック群の全 MIDI ノートを指定倍率へ変換する。"""
        if self._busy or not self._tracks:
            return
        self._log_ui("scaleTargetNotes", f"mode={self._scale_mode_index}")
        if self._scale_mode_index == 0:
            self._log_cb("倍率が「そのまま (1.0x)」のためノート変換をスキップしました。")
            return

        selected = self._selected_targets()
        if not selected:
            self._log_cb("エラー: 調整対象トラックを 1 つ以上選択してください。")
            return

        target_ids = [int(t["id"]) for t in selected]
        port = int(self._get_port())
        mode_idx = self._scale_mode_index
        recorded_bpm = float(self._recorded_bpm)
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if mode_idx == 3:
                    client.ensure_connected()
                    session = client.session_inspect("summary")
                    session_bpm = get_session_effective_bpm(session)
                    if recorded_bpm <= 0:
                        raise ValueError("録音時 BPM は 0 より大きい値を指定してください。")
                    factor = session_bpm / recorded_bpm
                    self._log_cb(
                        f"任意録音テンポ補正: 録音時 {recorded_bpm:.2f} BPM → "
                        f"セッション {session_bpm:.2f} BPM (倍率 {factor:.6f}x)"
                    )
                    if abs(factor - 1.0) < 1e-4:
                        self._log_cb(
                            "セッション BPM と録音時 BPM が同じ（倍率 1.0000x）のため"
                            "変換をスキップしました。先に「音声テンポ解析」画面で"
                            "セッションのテンポを反映してください。"
                        )
                        return
                else:
                    factor = {1: 2.0, 2: 0.5}[mode_idx]
                scale_tracks_midi_notes(client, target_ids, factor=factor, log_cb=self._log_cb)
                tracks = client.session_inspect("summary").get("tracks", [])
                self._tracksLoaded.emit(tracks)
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"ノートスケーリングエラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def analyzeSync(self) -> None:
        """調整対象トラック群をミックスして 1 拍ごとの類似度計測を実行する。"""
        if self._busy:
            return
        self._log_ui("analyzeSync")
        if not self._tracks:
            self._log_cb("エラー: 先に「トラック一覧を更新」でトラックを取得してください。")
            return

        ref_tr = self._tracks[self._ref_track_index]
        ref_id = int(ref_tr["id"])
        ref_name = str(ref_tr["name"])

        selected = [t for t in self._selected_targets() if int(t["id"]) != ref_id]
        if not selected:
            self._log_cb(
                "エラー: 基準トラックとは異なる調整対象トラックを 1 つ以上チェックしてください。"
            )
            return

        target_ids = [int(t["id"]) for t in selected]
        target_names = [str(t["name"]) for t in selected]

        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())
        search_b = self._search_beats
        sim_thresh = self._similarity_threshold

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                ref_path, tgt_path, session = prepare_sync_audio_paths(
                    client, ref_id, target_ids, log_cb=self._log_cb
                )
                sr = int(session.get("sample_rate", 48000))
                bpm = get_session_effective_bpm(session)
                bpb, _ = get_session_meter(session)

                plan = analyze_track_sync(
                    ref_path,
                    tgt_path,
                    ref_track_id=ref_id,
                    ref_track_name=ref_name,
                    target_track_ids=target_ids,
                    target_track_names=target_names,
                    sample_rate=sr,
                    bpm=bpm,
                    beats_per_bar=bpb,
                    search_beats=search_b,
                    similarity_threshold=sim_thresh,
                )
                self._analysisDone.emit(plan)
            except Exception as exc:
                self._log_cb(f"トラック同期解析エラー: {exc}")
                self._analysisDone.emit(None)

        threading.Thread(target=worker, daemon=True).start()

    @Property(list, constant=True)
    def refineModeLabels(self) -> list[str]:
        """位置微調整基準の選択肢一覧。"""
        return [
            "オーディオオンセット合わせ (推奨)",
            "4分音符グリッド平均",
            "8分音符グリッド平均",
            "16分音符グリッド平均",
            "微調整なし",
        ]

    @Property(int, notify=paramsChanged)
    def refineModeIndex(self) -> int:
        """選択中の位置微調整基準インデックス。"""
        return self._refine_mode_index

    @refineModeIndex.setter
    def refineModeIndex(self, value: int) -> None:
        idx = max(0, min(len(self._refine_modes) - 1, int(value)))
        if self._refine_mode_index != idx:
            self._refine_mode_index = idx
            self.paramsChanged.emit()

    @Slot()
    def applySyncToSoundCraft(self) -> None:
        """Dry-Run 解析結果を SoundCraft 上の全対象トラックへ反映する。"""
        if self._busy or self._plan is None:
            return

        self._busy = True
        self.busyChanged.emit()
        port = int(self._get_port())
        plan = self._plan
        refine_mode = self._refine_modes[self._refine_mode_index]

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_sync_plan(client, plan, refine_mode=refine_mode, log_cb=self._log_cb)
            except (ValueError, SoundCraftError, OSError) as exc:
                self._log_cb(f"同期反映エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
