"""プロジェクト素材インポート GUI の QObject ブリッジとエントリーポイント。"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.qml_host import run_qml_app
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.project_importer.logic import (
    import_project_assets,
    inspect_midi_file,
)


class ProjectImporterBridge(QObject):
    """QML 画面と Python 側のインポート・テンポ解析ロジックを仲介するブリッジ。"""

    portChanged = Signal()
    flacPathChanged = Signal()
    sketchMidiPathChanged = Signal()
    arrangeMidiPathChanged = Signal()
    sketchTempoChanged = Signal()
    arrangeTempoChanged = Signal()
    targetBpmTextChanged = Signal()
    busyChanged = Signal()
    logTextChanged = Signal()

    _logAppended = Signal(str)
    _taskFinished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._port = 7801
        self._flac_path = ""
        self._sketch_midi_path = ""
        self._arrange_midi_path = ""
        self._sketch_tempo_text = "未選択"
        self._arrange_tempo_text = "未選択"
        self._sketch_tracks_text = "未選択"
        self._arrange_tracks_text = "未選択"
        self._sketch_tempo_bpm = 0.0
        self._arrange_tempo_bpm = 0.0
        self._target_bpm_text = "120.00"
        self._tempo_initialized_from_midi = False
        self._busy = False
        self._log_text = ""

        self._logAppended.connect(self._on_log_appended)
        self._taskFinished.connect(self._on_task_finished)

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

    @Property(str, notify=sketchMidiPathChanged)
    def sketchMidiPath(self) -> str:
        return self._sketch_midi_path

    @sketchMidiPath.setter
    def sketchMidiPath(self, value: str) -> None:
        if self._sketch_midi_path != value:
            self._sketch_midi_path = value
            self.sketchMidiPathChanged.emit()
            self._inspect_midi_tempo(value, role="sketch")

    @Property(str, notify=arrangeMidiPathChanged)
    def arrangeMidiPath(self) -> str:
        return self._arrange_midi_path

    @arrangeMidiPath.setter
    def arrangeMidiPath(self, value: str) -> None:
        if self._arrange_midi_path != value:
            self._arrange_midi_path = value
            self.arrangeMidiPathChanged.emit()
            self._inspect_midi_tempo(value, role="arrange")

    @Property(str, notify=sketchTempoChanged)
    def sketchTempoText(self) -> str:
        return self._sketch_tempo_text

    @Property(str, notify=sketchTempoChanged)
    def sketchTracksText(self) -> str:
        return self._sketch_tracks_text

    @Property(float, notify=sketchTempoChanged)
    def sketchTempoBpm(self) -> float:
        return self._sketch_tempo_bpm

    @Property(str, notify=arrangeTempoChanged)
    def arrangeTempoText(self) -> str:
        return self._arrange_tempo_text

    @Property(str, notify=arrangeTempoChanged)
    def arrangeTracksText(self) -> str:
        return self._arrange_tracks_text

    @Property(float, notify=arrangeTempoChanged)
    def arrangeTempoBpm(self) -> float:
        return self._arrange_tempo_bpm

    @Property(str, notify=targetBpmTextChanged)
    def targetBpmText(self) -> str:
        return self._target_bpm_text

    @targetBpmText.setter
    def targetBpmText(self, value: str) -> None:
        if self._target_bpm_text != value:
            self._target_bpm_text = value
            self.targetBpmTextChanged.emit()

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(str, notify=logTextChanged)
    def logText(self) -> str:
        return self._log_text

    def _inspect_midi_tempo(self, path_str: str, *, role: str) -> None:
        """選択された MIDI からテンポとトラック一覧を読み取り、必要なら初期テンポとして採用する。"""
        trimmed = path_str.strip()
        if not trimmed:
            tempo_text, tracks_text, bpm = "未選択", "未選択", 0.0
        else:
            try:
                info = inspect_midi_file(trimmed)
                tempo_text = info.tempo_summary
                tracks_text = info.tracks_summary
                bpm = info.initial_bpm or 0.0
            except Exception as exc:
                tempo_text = f"読取エラー: {exc}"
                tracks_text = "読取エラー"
                bpm = 0.0

        if role == "sketch":
            self._sketch_tempo_text = tempo_text
            self._sketch_tracks_text = tracks_text
            self._sketch_tempo_bpm = bpm
            self.sketchTempoChanged.emit()
        else:
            self._arrange_tempo_text = tempo_text
            self._arrange_tracks_text = tracks_text
            self._arrange_tempo_bpm = bpm
            self.arrangeTempoChanged.emit()

        # 最初に有効なテンポを持つ MIDI を選択したタイミングで初期値に設定する
        if bpm > 0 and not self._tempo_initialized_from_midi:
            self._tempo_initialized_from_midi = True
            self.targetBpmText = f"{bpm:.2f}"
            role_label = "スケッチ MIDI" if role == "sketch" else "アレンジ MIDI"
            self._append_log(f"初期テンポとして {role_label} の値 ({bpm:.2f} BPM) を設定しました。")

    @Slot()
    def useSketchTempo(self) -> None:
        """スケッチ MIDI のテンポを反映用テンポへコピーする。"""
        if self._sketch_tempo_bpm > 0:
            self._tempo_initialized_from_midi = True
            self.targetBpmText = f"{self._sketch_tempo_bpm:.2f}"

    @Slot()
    def useArrangeTempo(self) -> None:
        """アレンジ MIDI のテンポを反映用テンポへコピーする。"""
        if self._arrange_tempo_bpm > 0:
            self._tempo_initialized_from_midi = True
            self.targetBpmText = f"{self._arrange_tempo_bpm:.2f}"

    @Slot()
    def clearLog(self) -> None:
        """ログ表示をクリアする。"""
        self._log_text = ""
        self.logTextChanged.emit()

    @Slot()
    def applyToSoundCraft(self) -> None:
        """入力された素材とテンポをバックグラウンドで SoundCraft へ反映する。"""
        if self._busy:
            return

        if not self._flac_path.strip():
            self._append_log("エラー: FLAC ファイルパスを指定してください。")
            return
        if not self._sketch_midi_path.strip() or not self._arrange_midi_path.strip():
            self._append_log("エラー: スケッチ MIDI とアレンジ MIDI の両方を指定してください。")
            return

        target_bpm: float | None = None
        bpm_raw = self._target_bpm_text.strip()
        if bpm_raw:
            try:
                target_bpm = float(bpm_raw)
                if target_bpm <= 0:
                    raise ValueError("0 より大きい数値を指定してください")
            except ValueError as exc:
                self._append_log(f"エラー: 反映テンポの値が不正です ({exc})。")
                return

        self._busy = True
        self.busyChanged.emit()

        port = self._port
        flac = self._flac_path.strip()
        sketch = self._sketch_midi_path.strip()
        arrange = self._arrange_midi_path.strip()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                import_project_assets(
                    client,
                    flac,
                    sketch,
                    arrange,
                    target_bpm=target_bpm,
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
    qml_path = Path(__file__).resolve().parent / "Main.qml"
    return run_qml_app(
        qml_path,
        context_objects={"bridge": bridge},
        app_name="SoundCraft Project Importer",
    )


if __name__ == "__main__":
    raise SystemExit(main())
