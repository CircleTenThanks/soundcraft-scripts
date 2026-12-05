"""プロジェクト素材インポート GUI の QObject ブリッジとエントリーポイント。"""

from __future__ import annotations

import copy
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication

from scripts.common.qml_host import run_qml_app
from scripts.common.session_logger import SessionLogger
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import clear_ui_state, get_ui_section, update_ui_section
from scripts.common.undo_manager import UndoRedoManager, undo_scope
from scripts.project_importer.analytics_bridge import LogAnalyticsBridge
from scripts.project_importer.arrange_bridge import ArrangeGeneratorBridge
from scripts.project_importer.chord_bridge import ChordAnalysisBridge
from scripts.project_importer.dataset_bridge import DatasetBridge
from scripts.project_importer.logic import (
    InstrumentPlugin,
    MediaImportSpec,
    apply_instrument_to_existing_tracks,
    detect_media_kind,
    import_media_assets,
    inspect_midi_file,
    list_instrument_plugins,
    list_instrument_tracks,
    save_track_preset,
)
from scripts.project_importer.melody_bass_bridge import MelodyBassBridge
from scripts.project_importer.musicxml_bridge import MusicXmlExportBridge
from scripts.project_importer.quantize_bridge import MidiQuantizeBridge
from scripts.project_importer.split_bridge import HandSplitBridge
from scripts.project_importer.sync_bridge import TrackSyncBridge
from scripts.project_importer.tempo_bridge import TempoAnalysisBridge
from scripts.project_importer.transcribe_bridge import AudioToMidiBridge
from scripts.project_importer.velocity_bridge import VelocityApplyBridge

MENU_CATALOG: list[dict[str, Any]] = [
    {
        "id": "import",
        "category": "1. セッション・素材管理",
        "title": "素材インポート＆音源設定",
        "description": (
            "FLAC/MIDI/動画のマルチ取り込み、トラック名編集、"
            "音源・プリセット・初期音量設定を行います。"
        ),
        "tags": [
            "素材",
            "インポート",
            "取り込み",
            "読み込み",
            "FLAC",
            "WAV",
            "MIDI",
            "MP4",
            "動画",
            "音源",
            "VST",
            "Ivory",
            "プリセット",
            "初期音量",
            "トラック名",
            "カラー",
            "色",
        ],
        "planned": False,
    },
    {
        "id": "tempo",
        "category": "2. 音声前処理・採譜",
        "title": "音声テンポ解析・拍子調整",
        "description": (
            "オーディオトラックのビート検出、拍子・1拍目位置・加減速の調整と "
            "SoundCraft テンポ反映を行います。"
        ),
        "tags": [
            "テンポ",
            "BPM",
            "拍子",
            "1拍目",
            "小節頭",
            "アウフタクト",
            "クリック",
            "メトロノーム",
            "漸減",
            "漸増",
            "加減速",
            "拍調整",
            "波形",
        ],
        "planned": False,
    },
    {
        "id": "transcribe",
        "category": "2. 音声前処理・採譜",
        "title": "音声 → MIDI 変換",
        "description": (
            "PianoTranscription (AMT) を用いてピアノ演奏オーディオを MIDI 採譜し、"
            "SoundCraft へ取り込みます。"
        ),
        "tags": [
            "採譜",
            "耳コピ",
            "書き起こし",
            "文字起こし",
            "音声からMIDI",
            "FLACからMIDI",
            "PianoTranscription",
            "AMT",
            "音源変換",
            "ピアノ変換",
        ],
        "planned": False,
    },
    {
        "id": "midi_scale",
        "category": "3. MIDI 編集・演奏整形",
        "title": "MIDI テンポ倍率・速度変換",
        "description": (
            "2.0x / 0.5x や任意録音 BPM からセッション BPM への速度変換を、"
            "クリップ長・CC#64 保持で反映します。"
        ),
        "tags": [
            "倍率",
            "倍速",
            "2倍",
            "0.5倍",
            "半分",
            "ノート長",
            "120bpm",
            "129bpm",
            "録音テンポ",
            "速度変換",
            "スケーリング",
            "長さ変更",
            "テンポ変換",
        ],
        "planned": False,
    },
    {
        "id": "sync",
        "category": "3. MIDI 編集・演奏整形",
        "title": "トラック同期（類似度アライメント）",
        "description": (
            "基準トラックと対象トラックを 1 拍ごとの類似度計測で比較し、"
            "ズレ・欠落区間を検出して同期します。"
        ),
        "tags": [
            "同期",
            "トラック同期",
            "ズレ",
            "ずれ",
            "欠落",
            "類似度",
            "アライメント",
            "1拍ごと",
            "位置調整",
            "オンセット",
            "ずれ補正",
        ],
        "planned": False,
    },
    {
        "id": "split",
        "category": "3. MIDI 編集・演奏整形",
        "title": "左右手分離（5本指・音域考慮）",
        "description": (
            "単一 MIDI を 5 本指・手のスパン・声部連結を考慮して"
            "右手 (RH) と左手 (LH) へ分離します。"
        ),
        "tags": [
            "左手",
            "右手",
            "左右分離",
            "両手",
            "手分け",
            "5本指",
            "スパン",
            "音域",
            "ピアノロール",
        ],
        "planned": False,
    },
    {
        "id": "quantize",
        "category": "3. MIDI 編集・演奏整形",
        "title": "MIDI クオンタイズ＆クリーンアップ",
        "description": (
            "Cubase 同等クオンタイズ、重複削除、CC#64 併用ノート短縮、"
            "オクターブ折り畳み＆5音超過削減を行います。"
        ),
        "tags": [
            "クオンタイズ",
            "Cubase",
            "重複削除",
            "重複整理",
            "サステイン",
            "CC64",
            "ペダル",
            "16分音符",
            "5音超過",
            "オクターブ",
            "クリーンアップ",
            "スウィング",
            "人間味",
        ],
        "planned": False,
    },
    {
        "id": "velocity_apply",
        "category": "3. MIDI 編集・演奏整形",
        "title": "ベロシティ・抑揚単独適用",
        "description": (
            "蓄積した抑揚データセットを用い、元の音源に合った既存ピアノ MIDI へ"
            "強弱表情を後付け・試聴比較して SoundCraft へ反映します。"
        ),
        "tags": ["抑揚", "ベロシティ", "強弱", "ダイナミクス", "表情付け", "後付け"],
        "planned": False,
    },
    {
        "id": "chord",
        "category": "4. 楽曲構造解析（コード・調）",
        "title": "コード検出＆コード・キー編集",
        "description": (
            "オンコード・転調対応のコード検出、付点分割・Chord Editor/Assistant 編集、"
            "SoundCraft マーカー反映を行います。"
        ),
        "tags": [
            "コード",
            "和音",
            "オンコード",
            "分数コード",
            "転調",
            "キー",
            "調",
            "マーカー",
            "Chords",
            "Key",
            "付点",
            "分割",
            "結合",
            "先読み",
            "鍵盤",
            "Chord Assistant",
            "Editor",
        ],
        "planned": False,
    },
    {
        "id": "melody_bass",
        "category": "4. 楽曲構造解析（コード・調）",
        "title": "主旋律・ベース骨格抽出＆検証",
        "description": (
            "既存／採譜 MIDI から主旋律ラインとベースラインを自動抽出・手動検証し、"
            "アレンジ生成用の骨格トラックとして出力します。"
        ),
        "tags": ["メロディ", "主旋律", "ベース", "骨格", "ボーカル", "抽出"],
        "planned": False,
    },
    {
        "id": "dataset",
        "category": "5. アレンジ学習・自動生成",
        "title": "パターン＆抑揚データセット収録・管理",
        "description": (
            "過去アレンジからピアノアレンジパターンとベロシティ抑揚パターンを"
            "抽出・蓄積・管理します。"
        ),
        "tags": [
            "データセット",
            "パターン",
            "収録",
            "学習",
            "蓄積",
            "ループ",
            "アルペジオ",
            "装飾音",
            "オフセット",
            "試聴",
            "品質選別",
        ],
        "planned": False,
    },
    {
        "id": "arrange_gen",
        "category": "5. アレンジ学習・自動生成",
        "title": "ピアノアレンジ自動生成",
        "description": (
            "主旋律・ベース・コード進行・原曲ダイナミクスと蓄積データセットから"
            "ピアノ伴奏を自動生成します。"
        ),
        "tags": ["自動生成", "アレンジ", "ピアノ編曲", "伴奏生成", "DP", "生成", "候補差し替え"],
        "planned": False,
    },
    {
        "id": "musicxml_export",
        "category": "5. アレンジ学習・自動生成",
        "title": "MusicXML / 楽譜エクスポート",
        "description": (
            "確定テンポ・拍子・調・コード・左右手 MIDI をもとに大譜表 MusicXML を書き出します。"
        ),
        "tags": ["楽譜", "譜面", "MusicXML", "スコア", "書き出し", "大譜表", "MuseScore", "Dorico"],
        "planned": False,
    },
    {
        "id": "log_analytics",
        "category": "6. システム・運用分析",
        "title": "操作ログ・検索ワード統計ビューア",
        "description": (
            "logs/ に蓄積された UI 操作頻度・メニュー検索ワード・エラー傾向を集計可視化します。"
        ),
        "tags": ["ログ", "統計", "検索ワード", "使用頻度", "エラー解析", "分析"],
        "planned": False,
    },
]


