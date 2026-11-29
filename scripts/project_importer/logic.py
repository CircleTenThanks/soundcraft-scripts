"""素材インポート（FLAC + スケッチ/アレンジ MIDI）および MIDI テンポ読み取りロジック。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import mido

from scripts.common.soundcraft_client import SoundCraftClient


@dataclass(frozen=True)
class MidiTrackInfo:
    """MIDI ファイル内のノートを含むトラック情報。"""

    index: int
    name: str
    note_count: int


@dataclass(frozen=True)
class MidiFileInfo:
    """MIDI ファイルから抽出したテンポおよびトラック情報。"""

    initial_bpm: float | None
    tempos: list[float]
    tempo_summary: str
    tracks: list[MidiTrackInfo]
    tracks_summary: str


@dataclass(frozen=True)
class ImportResult:
    """SoundCraft への素材反映結果。"""

    audio_tracks: list[int]
    sketch_tracks: list[int]
    arrange_tracks: list[int]
    applied_bpm: float | None


def inspect_midi_file(midi_path: str | Path) -> MidiFileInfo:
    """MIDI ファイル内のテンポ情報とノートを含むトラック一覧を読み取る。"""
    path = Path(midi_path)
    if not path.is_file():
        raise FileNotFoundError(f"MIDI ファイルが見つかりません: {path}")

    midi = mido.MidiFile(path)
    events: list[tuple[int, float]] = []
    tracks_info: list[MidiTrackInfo] = []

    for idx, track in enumerate(midi.tracks):
        abs_tick = 0
        note_count = 0
        for msg in track:
            abs_tick += msg.time
            if msg.type == "set_tempo":
                bpm = round(float(mido.tempo2bpm(msg.tempo)), 2)
                events.append((abs_tick, bpm))
            elif msg.type == "note_on" and msg.velocity > 0:
                note_count += 1

        if note_count > 0:
            track_name = track.name.strip() if track.name else f"Track {idx}"
            tracks_info.append(MidiTrackInfo(index=idx, name=track_name, note_count=note_count))

    events.sort(key=lambda item: item[0])
    tempos = [bpm for _, bpm in events]
    if not tempos:
        tempo_summary = "テンポ情報なし"
        initial_bpm = None
    else:
        initial_bpm = tempos[0]
        if len(set(tempos)) == 1:
            tempo_summary = f"{initial_bpm:.2f} BPM"
        else:
            tempo_summary = f"{initial_bpm:.2f} BPM ほか（全 {len(tempos)} 件）"

    if not tracks_info:
        tracks_summary = "ノート付きトラックなし"
    else:
        items = ", ".join(f"{t.name} ({t.note_count} notes)" for t in tracks_info)
        tracks_summary = f"{len(tracks_info)} トラック: {items}"

    return MidiFileInfo(
        initial_bpm=initial_bpm,
        tempos=tempos,
        tempo_summary=tempo_summary,
        tracks=tracks_info,
        tracks_summary=tracks_summary,
    )


def import_project_assets(
    client: SoundCraftClient,
    flac_path: str | Path,
    sketch_midi_path: str | Path,
    arrange_midi_path: str | Path,
    *,
    target_bpm: float | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> ImportResult:
    """FLAC とスケッチ/アレンジ 2 つの MIDI を SoundCraft へ反映する。

    - FLAC: 新規オーディオトラックへインポート
    - スケッチ MIDI: 新規インストゥルメンタルトラック群へインポート
    - アレンジ MIDI: 新規インストゥルメンタルトラック群へインポート
    - テンポ: target_bpm 指定時は最後に event.tempo でセッション先頭テンポを設定
    """

    def log(message: str) -> None:
        if log_cb is not None:
            log_cb(message)

    flac = Path(flac_path).expanduser().resolve()
    sketch_midi = Path(sketch_midi_path).expanduser().resolve()
    arrange_midi = Path(arrange_midi_path).expanduser().resolve()

    for label, path in (
        ("FLAC", flac),
        ("スケッチ MIDI", sketch_midi),
        ("アレンジ MIDI", arrange_midi),
    ):
        if not path.is_file():
            raise FileNotFoundError(f"{label} ファイルが存在しません: {path}")

    log(f"SoundCraft (port={client.port}) へ接続確認中...")
    session = client.session_inspect("summary")
    log(f"接続成功: セッション「{session.get('name', 'Untitled')}」")

    log(f"FLAC をインポート中: {flac.name}")
    audio_res = client.execute("file.import_audio", {"path": str(flac), "at": 0})
    audio_tracks = [int(item["track"]) for item in audio_res.get("imported", []) if "track" in item]
    log(f"オーディオトラックを作成しました: {audio_tracks}")

    log(f"スケッチ MIDI をインポート中: {sketch_midi.name}")
    sketch_res = client.execute("file.import_midi", {"path": str(sketch_midi), "at": 0})
    sketch_tracks = [int(tid) for tid in sketch_res.get("tracks", [])]
    log(f"スケッチ用インストゥルメンタルトラックを作成: {sketch_tracks}")

    log(f"アレンジ MIDI をインポート中: {arrange_midi.name}")
    arrange_res = client.execute("file.import_midi", {"path": str(arrange_midi), "at": 0})
    arrange_tracks = [int(tid) for tid in arrange_res.get("tracks", [])]
    log(f"アレンジ用インストゥルメンタルトラックを作成: {arrange_tracks}")

    applied_bpm: float | None = None
    if target_bpm is not None and target_bpm > 0:
        client.execute("event.tempo", {"bpm": float(target_bpm), "at": 0})
        applied_bpm = float(target_bpm)
        log(f"セッションテンポを {applied_bpm:.2f} BPM に設定しました")

    log("SoundCraft への反映が完了しました。")
    return ImportResult(
        audio_tracks=audio_tracks,
        sketch_tracks=sketch_tracks,
        arrange_tracks=arrange_tracks,
        applied_bpm=applied_bpm,
    )
