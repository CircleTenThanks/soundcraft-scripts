"""素材インポート（FLAC + スケッチ/アレンジ MIDI）および MIDI テンポ読み取りロジック。"""

from __future__ import annotations

import json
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


DEFAULT_PRESETS_DIR = Path(__file__).resolve().parents[2] / "presets"


@dataclass(frozen=True)
class InstrumentPlugin:
    """SoundCraft で利用可能なインストゥルメント音源・プリセット情報。"""

    id: str
    name: str
    kind: str
    vendor: str = ""
    preset_path: Path | None = None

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


def list_saved_presets(presets_dir: Path | None = None) -> list[InstrumentPlugin]:
    """presets/ 配下に保存済みのトラックプリセット一覧を取得する。"""
    target_dir = presets_dir or DEFAULT_PRESETS_DIR
    if not target_dir.is_dir():
        return []

    presets: list[InstrumentPlugin] = []
    for path in sorted(target_dir.glob("*.json")):
        presets.append(
            InstrumentPlugin(
                id=f"preset:{path.stem}",
                name=path.stem,
                kind="Preset",
                preset_path=path.resolve(),
            )
        )
    return presets


def list_instrument_tracks(client: SoundCraftClient) -> list[tuple[int, str]]:
    """現在の SoundCraft セッション内のインストゥルメンタルトラック一覧を返す。"""
    client.ensure_connected()
    session = client.session_inspect("summary")
    tracks: list[tuple[int, str]] = []
    for tr in session.get("tracks", []):
        if tr.get("kind") == "instrument" and "id" in tr:
            tracks.append((int(tr["id"]), str(tr.get("name", f"Track {tr['id']}"))))
    return tracks


def save_track_preset(
    client: SoundCraftClient,
    track_id: int,
    preset_name: str,
    presets_dir: Path | None = None,
) -> Path:
    """指定トラックの現在の音源・ステートを presets/ 配下へ JSON 保存する。"""
    clean_name = preset_name.strip().replace("/", "_").replace("\\", "_")
    if not clean_name or clean_name in {".", ".."}:
        raise ValueError("有効なプリセット名を入力してください。")

    client.ensure_connected()
    target_dir = (presets_dir or DEFAULT_PRESETS_DIR).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{clean_name}.json"

    client.execute("track.save_preset", {"track": track_id, "path": str(out_path)})
    # 外部プラグインで state が保存されている場合、params 一括再送による
    # Edited 状態化／モデルリセットを防ぐため params を空にして保存する
    data = json.loads(out_path.read_text(encoding="utf-8"))
    inst = data.get("instrument")
    if isinstance(inst, dict) and inst.get("state"):
        inst["params"] = {}
        out_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return out_path


def list_instrument_plugins(
    client: SoundCraftClient,
    presets_dir: Path | None = None,
) -> list[InstrumentPlugin]:
    """SoundCraft で利用可能な保存済みプリセットおよびインストゥルメント音源一覧を取得する。"""
    client.ensure_connected()
    plugins: list[InstrumentPlugin] = list_saved_presets(presets_dir)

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


def _load_preset_instrument(preset_path: Path) -> tuple[str, str | None]:
    """トラックプリセット JSON からプラグイン ID と Base64 ステートを読み取る。"""
    data = json.loads(preset_path.read_text(encoding="utf-8"))
    instrument = data.get("instrument")
    if not isinstance(instrument, dict) or not instrument.get("plugin"):
        raise ValueError(f"プリセットに有効な音源情報が含まれていません: {preset_path}")
    plugin_id = str(instrument["plugin"])
    state = instrument.get("state")
    return plugin_id, str(state) if isinstance(state, str) and state else None


def apply_instrument_to_tracks(
    client: SoundCraftClient,
    track_ids: list[int],
    *,
    instrument_plugin_id: str | None = None,
    instrument_preset_path: Path | None = None,
    log: Callable[[str], None] | None = None,
) -> None:
    """指定トラック群へ音源プラグインまたは保存済みプリセットの音色ステートを適用する。"""
    if not track_ids:
        return

    if instrument_preset_path is not None:
        plugin_id, _ = _load_preset_instrument(instrument_preset_path)
        label = f"プリセット「{instrument_preset_path.stem}」({plugin_id})"
        for track_id in track_ids:
            # SoundCraft はプラグイン ID 切替時のみ load_state を呼ぶため、
            # 一度内蔵音源へ切り替えてから track.load_preset で plugin と state を同時適用する
            client.execute(
                "mix.instrument",
                {"track": track_id, "plugin": "subtractive_synth"},
            )
            client.execute(
                "track.load_preset",
                {"path": str(instrument_preset_path), "tracks": [track_id]},
            )
            if log is not None:
                log(f"トラック {track_id} に {label} を適用しました")
        return

    if not instrument_plugin_id:
        return

    for track_id in track_ids:
        client.execute(
            "mix.instrument",
            {"track": track_id, "plugin": instrument_plugin_id},
        )
        if log is not None:
            log(f"トラック {track_id} に音源 {instrument_plugin_id} を適用しました")


def apply_instrument_to_existing_tracks(
    client: SoundCraftClient,
    *,
    instrument_plugin_id: str | None = None,
    instrument_preset_path: str | Path | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> list[int]:
    """現在開いているセッション内の全インストゥルメンタルトラックへ音源を適用する。"""

    def log(message: str) -> None:
        if log_cb is not None:
            log_cb(message)

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    tracks = list_instrument_tracks(client)
    track_ids = [tid for tid, _ in tracks]
    if not track_ids:
        log("適用対象のインストゥルメンタルトラックが見つかりませんでした。")
        return []

    preset_path = Path(instrument_preset_path).resolve() if instrument_preset_path else None
    apply_instrument_to_tracks(
        client,
        track_ids,
        instrument_plugin_id=instrument_plugin_id,
        instrument_preset_path=preset_path,
        log=log,
    )
    log(f"計 {len(track_ids)} トラックへの音源適用が完了しました。")
    return track_ids


def _apply_track_names_and_instrument(
    client: SoundCraftClient,
    track_ids: list[int],
    custom_names: list[str] | None,
    instrument_plugin_id: str | None,
    instrument_preset_path: Path | None,
    log: Callable[[str], None],
) -> None:
    """作成されたインストゥルメンタルトラック群へ音源/プリセットと名前を適用する。"""
    apply_instrument_to_tracks(
        client,
        track_ids,
        instrument_plugin_id=instrument_plugin_id,
        instrument_preset_path=instrument_preset_path,
        log=log,
    )
    for idx, track_id in enumerate(track_ids):
        if custom_names and idx < len(custom_names):
            _safe_rename_track(client, track_id, custom_names[idx], log)


def import_project_assets(
    client: SoundCraftClient,
    flac_path: str | Path,
    sketch_midi_path: str | Path,
    arrange_midi_path: str | Path,
    *,
    target_bpm: float | None = None,
    instrument_plugin_id: str | None = None,
    instrument_preset_path: str | Path | None = None,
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

    preset_path = Path(instrument_preset_path).resolve() if instrument_preset_path else None

    log(f"スケッチ MIDI をインポート中: {sketch_midi.name}")
    sketch_res = client.execute("file.import_midi", {"path": str(sketch_midi), "at": 0})
    sketch_tracks = [int(tid) for tid in sketch_res.get("tracks", [])]
    log(f"スケッチ用インストゥルメンタルトラックを作成: {sketch_tracks}")
    _apply_track_names_and_instrument(
        client,
        sketch_tracks,
        sketch_track_names,
        instrument_plugin_id,
        preset_path,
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
        preset_path,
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
