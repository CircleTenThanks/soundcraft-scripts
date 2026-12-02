"""Cubase 同等クオンタイズ調整・重複除去・サステイン最適化・5 本指音域整理モジュール。"""

from __future__ import annotations

import random
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import mido

from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.chord_analyzer import parse_chord_full
from scripts.project_importer.logic import assign_unique_track_colors
from scripts.project_importer.track_sync import TICKS_PER_QUARTER, WORK_DIR, _parse_tempo_events

GRID_BASE_TICKS: dict[str, int] = {
    "1/1": TICKS_PER_QUARTER * 4,
    "1/2": TICKS_PER_QUARTER * 2,
    "1/4": TICKS_PER_QUARTER,
    "1/8": TICKS_PER_QUARTER // 2,
    "1/16": TICKS_PER_QUARTER // 4,
    "1/32": TICKS_PER_QUARTER // 8,
    "1/64": TICKS_PER_QUARTER // 16,
}


@dataclass(frozen=True)
class QuantizeNote:
    """クオンタイズ・クリーンアップ対象の 1 MIDI ノート。"""

    start_ticks: int
    length_ticks: int
    pitch: int
    velocity: int
    channel: int = 0


@dataclass(frozen=True)
class MidiCCEvent:
    """MIDI コントロールチェンジ (CC#64 等) イベント。"""

    tick: int
    control: int
    value: int
    channel: int = 0


@dataclass(frozen=True)
class QuantizeParams:
    """Cubase Quantize Panel 互換のパラメータ設定。"""

    grid_type: str = "1/16"
    dotted: bool = False
    tuplet_n: int = 0  # 0=Off, 3=Triplet, 5=Quintuplet...
    soft_quantize: bool = False
    strength_pct: float = 100.0
    swing_pct: float = 0.0
    catch_range_ticks: int = 0  # 0=無制限
    safe_range_ticks: int = 0  # 0=保護なし
    rough_ticks: int = 0  # 0=ランダム揺らぎなし
    length_quantize: bool = False
    seed: int = 42


@dataclass
class MidiTrackData:
    """トラック全体のノート・CC・メタ情報。"""

    track_id: int
    track_name: str
    ticks_per_beat: int
    notes: list[QuantizeNote] = field(default_factory=list)
    cc_events: list[MidiCCEvent] = field(default_factory=list)
    other_meta: list[Any] = field(default_factory=list)


