"""コード検出・コードトラック編集・コードアシスタント風試聴 UI 用ブリッジ。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError
from scripts.project_importer.audio_preview import (
    AudioClickPreviewPlayer,
    ChordPreviewPlayer,
)
from scripts.project_importer.chord_analyzer import (
    ChordAnalysisResult,
    ChordCandidate,
    ChordSegment,
    _candidates_from_beat_scores,
    analyze_audio_chords,
    apply_chords_to_soundcraft_markers,
    apply_edit_trend_ahead,
    chord_name_to_midi_pitches,
    compute_chord_suspect_scores,
    refresh_all_candidates_with_context,
)
from scripts.project_importer.track_sync import WORK_DIR, _bounce_single_track, _parse_tempo_events


def _candidate_bar_color(score: float) -> str:
    """Cubase Chord Assistant 風にスコアに応じたバー色を返す。"""
    if score >= 0.80:
        return "#a8c957"
    if score >= 0.65:
        return "#d8cf57"
    if score >= 0.50:
        return "#e5b869"
    return "#e29878"


class ChordAnalysisBridge(QObject):
    """コード検出・共通ルーラー連動コードトラック・候補試聴を仲介するブリッジ。"""

    tracksChanged = Signal()
    selectedAudioTrackChanged = Signal()
    analysisChanged = Signal()
    segmentsChanged = Signal()
    selectionChanged = Signal()
    assistantTabChanged = Signal()
    playbackChanged = Signal()
    busyChanged = Signal()

    _tracksLoaded = Signal(list)
    _analysisDone = Signal(object, str)
    _taskFinished = Signal()

    def __init__(
        self,
        log_callback: Any,
        get_port_callback: Any,
        get_flac_callback: Any,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._get_port = get_port_callback
        self._get_flac = get_flac_callback

        self._audio_tracks: list[dict[str, Any]] = []
        self._audio_track_labels: list[str] = ["(オーディオトラック未取得)"]
        self._selected_audio_track_index = 0

        self._result: ChordAnalysisResult | None = None
        self._selected_segment_index = -1
        self._assistant_tab_index = 0  # 0: Detected, 1: Proximity, 2: Circle of Fifths, 3: List
        self._auto_predict_ahead = True

        self._playhead_sec = 0.0
        self._playing = False
        self._music_volume = 0.8
        self._music_muted = False
        self._click_volume = 0.0
        self._click_muted = True
        self._play_with_chords = True
        self._chord_overlay_volume = 0.75
        self._busy = False

        self._audio_player = AudioClickPreviewPlayer(self)
        self._audio_player.set_music_volume(self._music_volume, self._music_muted)
        self._audio_player.set_click_volume(self._click_volume, self._click_muted)
        self._audio_player.set_overlay_enabled(self._play_with_chords, self._chord_overlay_volume)
        self._audio_player.positionChanged.connect(self._on_audio_pos)
        self._audio_player.playingChanged.connect(self._on_audio_state)

        self._chord_player = ChordPreviewPlayer(self)

        self._tracksLoaded.connect(self._on_tracks_loaded)
        self._analysisDone.connect(self._on_analysis_done)
        self._taskFinished.connect(self._on_task_finished)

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
        try:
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
            bar_num = (seg.start_beat // bpb) + 1
            beat_in_bar = (seg.start_beat % bpb) + 1
            items.append(
                {
                    "index": idx,
                    "startSec": seg.start_sec,
                    "endSec": seg.end_sec,
                    "chord": seg.chord,
                    "confidence": seg.confidence,
                    "barLabel": f"{bar_num}.{beat_in_bar}",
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
        bar_num = (seg.start_beat // bpb) + 1
        beat_in_bar = (seg.start_beat % bpb) + 1
        return f"小節 {bar_num}.{beat_in_bar} ({seg.start_sec:.2f}s 〜 {seg.end_sec:.2f}s)"

    @Property(int, notify=assistantTabChanged)
    def assistantTabIndex(self) -> int:
        return self._assistant_tab_index

    @assistantTabIndex.setter
    def assistantTabIndex(self, value: int) -> None:
        if value in {0, 1, 2, 3} and self._assistant_tab_index != value:
            self._assistant_tab_index = value
            self.assistantTabChanged.emit()

    @Property("QVariantList", notify=selectionChanged)
    def currentCandidates(self) -> list[dict[str, Any]]:
        """現在の選択区間・現在のタブに応じた候補リストを返す。"""
        seg = self._get_selected_segment()
        if seg is None:
            return []
        source_map: dict[int, list[ChordCandidate]] = {
            0: seg.detected_candidates,
            1: seg.proximity_candidates,
            2: seg.cof_candidates,
            3: seg.cadence_candidates,
        }
        cands = source_map.get(self._assistant_tab_index, seg.detected_candidates)
        return [
            {
                "chord": c.chord,
                "score": c.score,
                "barColor": _candidate_bar_color(c.score),
            }
            for c in cands
        ]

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

    @Slot()
    def analyzeChords(self) -> None:
        """選択中オーディオトラック（またはローカル音声）のコードを自動検出する。"""
        if self._busy:
            return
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
                    tid = int(selected_track["id"])
                    client = SoundCraftClient(port=port)
                    client.ensure_connected()
                    session = client.session_inspect("full")
                    sample_rate = int(session.get("sample_rate", 48000))
                    tempo_events = _parse_tempo_events(session)
                    meters = session.get("meter", [])
                    if meters:
                        beats_per_bar = int(meters[0].get("numerator", 4))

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
                            WORK_DIR / f"chord_track_{tid}.wav",
                            session,
                            log_cb=self._log_cb,
                        )
                    target_path = str(resolved)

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

    @Slot(int)
    def selectSegment(self, index: int) -> None:
        """コードトラック上の区間を選択し、現在のコードをプレビュー試聴する。"""
        if not self._result or not (0 <= index < len(self._result.segments)):
            return
        self._selected_segment_index = index
        seg = self._result.segments[index]
        self.selectionChanged.emit()
        self.previewChord(seg.chord)

    @Slot(int)
    def setAssistantTab(self, index: int) -> None:
        """候補タブ（Detected/Proximity/CoF/List）を切り替え、候補を再表示する。"""
        if index in {0, 1, 2, 3}:
            self._assistant_tab_index = index
            self.assistantTabChanged.emit()
            self.selectionChanged.emit()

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

    @Slot()
    def confirmUpToSelected(self) -> None:
        """選択区間までを編集確定済み（保護境界）とし、右側へ傾向を先読み反映する。"""
        if not self._result or self._selected_segment_index < 0:
            return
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

    @Slot()
    def splitSelectedSegment(self) -> None:
        """選択中のコード区間を中央で 2 分割する（1 小節内のコードチェンジ用）。"""
        seg = self._get_selected_segment()
        if seg is None or not self._result:
            return
        if seg.end_sec - seg.start_sec < 0.3:
            self._log_cb("区間が短すぎるため分割できません。")
            return
        mid_beat = (seg.start_beat + seg.end_beat) // 2
        if mid_beat > seg.start_beat and mid_beat < len(self._result.beat_times):
            mid_sec = self._result.beat_times[mid_beat]
        else:
            mid_sec = 0.5 * (seg.start_sec + seg.end_sec)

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
        idx = self._selected_segment_index
        self._result.segments[idx : idx + 1] = [left, right]
        if idx <= self._result.edited_until_index:
            self._result.edited_until_index += 1
        else:
            self._result.edited_until_index = idx + 1
        predicted_count = 0
        if self._auto_predict_ahead:
            predicted_count = len(apply_edit_trend_ahead(self._result))
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        msg = f"区間 {idx + 1} を 2 分割しました。"
        if predicted_count > 0:
            msg += f"（分割傾向から右側 {predicted_count} 区間を先読み更新）"
        self._log_cb(msg)

    @Slot()
    def mergeSelectedWithNext(self) -> None:
        """選択中の区間を次の区間と結合する。"""
        if not self._result:
            return
        idx = self._selected_segment_index
        if idx < 0 or idx + 1 >= len(self._result.segments):
            return
        cur = self._result.segments[idx]
        nxt = self._result.segments[idx + 1]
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
        predicted_count = 0
        if self._auto_predict_ahead:
            predicted_count = len(apply_edit_trend_ahead(self._result))
        refresh_all_candidates_with_context(self._result)
        compute_chord_suspect_scores(self._result)
        self._rebuild_chord_overlay()
        self.segmentsChanged.emit()
        self.selectionChanged.emit()
        msg = f"区間 {idx + 1} と {idx + 2} を結合しました。"
        if predicted_count > 0:
            msg += f"（結合傾向から右側 {predicted_count} 区間を先読み更新）"
        self._log_cb(msg)

    @Slot()
    def jumpToNextSuspect(self) -> None:
        """要確認 (⚠) と判定された次の区間へ移動し、再生位置も合わせて試聴する。"""
        if not self._result or not self._result.segments:
            return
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
        """対象オーディオの再生／停止を切り替える。"""
        if not self._result:
            return
        if self._playing:
            self._audio_player.stop()
        else:
            self._audio_player.play(self._playhead_sec)

    @Slot()
    def saveChordJson(self) -> None:
        """確定済みコード進行を work/ 配下へ JSON 保存する。"""
        if not self._result:
            self._log_cb("エラー: 先にコード検出を実行してください。")
            return
        stem = Path(self._result.audio_path).stem
        out_path = WORK_DIR / f"chords_{stem}.json"
        saved = self._result.save_json(out_path)
        self._log_cb(f"確定コード進行を保存しました: {saved}")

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
