"""アレンジパターン＆ベロシティ抑揚データセット収録・管理 UI 用ブリッジ。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from scripts.common.midi_utils import CACHE_DIR, WORK_DIR, render_midi_file_to_wav
from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.common.state_store import get_ui_section, update_ui_section
from scripts.project_importer.audio_preview import AudioClickPreviewPlayer
from scripts.project_importer.pattern_dataset import (
    PatternDatasetStore,
    record_session_to_datasets,
    validate_recording_prerequisites,
)


class DatasetBridge(QObject):
    """データセット収録（事前準備検証・全小節追記・登録曲管理）用ブリッジ。"""

    tracksChanged = Signal()
    selectionChanged = Signal()
    prereqChanged = Signal()
    statsChanged = Signal()
    patternsChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _sessionLoaded = Signal(object)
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

        self._store = PatternDatasetStore()
        self._session: dict[str, Any] = {}
        self._audio_tracks: list[dict[str, Any]] = []
        self._midi_tracks: list[dict[str, Any]] = []
        self._audio_labels: list[str] = ["(オーディオトラック未取得)"]
        self._rh_labels: list[str] = ["(RH トラック未取得)"]
        self._lh_labels: list[str] = ["(LH トラック未取得)"]
        self._midi_track_items: list[dict[str, Any]] = []
        self._melody_labels: list[str] = ["(除外なし)"]

        saved = get_ui_section("dataset")
        self._sel_audio = 0
        self._sel_rh = 0
        self._sel_lh = 0
        self._sel_melody = 0
        self._mask_top_melody = bool(saved.get("mask_top_melody", True))
        self._use_piano_audio_input = False
        self._sel_piano_audio = 0
        self._piano_audio_path = str(saved.get("piano_audio_path", ""))
        self._import_transcribed_to_sc = bool(saved.get("import_transcribed_to_sc", False))
        self._chord_json_path = str(saved.get("chord_json_path", ""))
        self._song_title = str(saved.get("song_title", ""))

        self._prereq_items: list[dict[str, Any]] = []
        self._prereq_ok = False
        self._registered_songs: list[dict[str, Any]] = []
        self._selected_song_id: str = ""
        self._selected_song_patterns: list[dict[str, Any]] = []
        self._stats_text = "登録済みデータはまだありません。"
        self._busy = False

        self._preview_player = AudioClickPreviewPlayer(parent=self)
        self._playing_clip_key: str = ""
        self._preview_player.playingChanged.connect(self._on_preview_playing_changed)

        self._sessionLoaded.connect(self._on_session_loaded)
        self._taskFinished.connect(self._on_task_finished)
        self._refresh_store_stats()

    @Slot(bool)
    def _on_preview_playing_changed(self, playing: bool) -> None:
        if not playing:
            self._playing_clip_key = ""
        self.playbackChanged.emit()

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("パターン収録", control, detail)

    @Slot()
    def _on_task_finished(self) -> None:
        self._busy = False
        self.busyChanged.emit()
        self._refresh_store_stats()

    def _refresh_store_stats(self) -> None:
        songs = self._store.list_songs()
        stats = self._store.get_statistics()
        self._registered_songs = songs
        cov = ", ".join(f"{k}:{v}" for k, v in stats["quality_coverage"].items()) or "なし"
        self._stats_text = (
            f"登録曲数: {stats['song_count']} 曲 / "
            f"パターンMIDI: {stats['arrange_pattern_count']} 件 "
            f"(採用: {stats.get('approved_pattern_count', stats['arrange_pattern_count'])} 件) / "
            f"ベロシティ抑揚: {stats['velocity_pattern_count']} 件\n"
            f"コード品質カバレッジ: {cov}"
        )
        self.statsChanged.emit()
        if not self._selected_song_id and songs:
            self._selected_song_id = str(songs[0]["song_id"])
        elif self._selected_song_id and not any(
            s["song_id"] == self._selected_song_id for s in songs
        ):
            self._selected_song_id = str(songs[0]["song_id"]) if songs else ""
        self._refresh_selected_song_patterns()

    def _refresh_selected_song_patterns(self) -> None:
        if not self._selected_song_id:
            self._selected_song_patterns = []
            self.patternsChanged.emit()
            return
        recs = self._store.list_song_patterns(self._selected_song_id)
        rows: list[dict[str, Any]] = []
        for r in recs:
            tags_str = ", ".join(r.atmosphere_tags[:3]) if r.atmosphere_tags else "-"
            lead_str = f"先行 {r.lead_in_beats:.2f}拍" if r.lead_in_beats > 0.05 else "先頭から"
            rows.append(
                {
                    "song_id": r.song_id,
                    "segment_index": r.segment_index,
                    "chord": r.chord,
                    "key_name": r.key_name,
                    "duration_beats": r.duration_beats,
                    "lead_label": lead_str,
                    "atmosphere": tags_str,
                    "note_count": len(r.notes),
                    "clip_midi_path": r.clip_midi_path,
                    "has_clip": bool(
                        r.clip_midi_path and (self._store.arrange_dir / r.clip_midi_path).is_file()
                    ),
                    "status": r.status,
                    "clip_key": f"{r.song_id}:{r.segment_index}",
                }
            )
        self._selected_song_patterns = rows
        self.patternsChanged.emit()

    @Slot(object)
    def _on_session_loaded(self, session: Any) -> None:
        if not isinstance(session, dict):
            return
        self._session = session
        tracks = [t for t in session.get("tracks", []) if isinstance(t, dict) and "id" in t]
        self._audio_tracks = [t for t in tracks if t.get("kind") == "audio"]
        self._midi_tracks = [t for t in tracks if t.get("kind") in {"instrument", "midi"}]

        self._audio_labels = (
            [f"{t.get('name', 'Audio')} (id:{t['id']})" for t in self._audio_tracks]
            if self._audio_tracks
            else ["(オーディオトラックなし)"]
        )
        midi_lbls = (
            [f"{t.get('name', 'MIDI')} (id:{t['id']})" for t in self._midi_tracks]
            if self._midi_tracks
            else ["(MIDI トラックなし)"]
        )
        self._rh_labels = list(midi_lbls)
        self._lh_labels = list(midi_lbls)
        self._melody_labels = ["(除外なし)", *midi_lbls] if self._midi_tracks else ["(除外なし)"]

        has_rh_lh = any("RH" in str(t.get("name", "")) for t in self._midi_tracks) and any(
            "LH" in str(t.get("name", "")) for t in self._midi_tracks
        )
        items: list[dict[str, Any]] = []
        for idx, t in enumerate(self._midi_tracks):
            tname = str(t.get("name", "MIDI"))
            auto_chk = (
                ("RH" in tname or "LH" in tname)
                if has_rh_lh
                else (idx == 0 and not t.get("muted", False))
            )
            items.append(
                {
                    "id": int(t["id"]),
                    "name": tname,
                    "checked": bool(auto_chk),
                }
            )
        if items and not any(it["checked"] for it in items):
            items[0]["checked"] = True
        self._midi_track_items = items

        self._sel_audio = 0
        self._sel_rh = next(
            (i for i, t in enumerate(self._midi_tracks) if "RH" in str(t.get("name", ""))),
            0,
        )
        self._sel_lh = next(
            (i for i, t in enumerate(self._midi_tracks) if "LH" in str(t.get("name", ""))),
            min(1, max(0, len(self._midi_tracks) - 1)),
        )

        if not self._song_title and self._audio_tracks:
            self._song_title = str(self._audio_tracks[0].get("name", "Song")).strip()

        self.tracksChanged.emit()
        self.selectionChanged.emit()
        self._evaluate_prereq()

    def _evaluate_prereq(self) -> None:
        if not self._session:
            self._prereq_items = []
            self._prereq_ok = False
            self.prereqChanged.emit()
            return
        aid = (
            int(self._audio_tracks[self._sel_audio]["id"])
            if 0 <= self._sel_audio < len(self._audio_tracks)
            else None
        )
        rid = (
            int(self._midi_tracks[self._sel_rh]["id"])
            if 0 <= self._sel_rh < len(self._midi_tracks)
            else None
        )
        lid = (
            int(self._midi_tracks[self._sel_lh]["id"])
            if 0 <= self._sel_lh < len(self._midi_tracks)
            else None
        )
        paid = (
            int(self._audio_tracks[self._sel_piano_audio]["id"])
            if 0 <= self._sel_piano_audio < len(self._audio_tracks)
            else None
        )
        selected_mids = [
            int(it["id"]) for it in self._midi_track_items if bool(it.get("checked", False))
        ]
        res = validate_recording_prerequisites(
            self._session,
            audio_track_id=aid,
            midi_track_ids=selected_mids or None,
            rh_track_id=rid,
            lh_track_id=lid,
            chord_json_path=self._chord_json_path or None,
            use_piano_audio_input=self._use_piano_audio_input,
            piano_audio_track_id=paid,
            piano_audio_path=self._piano_audio_path or None,
        )
        self._prereq_items = res.items
        self._prereq_ok = res.ok
        self.prereqChanged.emit()

    @Property("QVariantList", notify=tracksChanged)
    def midiTrackItems(self) -> list[dict[str, Any]]:
        return self._midi_track_items

    @Property("QStringList", notify=tracksChanged)
    def melodyTrackLabels(self) -> list[str]:
        return self._melody_labels

    @Property(int, notify=selectionChanged)
    def selectedMelodyTrackIndex(self) -> int:
        return self._sel_melody

    @selectedMelodyTrackIndex.setter
    def selectedMelodyTrackIndex(self, value: int) -> None:
        if self._sel_melody != value:
            self._sel_melody = value
            self.selectionChanged.emit()

    @Property(bool, notify=selectionChanged)
    def maskTopMelody(self) -> bool:
        return self._mask_top_melody

    @maskTopMelody.setter
    def maskTopMelody(self, value: bool) -> None:
        v = bool(value)
        if self._mask_top_melody != v:
            self._mask_top_melody = v
            self.selectionChanged.emit()
            self._save_state()

    @Slot(int, bool)
    def setMidiTrackChecked(self, index: int, checked: bool) -> None:
        if 0 <= index < len(self._midi_track_items):
            self._midi_track_items[index]["checked"] = bool(checked)
            self.tracksChanged.emit()
            self._evaluate_prereq()

    @Property("QVariantList", notify=patternsChanged)
    def selectedSongPatterns(self) -> list[dict[str, Any]]:
        return self._selected_song_patterns

    @Property(str, notify=patternsChanged)
    def selectedSongId(self) -> str:
        return self._selected_song_id

    @Property(str, notify=playbackChanged)
    def playingClipKey(self) -> str:
        return self._playing_clip_key

    @Slot(str)
    def selectRegisteredSong(self, song_id: str) -> None:
        clean = str(song_id).strip()
        if self._selected_song_id != clean:
            self._selected_song_id = clean
            self._refresh_selected_song_patterns()

    @Slot(str, int)
    def previewPatternClip(self, song_id: str, segment_index: int) -> None:
        """個別収録パターン MIDI ファイルをシンセ合成して試聴再生／停止する。"""
        key = f"{song_id}:{segment_index}"
        if self._playing_clip_key == key and self._preview_player.is_playing():
            self._preview_player.stop()
            self._playing_clip_key = ""
            self.playbackChanged.emit()
            return

        recs = self._store.list_song_patterns(song_id)
        target = next((r for r in recs if r.segment_index == int(segment_index)), None)
        if target is None or not target.clip_midi_path:
            self._log_cb("試聴対象のパターン MIDI ファイルが見つかりません。")
            return
        mid_path = self._store.arrange_dir / target.clip_midi_path
        if not mid_path.is_file():
            self._log_cb(f"試聴ファイルが存在しません: {mid_path.name}")
            return

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        wav_out = CACHE_DIR / "preview_pattern_clip.wav"
        render_midi_file_to_wav(mid_path, wav_out, trim_leading_silence_sec=0.25)
        self._preview_player.load_audio(wav_out, [])
        self._preview_player.set_music_volume(0.85, False)
        self._preview_player.set_click_volume(0.0, True)
        self._playing_clip_key = key
        self._preview_player.play()
        self.playbackChanged.emit()
        self._log_ui("previewPatternClip", key)

    @Slot(str, int)
    def togglePatternStatus(self, song_id: str, segment_index: int) -> None:
        """個別パターンの採用 (approved) / 除外 (rejected) を切り替える。"""
        recs = self._store.list_song_patterns(song_id)
        target = next((r for r in recs if r.segment_index == int(segment_index)), None)
        if target is None:
            return
        next_status = "rejected" if target.status != "rejected" else "approved"
        if self._store.set_pattern_status(song_id, segment_index, next_status):
            self._log_ui("togglePatternStatus", f"{song_id}:{segment_index}={next_status}")
            self._refresh_store_stats()

    @Slot(str, int)
    def deletePatternClip(self, song_id: str, segment_index: int) -> None:
        """個別パターンと対応するパターン MIDI ファイルを削除する。"""
        if self._store.delete_pattern(song_id, segment_index):
            self._log_ui("deletePatternClip", f"{song_id}:{segment_index}")
            self._log_cb(f"パターン {song_id} #{segment_index + 1} を削除しました。")
            self._refresh_store_stats()

    @Property("QStringList", notify=tracksChanged)
    def audioTrackLabels(self) -> list[str]:
        return self._audio_labels

    @Property("QStringList", notify=tracksChanged)
    def rhTrackLabels(self) -> list[str]:
        return self._rh_labels

    @Property("QStringList", notify=tracksChanged)
    def lhTrackLabels(self) -> list[str]:
        return self._lh_labels

    @Property(int, notify=selectionChanged)
    def selectedAudioTrackIndex(self) -> int:
        return self._sel_audio

    @selectedAudioTrackIndex.setter
    def selectedAudioTrackIndex(self, value: int) -> None:
        if self._sel_audio != value:
            self._sel_audio = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    @Property(int, notify=selectionChanged)
    def selectedRhTrackIndex(self) -> int:
        return self._sel_rh

    @selectedRhTrackIndex.setter
    def selectedRhTrackIndex(self, value: int) -> None:
        if self._sel_rh != value:
            self._sel_rh = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    @Property(int, notify=selectionChanged)
    def selectedLhTrackIndex(self) -> int:
        return self._sel_lh

    @selectedLhTrackIndex.setter
    def selectedLhTrackIndex(self, value: int) -> None:
        if self._sel_lh != value:
            self._sel_lh = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    def _save_state(self) -> None:
        update_ui_section(
            "dataset",
            {
                "use_piano_audio_input": self._use_piano_audio_input,
                "piano_audio_path": self._piano_audio_path,
                "import_transcribed_to_sc": self._import_transcribed_to_sc,
                "chord_json_path": self._chord_json_path,
                "song_title": self._song_title,
            },
        )

    @Property(bool, notify=selectionChanged)
    def usePianoAudioInput(self) -> bool:
        return self._use_piano_audio_input

    @usePianoAudioInput.setter
    def usePianoAudioInput(self, value: bool) -> None:
        v = bool(value)
        if self._use_piano_audio_input != v:
            self._use_piano_audio_input = v
            self._log_ui("usePianoAudioInput", f"enabled={v}")
            self.selectionChanged.emit()
            self._evaluate_prereq()
            self._save_state()

    @Property(int, notify=selectionChanged)
    def selectedPianoAudioTrackIndex(self) -> int:
        return self._sel_piano_audio

    @selectedPianoAudioTrackIndex.setter
    def selectedPianoAudioTrackIndex(self, value: int) -> None:
        if self._sel_piano_audio != value:
            self._sel_piano_audio = value
            self.selectionChanged.emit()
            self._evaluate_prereq()

    @Property(str, notify=selectionChanged)
    def pianoAudioPath(self) -> str:
        return self._piano_audio_path

    @pianoAudioPath.setter
    def pianoAudioPath(self, value: str) -> None:
        clean = value.strip()
        if self._piano_audio_path != clean:
            self._piano_audio_path = clean
            self.selectionChanged.emit()
            self._evaluate_prereq()
            self._save_state()

    @Property(bool, notify=selectionChanged)
    def importTranscribedToSoundcraft(self) -> bool:
        return self._import_transcribed_to_sc

    @importTranscribedToSoundcraft.setter
    def importTranscribedToSoundcraft(self, value: bool) -> None:
        v = bool(value)
        if self._import_transcribed_to_sc != v:
            self._import_transcribed_to_sc = v
            self.selectionChanged.emit()
            self._save_state()

    @Property(str, notify=selectionChanged)
    def chordJsonPath(self) -> str:
        return self._chord_json_path

    @chordJsonPath.setter
    def chordJsonPath(self, value: str) -> None:
        clean = value.strip()
        if self._chord_json_path != clean:
            self._chord_json_path = clean
            self.selectionChanged.emit()
            self._evaluate_prereq()
            self._save_state()

    @Property(str, notify=selectionChanged)
    def songTitle(self) -> str:
        return self._song_title

    @songTitle.setter
    def songTitle(self, value: str) -> None:
        if self._song_title != value:
            self._song_title = value
            self.selectionChanged.emit()
            self._save_state()

    @Property(str, constant=True)
    def workDirUrl(self) -> str:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        return QUrl.fromLocalFile(str(WORK_DIR)).toString()

    @Property("QVariantList", notify=prereqChanged)
    def prereqItems(self) -> list[dict[str, Any]]:
        return self._prereq_items

    @Property(bool, notify=prereqChanged)
    def prereqOk(self) -> bool:
        return self._prereq_ok

    @Property("QVariantList", notify=statsChanged)
    def registeredSongs(self) -> list[dict[str, Any]]:
        return self._registered_songs

    @Property(str, notify=statsChanged)
    def statsText(self) -> str:
        return self._stats_text

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Slot(str)
    def setChordJsonUrl(self, url_or_path: str) -> None:
        raw = str(url_or_path).strip()
        local = QUrl(raw).toLocalFile() if raw.startswith("file:") else raw
        self.chordJsonPath = local

    @Slot(str)
    def setPianoAudioUrl(self, url_or_path: str) -> None:
        raw = str(url_or_path).strip()
        local = QUrl(raw).toLocalFile() if raw.startswith("file:") else raw
        self.pianoAudioPath = local

    @Slot()
    def refreshSessionAndStats(self) -> None:
        """SoundCraft の最新セッション状態とデータセット統計を更新する。"""
        self._refresh_store_stats()
        if self._busy:
            return
        self._log_ui("refreshSessionAndStats")
        port = int(self._get_port())

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                if not client.is_connected():
                    client.launch()
                session = client.session_inspect("full")
                self._sessionLoaded.emit(session)
            except (SoundCraftError, OSError) as exc:
                self._log_cb(f"収録用セッション取得失敗: {exc}")
                self._sessionLoaded.emit(None)

        threading.Thread(target=worker, daemon=True).start()

    @Slot()
    def recordToDatasets(self) -> None:
        """前提チェックを通過した場合に全区間のアレンジ＆抑揚パターンを収録する。"""
        if self._busy:
            return
        self._log_ui(
            "recordToDatasets", f"{self._song_title},audio_in={self._use_piano_audio_input}"
        )
        if not self._audio_tracks:
            self._log_cb(
                "エラー: 先にセッションを更新し、基準オーディオトラックを選択してください。"
            )
            return
        if not self._use_piano_audio_input and not self._midi_tracks:
            self._log_cb("エラー: RH/LH の MIDI トラックが見つかりません。")
            return

        aid = int(self._audio_tracks[self._sel_audio]["id"])
        selected_mids = [
            int(it["id"]) for it in self._midi_track_items if bool(it.get("checked", False))
        ]
        mel_id = (
            int(self._midi_tracks[self._sel_melody - 1]["id"])
            if 1 <= self._sel_melody <= len(self._midi_tracks)
            else None
        )
        mask_top = self._mask_top_melody
        paid = (
            int(self._audio_tracks[self._sel_piano_audio]["id"])
            if self._use_piano_audio_input and 0 <= self._sel_piano_audio < len(self._audio_tracks)
            else None
        )
        p_path = self._piano_audio_path or None
        use_audio = self._use_piano_audio_input
        import_sc = self._import_transcribed_to_sc
        title = (
            self._song_title.strip()
            or Path(str(self._audio_tracks[self._sel_audio].get("name", "Song"))).stem
        )
        json_p = self._chord_json_path or None
        port = int(self._get_port())

        self._busy = True
        self.busyChanged.emit()

        def worker() -> None:
            try:
                client = SoundCraftClient(port=port)
                record_session_to_datasets(
                    client,
                    audio_track_id=aid,
                    midi_track_ids=selected_mids or None,
                    melody_track_id=mel_id,
                    mask_top_melody=mask_top,
                    song_title=title,
                    chord_json_path=json_p,
                    use_piano_audio_input=use_audio,
                    piano_audio_track_id=paid,
                    piano_audio_path=p_path,
                    import_transcribed_to_soundcraft=import_sc,
                    store=self._store,
                    log_cb=self._log_cb,
                )
            except Exception as exc:
                self._log_cb(f"データセット収録エラー: {exc}")
            finally:
                self._taskFinished.emit()

        threading.Thread(target=worker, daemon=True).start()

    @Slot(str)
    def deleteSong(self, song_id: str) -> None:
        """登録済み楽曲のパターンデータを削除する。"""
        self._log_ui("deleteSong", song_id)
        if self._store.delete_song(song_id):
            self._log_cb(f"データセットから楽曲「{song_id}」を削除しました。")
        self._refresh_store_stats()
