"""プロジェクト素材インポート GUI の QObject ブリッジとエントリーポイント。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.qml_host import run_qml_app
from scripts.common.session_logger import SessionLogger
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import clear_ui_state, get_ui_section, update_ui_section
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
from scripts.project_importer.quantize_bridge import MidiQuantizeBridge
from scripts.project_importer.split_bridge import HandSplitBridge
from scripts.project_importer.sync_bridge import TrackSyncBridge
from scripts.project_importer.tempo_bridge import TempoAnalysisBridge
from scripts.project_importer.transcribe_bridge import AudioToMidiBridge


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
    busyChanged = Signal()
    logTextChanged = Signal()

    _logAppended = Signal(str)
    _taskFinished = Signal()
    _instrumentsLoaded = Signal(list, list)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        saved = get_ui_section("importer")
        self._port = int(saved.get("port", 7801))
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

        self._restore_media_items(saved.get("media_items", []))

        self._logAppended.connect(self._on_log_appended)
        self._taskFinished.connect(self._on_task_finished)
        self._instrumentsLoaded.connect(self._on_instruments_loaded)

    def _restore_media_items(self, raw_items: Any) -> None:
        if not isinstance(raw_items, list) or not raw_items:
            return
        restored: list[dict[str, Any]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            path_str = str(entry.get("path", "")).strip()
            if not path_str:
                continue
            item = self._build_media_item(path_str)
            saved_names = entry.get("track_names", [])
            if isinstance(saved_names, list):
                for ti, t_info in enumerate(item.get("trackItems", [])):
                    if ti < len(saved_names) and str(saved_names[ti]).strip():
                        t_info["editedName"] = str(saved_names[ti]).strip()
            restored.append(item)
        if restored:
            self._media_items = restored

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
        self._media_items.append(_empty_media_item())
        self.mediaItemsChanged.emit()
        self._save_importer_state()

    @Slot(int)
    def removeMediaRow(self, index: int) -> None:
        """指定インデックスの素材ファイル入力行を削除する（残り 1 行時はクリア）。"""
        if not (0 <= index < len(self._media_items)):
            return
        self._session_logger.log_ui_action("素材インポート", "removeMediaRow", f"index={index}")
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
            self._midi_volume_db = val
            self.volumeChanged.emit()
            self._save_importer_state()

    @Slot()
    def resetSavedUiState(self) -> None:
        """保存済みの前回設定を初期状態へリセットする。"""
        clear_ui_state()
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
    )
    sync_bridge = TrackSyncBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
    )
    split_bridge = HandSplitBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
    )
    chord_bridge = ChordAnalysisBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        get_flac_callback=lambda: bridge.flacPath,
        ui_log_callback=bridge.logUiAction,
    )
    quantize_bridge = MidiQuantizeBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
        ui_log_callback=bridge.logUiAction,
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
    bridge.refreshInstruments()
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
        },
        app_name="SoundCraft Project Importer",
    )


if __name__ == "__main__":
    raise SystemExit(main())