NEXT_MENU_MAP: dict[str, list[tuple[str, str]]] = {
    "import": [
        ("tempo", "取り込んだオーディオのテンポ・1拍目・拍子を確定します"),
        ("transcribe", "ピアノ音声から MIDI 採譜を実行します"),
        ("chord", "オーディオのコード進行・キーを検出します"),
    ],
    "tempo": [
        ("chord", "確定した拍グリッド上でコード・キーを検出します"),
        ("transcribe", "確定拍に揃えてピアノ音声を MIDI 変換します"),
        ("sync", "既存 MIDI とオーディオの同期を行います"),
    ],
    "transcribe": [
        ("midi_scale", "録音テンポとのズレや倍速/半速を補正します"),
        ("quantize", "重複・サステイン・クオンタイズで演奏を整えます"),
        ("melody_bass", "採譜結果から主旋律・ベース骨格を抽出・検証します"),
        ("split", "単一 MIDI を右手/左手へ分離します"),
        ("sync", "基準オーディオと 1 拍ごとに同期します"),
    ],
    "midi_scale": [
        ("sync", "倍率調整後のトラックを基準音声へ同期します"),
        ("quantize", "クオンタイズ・クリーンアップで仕上げます"),
        ("split", "右手/左手トラックへ分離します"),
    ],
    "sync": [
        ("quantize", "同期済み MIDI の重複・長さをクリーンアップします"),
        ("split", "同期済み MIDI を右手/左手へ分離します"),
        ("chord", "コード検出・コードトラック編集へ進みます"),
    ],
    "quantize": [
        ("velocity_apply", "整形済み MIDI へ抑揚データセットから強弱表情を付与します"),
        ("melody_bass", "整形済み MIDI から主旋律・ベース骨格を抽出・検証します"),
        ("split", "整形済み MIDI を右手/左手へ分離します"),
        ("dataset", "アレンジパターン＆抑揚データセットへ収録します"),
        ("chord", "コード検出＆コード・キー編集へ進みます"),
    ],
    "velocity_apply": [
        ("split", "抑揚適用済み MIDI を右手/左手へ分離します"),
        ("dataset", "パターン＆抑揚データセットへ収録します"),
        ("arrange_gen", "ピアノアレンジ自動生成へ進みます"),
    ],
    "split": [
        ("velocity_apply", "左右手分離済みトラックへ強弱抑揚を後付けします"),
        ("dataset", "左右手分離済み MIDI をデータセットへ収録します"),
        ("arrange_gen", "収録済みデータセットでアレンジ自動生成を行います"),
        ("musicxml_export", "左右手 MIDI を MusicXML 楽譜として書き出します"),
    ],
    "chord": [
        ("melody_bass", "確定コードを参照して主旋律・ベース骨格を抽出します"),
        ("dataset", "確定コード進行を用いてパターン＆抑揚を収録します"),
        ("arrange_gen", "確定コード進行と骨格 MIDI からアレンジを生成します"),
        ("musicxml_export", "確定コード・調を楽譜へ反映して MusicXML を書き出します"),
    ],
    "melody_bass": [
        ("arrange_gen", "抽出した主旋律・ベース骨格を使ってアレンジを自動生成します"),
        ("chord", "コード進行・キーを確認・調整します"),
    ],
    "dataset": [
        ("arrange_gen", "蓄積データセットを使ってピアノアレンジを自動生成します"),
        ("chord", "コード進行の微調整・確定を行います"),
    ],
    "arrange_gen": [
        ("quantize", "生成アレンジ MIDI のクオンタイズ・クリーンアップを微調整します"),
        ("split", "生成結果の右手/左手割り当てを個別編集します"),
        ("dataset", "新規パターンをデータセットへ追加収録します"),
        ("musicxml_export", "完成したピアノアレンジを MusicXML 楽譜として書き出します"),
    ],
    "musicxml_export": [
        ("log_analytics", "制作フローの操作ログ・統計を確認します"),
    ],
}


