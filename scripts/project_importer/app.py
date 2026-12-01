"""プロジェクト素材インポート GUI の QObject ブリッジとエントリーポイント。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.qml_host import run_qml_app
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.project_importer.logic import (
    InstrumentPlugin,
    apply_instrument_to_existing_tracks,
    import_project_assets,
    inspect_midi_file,
    list_instrument_plugins,
    list_instrument_tracks,
    save_track_preset,
)
from scripts.project_importer.split_bridge import HandSplitBridge
from scripts.project_importer.sync_bridge import TrackSyncBridge
from scripts.project_importer.tempo_bridge import TempoAnalysisBridge


class ProjectImporterBridge(QObject):
    """QML 画面と Python 側のインポート・テンポ・音源・トラック名ロジックを仲介するブリッジ。"""

    portChanged = Signal()
    flacPathChanged = Signal()
    audioTrackNameChanged = Signal()
    sketchMidiPathChanged = Signal()
    arrangeMidiPathChanged = Signal()
    sketchTracksChanged = Signal()
    arrangeTracksChanged = Signal()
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
        self._port = 7801
        self._flac_path = ""
        self._audio_track_name = ""
        self._sketch_midi_path = ""
        self._arrange_midi_path = ""
        self._sketch_tracks_text = "未選択"
        self._arrange_tracks_text = "未選択"
        self._sketch_track_items: list[dict[str, Any]] = []
        self._arrange_track_items: list[dict[str, Any]] = []

        self._instrument_options: list[InstrumentPlugin | None] = [None]
        self._instrument_labels: list[str] = ["既定 (変更しない)"]
        self._selected_instrument_index = 0
        self._session_track_ids: list[int] = []
        self._session_track_labels: list[str] = ["(インストゥルメンタルトラックなし)"]
        self._selected_save_track_index = 0
        self._preset_save_name = ""
        self._audio_volume_db = -20.0
        self._midi_volume_db = 0.0

        self._busy = False
        self._log_text = ""

        self._logAppended.connect(self._on_log_appended)
        self._taskFinished.connect(self._on_task_finished)
        self._instrumentsLoaded.connect(self._on_instruments_loaded)

    def _append_log(self, message: str) -> None:
        self._logAppended.emit(message)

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
        self._selected_instrument_index = 0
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

    @Property(str, notify=flacPathChanged)
    def flacPath(self) -> str:
        return self._flac_path

    @flacPath.setter
    def flacPath(self, value: str) -> None:
        if self._flac_path != value:
            self._flac_path = value
            self.flacPathChanged.emit()
            trimmed = value.strip()
            self.audioTrackName = Path(trimmed).stem if trimmed else ""

    @Property(str, notify=audioTrackNameChanged)
    def audioTrackName(self) -> str:
        return self._audio_track_name

    @audioTrackName.setter
    def audioTrackName(self, value: str) -> None:
        if self._audio_track_name != value:
            self._audio_track_name = value
            self.audioTrackNameChanged.emit()

    @Property(str, notify=sketchMidiPathChanged)
    def sketchMidiPath(self) -> str:
        return self._sketch_midi_path

    @sketchMidiPath.setter
    def sketchMidiPath(self, value: str) -> None:
        if self._sketch_midi_path != value:
            self._sketch_midi_path = value
            self.sketchMidiPathChanged.emit()
            self._inspect_midi(value, role="sketch")

    @Property(str, notify=arrangeMidiPathChanged)
    def arrangeMidiPath(self) -> str:
        return self._arrange_midi_path

    @arrangeMidiPath.setter
    def arrangeMidiPath(self, value: str) -> None:
        if self._arrange_midi_path != value:
            self._arrange_midi_path = value
            self.arrangeMidiPathChanged.emit()
            self._inspect_midi(value, role="arrange")

    @Property(str, notify=sketchTracksChanged)
    def sketchTracksText(self) -> str:
        return self._sketch_tracks_text

    @Property("QVariantList", notify=sketchTracksChanged)
    def sketchTrackItems(self) -> list[dict[str, Any]]:
        return self._sketch_track_items

    @Property(str, notify=arrangeTracksChanged)
    def arrangeTracksText(self) -> str:
        return self._arrange_tracks_text

    @Property("QVariantList", notify=arrangeTracksChanged)
    def arrangeTrackItems(self) -> list[dict[str, Any]]:
        return self._arrange_track_items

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
            self.selectedInstrumentIndexChanged.emit()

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

    def _inspect_midi(self, path_str: str, *, role: str) -> None:
        """選択された MIDI からトラック一覧を読み取る。"""
        trimmed = path_str.strip()
        track_items: list[dict[str, Any]] = []
        if not trimmed:
            tracks_text = "未選択"
        else:
            try:
                info = inspect_midi_file(trimmed)
                tracks_text = info.tracks_summary
                track_items = [
                    {
                        "originalName": t.name,
                        "noteCount": t.note_count,
                        "editedName": t.name,
                    }
                    for t in info.tracks
                ]
            except Exception as exc:
                tracks_text = f"読取エラー: {exc}"

        if role == "sketch":
            self._sketch_tracks_text = tracks_text
            self._sketch_track_items = track_items
            self.sketchTracksChanged.emit()
        else:
            self._arrange_tracks_text = tracks_text
            self._arrange_track_items = track_items
            self.arrangeTracksChanged.emit()

    @Slot(int, str)
    def setSketchTrackName(self, index: int, new_name: str) -> None:
        """スケッチ MIDI 側トラックの反映後名称を更新する。"""
        if 0 <= index < len(self._sketch_track_items):
            self._sketch_track_items[index]["editedName"] = new_name

    @Slot(int, str)
    def setArrangeTrackName(self, index: int, new_name: str) -> None:
        """アレンジ MIDI 側トラックの反映後名称を更新する。"""
        if 0 <= index < len(self._arrange_track_items):
            self._arrange_track_items[index]["editedName"] = new_name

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

    @Slot()
    def clearLog(self) -> None:
        """ログ表示をクリアする。"""
        self._log_text = ""
        self.logTextChanged.emit()

    @Slot()
    def applyToSoundCraft(self) -> None:
        """入力された素材・トラック名・音源・テンポを SoundCraft へ反映する。"""
        if self._busy:
            return

        if not self._flac_path.strip():
            self._append_log("エラー: FLAC ファイルパスを指定してください。")
            return
        if not self._sketch_midi_path.strip() or not self._arrange_midi_path.strip():
            self._append_log("エラー: スケッチ MIDI とアレンジ MIDI の両方を指定してください。")
            return

        self._busy = True
        self.busyChanged.emit()

        port = self._port
        flac = self._flac_path.strip()
        audio_name = self._audio_track_name.strip() or None
        sketch = self._sketch_midi_path.strip()
        arrange = self._arrange_midi_path.strip()
        sketch_names = [str(item["editedName"]) for item in self._sketch_track_items]
        arrange_names = [str(item["editedName"]) for item in self._arrange_track_items]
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
                client = SoundCraftClient(port=port)
                try:
                    import_project_assets(
                        client,
                        flac,
                        sketch,
                        arrange,
                        instrument_plugin_id=plugin_id,
                        instrument_preset_path=preset_path,
                        audio_track_name=audio_name,
                        sketch_track_names=sketch_names,
                        arrange_track_names=arrange_names,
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
                    import_project_assets(
                        client,
                        flac,
                        sketch,
                        arrange,
                        instrument_plugin_id=plugin_id,
                        instrument_preset_path=preset_path,
                        audio_track_name=audio_name,
                        sketch_track_names=sketch_names,
                        arrange_track_names=arrange_names,
                        audio_volume_db=audio_vol,
                        midi_volume_db=midi_vol,
                        log_cb=self._append_log,
                    )
            except (FileNotFoundError, SoundCraftError, OSError) as exc:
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
    )
    sync_bridge = TrackSyncBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
    )
    split_bridge = HandSplitBridge(
        log_callback=bridge._append_log,
        get_port_callback=lambda: bridge.port,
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
        },
        app_name="SoundCraft Project Importer",
    )


if __name__ == "__main__":
    raise SystemExit(main())
