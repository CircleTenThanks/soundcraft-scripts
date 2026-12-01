"""素材インポート（マルチ形式メディア対応）および MIDI テンポ・トラックカラー制御ロジック。"""

from __future__ import annotations

import colorsys
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import mido

from scripts.common.soundcraft_client import SoundCraftClient, SoundCraftError

AUDIO_EXTENSIONS = {".flac", ".wav", ".aiff", ".aif", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
MIDI_EXTENSIONS = {".mid", ".midi"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}

# 視認性の高い 20 色パレット (RGB)
TRACK_COLOR_PALETTE: tuple[tuple[int, int, int], ...] = (
    (66, 133, 244),  # Blue
    (234, 67, 53),  # Red
    (52, 168, 83),  # Green
    (251, 188, 5),  # Amber
    (171, 71, 188),  # Purple
    (0, 172, 193),  # Cyan
    (255, 112, 67),  # Deep Orange
    (124, 179, 66),  # Light Green
    (92, 107, 192),  # Indigo
    (236, 64, 122),  # Pink
    (38, 166, 154),  # Teal
    (255, 167, 38),  # Orange
    (141, 110, 99),  # Brown
    (120, 144, 156),  # Blue Grey
    (41, 182, 246),  # Light Blue
    (156, 204, 101),  # Lime
    (255, 202, 40),  # Yellow
    (126, 87, 194),  # Deep Purple
    (239, 83, 80),  # Coral
    (38, 198, 218),  # Aqua
)


def detect_media_kind(path: str | Path) -> str:
    """ファイル拡張子から取り込み種別 ('audio' | 'midi' | 'video' | 'unknown') を判定する。"""
    ext = Path(path).suffix.lower()
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in MIDI_EXTENSIONS:
        return "midi"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    return "unknown"


@dataclass(frozen=True)
class MidiTrackInfo:
    """MIDI ファイル内のノートを含むトラック情報。"""

    index: int
    name: str
    note_count: int


@dataclass(frozen=True)
class MidiFileInfo:
    """MIDI ファイルから抽出したトラック情報。"""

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


@dataclass(frozen=True)
class MediaImportSpec:
    """マルチ形式メディアインポートの 1 ファイル指定。"""

    path: Path
    track_names: list[str]


@dataclass(frozen=True)
class MultiImportResult:
    """マルチ形式メディアインポートの反映結果。"""

    audio_tracks: list[int]
    midi_tracks: list[int]
    video_tracks: list[int]


def inspect_midi_file(midi_path: str | Path) -> MidiFileInfo:
    """MIDI ファイル内のノートを含むトラック一覧を読み取る。"""
    path = Path(midi_path)
    if not path.is_file():
        raise FileNotFoundError(f"MIDI ファイルが見つかりません: {path}")

    midi = mido.MidiFile(path)
    tracks_info: list[MidiTrackInfo] = []

    for idx, track in enumerate(midi.tracks):
        note_count = sum(1 for msg in track if msg.type == "note_on" and msg.velocity > 0)
        if note_count > 0:
            track_name = track.name.strip() if track.name else f"Track {idx}"
            tracks_info.append(MidiTrackInfo(index=idx, name=track_name, note_count=note_count))

    if not tracks_info:
        tracks_summary = "ノート付きトラックなし"
    else:
        items = ", ".join(f"{t.name} ({t.note_count} notes)" for t in tracks_info)
        tracks_summary = f"{len(tracks_info)} トラック: {items}"

    return MidiFileInfo(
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
    instrument_plugin_id: str | None = None,
    instrument_preset_path: str | Path | None = None,
    audio_track_name: str | None = None,
    sketch_track_names: list[str] | None = None,
    arrange_track_names: list[str] | None = None,
    audio_volume_db: float = -20.0,
    midi_volume_db: float = 0.0,
    log_cb: Callable[[str], None] | None = None,
) -> ImportResult:
    """FLAC とスケッチ/アレンジ 2 つの MIDI を SoundCraft へ反映する。

    - FLAC: 新規オーディオトラックへインポート
    - スケッチ MIDI: 新規インストゥルメンタルトラック群へインポート
    - アレンジ MIDI: 新規インストゥルメンタルトラック群へインポート
    - 音源・トラック名: 指定があれば mix.instrument / track.rename で反映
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
    for tid in audio_tracks:
        client.execute("mix.volume", {"tracks": [tid], "db": float(audio_volume_db)})
        log(f"オーディオトラック {tid} の音量を {audio_volume_db:+.1f} dB に設定しました。")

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
    if abs(float(midi_volume_db)) > 1e-6:
        for tid in sketch_tracks + arrange_tracks:
            client.execute("mix.volume", {"tracks": [tid], "db": float(midi_volume_db)})
        log(
            f"MIDI トラック {sketch_tracks + arrange_tracks} の音量を "
            f"{midi_volume_db:+.1f} dB に設定しました。"
        )

    assign_unique_track_colors(
        client,
        [*audio_tracks, *sketch_tracks, *arrange_tracks],
        log_cb=log,
    )
    log("SoundCraft への反映が完了しました。")
    return ImportResult(
        audio_tracks=audio_tracks,
        sketch_tracks=sketch_tracks,
        arrange_tracks=arrange_tracks,
    )


def _collect_used_track_colors(
    client: SoundCraftClient,
    exclude_ids: set[int],
) -> set[tuple[int, int, int]]:
    """既存トラックの現在の RGB カラーを track.save_preset 経由で収集する。"""
    used: set[tuple[int, int, int]] = set()
    try:
        session = client.session_inspect("summary")
    except SoundCraftError:
        return used

    tracks = [
        int(t["id"])
        for t in session.get("tracks", [])
        if "id" in t and t.get("kind") not in {"master", "vca"} and int(t["id"]) not in exclude_ids
    ]
    if not tracks:
        return used

    with tempfile.TemporaryDirectory(prefix="sc_colors_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for tid in tracks:
            out_path = tmp_root / f"tr_{tid}.json"
            try:
                client.execute("track.save_preset", {"track": tid, "path": str(out_path)})
                data = json.loads(out_path.read_text(encoding="utf-8"))
                col = data.get("color")
                if isinstance(col, list) and len(col) == 3:
                    used.add((int(col[0]), int(col[1]), int(col[2])))
            except (SoundCraftError, OSError, ValueError, TypeError):
                continue
    return used


def _pick_distinct_color(used: set[tuple[int, int, int]]) -> tuple[int, int, int]:
    """既存使用色と重複しない RGB カラーを選出する。"""
    for rgb in TRACK_COLOR_PALETTE:
        if rgb not in used:
            return rgb

    # 全パレット使用済み時は、既存色から最も離れた色相・明度を生成する
    best_rgb = (100, 180, 240)
    best_dist = -1.0
    for step in range(36):
        hue = (step * 0.61803398875) % 1.0
        r_f, g_f, b_f = colorsys.hsv_to_rgb(hue, 0.72, 0.90)
        cand = (int(round(r_f * 255)), int(round(g_f * 255)), int(round(b_f * 255)))
        if cand in used:
            continue
        min_d = min(
            (cand[0] - u[0]) ** 2 + (cand[1] - u[1]) ** 2 + (cand[2] - u[2]) ** 2 for u in used
        )
        if min_d > best_dist:
            best_dist = float(min_d)
            best_rgb = cand
    return best_rgb


def assign_unique_track_colors(
    client: SoundCraftClient,
    track_ids: list[int],
    *,
    log_cb: Callable[[str], None] | None = None,
) -> dict[int, tuple[int, int, int]]:
    """指定された各トラックへ既存トラックと重複しない固有 RGB カラーを設定する。"""
    if not track_ids:
        return {}

    unique_ids = list(dict.fromkeys(int(tid) for tid in track_ids))
    used = _collect_used_track_colors(client, set(unique_ids))
    assigned: dict[int, tuple[int, int, int]] = {}

    for tid in unique_ids:
        rgb = _pick_distinct_color(used)
        used.add(rgb)
        try:
            client.execute("track.color", {"tracks": [tid], "color": list(rgb)})
            assigned[tid] = rgb
            if log_cb is not None:
                log_cb(f"トラック {tid} に固有カラー RGB{list(rgb)} を設定しました。")
        except SoundCraftError as exc:
            if log_cb is not None:
                log_cb(f"警告: トラック {tid} のカラー設定に失敗しました: {exc}")
    return assigned


def _extract_imported_track_ids(res: object) -> list[int]:
    """file.import_* の応答 JSON から新規作成されたトラック ID 一覧を取り出す。"""
    if not isinstance(res, dict):
        return []
    if isinstance(res.get("tracks"), list):
        return [int(tid) for tid in res["tracks"]]
    if isinstance(res.get("imported"), list):
        return [
            int(item["track"])
            for item in res["imported"]
            if isinstance(item, dict) and "track" in item
        ]
    return []


def import_media_assets(
    client: SoundCraftClient,
    items: list[MediaImportSpec],
    *,
    instrument_plugin_id: str | None = None,
    instrument_preset_path: str | Path | None = None,
    audio_volume_db: float = -20.0,
    midi_volume_db: float = 0.0,
    log_cb: Callable[[str], None] | None = None,
) -> MultiImportResult:
    """任意個数の音声・MIDI・動画ファイルを拡張子に応じた適切なトラックへ取り込む。"""

    def log(message: str) -> None:
        if log_cb is not None:
            log_cb(message)

    if not items:
        raise ValueError("インポート対象のファイルが指定されていません。")

    resolved_items: list[tuple[str, MediaImportSpec, Path]] = []
    for spec in items:
        path = Path(spec.path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"ファイルが存在しません: {path}")
        kind = detect_media_kind(path)
        if kind == "unknown":
            raise ValueError(f"未対応のファイル形式です: {path.name}")
        resolved_items.append((kind, spec, path))

    log(f"SoundCraft (port={client.port}) へ接続確認中...")
    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")
    session = client.session_inspect("summary")
    log(f"接続成功: セッション「{session.get('name', 'Untitled')}」")

    preset_path = Path(instrument_preset_path).resolve() if instrument_preset_path else None
    audio_tracks: list[int] = []
    midi_tracks: list[int] = []
    video_tracks: list[int] = []
    created_all: list[int] = []

    for kind, spec, path in resolved_items:
        if kind == "audio":
            log(f"音声ファイルをインポート中: {path.name}")
            res = client.execute("file.import_audio", {"path": str(path), "at": 0})
            tids = _extract_imported_track_ids(res)
            for idx, tid in enumerate(tids):
                if idx < len(spec.track_names) and spec.track_names[idx].strip():
                    _safe_rename_track(client, tid, spec.track_names[idx], log)
                client.execute("mix.volume", {"tracks": [tid], "db": float(audio_volume_db)})
                log(f"オーディオトラック {tid} の音量を {audio_volume_db:+.1f} dB に設定しました。")
            audio_tracks.extend(tids)
            created_all.extend(tids)

        elif kind == "midi":
            log(f"MIDI ファイルをインポート中: {path.name}")
            res = client.execute("file.import_midi", {"path": str(path), "at": 0})
            tids = _extract_imported_track_ids(res)
            log(f"インストゥルメンタルトラックを作成: {tids}")
            _apply_track_names_and_instrument(
                client,
                tids,
                spec.track_names,
                instrument_plugin_id,
                preset_path,
                log,
            )
            if abs(float(midi_volume_db)) > 1e-6:
                for tid in tids:
                    client.execute("mix.volume", {"tracks": [tid], "db": float(midi_volume_db)})
                log(f"MIDI トラック {tids} の音量を {midi_volume_db:+.1f} dB に設定しました。")
            midi_tracks.extend(tids)
            created_all.extend(tids)

        elif kind == "video":
            log(f"動画ファイルをインポート中: {path.name}")
            res = client.execute("file.import_video", {"path": str(path), "at": 0})
            tids = _extract_imported_track_ids(res)
            if tids:
                # 動画取り込みで作成されたトラックのリネームと、オーディオトラックへの音量適用
                post_session = client.session_inspect("summary")
                kind_by_id = {
                    int(t["id"]): str(t.get("kind", ""))
                    for t in post_session.get("tracks", [])
                    if "id" in t
                }
                for idx, tid in enumerate(tids):
                    if idx < len(spec.track_names) and spec.track_names[idx].strip():
                        _safe_rename_track(client, tid, spec.track_names[idx], log)
                    if kind_by_id.get(tid) == "audio":
                        client.execute(
                            "mix.volume", {"tracks": [tid], "db": float(audio_volume_db)}
                        )
                        log(
                            f"動画音声トラック {tid} の音量を "
                            f"{audio_volume_db:+.1f} dB に設定しました。"
                        )
            video_tracks.extend(tids)
            created_all.extend(tids)

    assign_unique_track_colors(client, created_all, log_cb=log)
    log("SoundCraft へのマルチ素材反映が完了しました。")
    return MultiImportResult(
        audio_tracks=audio_tracks,
        midi_tracks=midi_tracks,
        video_tracks=video_tracks,
    )
