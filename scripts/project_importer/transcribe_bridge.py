"""オーディオを PianoTranscription で MIDI 変換し SoundCraft へ反映するブリッジ。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.project_importer.logic import assign_unique_track_colors
from scripts.project_importer.piano_transcriber import (
    load_midi_notes_for_hand_split,
    transcribe_piano_audio_to_midi,
)
from scripts.project_importer.track_sync import _bounce_single_track


class AudioToMidiBridge(QObject):
    """オーディオ → MIDI 採譜変換＆SoundCraft 反映用ブリッジ。"""

    tracksChanged = Signal()
    paramsChanged = Signal()
    reportChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _done = Signal(str)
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

        saved = get_ui_section("audio_to_midi")
        self._audio_tracks: list[dict[str, Any]] = []
        self._audio_labels: list[str] = ["(オーディオトラック未取得)"]
        self._selected_audio_index = 0
        self._local_audio_path = str(saved.get("local_audio_path", ""))
        self._output_track_name = str(saved.get("output_track_name", ""))
        self._align_to_beat_grid = bool(saved.get("align_to_beat_grid", False))
        self._device_index = int(saved.get("device_index", 0))  # 0: auto, 1: cpu, 2: mps
        self._report_text = (
            "オーディオトラック（またはローカル音声ファイル）を選択し、"
            "「MIDI 変換して SoundCraft に反映」を実行してください。\n"
            "※ 既定では PianoTranscription の出力に手を加えずそのまま反映します。"
        )
        self._busy = False

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._done.connect(self._on_done)
        self._taskFinished.connect(self._on_task_finished)

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("音声→MIDI変換", control, detail)

    def _save_state(self) -> None:
        update_ui_section(
            "audio_to_midi",
            {
                "local_audio_path": self._local_audio_path,
                "output_track_name": self._output_track_name,
                "align_to_beat_grid": self._align_to_beat_grid,
                "device_index": self._device_index,
            },
        )

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()

    @Slot(str)
    def _on_done(self, report: str) -> None:
        self._report_text = report
        self.reportChanged.emit()

    @Slot(list)
    def _on_tracks_loaded(self, tracks: list[dict[str, Any]]) -> None:
        prev_tid: int | None = None
        if 0 <= self._selected_audio_index < len(self._audio_tracks):
            prev_tid = int(self._audio_tracks[self._selected_audio_index]["id"])
        self._audio_tracks = tracks
        if tracks:
            self._audio_labels = [f"{t['name']} (id:{t['id']})" for t in tracks]
            self._selected_audio_index = (
                next((i for i, t in enumerate(tracks) if int(t["id"]) == prev_tid), 0)
                if prev_tid is not None
                else 0
            )
        else:
            self._audio_labels = ["(オーディオトラックなし)"]
            self._selected_audio_index = 0
        self.tracksChanged.emit()
        self.paramsChanged.emit()
        self._log_cb(
            f"音声→MIDI変換タブ用オーディオトラック一覧を取得しました（{len(tracks)} 件）。"
        )

    @Property("QStringList", notify=tracksChanged)
    def audioTrackLabels(self) -> list[str]:
        return self._audio_labels

    @Property(int, notify=paramsChanged)
    def selectedAudioTrackIndex(self) -> int:
        return self._selected_audio_index

    @selectedAudioTrackIndex.setter
    def selectedAudioTrackIndex(self, value: int) -> None:
        if self._selected_audio_index != value:
            self._selected_audio_index = value
            self.paramsChanged.emit()

    @Property(str, notify=paramsChanged)
    def localAudioPath(self) -> str:
        return self._local_audio_path

    @localAudioPath.setter
    def localAudioPath(self, value: str) -> None:
        clean = value.strip()
        if self._local_audio_path != clean:
            self._local_audio_path = clean
            self.paramsChanged.emit()
            self._save_state()

    @Property(str, notify=paramsChanged)
    def outputTrackName(self) -> str:
        return self._output_track_name

    @outputTrackName.setter
    def outputTrackName(self, value: str) -> None:
        if self._output_track_name != value:
            self._output_track_name = value
            self.paramsChanged.emit()
            self._save_state()

    @Property(bool, notify=paramsChanged)
    def alignToBeatGrid(self) -> bool:
        return self._align_to_beat_grid

    @alignToBeatGrid.setter
    def alignToBeatGrid(self, value: bool) -> None:
        v = bool(value)
        if self._align_to_beat_grid != v:
            self._align_to_beat_grid = v
            self._log_ui("alignToBeatGrid", f"enabled={v}")
            self.paramsChanged.emit()
            self._save_state()

    @Property("QStringList", constant=True)
    def deviceLabels(self) -> list[str]:
        return ["自動 (推奨)", "CPU 固定", "MPS (Apple Silicon)"]

    @Property(int, notify=paramsChanged)
    def deviceIndex(self) -> int:
        return self._device_index

    @deviceIndex.setter
    def deviceIndex(self, value: int) -> None:
        if value in {0, 1, 2} and self._device_index != value:
            self._device_index = value
            self.paramsChanged.emit()
            self._save_state()

    @Property(str, notify=reportChanged)
    def reportText(self) -> str:
        return self._report_text

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Slot(str)
    def setLocalAudioUrl(self, url_or_path: str) -> None:
        raw = str(url_or_path).strip()
        local = QUrl(raw).toLocalFile() if raw.startswith("file:") else raw
        self.localAudioPath = local

    @Slot()
    def refreshTracks(self) -> None:
        """SoundCraft のオーディオトラック一覧を取得する。"""
        if self._busy:
            return
        self._log_ui("refreshTracks")
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    client.launch()
                session = client.session_inspect("summary")
                tracks = [
                    {
                        "id": int(t["id"]),
                        "name": str(t.get("name", f"Audio {t['id']}")),
                    }
                    for t in session.get("tracks", [])
                    if "id" in t and t.get("kind") == "audio"
                ]
                self._tracksLoaded.emit(tracks)
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"オーディオトラック一覧の取得に失敗しました: {exc}")
                self._tracksLoaded.emit([])

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def transcribeAndImport(self) -> None:
        """音声を PianoTranscription で MIDI 変換し、SoundCraft へ新規トラックとして反映する。"""
        if self._busy:
            return
        local_p = self._local_audio_path.strip()
        sel_tr = (
            self._audio_tracks[self._selected_audio_index]
            if 0 <= self._selected_audio_index < len(self._audio_tracks)
            else None
        )
        if not local_p and sel_tr is None:
            self._log_cb(
                "エラー: 変換対象のオーディオトラックまたは音声ファイルを選択してください。"
            )
            return

        self._log_ui(
            "transcribeAndImport",
            f"align={self._align_to_beat_grid},local={bool(local_p)}",
        )
        port = int(self._get_port())
        align = self._align_to_beat_grid
        out_name = self._output_track_name.strip()
        dev_str = ["auto", "cpu", "mps"][self._device_index]

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                client.ensure_connected()
                session = client.session_inspect("full")

                src_path: Path | None = None
                base_name = "transcribed"
                if local_p and Path(local_p).expanduser().is_file():
                    src_path = Path(local_p).expanduser().resolve()
                    base_name = src_path.stem
                elif sel_tr is not None:
                    tid = int(sel_tr["id"])
                    base_name = str(sel_tr.get("name", f"Audio_{tid}"))
                    tracks = {int(t["id"]): t for t in session.get("tracks", []) if "id" in t}
                    sources = {int(s["id"]): s for s in session.get("sources", []) if "id" in s}
                    tr = tracks.get(tid)
                    if tr:
                        clips = tr.get("clips", [])
                        if clips and clips[0].get("source") is not None:
                            sid = int(clips[0]["source"])
                            if sid in sources:
                                cand = Path(str(sources[sid]["path"]))
                                if cand.is_file():
                                    src_path = cand
                    if src_path is None:
                        src_path = _bounce_single_track(
                            client,
                            tid,
                            CACHE_DIR / f"amt_src_{tid}.wav",
                            session,
                            log_cb=self._log_cb,
                        )

                if src_path is None or not src_path.is_file():
                    raise FileNotFoundError("変換元の音声ファイルを特定できませんでした。")

                beat_times: list[float] | None = None
                if align:
                    sample_rate = max(1, int(session.get("sample_rate", 48000)))
                    raw_tempo = session.get("tempo", [])
                    bpm = (
                        float(raw_tempo[0].get("bpm", 120.0))
                        if raw_tempo and isinstance(raw_tempo[0], dict)
                        else 120.0
                    )
                    import librosa

                    dur_s = float(librosa.get_duration(path=str(src_path)))
                    step = 60.0 / max(20.0, bpm)
                    beat_times = [round(i * step, 5) for i in range(int(dur_s / step) + 4)]
                    if sample_rate <= 0:
                        beat_times = None

                out_mid = CACHE_DIR / f"amt_{base_name}.mid"
                saved_mid = transcribe_piano_audio_to_midi(
                    src_path,
                    out_mid,
                    beat_times=beat_times,
                    device=dev_str,
                    log_cb=self._log_cb,
                )

                notes = load_midi_notes_for_hand_split(saved_mid)
                before_ids = {int(t["id"]) for t in session.get("tracks", []) if "id" in t}
                client.execute("file.import_midi", {"path": str(saved_mid), "at": 0})
                after_session = client.session_inspect("summary")
                new_tracks = [
                    t
                    for t in after_session.get("tracks", [])
                    if "id" in t and int(t["id"]) not in before_ids
                ]

                final_name = out_name or f"{base_name} (AMT)"
                existing_names = {
                    str(t.get("name", "")) for t in after_session.get("tracks", []) if "id" in t
                }
                if final_name in existing_names:
                    suffix_num = 2
                    while f"{final_name} ({suffix_num})" in existing_names:
                        suffix_num += 1
                    final_name = f"{final_name} ({suffix_num})"

                created_ids: list[int] = []
                for nt in new_tracks:
                    ntid = int(nt["id"])
                    created_ids.append(ntid)
                    client.execute("track.rename", {"track": ntid, "name": final_name})
                if created_ids:
                    assign_unique_track_colors(client, created_ids, log_cb=self._log_cb)

                msg = (
                    f"採譜・反映完了!\n"
                    f"元音声: {src_path.name}\n"
                    f"生成 MIDI: {saved_mid}\n"
                    f"検出ノート数: {len(notes)} notes\n"
                    f"拍グリッド整列: {'ON' if align else 'OFF (PianoTranscription 生出力)'}\n"
                    f"作成トラック: {final_name} (ids={created_ids})\n\n"
                    f"次の推奨手順:\n"
                    f"1. SoundCraft 上で試聴して採譜結果を確認\n"
                    f"2. 必要に応じて「トラック同期」「左右手分離」「MIDI クオンタイズ」で調整\n"
                    f"3. 「パターン収録」タブでデータセットへ登録"
                )
                self._done.emit(msg)
                self._log_cb(
                    f"音声→MIDI 変換・反映完了: {final_name} "
                    f"({len(notes)} notes, ids={created_ids})"
                )
            except Exception as exc:
                self._log_cb(f"音声→MIDI 変換エラー: {exc}")
                self._done.emit(f"エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()
