"""MusicXML / 楽譜エクスポート画面用の QObject ブリッジ。"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR, WORK_DIR
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.project_importer.musicxml_exporter import (
    MusicXmlExportResult,
    export_session_to_musicxml,
)

_QUANTIZE_DIVS = [12, 24, 6]
_QUANTIZE_LABELS = [
    "16分音符 (標準・推奨)",
    "8分音符 (シンプル譜面)",
    "32分音符 (細密)",
]
_CHORD_SOURCE_KEYS = ["autosave", "session", "json"]
_CHORD_SOURCE_LABELS = [
    "コード自動保存 (cache/chord_autosave.json)",
    "SoundCraft セッションマーカー",
    "指定コード解析 JSON (cache/chords_*.json 等)",
]


class MusicXmlExportBridge(QObject):
    """MusicXML 楽譜エクスポートタブの状態管理とバックグラウンド処理を行うブリッジ。"""

    tracksChanged = Signal()
    paramsChanged = Signal()
    busyChanged = Signal()
    summaryChanged = Signal()

    _tracksLoaded = Signal(list)
    _exportDone = Signal(object, str)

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

        saved = get_ui_section("musicxml_export")
        self._restoring = True

        self._midi_tracks: list[dict[str, Any]] = []
        self._rh_labels: list[str] = ["(MIDI トラック未取得)"]
        self._lh_labels: list[str] = ["自動 RH/LH 分離 (hand_splitter)"]
        self._selected_rh_index = 0
        self._selected_lh_index = 0
        self._restored_rh_id: int | None = (
            int(saved["selected_rh_track_id"])
            if saved.get("selected_rh_track_id") is not None
            else None
        )
        self._restored_lh_id: int | None = (
            int(saved["selected_lh_track_id"])
            if saved.get("selected_lh_track_id") is not None
            else None
        )

        self._chord_source_index = max(0, min(2, int(saved.get("chord_source_index", 0))))
        self._chord_json_path = str(saved.get("chord_json_path", "")).strip()
        if not self._chord_json_path:
            default_auto = CACHE_DIR / "chord_autosave.json"
            if default_auto.is_file():
                self._chord_json_path = str(default_auto)

        self._title = str(saved.get("title", "Piano Score"))
        self._composer = str(saved.get("composer", "SoundCraft"))
        self._quantize_index = max(0, min(2, int(saved.get("quantize_index", 0))))
        self._allow_triplets = bool(saved.get("allow_triplets", True))
        self._split_pitch = max(24, min(84, int(saved.get("split_pitch", 60))))
        default_out = str((WORK_DIR / "piano_score.musicxml").resolve())
        self._output_path = str(saved.get("output_path", default_out)).strip() or default_out

        self._busy = False
        self._summary_text = "出力対象トラックを選択して「MusicXML 書き出し」を実行してください。"

        self._restoring = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._exportDone.connect(self._on_export_done)
        self.paramsChanged.connect(self._save_state)

    def _log_ui(self, control: str, detail: str = "") -> None:
        if callable(self._log_ui_cb):
            self._log_ui_cb("MusicXmlExport", control, detail)

    def _save_state(self) -> None:
        if getattr(self, "_restoring", False):
            return
        rh_id = (
            int(self._midi_tracks[self._selected_rh_index]["id"])
            if 0 <= self._selected_rh_index < len(self._midi_tracks)
            else self._restored_rh_id
        )
        lh_id: int | None = None
        if self._selected_lh_index > 0:
            lh_idx = self._selected_lh_index - 1
            if 0 <= lh_idx < len(self._midi_tracks):
                lh_id = int(self._midi_tracks[lh_idx]["id"])
        elif self._restored_lh_id is not None and not self._midi_tracks:
            lh_id = self._restored_lh_id

        update_ui_section(
            "musicxml_export",
            {
                "selected_rh_track_id": rh_id,
                "selected_lh_track_id": lh_id,
                "chord_source_index": self._chord_source_index,
                "chord_json_path": self._chord_json_path,
                "title": self._title,
                "composer": self._composer,
                "quantize_index": self._quantize_index,
                "allow_triplets": self._allow_triplets,
                "split_pitch": self._split_pitch,
                "output_path": self._output_path,
            },
        )

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(str, notify=summaryChanged)
    def summaryText(self) -> str:
        return self._summary_text

    @Property(list, notify=tracksChanged)
    def rhTrackLabels(self) -> list[str]:
        return self._rh_labels

    @Property(list, notify=tracksChanged)
    def lhTrackLabels(self) -> list[str]:
        return self._lh_labels

    @Property(int, notify=paramsChanged)
    def selectedRhIndex(self) -> int:
        return self._selected_rh_index

    @selectedRhIndex.setter
    def selectedRhIndex(self, value: int) -> None:
        idx = int(value)
        if 0 <= idx < len(self._rh_labels) and self._selected_rh_index != idx:
            self._selected_rh_index = idx
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def selectedLhIndex(self) -> int:
        return self._selected_lh_index

    @selectedLhIndex.setter
    def selectedLhIndex(self, value: int) -> None:
        idx = int(value)
        if 0 <= idx < len(self._lh_labels) and self._selected_lh_index != idx:
            self._selected_lh_index = idx
            self.paramsChanged.emit()

    @Property(list, constant=True)
    def chordSourceLabels(self) -> list[str]:
        return _CHORD_SOURCE_LABELS

    @Property(int, notify=paramsChanged)
    def chordSourceIndex(self) -> int:
        return self._chord_source_index

    @chordSourceIndex.setter
    def chordSourceIndex(self, value: int) -> None:
        idx = max(0, min(2, int(value)))
        if self._chord_source_index != idx:
            self._chord_source_index = idx
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def chordJsonPath(self) -> str:
        return self._chord_json_path

    @chordJsonPath.setter
    def chordJsonPath(self, value: str) -> None:
        cleaned = str(value).strip()
        if self._chord_json_path != cleaned:
            self._chord_json_path = cleaned
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        text = str(value)
        if self._title != text:
            self._title = text
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def composer(self) -> str:
        return self._composer

    @composer.setter
    def composer(self, value: str) -> None:
        text = str(value)
        if self._composer != text:
            self._composer = text
            self.paramsChanged.emit()

    @Property(list, constant=True)
    def quantizeLabels(self) -> list[str]:
        return _QUANTIZE_LABELS

    @Property(int, notify=paramsChanged)
    def quantizeIndex(self) -> int:
        return self._quantize_index

    @quantizeIndex.setter
    def quantizeIndex(self, value: int) -> None:
        idx = max(0, min(2, int(value)))
        if self._quantize_index != idx:
            self._quantize_index = idx
            self.paramsChanged.emit()

    @Property(bool, notify=paramsChanged)
    def allowTriplets(self) -> bool:
        return self._allow_triplets

    @allowTriplets.setter
    def allowTriplets(self, value: bool) -> None:
        b = bool(value)
        if self._allow_triplets != b:
            self._allow_triplets = b
            self.paramsChanged.emit()

    @Property(int, notify=paramsChanged)
    def splitPitch(self) -> int:
        return self._split_pitch

    @splitPitch.setter
    def splitPitch(self, value: int) -> None:
        p = max(24, min(84, int(value)))
        if self._split_pitch != p:
            self._split_pitch = p
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def outputPath(self) -> str:
        return self._output_path

    @outputPath.setter
    def outputPath(self, value: str) -> None:
        cleaned = str(value).strip()
        if self._output_path != cleaned:
            self._output_path = cleaned
            self.paramsChanged.emit()

    @Property(QUrl, constant=True)
    def workDirUrl(self) -> QUrl:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(WORK_DIR.resolve()))

    @Property(QUrl, constant=True)
    def cacheDirUrl(self) -> QUrl:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(CACHE_DIR.resolve()))

    @Slot(str)
    def setChordJsonFromUrl(self, url_str: str) -> None:
        local = QUrl(url_str).toLocalFile() or url_str
        self.chordJsonPath = local

    @Slot(str)
    def setOutputPathFromUrl(self, url_str: str) -> None:
        local = QUrl(url_str).toLocalFile() or url_str
        if local and not local.lower().endswith((".musicxml", ".xml")):
            local = f"{local}.musicxml"
        self.outputPath = local

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft から MIDI トラック一覧を取得する。"""
        if self._busy:
            return
        self._log_ui("refreshTracks")
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                session = client.session_inspect()
                tracks = session.get("tracks", [])
                midi_tracks: list[dict[str, Any]] = []
                if isinstance(tracks, list):
                    for t in tracks:
                        if not isinstance(t, dict):
                            continue
                        kind = str(t.get("kind", "")).lower()
                        if kind in {"instrument", "midi", "track"} or t.get("has_midi"):
                            midi_tracks.append(
                                {"id": int(t["id"]), "name": str(t.get("name", f"Track {t['id']}"))}
                            )
                self._tracksLoaded.emit(midi_tracks)
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"MusicXML エクスポート用トラック取得エラー: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    @Slot(list)
    def _on_tracks_loaded(self, midi_tracks: list[dict[str, Any]]) -> None:
        self._midi_tracks = midi_tracks
        if midi_tracks:
            labels = [f"{t['name']} (id:{t['id']})" for t in midi_tracks]
            self._rh_labels = labels
            self._lh_labels = ["自動 RH/LH 分離 (hand_splitter)", *labels]
            if self._restored_rh_id is not None:
                self._selected_rh_index = next(
                    (i for i, t in enumerate(midi_tracks) if int(t["id"]) == self._restored_rh_id),
                    0,
                )
            else:
                self._selected_rh_index = 0
            if self._restored_lh_id is not None:
                found = next(
                    (
                        i + 1
                        for i, t in enumerate(midi_tracks)
                        if int(t["id"]) == self._restored_lh_id
                    ),
                    0,
                )
                self._selected_lh_index = found
            else:
                self._selected_lh_index = 0
        else:
            self._rh_labels = ["(MIDI トラックなし)"]
            self._lh_labels = ["自動 RH/LH 分離 (hand_splitter)"]
            self._selected_rh_index = 0
            self._selected_lh_index = 0
        self.tracksChanged.emit()
        self.paramsChanged.emit()

    @Slot()
    def exportMusicXml(self) -> None:
        """選択トラックと設定を用いて MusicXML ファイルを書き出す。"""
        if self._busy:
            return
        if not (0 <= self._selected_rh_index < len(self._midi_tracks)):
            self._log_cb(
                "エラー: 書き出し対象の右手（または単一）MIDI トラックを選択してください。"
            )
            return
        rh_id = int(self._midi_tracks[self._selected_rh_index]["id"])
        lh_id: int | None = None
        if self._selected_lh_index > 0:
            lh_idx = self._selected_lh_index - 1
            if 0 <= lh_idx < len(self._midi_tracks):
                lh_id = int(self._midi_tracks[lh_idx]["id"])

        chord_source = _CHORD_SOURCE_KEYS[self._chord_source_index]
        chord_json = (
            str(CACHE_DIR / "chord_autosave.json")
            if chord_source == "autosave"
            else self._chord_json_path
        )
        grid_div = _QUANTIZE_DIVS[self._quantize_index]
        out_path = self._output_path or str((WORK_DIR / "piano_score.musicxml").resolve())
        port = int(self._get_port())

        self._log_ui("exportMusicXml", f"rh={rh_id} lh={lh_id} out={out_path}")
        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                res = export_session_to_musicxml(
                    port=port,
                    rh_track_id=rh_id,
                    lh_track_id=lh_id,
                    output_path=out_path,
                    title=self._title,
                    composer=self._composer,
                    chord_source=chord_source,
                    chord_json_path=chord_json,
                    min_grid_div=grid_div,
                    allow_triplets=self._allow_triplets,
                    split_pitch=self._split_pitch,
                )
                self._exportDone.emit(res, "")
            except SoundCraftError as exc:
                self._exportDone.emit(
                    None,
                    "SoundCraft と通信できませんでした。SoundCraft 本体が起動中か・"
                    "ポート番号が一致しているか確認し、「トラック更新」を押してから"
                    f"再試行してください。（詳細: {exc}）",
                )
            except (ValueError, FileNotFoundError, PermissionError, OSError) as exc:
                self._exportDone.emit(
                    None,
                    f"{exc}（出力先フォルダの書き込み権限や選択内容をご確認ください）",
                )
            except Exception as exc:
                self._exportDone.emit(
                    None,
                    "予期しないエラーで MusicXML を書き出せませんでした。"
                    "「トラック更新」と出力先・コード設定を確認して再試行してください。"
                    f"（詳細: {exc}）",
                )

        threading.Thread(target=worker, daemon=True).start()

    @Slot(object, str)
    def _on_export_done(self, res: MusicXmlExportResult | None, err: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        if err or res is None:
            self._summary_text = f"書き出しできませんでした:\n{err}"
            self.summaryChanged.emit()
            self._log_cb(f"MusicXML 書き出しエラー: {err}")
            return
        preview = "\n".join(res.preview_lines) if res.preview_lines else "(小節データなし)"
        expr_labels = {
            "grace": "装飾音符",
            "arpeggio": "アルペジオ",
            "trill": "トリル",
            "tremolo": "トレモロ",
            "glissando": "グリッサンド",
        }
        expr_summary = (
            " | ".join(f"{expr_labels.get(k, k)}:{v}" for k, v in res.expression_counts.items())
            if res.expression_counts
            else "なし"
        )
        self._summary_text = (
            f"出力先: {res.output_path}\n"
            f"小節数: {res.measure_count} | RH: {res.note_count_rh} 音 | "
            f"LH: {res.note_count_lh} 音 | "
            f"コード: {res.chord_count} | ペダル(CC#64): {res.pedal_count} | "
            f"テンポ: {res.tempo_count} | 調号: {res.key_count}\n"
            f"奏法変換: {expr_summary}\n"
            "--- 先頭小節プレビュー ---\n"
            f"{preview}"
        )
        self.summaryChanged.emit()
        self._log_cb(
            f"MusicXML を書き出しました: {res.output_path} "
            f"({res.measure_count} 小節, RH={res.note_count_rh}, LH={res.note_count_lh})"
        )