def _empty_media_item() -> dict[str, Any]:
    return {
        "path": "",
        "kind": "none",
        "kindLabel": "未選択",
        "summaryText": "",
        "trackItems": [],
    }


class ProjectImporterBridge(QObject):
    """QML 画面と Python 側のインポート・テンポ・音源・トラック名ロジックを仲介するブリッジ。"""

    portChanged = Signal()
    mediaItemsChanged = Signal()
    flacPathChanged = Signal()
    instrumentListChanged = Signal()
    selectedInstrumentIndexChanged = Signal()
    sessionTracksChanged = Signal()
    selectedSaveTrackIndexChanged = Signal()
    presetSaveNameChanged = Signal()
    volumeChanged = Signal()
    activeMenuChanged = Signal()
    undoRedoChanged = Signal()
    busyChanged = Signal()
    logTextChanged = Signal()
    startupRestoringChanged = Signal()
    startupStatusChanged = Signal()

    _logAppended = Signal(str)
    _taskFinished = Signal()
    _instrumentsLoaded = Signal(list, list)
    _mediaItemsRestored = Signal(list)
    _startupSubProgress = Signal(int, float, str)
    _undoManagerChanged = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        saved = get_ui_section("importer")
        app_saved = get_ui_section("app")
        self._port = int(saved.get("port", 7801))
        self._active_menu_id = str(app_saved.get("active_menu_id", "import")) or "import"
        self._media_items: list[dict[str, Any]] = [_empty_media_item()]

        self._instrument_options: list[InstrumentPlugin | None] = [None]
        self._instrument_labels: list[str] = ["既定 (変更しない)"]
        self._selected_instrument_index = 0
        self._saved_instrument_label = str(saved.get("instrument_label", ""))
        self._session_track_ids: list[int] = []
        self._session_track_labels: list[str] = ["(インストゥルメンタルトラックなし)"]
        self._selected_save_track_index = 0
        self._preset_save_name = ""
        self._audio_volume_db = float(saved.get("audio_volume_db", -20.0))
        self._midi_volume_db = float(saved.get("midi_volume_db", 0.0))

        self._busy = False
        self._log_text = ""
        self._session_logger = SessionLogger()
        self.undo_manager = UndoRedoManager()

        self._pending_raw_media_items: Any = saved.get("media_items", [])
        self._startup_restoring = True
        self._startup_status_message = "前回の作業状態を復元中..."
        self._startup_progress = 0.0
        self._startup_tasks: list[tuple[str, Any]] = []
        self._startup_completed_count = 0
        self._startup_task_progress: list[float] = []
        self._startup_task_weights: list[float] = []
        self._startup_task_active: list[bool] = []
        self._startup_task_messages: list[str] = []
        self._startup_t0 = 0.0
        self._startup_started = False
        self._media_restore_done_cb: Any = None

        self._logAppended.connect(self._on_log_appended)
        self._taskFinished.connect(self._on_task_finished)
        self._instrumentsLoaded.connect(self._on_instruments_loaded)
        self._mediaItemsRestored.connect(self._on_media_items_restored)
        self._startupSubProgress.connect(self._on_startup_sub_progress)
        self.undo_manager.set_on_change(self._undoManagerChanged.emit)
        self._undoManagerChanged.connect(lambda _menu_id: self.undoRedoChanged.emit())

    def _build_restored_media_items(
        self, raw_items: Any, on_progress: Any = None
    ) -> list[dict[str, Any]]:
        if not isinstance(raw_items, list) or not raw_items:
            return []
        restored: list[dict[str, Any]] = []
        total = max(1, len(raw_items))
        for idx, entry in enumerate(raw_items):
            if not isinstance(entry, dict):
                continue
            path_str = str(entry.get("path", "")).strip()
            if not path_str:
                continue
            if callable(on_progress):
                on_progress((idx + 0.2) / total, f"素材メタ情報を復元中 ({idx + 1}/{total})...")
            item = self._build_media_item(path_str)
            saved_names = entry.get("track_names", [])
            if isinstance(saved_names, list):
                for ti, t_info in enumerate(item.get("trackItems", [])):
                    if ti < len(saved_names) and str(saved_names[ti]).strip():
                        t_info["editedName"] = str(saved_names[ti]).strip()
            restored.append(item)
            if callable(on_progress):
                on_progress((idx + 1.0) / total, f"素材メタ情報を復元中 ({idx + 1}/{total})...")
        return restored

    def _restore_media_items(self, raw_items: Any) -> None:
        restored = self._build_restored_media_items(raw_items)
        if restored:
            self._media_items = restored

    @Slot(list)
    def _on_media_items_restored(self, restored: list[dict[str, Any]]) -> None:
        if restored:
            self._media_items = restored
            self.mediaItemsChanged.emit()
            self.flacPathChanged.emit()
        cb = self._media_restore_done_cb
        self._media_restore_done_cb = None
        if callable(cb):
            cb()

    def restoreMediaItemsAsync(self, on_done: Any = None, on_progress: Any = None) -> None:
        """起動表示後に前回素材一覧のメタ情報解析をバックグラウンドで復元する。"""
        self._media_restore_done_cb = on_done
        raw_items = self._pending_raw_media_items
        if not isinstance(raw_items, list) or not raw_items:
            self._on_media_items_restored([])
            return

        def worker() -> None:
            try:
                restored = self._build_restored_media_items(raw_items, on_progress=on_progress)
            except Exception:
                restored = []
            self._mediaItemsRestored.emit(restored)

        threading.Thread(target=worker, daemon=True).start()

    @Slot(int, float, str)
    def _on_startup_sub_progress(self, task_idx: int, fraction: float, message: str) -> None:
        if not self._startup_restoring:
            return
        if 0 <= task_idx < len(self._startup_task_progress):
            clamped = max(0.0, min(1.0, float(fraction)))
            if clamped > self._startup_task_progress[task_idx]:
                self._startup_task_progress[task_idx] = clamped
            if message:
                self._startup_task_messages[task_idx] = message
        total_w = max(0.001, sum(self._startup_task_weights))
        overall = min(
            1.0,
            sum(
                p * w
                for p, w in zip(
                    self._startup_task_progress, self._startup_task_weights, strict=False
                )
            )
            / total_w,
        )
        if overall > self._startup_progress:
            self._startup_progress = overall
        if message:
            self._startup_status_message = message
        elapsed_ms = int((time.perf_counter() - self._startup_t0) * 1000)
        self._session_logger.log_exec(
            "INFO",
            f"[StartupRestore] +{elapsed_ms}ms task={task_idx} frac={fraction:.2f} "
            f"overall={overall * 100:.1f}% msg={self._startup_status_message}",
        )
        self.startupStatusChanged.emit()

    def registerStartupTasks(self, tasks: list[tuple[str, Any]]) -> None:
        """GUI 表示後に実行する非同期復元タスク（表示文言, 起動関数）を登録する。"""
        self._startup_tasks = list(tasks)

    @Property(bool, notify=startupRestoringChanged)
    def startupRestoring(self) -> bool:
        """起動直後の非同期状態復元が進行中かどうかを返す。"""
        return self._startup_restoring

    @Property(str, notify=startupStatusChanged)
    def startupStatusMessage(self) -> str:
        """起動・状態復元中のステータス表示文言を返す。"""
        return self._startup_status_message

    @Property(float, notify=startupStatusChanged)
    def startupProgress(self) -> float:
        """起動・状態復元の進捗率（0.0〜1.0）を返す。"""
        return self._startup_progress

    @Slot()
    def startStartupRestore(self) -> None:
        """GUI 表示直後に登録済みタスクと音源一覧取得を非同期実行する。"""
        if self._startup_started:
            return
        self._startup_started = True
        tasks: list[tuple[str, Any]] = [
            ("素材一覧を復元中...", self.restoreMediaItemsAsync),
            *self._startup_tasks,
        ]
        default_weights = [0.10, 0.50, 0.40]
        self._startup_completed_count = 0
        self._startup_task_progress = [0.0] * len(tasks)
        self._startup_task_weights = [
            default_weights[i] if i < len(default_weights) else 0.25 for i in range(len(tasks))
        ]
        self._startup_task_active = [True] * len(tasks)
        self._startup_task_messages = [label for label, _ in tasks]
        self._startup_t0 = time.perf_counter()
        task_labels = [label for label, _ in tasks]
        self._session_logger.log_exec(
            "INFO",
            f"[StartupRestore] start tasks={task_labels} weights={self._startup_task_weights}",
        )
        total_w = max(0.001, sum(self._startup_task_weights))
        self._startup_restoring = True
        self._startup_progress = 0.0
        self._startup_status_message = "前回の作業状態を復元中..."
        self.startupRestoringChanged.emit()
        self.startupStatusChanged.emit()

        for task_idx, (_label, runner) in enumerate(tasks):

            def make_progress(idx: int) -> Any:
                def _report(frac: float, msg: str = "") -> None:
                    self._startupSubProgress.emit(idx, float(frac), msg)

                return _report

            def make_done(idx: int) -> Any:
                def _done() -> None:
                    if 0 <= idx < len(self._startup_task_progress):
                        self._startup_task_progress[idx] = 1.0
                        self._startup_task_active[idx] = False
                    self._startup_completed_count += 1
                    overall = min(
                        1.0,
                        sum(
                            p * w
                            for p, w in zip(
                                self._startup_task_progress,
                                self._startup_task_weights,
                                strict=False,
                            )
                        )
                        / total_w,
                    )
                    self._startup_progress = max(self._startup_progress, overall)
                    elapsed_ms = int((time.perf_counter() - self._startup_t0) * 1000)
                    self._session_logger.log_exec(
                        "INFO",
                        f"[StartupRestore] +{elapsed_ms}ms done task={idx} "
                        f"overall={self._startup_progress * 100:.1f}%",
                    )
                    if self._startup_completed_count >= len(tasks):
                        self._startup_progress = 1.0
                        self._startup_restoring = False
                        self._startup_status_message = "復元完了"
                        self.startupStatusChanged.emit()
                        self.startupRestoringChanged.emit()
                        self.refreshInstruments()
                    else:
                        next_msg = next(
                            (
                                self._startup_task_messages[i]
                                for i, active in enumerate(self._startup_task_active)
                                if active and self._startup_task_messages[i]
                            ),
                            "",
                        )
                        if next_msg:
                            self._startup_status_message = next_msg
                        self.startupStatusChanged.emit()

                return _done

            runner(make_done(task_idx), on_progress=make_progress(task_idx))

    def _save_importer_state(self) -> None:
        inst_lbl = (
            self._instrument_labels[self._selected_instrument_index]
            if 0 <= self._selected_instrument_index < len(self._instrument_labels)
            else ""
        )
        media_payload = [
            {
                "path": str(item.get("path", "")).strip(),
                "track_names": [str(t.get("editedName", "")) for t in item.get("trackItems", [])],
            }
            for item in self._media_items
            if str(item.get("path", "")).strip()
        ]
        update_ui_section(
            "importer",
            {
                "port": int(self._port),
                "audio_volume_db": float(self._audio_volume_db),
                "midi_volume_db": float(self._midi_volume_db),
                "instrument_label": inst_lbl,
                "media_items": media_payload,
            },
        )

    def _append_log(self, message: str) -> None:
        level = "ERROR" if ("エラー" in message or "失敗" in message) else "INFO"
        self._session_logger.log_exec(level, message)
        self._logAppended.emit(message)

    @Property(list, constant=True)
    def menuItems(self) -> list[dict[str, Any]]:
        """カテゴリ分けされた検索可能メニュー定義一覧を返す。"""
        return MENU_CATALOG

    @Property(str, notify=activeMenuChanged)
    def activeMenuId(self) -> str:
        """前回開いていたメニュー ID を返す。"""
        return self._active_menu_id

    @Slot(str)
    def copyTextToClipboard(self, text: str) -> None:
        """指定文字列（機能名など）をクリップボードへコピーする。"""
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(str(text))
        self.logUiAction("Main", "copyMenuTitle", str(text))

    @Slot(str)
    def saveActiveMenu(self, menu_id: str) -> None:
        """現在のアクティブメニュー ID を app 状態へ保存する。"""
        cleaned = str(menu_id).strip() or "import"
        valid_ids = {str(m["id"]) for m in MENU_CATALOG}
        if cleaned not in valid_ids:
            cleaned = "import"
        if self._active_menu_id != cleaned:
            self._active_menu_id = cleaned
            self.activeMenuChanged.emit()
            self.undoRedoChanged.emit()
        update_ui_section("app", {"active_menu_id": cleaned})

    def _capture_import_state(self) -> dict[str, Any]:
        return {
            "media_items": copy.deepcopy(self._media_items),
            "selected_instrument_index": int(self._selected_instrument_index),
            "saved_instrument_label": str(self._saved_instrument_label),
            "audio_volume_db": float(self._audio_volume_db),
            "midi_volume_db": float(self._midi_volume_db),
        }

    def _restore_import_state(self, snap: dict[str, Any]) -> None:
        self._media_items = copy.deepcopy(snap.get("media_items") or [_empty_media_item()])
        self._selected_instrument_index = int(snap.get("selected_instrument_index", 0))
        self._saved_instrument_label = str(snap.get("saved_instrument_label", ""))
        self._audio_volume_db = float(snap.get("audio_volume_db", -20.0))
        self._midi_volume_db = float(snap.get("midi_volume_db", 0.0))
        self.mediaItemsChanged.emit()
        self.flacPathChanged.emit()
        self.selectedInstrumentIndexChanged.emit()
        self.volumeChanged.emit()
        self._save_importer_state()

    @Property(bool, notify=undoRedoChanged)
    def canUndoCurrentMenu(self) -> bool:
        """現在表示中メニューで元に戻す操作が可能かを返す。"""
        return self.undo_manager.can_undo(self._active_menu_id)

    @Property(bool, notify=undoRedoChanged)
    def canRedoCurrentMenu(self) -> bool:
        """現在表示中メニューで進める（やり直し）操作が可能かを返す。"""
        return self.undo_manager.can_redo(self._active_menu_id)

    @Property(str, notify=undoRedoChanged)
    def undoCurrentMenuLabel(self) -> str:
        """現在メニューの次に元に戻す操作の説明ラベルを返す。"""
        return self.undo_manager.undo_label(self._active_menu_id)

    @Property(str, notify=undoRedoChanged)
    def redoCurrentMenuLabel(self) -> str:
        """現在メニューの次に進める（やり直し）操作の説明ラベルを返す。"""
        return self.undo_manager.redo_label(self._active_menu_id)

    @Slot()
    def undoActiveMenu(self) -> None:
        """現在表示中メニューの直前操作を 1 つ元に戻す。"""
        label = self.undo_manager.undo(self._active_menu_id)
        if label:
            self.logUiAction("Main", "undoActiveMenu", f"{self._active_menu_id}:{label}")
            self._append_log(f"元に戻しました: {label}")

    @Slot()
    def redoActiveMenu(self) -> None:
        """現在表示中メニューで元に戻した操作を 1 つ進める（やり直す）。"""
        label = self.undo_manager.redo(self._active_menu_id)
        if label:
            self.logUiAction("Main", "redoActiveMenu", f"{self._active_menu_id}:{label}")
            self._append_log(f"進めました（やり直し）: {label}")

    @Slot(str, result=list)
    def nextMenusFor(self, menu_id: str) -> list[dict[str, str]]:
        """指定メニューの次に進む有力候補メニューリストを優先順で返す。"""
        title_map = {str(m["id"]): str(m["title"]) for m in MENU_CATALOG}
        out: list[dict[str, str]] = []
        for target_id, reason in NEXT_MENU_MAP.get(str(menu_id).strip(), []):
            if target_id in title_map:
                out.append({"id": target_id, "title": title_map[target_id], "reason": reason})
        return out

    @Slot(str, int, str)
    def logMenuSearch(self, query: str, hit_count: int, selected_menu_id: str = "") -> None:
        """メニュー検索バーの入力ワード・ヒット件数・遷移先をログへ記録する。"""
        self._session_logger.log_menu_search(query, hit_count, selected_menu_id)

    @Slot(str, str)
    @Slot(str, str, str)
    def logUiAction(self, tab: str, control: str, detail: str = "") -> None:
        """GUI 上のボタンクリック・タブ切替等の操作ログを記録する。"""
        self._session_logger.log_ui_action(tab, control, detail)

    @Slot(str)
    def _on_log_appended(self, message: str) -> None:
        self._log_text = f"{self._log_text}\n{message}" if self._log_text else message
        self.logTextChanged.emit()

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Slot(list, list)
    def _on_instruments_loaded(
        self,
        plugins: list[InstrumentPlugin],
        session_tracks: list[tuple[int, str]],
    ) -> None:
        self._instrument_options = [None, *plugins]
        self._instrument_labels = [
            "既定 (変更しない)",
            *[p.display_label for p in plugins],
        ]
        restored_idx = 0
        if self._saved_instrument_label and self._saved_instrument_label in self._instrument_labels:
            restored_idx = self._instrument_labels.index(self._saved_instrument_label)
        self._selected_instrument_index = restored_idx
        self.instrumentListChanged.emit()
        self.selectedInstrumentIndexChanged.emit()

        if session_tracks:
            self._session_track_ids = [tid for tid, _ in session_tracks]
            self._session_track_labels = [f"{name} (id:{tid})" for tid, name in session_tracks]
        else:
            self._session_track_ids = []
            self._session_track_labels = ["(インストゥルメンタルトラックなし)"]
        self._selected_save_track_index = 0
        self.sessionTracksChanged.emit()
        self.selectedSaveTrackIndexChanged.emit()

        self._append_log(f"音源・プリセット一覧を取得しました（{len(plugins)} 件）。")

    @Property(int, notify=portChanged)
    def port(self) -> int:
        return self._port

    @port.setter
    def port(self, value: int) -> None:
        if self._port != value:
            self._port = value
            self.portChanged.emit()
            self._save_importer_state()

    @Property("QVariantList", notify=mediaItemsChanged)
    def mediaItems(self) -> list[dict[str, Any]]:
        return self._media_items

    @Property(str, notify=flacPathChanged)
    def flacPath(self) -> str:
        """互換用: 選択中の先頭オーディオファイルパスを返す。"""
        for item in self._media_items:
            if item.get("kind") == "audio" and str(item.get("path", "")).strip():
                return str(item["path"]).strip()
        return ""

    @Property("QStringList", notify=instrumentListChanged)
    def instrumentLabels(self) -> list[str]:
        return self._instrument_labels

    @Property(int, notify=selectedInstrumentIndexChanged)
    def selectedInstrumentIndex(self) -> int:
        return self._selected_instrument_index

    @selectedInstrumentIndex.setter
    def selectedInstrumentIndex(self, value: int) -> None:
        if 0 <= value < len(self._instrument_options) and self._selected_instrument_index != value:
            with undo_scope(
                self.undo_manager,
                "import",
                f"音源変更 ({self._instrument_labels[value]})",
                self._capture_import_state,
                self._restore_import_state,
            ):
                self._selected_instrument_index = value
                self._saved_instrument_label = self._instrument_labels[value]
            self.selectedInstrumentIndexChanged.emit()
            self._save_importer_state()

    @Property("QStringList", notify=sessionTracksChanged)
    def sessionTrackLabels(self) -> list[str]:
        return self._session_track_labels

    @Property(int, notify=selectedSaveTrackIndexChanged)
    def selectedSaveTrackIndex(self) -> int:
        return self._selected_save_track_index

    @selectedSaveTrackIndex.setter
    def selectedSaveTrackIndex(self, value: int) -> None:
        if (
            0 <= value < len(self._session_track_labels)
            and self._selected_save_track_index != value
        ):
            self._selected_save_track_index = value
            self.selectedSaveTrackIndexChanged.emit()

    @Property(str, notify=presetSaveNameChanged)
    def presetSaveName(self) -> str:
        return self._preset_save_name

    @presetSaveName.setter
    def presetSaveName(self, value: str) -> None:
        if self._preset_save_name != value:
            self._preset_save_name = value
            self.presetSaveNameChanged.emit()

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(str, notify=logTextChanged)
    def logText(self) -> str:
        return self._log_text

    def _build_media_item(self, path_str: str) -> dict[str, Any]:
        """選択されたメディアファイルの種別とトラック情報を構築する。"""
        trimmed = path_str.strip()
        if not trimmed:
            return _empty_media_item()

        kind = detect_media_kind(trimmed)
        if kind == "midi":
            try:
                info = inspect_midi_file(trimmed)
                track_items = [
                    {
                        "originalName": f"{t.name} ({t.note_count} notes)",
                        "editedName": t.name,
                    }
                    for t in info.tracks
                ]
                return {
                    "path": trimmed,
                    "kind": "midi",
                    "kindLabel": "MIDI",
                    "summaryText": info.tracks_summary,
                    "trackItems": track_items,
                }
            except Exception as exc:
                return {
                    "path": trimmed,
                    "kind": "midi",
                    "kindLabel": "MIDI (読取エラー)",
                    "summaryText": f"読取エラー: {exc}",
                    "trackItems": [],
                }

        if kind in {"audio", "video"}:
            stem = Path(trimmed).stem
            kind_label = "音声" if kind == "audio" else "動画"
            return {
                "path": trimmed,
                "kind": kind,
                "kindLabel": kind_label,
                "summaryText": f"{kind_label}トラック 1 件",
                "trackItems": [{"originalName": Path(trimmed).name, "editedName": stem}],
            }

        return {
            "path": trimmed,
            "kind": "unknown",
            "kindLabel": "未対応形式",
            "summaryText": f"未対応の拡張子です: {Path(trimmed).suffix}",
            "trackItems": [],
        }

    @Slot()
    def addMediaRow(self) -> None:
        """素材ファイル入力行を 1 行追加する。"""
        self._session_logger.log_ui_action("素材インポート", "addMediaRow")
        with undo_scope(
            self.undo_manager,
            "import",
            "素材行を追加",
            self._capture_import_state,
            self._restore_import_state,
        ):
            self._media_items.append(_empty_media_item())
        self.mediaItemsChanged.emit()
        self._save_importer_state()

    @Slot(int)
    def removeMediaRow(self, index: int) -> None:
        """指定インデックスの素材ファイル入力行を削除する（残り 1 行時はクリア）。"""
        if not (0 <= index < len(self._media_items)):
            return
        self._session_logger.log_ui_action("素材インポート", "removeMediaRow", f"index={index}")
        with undo_scope(
            self.undo_manager,
            "import",
            f"素材行 {index + 1} を削除",
            self._capture_import_state,
            self._restore_import_state,
        ):
            if len(self._media_items) <= 1:
                self._media_items[0] = _empty_media_item()
            else:
                self._media_items.pop(index)
        self.mediaItemsChanged.emit()
        self.flacPathChanged.emit()
        self._save_importer_state()

    @Slot(int, str)
    def setMediaPath(self, index: int, new_path: str) -> None:
        """指定行のファイルパスを設定し、種別・トラック情報を更新する。"""
        if not (0 <= index < len(self._media_items)):
            return
        with undo_scope(
            self.undo_manager,
            "import",
            f"素材ファイル変更 ({Path(new_path).name or '未選択'})",
            self._capture_import_state,
            self._restore_import_state,
        ):
            self._media_items[index] = self._build_media_item(new_path)
        self.mediaItemsChanged.emit()
        self.flacPathChanged.emit()
        self._save_importer_state()

    @Slot(int, int, str)
    def setMediaTrackName(self, item_index: int, track_index: int, new_name: str) -> None:
        """指定行・指定トラックの反映後名称を更新する。"""
        if not (0 <= item_index < len(self._media_items)):
            return
        track_items = self._media_items[item_index].get("trackItems", [])
        if 0 <= track_index < len(track_items):
            with undo_scope(
                self.undo_manager,
                "import",
                f"トラック名変更 ({new_name})",
                self._capture_import_state,
                self._restore_import_state,
            ):
                track_items[track_index]["editedName"] = new_name
            self._save_importer_state()

    @Slot()
    def refreshInstruments(self) -> None:
        """起動中の SoundCraft から利用可能な音源・トラック一覧を非同期取得する。"""
        if self._busy:
            return
        port = self._port

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    self._append_log("SoundCraft が未起動のため起動します...")
                    client.launch()
                    self._append_log(f"SoundCraft を起動しました (port={port})")
                plugins = list_instrument_plugins(client)
                tracks = list_instrument_tracks(client)
                self._instrumentsLoaded.emit(plugins, tracks)
            except (SoundCraftError, OSError) as exc:
                self._append_log(f"音源一覧の取得に失敗しました: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def applyInstrumentToExistingTracks(self) -> None:
        """選択中の音源・プリセットを開いている全インストゥルメンタルトラックへ適用する。"""
        if self._busy:
            return
        selected_opt = self._instrument_options[self._selected_instrument_index]
        if selected_opt is None:
            self._append_log("エラー: 適用する音源またはプリセットを選択してください。")
            return

        self._busy = True
        self.busyChanged.emit()
        port = self._port
        plugin_id = selected_opt.id if selected_opt.preset_path is None else None
        preset_path = selected_opt.preset_path

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                apply_instrument_to_existing_tracks(
                    client,
                    instrument_plugin_id=plugin_id,
                    instrument_preset_path=preset_path,
                    log_cb=self._append_log,
                )
            except (ValueError, SoundCraftError, OSError) as exc:
                self._append_log(f"音源の適用に失敗しました: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def saveCurrentTrackPreset(self) -> None:
        """選択中トラックの現在設定（Ivory等の音色ステート含む）をプリセット保存する。"""
        if self._busy:
            return
        if not self._session_track_ids:
            self._append_log("エラー: 保存元となるインストゥルメンタルトラックがありません。")
            return
        preset_name = self._preset_save_name.strip()
        if not preset_name:
            self._append_log("エラー: 保存するプリセット名を入力してください。")
            return

        self._busy = True
        self.busyChanged.emit()
        port = self._port
        track_id = self._session_track_ids[self._selected_save_track_index]

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                saved = save_track_preset(client, track_id, preset_name)
                self._append_log(f"プリセットを保存しました: {saved}")
                plugins = list_instrument_plugins(client)
                tracks = list_instrument_tracks(client)
                self._instrumentsLoaded.emit(plugins, tracks)
            except (ValueError, SoundCraftError, OSError) as exc:
                self._append_log(f"プリセット保存に失敗しました: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def restartSoundCraft(self) -> None:
        """SoundCraft を起動または再起動し、音源一覧を再取得する。"""
        if self._busy:
            return

        self._busy = True
        self.busyChanged.emit()
        port = self._port

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if client.is_connected():
                    self._append_log(f"SoundCraft を再起動しています (port={port})...")
                    client.restart()
                    self._append_log("SoundCraft を再起動しました。")
                else:
                    self._append_log(f"SoundCraft を起動しています (port={port})...")
                    client.launch()
                    self._append_log("SoundCraft を起動しました。")
                plugins = list_instrument_plugins(client)
                tracks = list_instrument_tracks(client)
                self._instrumentsLoaded.emit(plugins, tracks)
            except (SoundCraftError, OSError) as exc:
                self._append_log(f"SoundCraft の起動/再起動に失敗しました: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Property(float, notify=volumeChanged)
    def audioVolumeDb(self) -> float:
        """FLAC インポート時の初期音量 (dB)。"""
        return self._audio_volume_db

    @audioVolumeDb.setter
    def audioVolumeDb(self, value: float) -> None:
        val = max(-144.0, min(12.0, float(value)))
        if abs(self._audio_volume_db - val) > 1e-6:
            with undo_scope(
                self.undo_manager,
                "import",
                f"音声音量変更 ({val:.1f} dB)",
                self._capture_import_state,
                self._restore_import_state,
            ):
                self._audio_volume_db = val
            self.volumeChanged.emit()
            self._save_importer_state()

    @Property(float, notify=volumeChanged)
    def midiVolumeDb(self) -> float:
        """MIDI インポート時の初期音量 (dB)。"""
        return self._midi_volume_db

    @midiVolumeDb.setter
    def midiVolumeDb(self, value: float) -> None:
        val = max(-144.0, min(12.0, float(value)))
        if abs(self._midi_volume_db - val) > 1e-6:
            with undo_scope(
                self.undo_manager,
                "import",
                f"MIDI 音量変更 ({val:.1f} dB)",
                self._capture_import_state,
                self._restore_import_state,
            ):
                self._midi_volume_db = val
            self.volumeChanged.emit()
            self._save_importer_state()

    @Slot()
    def resetSavedUiState(self) -> None:
        """保存済みの前回設定を初期状態へリセットする。"""
        clear_ui_state()
        self.undo_manager.clear()
        self._port = 7801
        self._media_items = [_empty_media_item()]
        self._selected_instrument_index = 0
        self._saved_instrument_label = ""
        self._audio_volume_db = -20.0
        self._midi_volume_db = 0.0
        self.portChanged.emit()
        self.mediaItemsChanged.emit()
        self.flacPathChanged.emit()
        self.selectedInstrumentIndexChanged.emit()
        self.volumeChanged.emit()
        self._append_log("保存済みの前回設定を初期化しました。")

    @Slot()
    def clearLog(self) -> None:
        """ログ表示をクリアする。"""
        self._log_text = ""
        self.logTextChanged.emit()

    @Slot()
    def applyToSoundCraft(self) -> None:
        """入力された全素材・トラック名・音源・初期音量を SoundCraft へ反映する。"""
        if self._busy:
            return
        self._session_logger.log_ui_action("素材インポート", "applyToSoundCraft")

        specs: list[MediaImportSpec] = []
        for item in self._media_items:
            raw_path = str(item.get("path", "")).strip()
            if not raw_path:
                continue
            if item.get("kind") == "unknown":
                self._append_log(f"エラー: 未対応のファイル形式が含まれています: {raw_path}")
                return
            names = [str(t.get("editedName", "")) for t in item.get("trackItems", [])]
            specs.append(MediaImportSpec(path=Path(raw_path), track_names=names))

        if not specs:
            self._append_log("エラー: 取り込むメディアファイルを 1 つ以上指定してください。")
            return

        self._busy = True
        self.busyChanged.emit()

        port = self._port
        selected_opt = self._instrument_options[self._selected_instrument_index]
        plugin_id = selected_opt.id if selected_opt and selected_opt.preset_path is None else None
        preset_path = selected_opt.preset_path if selected_opt else None
        self._append_log(
            f"選択中の音源: {self._instrument_labels[self._selected_instrument_index]}"
        )
        audio_vol = float(self._audio_volume_db)
        midi_vol = float(self._midi_volume_db)

        def worker() -> None:
            try:
                with self._session_logger.measure("素材インポート: SoundCraft へ反映"):
                    client = SoundCraftClient(port=port)
                    try:
                        import_media_assets(
                            client,
                            specs,
                            instrument_plugin_id=plugin_id,
                            instrument_preset_path=preset_path,
                            audio_volume_db=audio_vol,
                            midi_volume_db=midi_vol,
                            log_cb=self._append_log,
                        )
                    except SoundCraftError as exc:
                        if client.is_connected():
                            raise
                        self._append_log(
                            f"接続エラーが発生したため SoundCraft を再起動して再試行します: {exc}"
                        )
                        client.restart()
                        import_media_assets(
                            client,
                            specs,
                            instrument_plugin_id=plugin_id,
                            instrument_preset_path=preset_path,
                            audio_volume_db=audio_vol,
                            midi_volume_db=midi_vol,
                            log_cb=self._append_log,
                        )
            except (FileNotFoundError, ValueError, SoundCraftError, OSError) as exc:
                self._append_log(f"エラー: {exc}")
            except Exception as exc:
                self._append_log(f"予期しないエラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()


def main() -> int:
    """GUI アプリケーションを起動する。"""
    bridge = ProjectImporterBridge()
    tempo_bridge = TempoAnalysisBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        get_flac_callback=lambda: bridge.flacPath,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    sync_bridge = TrackSyncBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    split_bridge = HandSplitBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    chord_bridge = ChordAnalysisBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        get_flac_callback=lambda: bridge.flacPath,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    quantize_bridge = MidiQuantizeBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    dataset_bridge = DatasetBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
    )
    transcribe_bridge = AudioToMidiBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
    )
    arrange_bridge = ArrangeGeneratorBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    melody_bass_bridge = MelodyBassBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    velocity_bridge = VelocityApplyBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
        undo_manager=bridge.undo_manager,
    )
    musicxml_bridge = MusicXmlExportBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
    )
    analytics_bridge = LogAnalyticsBridge(
        log_callback=bridge._append_log,
        ui_log_callback=bridge.logUiAction,
        menu_items=MENU_CATALOG,
    )
    bridge.registerStartupTasks(
        [
            ("テンポ解析の音声波形を復元中...", tempo_bridge.restoreDeferredState),
            ("コード解析結果を復元中...", chord_bridge.restoreDeferredState),
        ]
    )
    qml_path = Path(__file__).resolve().parent / "Main.qml"
    return run_qml_app(
        qml_path,
        context_objects={
            "bridge": bridge,
            "tempoBridge": tempo_bridge,
            "syncBridge": sync_bridge,
            "splitBridge": split_bridge,
            "chordBridge": chord_bridge,
            "quantizeBridge": quantize_bridge,
            "datasetBridge": dataset_bridge,
            "transcribeBridge": transcribe_bridge,
            "arrangeBridge": arrange_bridge,
            "melodyBassBridge": melody_bass_bridge,
            "velocityBridge": velocity_bridge,
            "musicXmlBridge": musicxml_bridge,
            "analyticsBridge": analytics_bridge,
        },
        app_name="SoundCraft Project Importer",
    )


if __name__ == "__main__":
    raise SystemExit(main())