def compute_grid_ticks(grid_type: str, *, dotted: bool = False, tuplet_n: int = 0) -> float:
    """音価・付点・連符から 1 グリッドあたりの tick 幅を算出する。"""
    base = float(GRID_BASE_TICKS.get(grid_type, TICKS_PER_QUARTER // 4))
    if dotted:
        base *= 1.5
    if tuplet_n >= 2:
        # 連符: 例 3連符なら 2 つ分の長さを 3 等分する
        normal_pair = 2.0
        if tuplet_n == 5 or tuplet_n == 7:
            normal_pair = 4.0
        base = (base * normal_pair) / float(tuplet_n)
    return max(1.0, base)


def build_grid_preview_positions(
    beats_per_bar: int,
    params: QuantizeParams,
) -> list[float]:
    """UI の小節内グリッドプレビュー用の正規化位置 (0.0 .. 1.0) リストを返す。"""
    bar_ticks = float(max(1, beats_per_bar) * TICKS_PER_QUARTER)
    step = compute_grid_ticks(params.grid_type, dotted=params.dotted, tuplet_n=params.tuplet_n)
    swing_ratio = max(0.0, min(1.0, params.swing_pct / 100.0))

    positions: list[float] = []
    idx = 0
    while True:
        pos = idx * step
        if idx % 2 == 1 and swing_ratio > 0.0:
            pos += (step * 0.5) * swing_ratio
        if pos >= bar_ticks - 1e-6:
            break
        positions.append(pos / bar_ticks)
        idx += 1
    return positions


def _nearest_swung_grid_tick(
    tick: int,
    step: float,
    swing_ratio: float,
) -> int:
    """スウィング適用済みの最も近いグリッド tick を返す。"""
    base_idx = round(float(tick) / step)
    best_tick = 0
    best_dist = float("inf")
    for cand_idx in (max(0, base_idx - 1), max(0, base_idx), max(0, base_idx + 1)):
        g_pos = cand_idx * step
        if cand_idx % 2 == 1 and swing_ratio > 0.0:
            g_pos += (step * 0.5) * swing_ratio
        dist = abs(float(tick) - g_pos)
        if dist < best_dist:
            best_dist = dist
            best_tick = round(g_pos)
    return max(0, best_tick)


def apply_cubase_quantize(
    notes: list[QuantizeNote],
    params: QuantizeParams,
) -> list[QuantizeNote]:
    """Cubase 同等のクオンタイズ（強さ・スウィング・キャッチ/セーフ範囲・ラフ・長さ）を適用する。"""
    if not notes:
        return []

    step = compute_grid_ticks(params.grid_type, dotted=params.dotted, tuplet_n=params.tuplet_n)
    swing_ratio = max(0.0, min(1.0, params.swing_pct / 100.0))
    strength = max(0.0, min(1.0, params.strength_pct / 100.0)) if params.soft_quantize else 1.0
    rng = random.Random(params.seed)

    out: list[QuantizeNote] = []
    for note in notes:
        target = _nearest_swung_grid_tick(note.start_ticks, step, swing_ratio)
        dist = abs(note.start_ticks - target)

        new_start = note.start_ticks
        if (params.catch_range_ticks <= 0 or dist <= params.catch_range_ticks) and (
            params.safe_range_ticks <= 0 or dist > params.safe_range_ticks
        ):
            moved = note.start_ticks + (target - note.start_ticks) * strength
            if params.rough_ticks > 0:
                moved += rng.randint(-params.rough_ticks, params.rough_ticks)
            new_start = max(0, round(moved))

        new_len = note.length_ticks
        if params.length_quantize:
            q_len = max(round(step), round(note.length_ticks / step) * round(step))
            new_len = max(1, round(note.length_ticks + (q_len - note.length_ticks) * strength))

        out.append(replace(note, start_ticks=new_start, length_ticks=new_len))

    out.sort(key=lambda n: (n.start_ticks, n.pitch))
    return out


def deduplicate_same_pitch_notes(notes: list[QuantizeNote]) -> tuple[list[QuantizeNote], int]:
    """同じ高さに重複するノートを整理する。

    優先順: 開始が早い (最初) > 長さが長い > ベロシティが大きい。
    """
    if not notes:
        return [], 0

    by_pitch: dict[int, list[QuantizeNote]] = {}
    for n in notes:
        by_pitch.setdefault(n.pitch, []).append(n)

    kept: list[QuantizeNote] = []
    removed = 0
    for pitch_notes in by_pitch.values():
        ordered = sorted(
            pitch_notes,
            key=lambda n: (n.start_ticks, -n.length_ticks, -n.velocity),
        )
        accepted: list[QuantizeNote] = []
        for cur in ordered:
            if accepted:
                prev = accepted[-1]
                prev_end = prev.start_ticks + prev.length_ticks
                if cur.start_ticks < prev_end:
                    removed += 1
                    continue
            accepted.append(cur)
        kept.extend(accepted)

    kept.sort(key=lambda n: (n.start_ticks, n.pitch))
    return kept, removed


def _extract_sustain_intervals(cc_events: list[MidiCCEvent]) -> list[tuple[int, int]]:
    """既存 CC#64 イベントからペダルが踏まれている区間 [(on_tick, off_tick), ...] を抽出する。"""
    sustain_ev = sorted((e for e in cc_events if e.control == 64), key=lambda e: e.tick)
    intervals: list[tuple[int, int]] = []
    on_tick: int | None = None
    for ev in sustain_ev:
        if ev.value >= 64 and on_tick is None:
            on_tick = ev.tick
        elif ev.value < 64 and on_tick is not None:
            if ev.tick > on_tick:
                intervals.append((on_tick, ev.tick))
            on_tick = None
    if on_tick is not None:
        intervals.append((on_tick, 10**9))
    return intervals


def optimize_sustain_and_note_lengths(
    notes: list[QuantizeNote],
    cc_events: list[MidiCCEvent],
    *,
    max_note_ticks: int = TICKS_PER_QUARTER // 4,
    group_window_ticks: int = 30,
) -> tuple[list[QuantizeNote], list[MidiCCEvent], int]:
    """サステイン (CC#64) 併用により 16 分音符限度でノートを短縮する（既存 CC#64 競合回避）。"""
    if not notes:
        return [], list(cc_events), 0

    limit_ticks = max(60, int(max_note_ticks))
    existing_sustain = _extract_sustain_intervals(cc_events)
    existing_offs = sorted(ev.tick for ev in cc_events if ev.control == 64 and ev.value < 64)
    non_sustain_cc = [ev for ev in cc_events if ev.control != 64]

    # 同時発音グループ化
    ordered = sorted(notes, key=lambda n: (n.start_ticks, n.pitch))
    groups: list[list[QuantizeNote]] = []
    for n in ordered:
        if groups and abs(n.start_ticks - groups[-1][0].start_ticks) <= group_window_ticks:
            groups[-1].append(n)
        else:
            groups.append([n])

    out_notes: list[QuantizeNote] = []
    new_sustain_intervals: list[tuple[int, int]] = list(existing_sustain)
    shortened_count = 0

    for g_idx, grp in enumerate(groups):
        grp_start = grp[0].start_ticks
        next_grp_start = groups[g_idx + 1][0].start_ticks if g_idx + 1 < len(groups) else 10**9
        # グループ内で持続させたいターゲット終了位置
        max_orig_end = max(n.start_ticks + n.length_ticks for n in grp)
        has_long_note = any(n.length_ticks > limit_ticks for n in grp)

        # 既存ペダル OFF イベントがノート保持途中に存在するなら、競合・音切れを防ぐため短縮を控える
        off_during_hold = any(grp_start < off_t < max_orig_end for off_t in existing_offs)
        covered_by_existing = any(s <= grp_start and max_orig_end <= e for s, e in existing_sustain)

        if has_long_note and not off_during_hold:
            if not covered_by_existing:
                # 次の発音グループと重ならない範囲までサステイン ON/OFF を付与
                ped_end = min(max_orig_end, next_grp_start - 10)
                if ped_end > grp_start + limit_ticks:
                    new_sustain_intervals.append((grp_start, ped_end))
                else:
                    ped_end = 0
            else:
                ped_end = max_orig_end

            if covered_by_existing or ped_end > grp_start + limit_ticks:
                for n in grp:
                    if n.length_ticks > limit_ticks:
                        out_notes.append(replace(n, length_ticks=limit_ticks))
                        shortened_count += 1
                    else:
                        out_notes.append(n)
                continue

        out_notes.extend(grp)

    # 重複・隣接するサステイン区間を整理して CC#64 イベントへ戻す
    merged_intervals: list[tuple[int, int]] = []
    for s, e in sorted(new_sustain_intervals):
        if s >= e:
            continue
        if merged_intervals and s <= merged_intervals[-1][1] + 5:
            ps, pe = merged_intervals[-1]
            # 既存踏み替え境界は尊重して完全には潰さない（新規追加分同士のみ結合）
            if (s, e) not in existing_sustain and (ps, pe) not in existing_sustain:
                merged_intervals[-1] = (ps, max(pe, e))
                continue
        merged_intervals.append((s, e))

    merged_cc: list[MidiCCEvent] = list(non_sustain_cc)
    for s, e in merged_intervals:
        merged_cc.append(MidiCCEvent(tick=max(0, s), control=64, value=127))
        if e < 10**8:
            merged_cc.append(MidiCCEvent(tick=max(0, e), control=64, value=0))

    merged_cc.sort(key=lambda e: (e.tick, e.control, e.value))
    out_notes.sort(key=lambda n: (n.start_ticks, n.pitch))
    return out_notes, merged_cc, shortened_count


def _chord_tone_priority(
    pitch: int,
    chord_name: str | None,
    is_highest: bool,
    is_lowest: bool,
) -> float:
    """5 音超過時の残存優先度を返す（低いほど削除されやすい）。"""
    score = 0.0
    if is_highest:
        score += 100.0  # トップメロディ保護
    if is_lowest:
        score += 50.0  # ベース音保護

    if chord_name:
        root_pc, suf, bass_pc = parse_chord_full(chord_name)
        pc = pitch % 12
        rel = (pc - root_pc) % 12
        is_minor = suf.startswith("m") and not suf.startswith("maj")
        third = 3 if is_minor else 4
        if bass_pc is not None and pc == bass_pc:
            score += 40.0
        elif rel == 0:
            score += 30.0
        elif rel == third:
            score += 35.0  # 長短を決定する 3 度を最優先保護
        elif ("7" in suf or "maj7" in suf) and rel in {10, 11}:
            score += 28.0
        elif rel == 7:
            score += 12.0  # 5 度は省略しやすい
        else:
            score += 5.0
    return score


def fold_octave_and_limit_polyphony(
    notes: list[QuantizeNote],
    *,
    chord_at_tick: Callable[[int], str | None] | None = None,
    max_voices: int = 5,
    group_window_ticks: int = 30,
) -> tuple[list[QuantizeNote], int, int]:
    """同時発音ノートを 1 オクターブ範囲へ折り畳み（競合時は削除）、最大 5 音へ整理する。

    Returns:
        (整理後ノート列, オクターブ移動数, 削除数)
    """
    if not notes:
        return [], 0, 0

    ordered = sorted(notes, key=lambda n: (n.start_ticks, n.pitch))
    groups: list[list[QuantizeNote]] = []
    for n in ordered:
        if groups and abs(n.start_ticks - groups[-1][0].start_ticks) <= group_window_ticks:
            groups[-1].append(n)
        else:
            groups.append([n])

    out: list[QuantizeNote] = []
    moved_count = 0
    deleted_count = 0

    for grp in groups:
        if len(grp) <= 1:
            out.extend(grp)
            continue

        # 最も多くのノートが自然に収まる 12 半音ウィンドウ [best_low, best_low + 11] を決定
        pitches = [n.pitch for n in grp]
        min_p, max_p = min(pitches), max(pitches)
        best_low = min_p
        best_in_count = -1
        for low in range(max(0, min_p), min(116, max_p + 1)):
            hi = low + 11
            cnt = sum(1 for p in pitches if low <= p <= hi)
            if cnt > best_in_count:
                best_in_count = cnt
                best_low = low
        best_hi = best_low + 11

        in_range: list[QuantizeNote] = [n for n in grp if best_low <= n.pitch <= best_hi]
        existing_pitches = {n.pitch for n in in_range}

        for n in grp:
            if best_low <= n.pitch <= best_hi:
                continue
            cand_pitch = n.pitch
            while cand_pitch < best_low:
                cand_pitch += 12
            while cand_pitch > best_hi:
                cand_pitch -= 12

            if best_low <= cand_pitch <= best_hi and cand_pitch not in existing_pitches:
                in_range.append(replace(n, pitch=cand_pitch))
                existing_pitches.add(cand_pitch)
                moved_count += 1
            else:
                # 範囲外かつ移動先で既に音と競合する、または収まらない場合は削除
                deleted_count += 1

        # 同時発音数が max_voices (5) を超える場合、コードを考慮して支障がない音を削除
        if len(in_range) > max_voices:
            chord_name = chord_at_tick(grp[0].start_ticks) if chord_at_tick else None
            in_range.sort(key=lambda n: n.pitch)
            low_p = in_range[0].pitch
            high_p = in_range[-1].pitch
            # 同ピッチクラスのオクターブ重複にはペナルティ
            pc_counts: dict[int, int] = {}
            for n in in_range:
                pc_counts[n.pitch % 12] = pc_counts.get(n.pitch % 12, 0) + 1

            scored = []
            for n in in_range:
                pr = _chord_tone_priority(
                    n.pitch,
                    chord_name,
                    is_highest=(n.pitch == high_p),
                    is_lowest=(n.pitch == low_p),
                )
                if pc_counts[n.pitch % 12] > 1 and n.pitch not in {low_p, high_p}:
                    pr -= 20.0
                scored.append((pr, n))

            scored.sort(key=lambda x: x[0], reverse=True)
            kept = [n for _, n in scored[:max_voices]]
            deleted_count += len(in_range) - len(kept)
            in_range = kept

        out.extend(in_range)

    out.sort(key=lambda n: (n.start_ticks, n.pitch))
    return out, moved_count, deleted_count


def export_track_midi_data(
    client: SoundCraftClient,
    track_id: int,
) -> MidiTrackData:
    """SoundCraft から指定トラックを SMF 書き出ししてノートと CC#64 を読み取る。"""
    client.ensure_connected()
    tr = client.track_inspect(track_id)
    tr_name = str(tr.get("name", f"Track {track_id}"))

    with tempfile.TemporaryDirectory(prefix="sc_q_") as td:
        mid_path = Path(td) / f"tr_{track_id}.mid"
        client.execute("file.export_midi", {"path": str(mid_path), "tracks": [track_id]})
        mid = mido.MidiFile(str(mid_path))

    notes: list[QuantizeNote] = []
    cc_events: list[MidiCCEvent] = []
    active: dict[tuple[int, int], list[tuple[int, int]]] = {}

    for track in mid.tracks:
        abs_tick = 0
        for msg in track:
            abs_tick += int(msg.time)
            if msg.type == "note_on" and msg.velocity > 0:
                active.setdefault((msg.channel, msg.note), []).append((abs_tick, int(msg.velocity)))
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                stack = active.get((msg.channel, msg.note))
                if stack:
                    st, vel = stack.pop(0)
                    notes.append(
                        QuantizeNote(
                            start_ticks=st,
                            length_ticks=max(1, abs_tick - st),
                            pitch=int(msg.note),
                            velocity=vel,
                            channel=int(msg.channel),
                        )
                    )
            elif msg.type == "control_change":
                cc_events.append(
                    MidiCCEvent(
                        tick=abs_tick,
                        control=int(msg.control),
                        value=int(msg.value),
                        channel=int(msg.channel),
                    )
                )

    notes.sort(key=lambda n: (n.start_ticks, n.pitch))
    return MidiTrackData(
        track_id=track_id,
        track_name=tr_name,
        ticks_per_beat=int(mid.ticks_per_beat or TICKS_PER_QUARTER),
        notes=notes,
        cc_events=cc_events,
    )


def write_midi_data_to_file(
    data: MidiTrackData,
    notes: list[QuantizeNote],
    cc_events: list[MidiCCEvent],
    out_path: str | Path,
) -> Path:
    """整理後のノートと CC イベントを SMF (.mid) として保存する。"""
    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    mid = mido.MidiFile(ticks_per_beat=TICKS_PER_QUARTER)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage("track_name", name=data.track_name, time=0))

    raw_msgs: list[tuple[int, int, mido.Message]] = []
    for cc in cc_events:
        raw_msgs.append(
            (
                max(0, cc.tick),
                0,
                mido.Message(
                    "control_change",
                    channel=cc.channel,
                    control=cc.control,
                    value=max(0, min(127, cc.value)),
                    time=0,
                ),
            )
        )
    for n in notes:
        raw_msgs.append(
            (
                max(0, n.start_ticks),
                1,
                mido.Message(
                    "note_on",
                    channel=n.channel,
                    note=max(0, min(127, n.pitch)),
                    velocity=max(1, min(127, n.velocity)),
                    time=0,
                ),
            )
        )
        raw_msgs.append(
            (
                max(1, n.start_ticks + max(1, n.length_ticks)),
                2,
                mido.Message(
                    "note_off",
                    channel=n.channel,
                    note=max(0, min(127, n.pitch)),
                    velocity=0,
                    time=0,
                ),
            )
        )

    raw_msgs.sort(key=lambda x: (x[0], x[1]))
    last_tick = 0
    for tick, _, msg in raw_msgs:
        delta = max(0, tick - last_tick)
        tr.append(msg.copy(time=delta))
        last_tick = tick

    tr.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(str(out))
    return out


def apply_quantized_midi_to_soundcraft(
    client: SoundCraftClient,
    src_data: MidiTrackData,
    notes: list[QuantizeNote],
    cc_events: list[MidiCCEvent],
    *,
    new_track_name: str | None = None,
    mute_source: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> int:
    """整理・クオンタイズ済み MIDI を CC#64 ごと新規トラックとして SoundCraft へ反映する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    out_mid = WORK_DIR / f"quantized_{src_data.track_id}.mid"
    write_midi_data_to_file(src_data, notes, cc_events, out_mid)

    res = client.execute("file.import_midi", {"path": str(out_mid), "at": 0})
    created = [int(t) for t in res.get("tracks", [])] if isinstance(res, dict) else []
    if not created:
        raise RuntimeError("file.import_midi でトラックが作成されませんでした。")
    new_tid = created[0]

    target_name = (new_track_name or "").strip() or f"{src_data.track_name} (Quantized)"
    client.execute("track.rename", {"track": new_tid, "name": target_name})
    assign_unique_track_colors(client, [new_tid], log_cb=log)

    if mute_source:
        client.execute("mix.mute", {"tracks": [src_data.track_id], "value": True})
        log(f"元トラック (id:{src_data.track_id}) をミュートしました。")

    log(
        f"クオンタイズ・整理済み MIDI をトラック「{target_name}」(id:{new_tid}) "
        f"へ反映しました (notes={len(notes)}, cc={len(cc_events)})。"
    )
    return new_tid


def build_session_chord_lookup(
    client: SoundCraftClient,
) -> Callable[[int], str | None]:
    """SoundCraft の Markers 2 (コードマーカー) から tick 位置のコード名を引く関数を返す。"""
    session = client.session_inspect("full")
    sr = int(session.get("sample_rate", 48000))
    tempo_events = _parse_tempo_events(session)
    markers = sorted(
        (
            m
            for m in session.get("markers", [])
            if isinstance(m, dict) and not str(m.get("name", "")).startswith("Key:")
        ),
        key=lambda m: int(m.get("start", 0)),
    )
    if not markers:
        return lambda _tick: None

    # sample -> beat -> tick 変換用に簡易テーブルを作成
    from scripts.project_importer.track_sync import _sample_to_beats

    chord_points: list[tuple[int, str]] = []
    for m in markers:
        beats = _sample_to_beats(int(m.get("start", 0)), tempo_events, sr)
        chord_points.append((round(beats * TICKS_PER_QUARTER), str(m.get("name", ""))))

    def lookup(tick: int) -> str | None:
        found: str | None = None
        for t_pos, cname in chord_points:
            if t_pos <= tick:
                found = cname
            else:
                break
        return found

    return lookup
