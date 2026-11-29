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
class InstrumentPlugin:
    """SoundCraft で利用可能なインストゥルメント音源情報。"""

    id: str
    name: str
    kind: str
    vendor: str = ""

    @property
    def display_label(self) -> str:
        """UI 表示用のラベル文字列を返す。"""
        if self.vendor:
            return f"[{self.kind}] {self.name} ({self.vendor})"
        return f"[{self.kind}] {self.name}"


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


def list_instrument_plugins(client: SoundCraftClient) -> list[InstrumentPlugin]:
    """SoundCraft から利用可能なインストゥルメント音源一覧を取得する。"""
    client.ensure_connected()
    plugins: list[InstrumentPlugin] = []

    vst3_list = client.execute("engine.vst3_plugins", {})
    if isinstance(vst3_list, list):
        for item in vst3_list:
            if item.get("is_instrument"):
                plugins.append(
                    InstrumentPlugin(
                        id=str(item["id"]),
                        name=str(item.get("name", item["id"])),
                        kind="VST3",
                        vendor=str(item.get("vendor", "")),
                    )
                )

    clap_list = client.execute("engine.clap_plugins", {})
    if isinstance(clap_list, list):
        for item in clap_list:
            if item.get("is_instrument"):
                plugins.append(
                    InstrumentPlugin(
                        id=str(item["id"]),
                        name=str(item.get("name", item["id"])),
                        kind="CLAP",
                        vendor=str(item.get("vendor", "")),
                    )
                )

    builtin_list = client.execute("engine.plugins", {})
    if isinstance(builtin_list, list):
        for item in builtin_list:
            if item.get("instrument"):
                plugins.append(
                    InstrumentPlugin(
                        id=str(item["id"]),
                        name=str(item.get("name", item["id"])),
                        kind="Built-in",
                    )
                )

    return plugins


def _safe_rename_track(
    client: SoundCraftClient,
    track_id: int,
    new_name: str,
    log: Callable[[str], None],
) -> None:
    """現在のトラック名と異なる場合のみリネームを実行する。"""
    target = new_name.strip()
    if not target:
        return
    info = client.track_inspect(track_id)
    current_name = str(info.get("name", ""))
    if current_name == target:
        return
    client.execute("track.rename", {"track": track_id, "name": target})
    log(f"トラック {track_id} を「{target}」にリネームしました")


def _apply_track_names_and_instrument(
    client: SoundCraftClient,
    track_ids: list[int],
    custom_names: list[str] | None,
    instrument_plugin_id: str | None,
    log: Callable[[str], None],
) -> None:
    """作成されたインストゥルメンタルトラック群へ名前と音源を適用する。"""
    for idx, track_id in enumerate(track_ids):
        if custom_names and idx < len(custom_names):
            _safe_rename_track(client, track_id, custom_names[idx], log)

        if instrument_plugin_id:
            client.execute(
                "mix.instrument",
                {"track": track_id, "plugin": instrument_plugin_id},
            )
            log(f"トラック {track_id} に音源 {instrument_plugin_id} を設定しました")


def import_project_assets(
    client: SoundCraftClient,
    flac_path: str | Path,
    sketch_midi_path: str | Path,
    arrange_midi_path: str | Path,
    *,
    target_bpm: float | None = None,
    instrument_plugin_id: str | None = None,
    audio_track_name: str | None = None,
    sketch_track_names: list[str] | None = None,
    arrange_track_names: list[str] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> ImportResult:
    """FLAC とスケッチ/アレンジ 2 つの MIDI を SoundCraft へ反映する。

    - FLAC: 新規オーディオトラックへインポート
    - スケッチ MIDI: 新規インストゥルメンタルトラック群へインポート
    - アレンジ MIDI: 新規インストゥルメンタルトラック群へインポート
    - 音源・トラック名: 指定があれば mix.instrument / track.rename で反映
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
    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")
    session = client.session_inspect("summary")
    log(f"接続成功: セッション「{session.get('name', 'Untitled')}」")

    log(f"FLAC をインポート中: {flac.name}")
    audio_res = client.execute("file.import_audio", {"path": str(flac), "at": 0})
    audio_tracks = [int(item["track"]) for item in audio_res.get("imported", []) if "track" in item]
    if audio_track_name and audio_track_name.strip() and audio_tracks:
        _safe_rename_track(client, audio_tracks[0], audio_track_name, log)
    else:
        log(f"オーディオトラックを作成しました: {audio_tracks}")

    log(f"スケッチ MIDI をインポート中: {sketch_midi.name}")
    sketch_res = client.execute("file.import_midi", {"path": str(sketch_midi), "at": 0})
    sketch_tracks = [int(tid) for tid in sketch_res.get("tracks", [])]
    log(f"スケッチ用インストゥルメンタルトラックを作成: {sketch_tracks}")
    _apply_track_names_and_instrument(
        client,
        sketch_tracks,
        sketch_track_names,
        instrument_plugin_id,
        log,
    )

    log(f"アレンジ MIDI をインポート中: {arrange_midi.name}")
    arrange_res = client.execute("file.import_midi", {"path": str(arrange_midi), "at": 0})
    arrange_tracks = [int(tid) for tid in arrange_res.get("tracks", [])]
    log(f"アレンジ用インストゥルメンタルトラックを作成: {arrange_tracks}")
    _apply_track_names_and_instrument(
        client,
        arrange_tracks,
        arrange_track_names,
        instrument_plugin_id,
        log,
    )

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
