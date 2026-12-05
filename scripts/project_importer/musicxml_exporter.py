"""確定テンポ・拍子・調・コード・左右手 MIDI から MusicXML (4.0) を生成するモジュール。"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.common.midi_utils import (
    DEFAULT_TICKS_PER_QUARTER,
    get_session_meter,
    parse_tempo_events_from_session,
)
from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.engraving_theory import (
    DynamicExpressionPlan,
    MeasureAccidentalTracker,
    compute_beam_tags_for_sequence,
    estimate_dynamics_and_wedges,
    estimate_phrase_slurs,
    spell_midi_pitch,
    split_contrapuntal_measure_voices,
    synthesize_missing_pedals,
)
from scripts.project_importer.hand_splitter import (
    HandNote,
    fetch_track_notes_for_split,
    split_notes_two_hands,
)

DIVISIONS_PER_QUARTER = 48  # 4分音符=48 (16分=12, 32分=6, 64分=3, 8分3連=16, 16分3連=8, 32分3連=4)

_KEY_TO_FIFTHS: dict[str, tuple[int, str]] = {
    "C": (0, "major"),
    "G": (1, "major"),
    "D": (2, "major"),
    "A": (3, "major"),
    "E": (4, "major"),
    "B": (5, "major"),
    "F#": (6, "major"),
    "Gb": (-6, "major"),
    "F": (-1, "major"),
    "Bb": (-2, "major"),
    "Eb": (-3, "major"),
    "Ab": (-4, "major"),
    "Db": (-5, "major"),
    "Cb": (-7, "major"),
    "C#": (7, "major"),
    "Am": (0, "minor"),
    "Em": (1, "minor"),
    "Bm": (2, "minor"),
    "F#m": (3, "minor"),
    "C#m": (4, "minor"),
    "G#m": (5, "minor"),
    "D#m": (6, "minor"),
    "Ebm": (-6, "minor"),
    "Dm": (-1, "minor"),
    "Gm": (-2, "minor"),
    "Cm": (-3, "minor"),
    "Fm": (-4, "minor"),
    "Bbm": (-5, "minor"),
    "Abm": (-7, "minor"),
}

_NOTE_SPELL_SHARP: list[tuple[str, int]] = [
    ("C", 0),
    ("C", 1),
    ("D", 0),
    ("D", 1),
    ("E", 0),
    ("F", 0),
    ("F", 1),
    ("G", 0),
    ("G", 1),
    ("A", 0),
    ("A", 1),
    ("B", 0),
]

_NOTE_SPELL_FLAT: list[tuple[str, int]] = [
    ("C", 0),
    ("D", -1),
    ("D", 0),
    ("E", -1),
    ("E", 0),
    ("F", 0),
    ("G", -1),
    ("G", 0),
    ("A", -1),
    ("A", 0),
    ("B", -1),
    ("B", 0),
]

# (divisions単位の長さ, MusicXML type名, dot有無, normal_notes, actual_notes)
_DURATION_TABLE: list[tuple[int, str, bool, int, int]] = [
    (192, "whole", False, 1, 1),
    (144, "half", True, 1, 1),
    (96, "half", False, 1, 1),
    (72, "quarter", True, 1, 1),
    (48, "quarter", False, 1, 1),
    (36, "eighth", True, 1, 1),
    (32, "quarter", False, 2, 3),  # 4分3連
    (24, "eighth", False, 1, 1),
    (18, "16th", True, 1, 1),
    (16, "eighth", False, 2, 3),  # 8分3連
    (12, "16th", False, 1, 1),
    (9, "32nd", True, 1, 1),
    (8, "16th", False, 2, 3),  # 16分3連
    (6, "32nd", False, 1, 1),
    (4, "32nd", False, 2, 3),  # 32分3連
    (3, "64th", False, 1, 1),
    (2, "64th", False, 2, 3),  # 64分3連
]

_CHORD_RE = re.compile(r"^([A-G])([#b]?)(.*?)(?:/([A-G][#b]?))?$")


@dataclass(slots=True)
class ScoreNote:
    """楽譜出力用の量子化済みノート。"""

    start_tick: int
    duration_tick: int
    pitch: int
    velocity: int
    staff: int  # 1=RH, 2=LH


@dataclass(slots=True)
class PedalEvent:
    """CC#64 サステインペダルイベント。"""

    tick: int
    is_down: bool


@dataclass(slots=True)
class ChordEvent:
    """コード・調イベント。"""

    tick: int
    chord: str
    key_name: str = ""


@dataclass(slots=True)
class MusicXmlExportResult:
    """MusicXML 書き出し結果のサマリー。"""

    output_path: Path
    measure_count: int
    note_count_rh: int
    note_count_lh: int
    chord_count: int
    pedal_count: int
    tempo_count: int
    key_count: int
    expression_counts: dict[str, int] = field(default_factory=dict)
    preview_lines: list[str] = field(default_factory=list)


def parse_key_signature(key_name: str) -> tuple[int, str]:
    """調名文字列から MusicXML の (fifths, mode) を返す。"""
    cleaned = key_name.strip().replace("♭", "b").replace("♯", "#")
    lower = cleaned.lower()
    if lower.endswith(" major"):
        cleaned = cleaned[:-6].strip()
    elif lower.endswith(" minor"):
        cleaned = f"{cleaned[:-6].strip()}m"
    if cleaned in _KEY_TO_FIFTHS:
        return _KEY_TO_FIFTHS[cleaned]
    return (0, "major")


def _parse_note_token(token: str) -> tuple[str, int] | None:
    cleaned = token.strip().replace("♭", "b").replace("♯", "#")
    if not cleaned or cleaned[0] not in "ABCDEFG":
        return None
    step = cleaned[0]
    alter = 0
    if len(cleaned) >= 2:
        if cleaned[1] == "#":
            alter = 1
        elif cleaned[1] == "b":
            alter = -1
    return step, alter


def _map_chord_kind(suffix: str) -> str:
    s = suffix.strip()
    if not s:
        return "major"
    if s in {"m", "min", "-"}:
        return "minor"
    if s in {"7", "dom7"}:
        return "dominant"
    if s in {"maj7", "M7", "Δ7"}:
        return "major-seventh"
    if s in {"m7", "min7", "-7"}:
        return "minor-seventh"
    if s in {"m7b5", "m7-5", "ø", "ø7"}:
        return "half-diminished"
    if s in {"dim", "o"}:
        return "diminished"
    if s in {"dim7", "o7"}:
        return "diminished-seventh"
    if s in {"aug", "+"}:
        return "augmented"
    if s in {"sus4"}:
        return "suspended-fourth"
    if s in {"sus2"}:
        return "suspended-second"
    if s in {"6"}:
        return "major-sixth"
    if s in {"m6"}:
        return "minor-sixth"
    if s in {"9"}:
        return "dominant-ninth"
    if s in {"maj9", "M9"}:
        return "major-ninth"
    if s in {"m9"}:
        return "minor-ninth"
    if s.startswith(("m(", "m7", "min")):
        return "minor-seventh" if "7" in s else "minor"
    if "maj7" in s or "M7" in s:
        return "major-seventh"
    if "7" in s:
        return "dominant"
    return "major"


def _tick_to_div(tick: int, tpb: int = DEFAULT_TICKS_PER_QUARTER) -> int:
    return int(round((tick * DIVISIONS_PER_QUARTER) / float(max(1, tpb))))


def _detect_musical_expressions(
    src_notes: list[HandNote],
    tpb: int,
) -> tuple[
    list[HandNote],
    list[tuple[int, int, str]],  # (abs_ticks, pitch, kind)
    list[tuple[int, int]],  # (target_abs_ticks, grace_pitch)
    dict[str, int],
]:
    """明らかに装飾音符・アルペジオ・トレモロ/トリル・グリッサンドと判定できる奏法のみ抽出する。"""
    if not src_notes:
        return [], [], [], {}

    ordered = sorted(src_notes, key=lambda n: (n.abs_ticks, n.pitch))
    counts: dict[str, int] = {
        "grace": 0,
        "arpeggio": 0,
        "trill": 0,
        "tremolo": 0,
        "glissando": 0,
    }
    raw_exprs: list[tuple[int, int, str]] = []
    raw_graces: list[tuple[int, int]] = []
    out_notes: list[HandNote] = []

    def _clone(n: HandNote, *, abs_t: int | None = None, len_t: int | None = None) -> HandNote:
        t_val = n.abs_ticks if abs_t is None else abs_t
        l_val = n.length_ticks if len_t is None else max(1, len_t)
        return HandNote(
            note_id=n.note_id,
            clip_index=n.clip_index,
            clip_id=n.clip_id,
            note_index_in_clip=n.note_index_in_clip,
            abs_ticks=t_val,
            start_ticks=t_val,
            length_ticks=l_val,
            pitch=n.pitch,
            velocity=n.velocity,
            hand=n.hand,
            overridden=n.overridden,
        )

    i = 0
    n_len = len(ordered)
    while i < n_len:
        cur = ordered[i]

        # 1. トリル / 2音トレモロ: 4音以上の単音反復 (A, B, A, B, ...)
        if i + 3 < n_len:
            j = i
            p_a = ordered[i].pitch
            p_b = ordered[i + 1].pitch
            if p_a != p_b and 1 <= abs(p_a - p_b) <= 12:
                while j + 1 < n_len:
                    nxt = ordered[j + 1]
                    gap = nxt.abs_ticks - ordered[j].abs_ticks
                    expected_p = p_a if ((j + 1 - i) % 2 == 0) else p_b
                    if (
                        0 < gap <= int(0.18 * tpb)
                        and nxt.pitch == expected_p
                        and ordered[j].length_ticks <= int(0.22 * tpb)
                    ):
                        j += 1
                    else:
                        break
                if j - i + 1 >= 4:
                    total_dur = max(
                        int(0.5 * tpb),
                        (ordered[j].abs_ticks + ordered[j].length_ticks) - cur.abs_ticks,
                    )
                    if abs(p_a - p_b) <= 2:
                        out_notes.append(_clone(cur, len_t=total_dur))
                        raw_exprs.append((cur.abs_ticks, p_a, "trill"))
                        counts["trill"] += 1
                    else:
                        half = max(1, total_dur // 2)
                        out_notes.append(_clone(cur, len_t=half))
                        out_notes.append(
                            _clone(
                                ordered[i + 1], abs_t=cur.abs_ticks + half, len_t=total_dur - half
                            )
                        )
                        raw_exprs.append((cur.abs_ticks, p_a, "trem_start"))
                        raw_exprs.append((cur.abs_ticks + half, p_b, "trem_stop"))
                        counts["tremolo"] += 1
                    i = j + 1
                    continue

        # 2. グリッサンド: 6音以上の超短音が一方向に1〜3半音刻みで1オクターブ以上移動
        if i + 5 < n_len:
            direction = (
                1
                if ordered[i + 1].pitch > cur.pitch
                else (-1 if ordered[i + 1].pitch < cur.pitch else 0)
            )
            if direction != 0:
                j = i
                while j + 1 < n_len:
                    nxt = ordered[j + 1]
                    gap = nxt.abs_ticks - ordered[j].abs_ticks
                    step = (nxt.pitch - ordered[j].pitch) * direction
                    if 0 < gap <= int(0.14 * tpb) and 1 <= step <= 3:
                        j += 1
                    else:
                        break
                span = (ordered[j].pitch - cur.pitch) * direction
                if j - i + 1 >= 6 and span >= 12:
                    last = ordered[j]
                    lead_len = max(int(0.25 * tpb), last.abs_ticks - cur.abs_ticks)
                    out_notes.append(_clone(cur, len_t=lead_len))
                    out_notes.append(_clone(last))
                    raw_exprs.append((cur.abs_ticks, cur.pitch, "gliss_start"))
                    raw_exprs.append((last.abs_ticks, last.pitch, "gliss_stop"))
                    counts["glissando"] += 1
                    i = j + 1
                    continue

        # 3. アルペジオ: 通常の同時和音のヒューマナイズ (微小ズレ) は除外し、
        # 明らかなロール奏法 (合計ズレ>=0.15拍かつ各音0.04〜0.16拍差で持続) のみ変換
        if i + 2 < n_len:
            d0 = ordered[i + 1].pitch - cur.pitch
            direction = 1 if d0 > 0 else (-1 if d0 < 0 else 0)
            if direction != 0:
                j = i
                while j + 1 < n_len:
                    nxt = ordered[j + 1]
                    gap = nxt.abs_ticks - ordered[j].abs_ticks
                    step = (nxt.pitch - ordered[j].pitch) * direction
                    if int(0.04 * tpb) <= gap <= int(0.16 * tpb) and step > 0:
                        j += 1
                    else:
                        break
                if j - i + 1 >= 3:
                    last_start = ordered[j].abs_ticks
                    total_spread = last_start - cur.abs_ticks
                    all_overlap = all(
                        ordered[k].abs_ticks + ordered[k].length_ticks >= last_start
                        for k in range(i, j)
                    )
                    end_tick = max(
                        ordered[k].abs_ticks + ordered[k].length_ticks for k in range(i, j + 1)
                    )
                    chord_len = end_tick - cur.abs_ticks
                    if (
                        total_spread >= int(0.15 * tpb)
                        and all_overlap
                        and chord_len >= int(0.50 * tpb)
                    ):
                        kind = "arp_up" if direction > 0 else "arp_down"
                        for k in range(i, j + 1):
                            out_notes.append(
                                _clone(ordered[k], abs_t=cur.abs_ticks, len_t=chord_len)
                            )
                            raw_exprs.append((cur.abs_ticks, ordered[k].pitch, kind))
                        counts["arpeggio"] += 1
                        i = j + 1
                        continue

        # 4. 装飾音符 (前打音): 16分未満の極短単音 (<=0.16拍差・<=0.20拍長) が
        # 直後の長い音符 (>=0.75拍) へ1〜3半音で接続する場合のみ変換
        if i + 1 < n_len:
            nxt = ordered[i + 1]
            gap = nxt.abs_ticks - cur.abs_ticks
            is_single_before = i == 0 or ordered[i - 1].abs_ticks != cur.abs_ticks
            if (
                is_single_before
                and 0 < gap <= int(0.16 * tpb)
                and cur.length_ticks <= int(0.20 * tpb)
                and nxt.length_ticks >= int(0.75 * tpb)
                and 1 <= abs(nxt.pitch - cur.pitch) <= 3
            ):
                raw_graces.append((nxt.abs_ticks, cur.pitch))
                counts["grace"] += 1
                i += 1
                continue

        out_notes.append(cur)
        i += 1

    return out_notes, raw_exprs, raw_graces, counts


def _quantize_notes_beat_aware(
    src: list[HandNote],
    tpb: int,
    grid: int,
    *,
    allow_triplets: bool,
) -> list[tuple[int, int, int, int]]:
    """拍単位で3連符拍を判定し、通常拍は2進グリッド・3連拍は16div(8分3連)へ量子化する。"""
    beat_len = DIVISIONS_PER_QUARTER  # 48
    raw_items: list[tuple[int, int, int, int]] = []
    triplet_hits_by_beat: dict[int, set[int]] = {}

    for n in src:
        s_raw = max(0, _tick_to_div(n.abs_ticks, tpb))
        d_raw = max(1, _tick_to_div(n.length_ticks, tpb))
        raw_items.append((s_raw, d_raw, int(n.pitch), int(n.velocity)))
        if allow_triplets:
            b_idx = s_raw // beat_len
            in_b = s_raw % beat_len
            trip_dist = min(abs(in_b - 16), abs(in_b - 32))
            bin_dist = min(abs(in_b - k) for k in (0, 12, 24, 36, 48))
            if trip_dist < bin_dist and trip_dist <= 4:
                triplet_hits_by_beat.setdefault(b_idx, set()).add(round(in_b / 16) * 16)

    triplet_beats = {b for b, slots in triplet_hits_by_beat.items() if len(slots) >= 2}

    res: list[tuple[int, int, int, int]] = []
    for s_raw, d_raw, pitch, vel in raw_items:
        b_idx = s_raw // beat_len
        if b_idx in triplet_beats:
            trip_unit = 16
            s_div = max(0, round(s_raw / float(trip_unit)) * trip_unit)
            dur_q = max(trip_unit, round(d_raw / float(trip_unit)) * trip_unit)
            # 3連拍を越える場合は次の拍頭で終端を通常グリッドへ合わせる
            e_raw = s_div + dur_q
            end_beat = e_raw // beat_len
            if end_beat not in triplet_beats and (e_raw % beat_len) != 0:
                e_div = max(s_div + trip_unit, round(e_raw / float(grid)) * grid)
            else:
                e_div = e_raw
            res.append((s_div, e_div, pitch, vel))
        else:
            s_div = max(0, round(s_raw / float(grid)) * grid)
            dur_q = max(grid, round(d_raw / float(grid)) * grid)
            res.append((s_div, s_div + dur_q, pitch, vel))
    return res


def _enforce_playable_hands(
    rh_q: list[tuple[int, int, int, int]],
    lh_q: list[tuple[int, int, int, int]],
    *,
    max_notes_per_hand: int = 5,
    preferred_span: int = 12,
    max_span_semitones: int = 14,
    max_total_notes: int = 8,
) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """片手4〜5指・12半音目標(最大14半音)・両手8音目標へ収まるよう再配分と冗長音整理を行う。"""
    rh_by_t: dict[int, list[tuple[int, int, int, int]]] = {}
    lh_by_t: dict[int, list[tuple[int, int, int, int]]] = {}
    for item in rh_q:
        rh_by_t.setdefault(item[0], []).append(item)
    for item in lh_q:
        lh_by_t.setdefault(item[0], []).append(item)

    all_onsets = sorted(set(rh_by_t) | set(lh_by_t))

    def _thin_hand(
        items: list[tuple[int, int, int, int]],
        *,
        keep_highest: bool,
        target_max_notes: int = max_notes_per_hand,
    ) -> list[tuple[int, int, int, int]]:
        if not items:
            return []
        dedup: dict[int, tuple[int, int, int, int]] = {}
        for it in items:
            p = it[2]
            if p not in dedup or it[3] > dedup[p][3]:
                dedup[p] = it
        ordered = sorted(dedup.values(), key=lambda x: x[2])
        span_limit = preferred_span if len(ordered) >= 4 else max_span_semitones
        if len(ordered) <= target_max_notes and (ordered[-1][2] - ordered[0][2] <= span_limit):
            return ordered

        anchor = ordered[-1] if keep_highest else ordered[0]
        in_reach = [it for it in ordered if abs(anchor[2] - it[2]) <= span_limit]
        if not in_reach:
            in_reach = [anchor]
        if len(in_reach) <= target_max_notes:
            return in_reach

        kept: list[tuple[int, int, int, int]] = [in_reach[0]]
        if in_reach[-1][2] != in_reach[0][2]:
            kept.append(in_reach[-1])
        seen_pcs = {it[2] % 12 for it in kept}
        middle = in_reach[1:-1]
        for it in reversed(middle) if keep_highest else middle:
            if len(kept) >= target_max_notes:
                break
            if it[2] % 12 not in seen_pcs:
                kept.append(it)
                seen_pcs.add(it[2] % 12)
        for it in reversed(middle) if keep_highest else middle:
            if len(kept) >= target_max_notes:
                break
            if it not in kept:
                kept.append(it)
        return sorted(kept, key=lambda x: x[2])

    out_rh: list[tuple[int, int, int, int]] = []
    out_lh: list[tuple[int, int, int, int]] = []

    for t in all_onsets:
        r_list = sorted(rh_by_t.get(t, []), key=lambda x: x[2])
        l_list = sorted(lh_by_t.get(t, []), key=lambda x: x[2])

        # -1. 左右手音域逆転および極端な飛び地 (RHのベース域混入 / LHの超高音域混入) の正規化
        low_rh = [it for it in r_list if it[2] < 48]
        if low_rh:
            r_list = [it for it in r_list if it[2] >= 48]
            l_list = sorted([*l_list, *low_rh], key=lambda x: x[2])

        if r_list and l_list and l_list[0][2] > r_list[-1][2] + 2:
            # 左手全体の最低音が右手全体の最高音より高い完全逆転時は高低を入れ替える
            merged = sorted([*r_list, *l_list], key=lambda x: x[2])
            mid = max(1, min(len(l_list), len(merged) - 1))
            l_list = merged[:mid]
            r_list = merged[mid:]

        if (
            l_list
            and not r_list
            and (l_list[0][2] >= 72 or l_list[-1][2] >= 79)
            and (
                l_list[0][2] >= 67
                or (
                    l_list[-1][2] - l_list[0][2] <= max_span_semitones
                    and len(l_list) <= max_notes_per_hand
                )
            )
        ):
            # 右手休み中に左手が C5 以上全体や G5 以上の超高音のみを持つ場合は右手パートへ移す
            r_list = l_list
            l_list = []

        while l_list and l_list[-1][2] >= 79 and len(r_list) < max_notes_per_hand:
            cand = l_list[-1]
            if not r_list or (
                max(cand[2], r_list[-1][2]) - min(cand[2], r_list[0][2]) <= max_span_semitones
            ):
                r_list = sorted([*r_list, cand], key=lambda x: x[2])
                l_list.pop()
            else:
                break

        # 0. 左手に低音ベース (<55) と高音域 (>=60) が混在し、右手に余裕があれば上側を右手へ移す
        while (
            len(l_list) >= 2
            and l_list[0][2] < 55
            and l_list[-1][2] >= 60
            and len(r_list) < max_notes_per_hand
        ):
            cand = l_list[-1]
            new_rh = sorted([*r_list, cand], key=lambda x: x[2])
            if new_rh[-1][2] - new_rh[0][2] <= max_span_semitones:
                r_list = new_rh
                l_list.pop()
            else:
                break

        # 1. 右手が12半音超/5音超で左手に余裕がある場合は下側の音(C5未満に限る)を左手へ移す
        while r_list and (
            len(r_list) > max_notes_per_hand or (r_list[-1][2] - r_list[0][2] > preferred_span)
        ):
            cand = r_list[0]
            if cand[2] >= 72:
                break
            new_lh = sorted([*l_list, cand], key=lambda x: x[2])
            lh_limit = preferred_span if len(new_lh) >= 4 else max_span_semitones
            if len(new_lh) <= max_notes_per_hand and (new_lh[-1][2] - new_lh[0][2] <= lh_limit):
                l_list = new_lh
                r_list.pop(0)
            else:
                break

        # 2. 左手が12半音超/5音超で右手に余裕がある場合は上側の音を右手へ移す
        while l_list and (
            len(l_list) > max_notes_per_hand or (l_list[-1][2] - l_list[0][2] > preferred_span)
        ):
            cand = l_list[-1]
            new_rh = sorted([*r_list, cand], key=lambda x: x[2])
            rh_limit = preferred_span if len(new_rh) >= 4 else max_span_semitones
            if len(new_rh) <= max_notes_per_hand and (new_rh[-1][2] - new_rh[0][2] <= rh_limit):
                r_list = new_rh
                l_list.pop()
            else:
                break

        r_thin = _thin_hand(r_list, keep_highest=True)
        l_thin = _thin_hand(l_list, keep_highest=False)

        # 3. 両手合計が max_total_notes (8音) を超える場合は多い側から外声優先で整理する
        while len(r_thin) + len(l_thin) > max_total_notes:
            if len(r_thin) >= len(l_thin) and len(r_thin) > 2:
                r_thin = _thin_hand(r_thin, keep_highest=True, target_max_notes=len(r_thin) - 1)
            elif len(l_thin) > 2:
                l_thin = _thin_hand(l_thin, keep_highest=False, target_max_notes=len(l_thin) - 1)
            else:
                break

        out_rh.extend(r_thin)
        out_lh.extend(l_thin)

    return out_rh, out_lh


def _flatten_single_voice_notes(
    notes: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """単一声部内で次オンセットとの重なりと同一和音内の不均一終端を揃える。"""
    if not notes:
        return []
    by_onset: dict[int, list[tuple[int, int, int, int]]] = {}
    for item in notes:
        by_onset.setdefault(item[0], []).append(item)
    onsets = sorted(by_onset)
    flattened: list[tuple[int, int, int, int]] = []
    for idx, onset in enumerate(onsets):
        next_onset = onsets[idx + 1] if idx + 1 < len(onsets) else None
        clamped_items: list[tuple[int, int, int, int]] = []
        for s_div, e_div, pitch, vel in by_onset[onset]:
            clamped_e = min(e_div, next_onset) if next_onset is not None else e_div
            if clamped_e > s_div:
                clamped_items.append((s_div, clamped_e, pitch, vel))
        if not clamped_items:
            continue
        # 同一オンセット和音の終端を最短構成音へ統一し、休符直前の片割れタイ(before_rest)を防ぐ
        unified_e = min(it[1] for it in clamped_items)
        for s_div, _ce, pitch, vel in clamped_items:
            flattened.append((s_div, unified_e, pitch, vel))
    return flattened


def _snap_awkward_durations(
    notes: list[tuple[int, int, int, int]],
    measure_bounds: list[tuple[int, int]],
) -> list[tuple[int, int, int, int]]:
    """離鍵揺れによる微小な小節線はみ出し(<=12div)や休符前+12端数二重タイを標準音価へ丸める。"""
    if not notes or not measure_bounds:
        return notes
    by_onset: dict[int, list[tuple[int, int, int, int]]] = {}
    for item in notes:
        by_onset.setdefault(item[0], []).append(item)
    onsets = sorted(by_onset)

    def _measure_of(t: int) -> tuple[int, int] | None:
        for ms, me in measure_bounds:
            if ms <= t < me:
                return ms, me
        return None

    out: list[tuple[int, int, int, int]] = []
    for idx, onset in enumerate(onsets):
        items = by_onset[onset]
        cur_e = min(it[1] for it in items)
        next_onset = onsets[idx + 1] if idx + 1 < len(onsets) else None
        dur = cur_e - onset
        mb = _measure_of(onset)
        new_e = cur_e
        if mb is not None:
            _ms, me = mb
            # 1. 小節線を <= 12 div だけ跨ぐ離鍵オーバーハングを小節末で切る
            if (
                dur >= DIVISIONS_PER_QUARTER
                and me < cur_e <= me + 12
                or (
                    dur >= 72
                    and cur_e < me
                    and (me - cur_e) <= 12
                    and (next_onset is None or next_onset >= me)
                )
            ):
                new_e = me
            # 3. 休符前の長音 +12 端数タイ (84=72+12, 108=96+12, 156=144+12) を単一音価へ丸める
            elif (next_onset is None or cur_e < next_onset) and dur in {84, 108, 156}:
                new_e = cur_e - 12
        if next_onset is not None:
            new_e = min(new_e, next_onset)
        if new_e <= onset:
            new_e = cur_e
        for s_div, _e, pitch, vel in items:
            out.append((s_div, new_e, pitch, vel))
    return out


def _append_octave_shift(
    parent: ET.Element, *, staff_num: int, shift_type: str, number: int
) -> None:
    """8va (down) / 8vb (up) / stop の octave-shift 指示を出力する。"""
    placement = "above" if staff_num == 1 else "below"
    direction = ET.SubElement(parent, "direction", placement=placement)
    dtype = ET.SubElement(direction, "direction-type")
    if shift_type == "stop":
        ET.SubElement(dtype, "octave-shift", type="stop", size="8", number=str(number))
    else:
        ET.SubElement(dtype, "octave-shift", type=shift_type, size="8", number=str(number))
    ET.SubElement(direction, "staff").text = str(staff_num)


def _should_start_8va_at(
    onsets: list[int],
    by_onset: dict[int, list[tuple[int, int, int]]],
    start_idx: int,
) -> bool:
    """指定オンセットから上加線 4 本付近以上の高音パッセージ (F6+/D5+) が連続するか判定する。"""
    if start_idx >= len(onsets):
        return False
    t0 = onsets[start_idx]
    ps0 = [it[1] for it in by_onset[t0]]
    if not ps0 or min(ps0) < 74 or max(ps0) < 89:
        return False
    high_end = t0
    high_count = 0
    for t_k in onsets[start_idx:]:
        items = by_onset[t_k]
        ps = [it[1] for it in items]
        if min(ps) >= 72 and max(ps) >= 84:
            high_end = max(high_end, t_k + min(it[0] for it in items))
            high_count += 1
        else:
            break
    return (high_end - t0) >= DIVISIONS_PER_QUARTER or high_count >= 2


def _should_start_8vb_at(
    onsets: list[int],
    by_onset: dict[int, list[tuple[int, int, int]]],
    start_idx: int,
) -> bool:
    """指定オンセットから下加線付近以上の低音パッセージ (C2-/C3-) が連続するか判定する。"""
    if start_idx >= len(onsets):
        return False
    t0 = onsets[start_idx]
    ps0 = [it[1] for it in by_onset[t0]]
    if not ps0 or min(ps0) > 36 or max(ps0) > 48:
        return False
    low_end = t0
    low_count = 0
    for t_k in onsets[start_idx:]:
        items = by_onset[t_k]
        ps = [it[1] for it in items]
        if min(ps) <= 38 and max(ps) <= 52:
            low_end = max(low_end, t_k + min(it[0] for it in items))
            low_count += 1
        else:
            break
    return (low_end - t0) >= DIVISIONS_PER_QUARTER or low_count >= 2


def _decompose_duration(dur_div: int) -> list[tuple[int, str, bool, int, int]]:
    """任意の divisions 長さを標準音価・付点・連符の組み合わせへ分解する。"""
    rem = max(1, int(dur_div))
    out: list[tuple[int, str, bool, int, int]] = []
    while rem > 0:
        picked: tuple[int, str, bool, int, int] | None = None
        for item in _DURATION_TABLE:
            if item[0] <= rem and (rem - item[0]) != 1:
                picked = item
                break
        if picked is None:
            picked = _DURATION_TABLE[-1]
        out.append(picked)
        rem -= picked[0]
    return out


def fetch_cc64_pedal_events(client: SoundCraftClient, track_id: int) -> list[PedalEvent]:
    """SoundCraft の指定トラックから CC#64 (Sustain Pedal) イベントを取得する。"""
    try:
        resp = client.execute("midi.get_events", {"track_id": int(track_id)})
    except Exception:
        return []
    raw_events = resp.get("events", [])
    if not isinstance(raw_events, list):
        return []
    out: list[PedalEvent] = []
    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get("type", ev.get("kind", ""))).lower()
        cc_num = ev.get("controller", ev.get("cc"))
        if ev_type in {"cc", "control_change", "control"} and int(cc_num or -1) == 64:
            tick = int(ev.get("tick", ev.get("at", 0)))
            val = int(ev.get("value", ev.get("val", 0)))
            out.append(PedalEvent(tick=max(0, tick), is_down=(val >= 64)))
    out.sort(key=lambda p: (p.tick, 0 if not p.is_down else 1))
    return out


def load_chord_events_from_json(json_path: str | Path) -> list[ChordEvent]:
    """コード解析 JSON (chords_*.json / chord_autosave.json) からコード・調イベントを読む。"""
    path = Path(json_path).expanduser()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    segs = data.get("segments", [])
    if not isinstance(segs, list):
        return []
    bpm = max(20.0, float(data.get("bpm", 120.0) or 120.0))
    tpb = int(data.get("ticks_per_beat", DEFAULT_TICKS_PER_QUARTER) or DEFAULT_TICKS_PER_QUARTER)
    top_key = str(data.get("key_name", data.get("detected_key", ""))).strip()
    key_segments = data.get("key_segments", [])
    if not isinstance(key_segments, list):
        key_segments = []

    def _key_at_beat(beat_val: float) -> str:
        for ks in key_segments:
            if not isinstance(ks, dict):
                continue
            sb = float(ks.get("start_beat", 0.0))
            eb = float(ks.get("end_beat", 1e9))
            if sb <= beat_val < eb:
                k = str(ks.get("key_name", "")).strip()
                if k:
                    return k
        return top_key

    out: list[ChordEvent] = []
    for ks in key_segments:
        if not isinstance(ks, dict):
            continue
        k_name = str(ks.get("key_name", "")).strip()
        if k_name:
            k_tick = max(0, int(round(float(ks.get("start_beat", 0.0)) * tpb)))
            out.append(ChordEvent(tick=k_tick, chord="", key_name=k_name))

    for seg in segs:
        if not isinstance(seg, dict):
            continue
        chord = str(seg.get("chord", "")).strip()
        if not chord or chord.upper() == "N":
            continue
        if "start_tick" in seg:
            tick = int(seg["start_tick"])
            beat_pos = tick / float(max(1, tpb))
        elif "start_beat" in seg:
            beat_pos = float(seg["start_beat"])
            tick = int(round(beat_pos * tpb))
        else:
            start_sec = float(seg.get("start_sec", 0.0))
            beat_pos = start_sec * (bpm / 60.0)
            tick = int(round(beat_pos * tpb))
        key_name = str(seg.get("key", seg.get("key_name", ""))).strip() or _key_at_beat(beat_pos)
        out.append(ChordEvent(tick=max(0, tick), chord=chord, key_name=key_name))
    out.sort(key=lambda c: c.tick)
    return out


def extract_chord_events_from_session(session: dict[str, Any]) -> list[ChordEvent]:
    """SoundCraft セッションマーカーからコード・調イベントを抽出する。"""
    markers = session.get("markers", [])
    if not isinstance(markers, list):
        return []
    out: list[ChordEvent] = []
    for m in markers:
        if not isinstance(m, dict):
            continue
        tick = int(m.get("at", m.get("tick", 0)))
        name = str(m.get("name", m.get("label", ""))).strip()
        if not name:
            continue
        if name.startswith("Key:"):
            k_name = name[4:].strip()
            if k_name:
                out.append(ChordEvent(tick=max(0, tick), chord="", key_name=k_name))
            continue
        key_match = re.search(r"\[Key:\s*([^\]]+)\]", name)
        key_name = key_match.group(1).strip() if key_match else ""
        chord_part = re.sub(r"\[.*?\]", "", name).strip()
        if chord_part:
            out.append(ChordEvent(tick=max(0, tick), chord=chord_part, key_name=key_name))
    out.sort(key=lambda c: c.tick)
    return out


def _append_pitch_element(
    parent: ET.Element,
    midi_pitch: int,
    prefer_flat: bool,
    *,
    fifths: int | None = None,
    chord_name: str = "",
    melody_direction: int = 0,
    acc_tracker: MeasureAccidentalTracker | None = None,
    is_tie_stop: bool = False,
    forced_spell: tuple[str, int, int] | None = None,
) -> tuple[str | None, bool, tuple[str, int, int]]:
    """調号・コード構成音・進行方向に応じた pitch を付与し、臨時記号情報と選択スペルを返す。"""
    if forced_spell is not None:
        step, alter, octave = forced_spell
    elif fifths is not None:
        step, alter, octave = spell_midi_pitch(
            midi_pitch,
            fifths=fifths,
            chord_name=chord_name,
            melody_direction=melody_direction,
        )
    else:
        spell = _NOTE_SPELL_FLAT if prefer_flat else _NOTE_SPELL_SHARP
        step, alter = spell[int(midi_pitch) % 12]
        octave = (int(midi_pitch) // 12) - 1
    pitch_el = ET.SubElement(parent, "pitch")
    ET.SubElement(pitch_el, "step").text = step
    if alter != 0:
        ET.SubElement(pitch_el, "alter").text = str(alter)
    ET.SubElement(pitch_el, "octave").text = str(octave)
    chosen = (step, alter, octave)
    if acc_tracker is not None:
        acc_text, acc_caut = acc_tracker.check_note(octave, step, alter, is_tie_stop=is_tie_stop)
        return acc_text, acc_caut, chosen
    return None, False, chosen


def _append_accidental_element(parent: ET.Element, acc_text: str | None, cautionary: bool) -> None:
    if not acc_text:
        return
    attrs: dict[str, str] = {}
    if cautionary:
        attrs["cautionary"] = "yes"
        attrs["parentheses"] = "yes"
    ET.SubElement(parent, "accidental", **attrs).text = acc_text


def _append_dynamics_direction(parent: ET.Element, dyn: str, *, staff_num: int = 1) -> None:
    direction = ET.SubElement(parent, "direction", placement="below")
    dtype = ET.SubElement(direction, "direction-type")
    dyns = ET.SubElement(dtype, "dynamics")
    ET.SubElement(dyns, dyn)
    ET.SubElement(direction, "staff").text = str(staff_num)


def _append_wedge_direction(parent: ET.Element, wedge_type: str, *, staff_num: int = 1) -> None:
    direction = ET.SubElement(parent, "direction", placement="below")
    dtype = ET.SubElement(direction, "direction-type")
    ET.SubElement(dtype, "wedge", type=wedge_type, number="1")
    ET.SubElement(direction, "staff").text = str(staff_num)


def _append_harmony_element(parent: ET.Element, chord_name: str, *, offset_div: int = 0) -> None:
    m = _CHORD_RE.match(chord_name.strip().replace("♭", "b").replace("♯", "#"))
    if not m:
        return
    root_step = m.group(1)
    root_alt_str = m.group(2)
    suffix = m.group(3) or ""
    bass_str = m.group(4) or ""
    harmony = ET.SubElement(parent, "harmony")
    root_el = ET.SubElement(harmony, "root")
    ET.SubElement(root_el, "root-step").text = root_step
    if root_alt_str == "#":
        ET.SubElement(root_el, "root-alter").text = "1"
    elif root_alt_str == "b":
        ET.SubElement(root_el, "root-alter").text = "-1"
    kind_el = ET.SubElement(harmony, "kind")
    kind_el.set("text", suffix)
    kind_el.text = _map_chord_kind(suffix)
    if bass_str:
        parsed_bass = _parse_note_token(bass_str)
        if parsed_bass is not None:
            b_step, b_alt = parsed_bass
            bass_el = ET.SubElement(harmony, "bass")
            ET.SubElement(bass_el, "bass-step").text = b_step
            if b_alt != 0:
                ET.SubElement(bass_el, "bass-alter").text = str(b_alt)
    if offset_div != 0:
        ET.SubElement(harmony, "offset").text = str(int(offset_div))


def _append_tempo_direction(parent: ET.Element, bpm: float) -> None:
    direction = ET.SubElement(parent, "direction", placement="above")
    dtype = ET.SubElement(direction, "direction-type")
    metro = ET.SubElement(dtype, "metronome")
    ET.SubElement(metro, "beat-unit").text = "quarter"
    ET.SubElement(metro, "per-minute").text = f"{round(bpm)}"
    ET.SubElement(direction, "sound", tempo=f"{bpm:.2f}")


def _append_pedal_direction(parent: ET.Element, is_down: bool) -> None:
    direction = ET.SubElement(parent, "direction", placement="below")
    dtype = ET.SubElement(direction, "direction-type")
    ET.SubElement(dtype, "pedal", type="start" if is_down else "stop", line="yes")
    ET.SubElement(direction, "staff").text = "2"


def _emit_rest_sequence(
    measure_el: ET.Element,
    *,
    dur_div: int,
    staff_num: int,
    tuplet_state: list[int] | None = None,  # [remaining_in_tuplet]
    voice_str: str | None = None,
    beam_slots: list[tuple[ET.Element, dict[str, object]]] | None = None,
    cursor_in_bar: int = 0,
) -> None:
    """指定 divisions 長の休符列を出力する。"""
    v_str = voice_str or ("1" if staff_num == 1 else "5")
    cur_pos = cursor_in_bar
    for r_dur, r_type, r_dot, r_norm, r_act in _decompose_duration(dur_div):
        n_el = ET.SubElement(measure_el, "note")
        ET.SubElement(n_el, "rest")
        ET.SubElement(n_el, "duration").text = str(r_dur)
        ET.SubElement(n_el, "voice").text = v_str
        ET.SubElement(n_el, "type").text = r_type
        if r_dot:
            ET.SubElement(n_el, "dot")
        if r_act != r_norm:
            tm = ET.SubElement(n_el, "time-modification")
            ET.SubElement(tm, "actual-notes").text = str(r_act)
            ET.SubElement(tm, "normal-notes").text = str(r_norm)
        ET.SubElement(n_el, "staff").text = str(staff_num)
        if beam_slots is not None:
            beam_slots.append(
                (
                    n_el,
                    {
                        "pos": cur_pos,
                        "dur": r_dur,
                        "type": r_type,
                        "is_rest": True,
                        "break_before": True,
                    },
                )
            )
        cur_pos += r_dur
        if tuplet_state is not None and r_act != r_norm:
            notations = ET.SubElement(n_el, "notations")
            if tuplet_state[0] <= 0:
                ET.SubElement(notations, "tuplet", type="start", bracket="yes")
                tuplet_state[0] = DIVISIONS_PER_QUARTER
            tuplet_state[0] -= r_dur
            if tuplet_state[0] <= 0:
                ET.SubElement(notations, "tuplet", type="stop")
                tuplet_state[0] = 0


def _emit_staff_measure_content(
    measure_el: ET.Element,
    *,
    staff_num: int,
    m_start_div: int,
    m_len_div: int,
    notes: list[tuple[int, int, int, int]],  # (start_div, end_div, pitch, vel)
    prefer_flat: bool,
    pedals_in_measure: list[tuple[int, bool]] | None = None,
    chords_in_measure: list[tuple[int, str]] | None = None,
    expr_by_key: dict[tuple[int, int], set[str]] | None = None,
    grace_by_div: dict[int, list[int]] | None = None,
    initial_lh_clef: str = "F",
    initial_octave_shift: bool = False,
    voice_str_override: str | None = None,
    stem_direction: str = "",
    beats: int = 4,
    beat_type: int = 4,
    fifths: int = 0,
    chord_timeline: list[tuple[int, str]] | None = None,
    acc_tracker: MeasureAccidentalTracker | None = None,
    dyn_plan: DynamicExpressionPlan | None = None,
    slur_starts: set[int] | None = None,
    slur_stops: set[int] | None = None,
    active_wedge: list[bool] | None = None,
    counterpart_notes: list[tuple[int, int, int, int]] | None = None,
    allow_midbar_switches: bool = True,
    tie_spell_cache: dict[tuple[str, int], tuple[str, int, int]] | None = None,
) -> tuple[str, bool]:
    """1 小節分の指定声部 (Staff 1=RH / Staff 2=LH) の音符・和音・タイ・連桁・休符を出力する。"""
    m_end_div = m_start_div + m_len_div
    triplet_beats_in_m: set[int] = set()
    for s_div, e_div, _p, _v in notes:
        cs = max(m_start_div, s_div)
        ce = min(m_end_div, e_div)
        if ce <= cs:
            continue
        if (cs % 3) != 0:
            triplet_beats_in_m.add(cs // DIVISIONS_PER_QUARTER)
        if (ce % 3) != 0:
            triplet_beats_in_m.add((ce - 1) // DIVISIONS_PER_QUARTER)

    by_onset: dict[int, list[tuple[int, int, int]]] = {}
    mid_bar = m_start_div + (m_len_div // 2) if m_len_div == 192 else -1
    for s_div, e_div, pitch, _vel in notes:
        clamped_s = max(m_start_div, s_div)
        clamped_e = min(m_end_div, e_div)
        if clamped_e <= clamped_s:
            continue
        split_points: list[int] = [clamped_s]
        if triplet_beats_in_m:
            cur_b = clamped_s // DIVISIONS_PER_QUARTER
            end_b = (clamped_e - 1) // DIVISIONS_PER_QUARTER
            for b in range(cur_b, end_b):
                b_bound = (b + 1) * DIVISIONS_PER_QUARTER
                if b in triplet_beats_in_m or (b + 1) in triplet_beats_in_m:
                    split_points.append(b_bound)
        # 4/4 拍子の2〜3拍目境界 (Imaginary Barline) を跨ぐ 1 拍超の長音のみタイ分割する
        if (
            mid_bar > 0
            and clamped_s < mid_bar < clamped_e
            and (clamped_e - clamped_s) > DIVISIONS_PER_QUARTER
            and not (clamped_s == m_start_div and (clamped_e - clamped_s) in {144, 192})
        ):
            split_points.append(mid_bar)
        split_points.append(clamped_e)
        uniq_pts = sorted(set(split_points))
        for p_i in range(len(uniq_pts) - 1):
            seg_s = uniq_pts[p_i]
            seg_e = uniq_pts[p_i + 1]
            tie_start = seg_e < e_div
            tie_stop = seg_s > s_div
            by_onset.setdefault(seg_s, []).append(
                (seg_e - seg_s, pitch, (1 if tie_start else 0) | (2 if tie_stop else 0))
            )

    pedal_idx = 0
    pedals = sorted(pedals_in_measure or [], key=lambda p: (p[0], 0 if not p[1] else 1))
    chord_idx = 0
    chords = sorted(chords_in_measure or [], key=lambda c: c[0])
    cursor = m_start_div
    voice_str = voice_str_override or ("1" if staff_num == 1 else "5")
    tuplet_state = [0]
    cur_clef = initial_lh_clef
    cur_oct = initial_octave_shift
    beam_slots: list[tuple[ET.Element, dict[str, object]]] = []
    spell_cache = tie_spell_cache if tie_spell_cache is not None else {}
    timeline = chord_timeline or chords
    tl_idx = 0
    active_chord_name = ""

    def active_chord_at(pos_div: int) -> str:
        nonlocal tl_idx, active_chord_name
        while tl_idx < len(timeline) and timeline[tl_idx][0] <= pos_div:
            if timeline[tl_idx][1]:
                active_chord_name = timeline[tl_idx][1]
            tl_idx += 1
        return active_chord_name

    def flush_pedals_up_to(target_div: int) -> None:
        nonlocal pedal_idx
        while pedal_idx < len(pedals) and pedals[pedal_idx][0] <= target_div:
            _append_pedal_direction(measure_el, pedals[pedal_idx][1])
            pedal_idx += 1

    def flush_chords_up_to(target_div: int, *, ref_cursor: int) -> None:
        nonlocal chord_idx
        while chord_idx < len(chords) and chords[chord_idx][0] <= target_div:
            c_div, c_name = chords[chord_idx]
            _append_harmony_element(measure_el, c_name, offset_div=c_div - ref_cursor)
            chord_idx += 1

    def emit_rest_with_chords(from_div: int, to_div: int) -> None:
        cur = from_div
        while chord_idx < len(chords) and chords[chord_idx][0] < to_div:
            c_div, _c_name = chords[chord_idx]
            if c_div > cur:
                _emit_rest_sequence(
                    measure_el,
                    dur_div=c_div - cur,
                    staff_num=staff_num,
                    tuplet_state=tuplet_state,
                    voice_str=voice_str,
                    beam_slots=beam_slots,
                    cursor_in_bar=cur - m_start_div,
                )
                cur = c_div
            flush_chords_up_to(cur, ref_cursor=cur)
        if cur < to_div:
            _emit_rest_sequence(
                measure_el,
                dur_div=to_div - cur,
                staff_num=staff_num,
                tuplet_state=tuplet_state,
                voice_str=voice_str,
                beam_slots=beam_slots,
                cursor_in_bar=cur - m_start_div,
            )

    onsets = sorted(by_onset)
    # 小節内に音符がなく中間コードもない場合は標準の小節全休符 (<rest measure="yes"/>) とする
    if not onsets and not chords:
        flush_pedals_up_to(m_end_div)
        n_el = ET.SubElement(measure_el, "note")
        ET.SubElement(n_el, "rest", measure="yes")
        ET.SubElement(n_el, "duration").text = str(m_len_div)
        ET.SubElement(n_el, "voice").text = voice_str
        ET.SubElement(n_el, "staff").text = str(staff_num)
        return cur_clef, cur_oct

    # 前後オンセット間の旋律進行方向（経過音スペリング用）
    prev_top_pitch: int | None = None
    has_low_bass_in_m = any(min(it[1] for it in by_onset[t_k]) < 52 for t_k in onsets)

    for i, onset in enumerate(onsets):
        if onset < cursor:
            continue
        if onset > cursor:
            flush_pedals_up_to(cursor)
            emit_rest_with_chords(cursor, onset)
            cursor = onset

        # 前音からのタイ継続中の音符位置では音部記号・オクターブ記号を絶対に切り替えない
        cur_tie_in = any(bool(item[2] & 2) for item in by_onset[onset])
        cur_pitches = [item[1] for item in by_onset[onset]]
        cur_min = min(cur_pitches)
        cur_max = max(cur_pitches)
        did_notation_break = False

        # Staff 1 の小節途中 8va 自動開始・終了
        if allow_midbar_switches and staff_num == 1 and i > 0 and not cur_tie_in:
            if not cur_oct and _should_start_8va_at(onsets, by_onset, i):
                _append_octave_shift(measure_el, staff_num=1, shift_type="down", number=1)
                cur_oct = True
                did_notation_break = True
            elif cur_oct and (cur_min < 72 or cur_max < 86):
                _append_octave_shift(measure_el, staff_num=1, shift_type="stop", number=1)
                cur_oct = False
                did_notation_break = True

        # Staff 2 の小節途中での音部記号・8vb 自動切替
        if allow_midbar_switches and staff_num == 2 and i > 0 and not cur_tie_in:
            if cur_clef == "F" and cur_min >= 57 and cur_max >= 64:
                high_span_end = onset
                for t_k in onsets[i:]:
                    ps = [it[1] for it in by_onset[t_k]]
                    if min(ps) >= 57:
                        high_span_end = max(high_span_end, t_k + min(it[0] for it in by_onset[t_k]))
                    else:
                        break
                if (high_span_end - onset) >= 24 or cur_max >= 67:
                    if cur_oct:
                        _append_octave_shift(measure_el, staff_num=2, shift_type="stop", number=2)
                        cur_oct = False
                    attr_mid = ET.SubElement(measure_el, "attributes")
                    c2_mid = ET.SubElement(attr_mid, "clef", number="2")
                    ET.SubElement(c2_mid, "sign").text = "G"
                    ET.SubElement(c2_mid, "line").text = "2"
                    cur_clef = "G"
                    did_notation_break = True
            elif cur_clef == "G" and (cur_min < 52 or cur_max < 60):
                attr_mid = ET.SubElement(measure_el, "attributes")
                c2_mid = ET.SubElement(attr_mid, "clef", number="2")
                ET.SubElement(c2_mid, "sign").text = "F"
                ET.SubElement(c2_mid, "line").text = "4"
                cur_clef = "F"
                did_notation_break = True
            if cur_clef == "F":
                if not cur_oct and _should_start_8vb_at(onsets, by_onset, i):
                    _append_octave_shift(measure_el, staff_num=2, shift_type="up", number=2)
                    cur_oct = True
                    did_notation_break = True
                elif cur_oct and (cur_max > 52 or cur_min > 38):
                    _append_octave_shift(measure_el, staff_num=2, shift_type="stop", number=2)
                    cur_oct = False
                    did_notation_break = True

        # クロススタッフ: ヘ音記号中の瞬間的 C4〜D5 上行アルペジオを上段へ送る
        next_limit = onsets[i + 1] if i + 1 < len(onsets) else m_end_div
        max_allowed = max(1, next_limit - onset)
        chord_items = sorted(by_onset[onset], key=lambda x: x[1])
        chord_dur = min(max_allowed, min(item[0] for item in chord_items))

        note_staff = staff_num
        if (
            staff_num == 2
            and voice_str == "5"
            and cur_clef == "F"
            and not cur_oct
            and not cur_tie_in
            and not any(it[2] != 0 for it in chord_items)
            and has_low_bass_in_m
            and cur_min >= 60
            and cur_max <= 74
            and chord_dur <= DIVISIONS_PER_QUARTER
        ):
            rh_conflict = any(
                cs < onset + chord_dur and ce > onset and cp <= cur_max + 2
                for cs, ce, cp, _cv in (counterpart_notes or [])
            )
            if not rh_conflict:
                note_staff = 1

        flush_pedals_up_to(onset)
        flush_chords_up_to(onset, ref_cursor=onset)
        cur_chord_name = active_chord_at(onset)

        # 強弱・クレッシェンド開始出力 (主声部 voice 1 のみ)
        if dyn_plan is not None and voice_str == "1":
            if onset in dyn_plan.dynamics_by_div:
                _append_dynamics_direction(measure_el, dyn_plan.dynamics_by_div[onset], staff_num=1)
            if (
                onset in dyn_plan.wedge_starts_by_div
                and active_wedge is not None
                and not active_wedge[0]
            ):
                _append_wedge_direction(
                    measure_el, dyn_plan.wedge_starts_by_div[onset], staff_num=1
                )
                active_wedge[0] = True

        mel_dir = 0
        if prev_top_pitch is not None:
            if cur_max > prev_top_pitch:
                mel_dir = 1
            elif cur_max < prev_top_pitch:
                mel_dir = -1
        elif i + 1 < len(onsets):
            nxt_max = max(it[1] for it in by_onset[onsets[i + 1]])
            if nxt_max > cur_max:
                mel_dir = 1
            elif nxt_max < cur_max:
                mel_dir = -1

        if grace_by_div and onset in grace_by_div:
            for g_pitch in grace_by_div[onset]:
                g_el = ET.SubElement(measure_el, "note")
                ET.SubElement(g_el, "grace", slash="yes")
                g_acc, g_caut, _g_sp = _append_pitch_element(
                    g_el,
                    g_pitch,
                    prefer_flat,
                    fifths=fifths,
                    chord_name=cur_chord_name,
                    melody_direction=mel_dir,
                    acc_tracker=acc_tracker,
                    is_tie_stop=False,
                )
                ET.SubElement(g_el, "voice").text = voice_str
                ET.SubElement(g_el, "type").text = "eighth"
                _append_accidental_element(g_el, g_acc, g_caut)
                ET.SubElement(g_el, "staff").text = str(note_staff)

        parts = _decompose_duration(chord_dur)
        # この音符が鳴っている途中でコードが変わる場合は offset 付きで配置する
        flush_chords_up_to(onset + chord_dur - 1, ref_cursor=onset)

        cur_part_pos = onset - m_start_div
        for p_idx, (p_dur, p_type, p_dot, p_norm, p_act) in enumerate(parts):
            is_first_part = p_idx == 0
            is_last_part = p_idx == len(parts) - 1
            t_start_here = False
            t_stop_here = False
            if p_act != p_norm:
                if tuplet_state[0] <= 0:
                    t_start_here = True
                    tuplet_state[0] = DIVISIONS_PER_QUARTER
                tuplet_state[0] -= p_dur
                if tuplet_state[0] <= 0:
                    t_stop_here = True
                    tuplet_state[0] = 0
            for idx, (_orig_dur, pitch, orig_tie) in enumerate(chord_items):
                n_el = ET.SubElement(measure_el, "note")
                if idx > 0:
                    ET.SubElement(n_el, "chord")
                need_stop = (not is_first_part) or bool(orig_tie & 2)
                need_start = (not is_last_part) or bool(orig_tie & 1)
                tie_key = (voice_str, pitch)
                forced_sp = spell_cache.get(tie_key) if need_stop else None
                acc_text, acc_caut, chosen_sp = _append_pitch_element(
                    n_el,
                    pitch,
                    prefer_flat,
                    fifths=fifths,
                    chord_name=cur_chord_name,
                    melody_direction=mel_dir,
                    acc_tracker=acc_tracker,
                    is_tie_stop=need_stop,
                    forced_spell=forced_sp,
                )
                if need_start:
                    spell_cache[tie_key] = chosen_sp
                else:
                    spell_cache.pop(tie_key, None)
                ET.SubElement(n_el, "duration").text = str(p_dur)

                if need_stop:
                    ET.SubElement(n_el, "tie", type="stop")
                if need_start:
                    ET.SubElement(n_el, "tie", type="start")
                ET.SubElement(n_el, "voice").text = voice_str
                ET.SubElement(n_el, "type").text = p_type
                if p_dot:
                    ET.SubElement(n_el, "dot")
                _append_accidental_element(n_el, acc_text, acc_caut)
                if p_act != p_norm:
                    tm = ET.SubElement(n_el, "time-modification")
                    ET.SubElement(tm, "actual-notes").text = str(p_act)
                    ET.SubElement(tm, "normal-notes").text = str(p_norm)
                if stem_direction:
                    ET.SubElement(n_el, "stem").text = stem_direction
                elif note_staff != staff_num:
                    ET.SubElement(n_el, "stem").text = "down"
                ET.SubElement(n_el, "staff").text = str(note_staff)

                if idx == 0:
                    beam_slots.append(
                        (
                            n_el,
                            {
                                "pos": cur_part_pos,
                                "dur": p_dur,
                                "type": p_type,
                                "is_rest": False,
                                "break_before": did_notation_break and is_first_part,
                            },
                        )
                    )

                note_exprs = (
                    expr_by_key.get((onset, pitch), set())
                    if (expr_by_key and is_first_part)
                    else set()
                )
                need_slur_stop = (
                    idx == 0 and is_last_part and slur_stops is not None and onset in slur_stops
                )
                need_slur_start = (
                    idx == 0 and is_first_part and slur_starts is not None and onset in slur_starts
                )
                need_tup = idx == 0 and (t_start_here or t_stop_here)
                if (
                    need_stop
                    or need_start
                    or need_slur_stop
                    or need_slur_start
                    or need_tup
                    or note_exprs
                ):
                    notations = ET.SubElement(n_el, "notations")
                    if need_stop:
                        ET.SubElement(notations, "tied", type="stop")
                    if need_start:
                        ET.SubElement(notations, "tied", type="start")
                    if need_slur_stop:
                        ET.SubElement(notations, "slur", type="stop", number="1")
                    if need_slur_start:
                        ET.SubElement(notations, "slur", type="start", number="1")
                    if idx == 0 and t_start_here:
                        ET.SubElement(notations, "tuplet", type="start", bracket="yes")
                    if idx == 0 and t_stop_here:
                        ET.SubElement(notations, "tuplet", type="stop")
                    if "gliss_start" in note_exprs:
                        ET.SubElement(
                            notations,
                            "glissando",
                            type="start",
                            number="1",
                            **{"line-type": "wavy"},
                        )
                    if "gliss_stop" in note_exprs:
                        ET.SubElement(
                            notations,
                            "glissando",
                            type="stop",
                            number="1",
                            **{"line-type": "wavy"},
                        )
                    orn_tags = note_exprs & {"trill", "trem_start", "trem_stop"}
                    if orn_tags:
                        orn = ET.SubElement(notations, "ornaments")
                        if "trill" in orn_tags:
                            ET.SubElement(orn, "trill-mark")
                        if "trem_start" in orn_tags:
                            ET.SubElement(orn, "tremolo", type="start").text = "2"
                        if "trem_stop" in orn_tags:
                            ET.SubElement(orn, "tremolo", type="stop").text = "2"
                    if "arp_up" in note_exprs:
                        ET.SubElement(notations, "arpeggiate", direction="up")
                    elif "arp_down" in note_exprs:
                        ET.SubElement(notations, "arpeggiate", direction="down")
            cur_part_pos += p_dur

        if (
            dyn_plan is not None
            and voice_str == "1"
            and onset in dyn_plan.wedge_stops_at_div
            and active_wedge is not None
            and active_wedge[0]
        ):
            _append_wedge_direction(measure_el, "stop", staff_num=1)
            active_wedge[0] = False

        prev_top_pitch = cur_max
        cursor = onset + chord_dur

    flush_pedals_up_to(m_end_div)
    if cursor < m_end_div:
        emit_rest_with_chords(cursor, m_end_div)
    flush_chords_up_to(m_end_div - 1, ref_cursor=m_end_div)

    # 明示的 <beam> タグを DTD 正順 (<staff> の後ろ・<notations> の前) へ挿入
    if beam_slots:
        beam_maps = compute_beam_tags_for_sequence(
            [s[1] for s in beam_slots],
            beats=beats,
            beat_type=beat_type,
        )
        for (n_el, _meta), b_map in zip(beam_slots, beam_maps, strict=True):
            if not b_map:
                continue
            children = list(n_el)
            ins_idx = len(children)
            for c_i, c_el in enumerate(children):
                if c_el.tag == "notations":
                    ins_idx = c_i
                    break
            for b_num, b_val in sorted(b_map.items()):
                beam_el = ET.Element("beam", number=str(b_num))
                beam_el.text = b_val
                n_el.insert(ins_idx, beam_el)
                ins_idx += 1

    return cur_clef, cur_oct


def _filter_valid_slurs(
    raw_starts: set[int],
    raw_stops: set[int],
    valid_onsets_ordered: list[int],
    poly_measures: set[int],
    measure_ranges: list[tuple[int, int]],
) -> tuple[set[int], set[int]]:
    """出力実在する単一声部オンセット上で 1 対 1 に閉じるスラーのみを確定する。"""
    if not raw_starts or not raw_stops or not valid_onsets_ordered:
        return set(), set()

    def _m_idx_for(t: int) -> int:
        for idx, (ms, me) in enumerate(measure_ranges, start=1):
            if ms <= t < me:
                return idx
        return -1

    valid_set = set(valid_onsets_ordered)
    out_s: set[int] = set()
    out_e: set[int] = set()
    in_slur_start: int | None = None
    for t in valid_onsets_ordered:
        m_i = _m_idx_for(t)
        if m_i in poly_measures:
            in_slur_start = None
            continue
        if in_slur_start is not None and t in raw_stops and t > in_slur_start:
            # 間に2声部小節を挟まないときだけ確定
            s_m = _m_idx_for(in_slur_start)
            if not any(pm in poly_measures for pm in range(s_m, m_i + 1)):
                out_s.add(in_slur_start)
                out_e.add(t)
            in_slur_start = None
        elif in_slur_start is None and t in raw_starts and t in valid_set:
            in_slur_start = t
    return out_s, out_e


def build_musicxml_score(
    *,
    rh_notes: list[HandNote],
    lh_notes: list[HandNote] | None,
    output_path: str | Path,
    title: str = "Piano Score",
    composer: str = "SoundCraft",
    tempo_events: list[tuple[int, float]] | None = None,
    time_sig_events: list[tuple[int, int, int]] | None = None,
    chord_events: list[ChordEvent] | None = None,
    pedal_events: list[PedalEvent] | None = None,
    ticks_per_beat: int = DEFAULT_TICKS_PER_QUARTER,
    min_grid_div: int = 12,  # 12=16分音符, 24=8分音符, 6=32分音符
    allow_triplets: bool = True,
    split_pitch: int = 60,
    detect_expressions: bool = True,
    enable_polyphony: bool = True,
    auto_pedal_when_empty: bool = True,
    auto_dynamics_slurs: bool = True,
) -> MusicXmlExportResult:
    """RH/LH ノートとテンポ・拍子・コード・ペダル情報から MusicXML ファイルを書き出す。"""
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    # LH 未指定時は hand_splitter.py を共通利用して自動左右手分離
    if lh_notes is None:
        split_res, _warnings = split_notes_two_hands(rh_notes, split_pitch=split_pitch)
        rh_src = [n for n in split_res if n.hand == "RH"]
        lh_src = [n for n in split_res if n.hand == "LH"]
    else:
        rh_src = list(rh_notes)
        lh_src = list(lh_notes)

    tpb = max(1, int(ticks_per_beat))
    grid = max(6, int(min_grid_div))

    expr_counts: dict[str, int] = {}
    rh_expr_map: dict[tuple[int, int], set[str]] = {}
    lh_expr_map: dict[tuple[int, int], set[str]] = {}
    rh_grace_map: dict[int, list[int]] = {}
    lh_grace_map: dict[int, list[int]] = {}

    if detect_expressions:
        rh_src, rh_raw_e, rh_raw_g, rh_cnt = _detect_musical_expressions(rh_src, tpb)
        lh_src, lh_raw_e, lh_raw_g, lh_cnt = _detect_musical_expressions(lh_src, tpb)
        for k in ("grace", "arpeggio", "trill", "tremolo", "glissando"):
            total_k = rh_cnt.get(k, 0) + lh_cnt.get(k, 0)
            if total_k > 0:
                expr_counts[k] = total_k
        for raw_t, p, kind in rh_raw_e:
            q_div = max(0, round(_tick_to_div(raw_t, tpb) / float(grid)) * grid)
            rh_expr_map.setdefault((q_div, p), set()).add(kind)
        for raw_t, p, kind in lh_raw_e:
            q_div = max(0, round(_tick_to_div(raw_t, tpb) / float(grid)) * grid)
            lh_expr_map.setdefault((q_div, p), set()).add(kind)
        for raw_t, g_p in rh_raw_g:
            q_div = max(0, round(_tick_to_div(raw_t, tpb) / float(grid)) * grid)
            rh_grace_map.setdefault(q_div, []).append(g_p)
        for raw_t, g_p in lh_raw_g:
            q_div = max(0, round(_tick_to_div(raw_t, tpb) / float(grid)) * grid)
            lh_grace_map.setdefault(q_div, []).append(g_p)

    rh_q = _quantize_notes_beat_aware(rh_src, tpb, grid, allow_triplets=allow_triplets)
    lh_q = _quantize_notes_beat_aware(lh_src, tpb, grid, allow_triplets=allow_triplets)
    rh_pre_flat, lh_pre_flat = _enforce_playable_hands(rh_q, lh_q)
    rh_q = _flatten_single_voice_notes(rh_pre_flat)
    lh_q = _flatten_single_voice_notes(lh_pre_flat)

    tempos_div = sorted(
        {
            max(0, _tick_to_div(tick, tpb)): max(10.0, float(bpm))
            for tick, bpm in (tempo_events or [(0, 120.0)])
        }.items()
    )
    if not tempos_div or tempos_div[0][0] != 0:
        tempos_div.insert(0, (0, 120.0))

    ts_div = sorted(
        {
            max(0, _tick_to_div(tick, tpb)): (max(1, int(b)), max(1, int(bt)))
            for tick, b, bt in (time_sig_events or [(0, 4, 4)])
        }.items()
    )
    if not ts_div or ts_div[0][0] != 0:
        ts_div.insert(0, (0, (4, 4)))

    chords_div = sorted(
        [(_tick_to_div(c.tick, tpb), c.chord, c.key_name) for c in (chord_events or [])],
        key=lambda c: c[0],
    )
    pedals_div = sorted(
        [(_tick_to_div(p.tick, tpb), p.is_down) for p in (pedal_events or [])],
        key=lambda p: (p[0], 0 if not p[1] else 1),
    )
    if auto_pedal_when_empty and not pedals_div:
        pedals_div = synthesize_missing_pedals(
            [*rh_pre_flat, *lh_pre_flat],
            [*rh_q, *lh_q],
            [c[0] for c in chords_div if c[1]],
        )

    max_div = max(
        [DIVISIONS_PER_QUARTER * 4]
        + [e for _, e, _, _ in rh_q]
        + [e for _, e, _, _ in lh_q]
        + [c[0] + DIVISIONS_PER_QUARTER for c in chords_div]
    )

    # 小節区切りを計算
    measures: list[tuple[int, int, int, int]] = []  # (start_div, len_div, beats, beat_type)
    cur_div = 0
    ts_idx = 0
    cur_beats, cur_btype = ts_div[0][1]
    while cur_div < max_div or not measures:
        while ts_idx + 1 < len(ts_div) and ts_div[ts_idx + 1][0] <= cur_div:
            ts_idx += 1
            cur_beats, cur_btype = ts_div[ts_idx][1]
        m_len = max(1, int(round(DIVISIONS_PER_QUARTER * cur_beats * (4.0 / cur_btype))))
        measures.append((cur_div, m_len, cur_beats, cur_btype))
        cur_div += m_len

    # MusicXML DOM 構築
    score = ET.Element("score-partwise", version="4.0")
    work = ET.SubElement(score, "work")
    ET.SubElement(work, "work-title").text = title.strip() or "Piano Score"
    ident = ET.SubElement(score, "identification")
    creator = ET.SubElement(ident, "creator", type="composer")
    creator.text = composer.strip() or "SoundCraft"

    part_list = ET.SubElement(score, "part-list")
    sp = ET.SubElement(part_list, "score-part", id="P1")
    ET.SubElement(sp, "part-name").text = "Piano"
    part = ET.SubElement(score, "part", id="P1")

    prev_fifths: int | None = None
    prev_mode: str | None = None
    prev_ts: tuple[int, int] | None = None
    prev_bpm: float | None = None
    prev_lh_clef = "F"
    active_8va = False
    active_8vb = False
    tempo_count = 0
    key_count = 0
    preview_lines: list[str] = []

    measure_ranges = [(ms, ms + ml) for ms, ml, _b, _bt in measures]
    rh_q = _snap_awkward_durations(rh_q, measure_ranges)
    lh_q = _snap_awkward_durations(lh_q, measure_ranges)

    rh_acc_tracker = MeasureAccidentalTracker(0)
    lh_acc_tracker = MeasureAccidentalTracker(0)
    tie_spell_cache: dict[tuple[str, int], tuple[str, int, int]] = {}
    chord_timeline = [(t, ch) for t, ch, _ in chords_div if ch]

    # 独立対位法 2 声部小節の事前抽出（小節内に閉じる明確な保続声部＋動きのみ対象）
    poly_rh: dict[int, tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]] = {}
    poly_lh: dict[int, tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]] = {}
    if enable_polyphony:
        for m_idx, (m_start, m_len, _b, _bt) in enumerate(measures, start=1):
            m_end = m_start + m_len
            rh_raw_m = [n for n in rh_pre_flat if n[0] < m_end and n[1] > m_start]
            if rh_raw_m and all(m_start <= n[0] and n[1] <= m_end for n in rh_raw_m):
                split_v = split_contrapuntal_measure_voices(rh_raw_m, m_start, m_len)
                if split_v is not None:
                    poly_rh[m_idx] = (
                        _snap_awkward_durations(
                            _flatten_single_voice_notes(split_v[0]), measure_ranges
                        ),
                        _snap_awkward_durations(
                            _flatten_single_voice_notes(split_v[1]), measure_ranges
                        ),
                    )
            lh_raw_m = [n for n in lh_pre_flat if n[0] < m_end and n[1] > m_start]
            if lh_raw_m and all(m_start <= n[0] and n[1] <= m_end for n in lh_raw_m):
                split_v_lh = split_contrapuntal_measure_voices(lh_raw_m, m_start, m_len)
                if split_v_lh is not None:
                    poly_lh[m_idx] = (
                        _snap_awkward_durations(
                            _flatten_single_voice_notes(split_v_lh[0]), measure_ranges
                        ),
                        _snap_awkward_durations(
                            _flatten_single_voice_notes(split_v_lh[1]), measure_ranges
                        ),
                    )

    # ベロシティ強弱・クレッシェンド/デクレッシェンド・スラー推定
    dyn_plan: DynamicExpressionPlan | None = None
    slur_starts: set[int] = set()
    slur_stops: set[int] = set()
    active_wedge = [False]
    if auto_dynamics_slurs and rh_q:
        dyn_plan = estimate_dynamics_and_wedges(rh_q)
        raw_slur_s, raw_slur_e = estimate_phrase_slurs(rh_q)
        valid_v1_onsets = sorted({s for s, _e, _p, _v in rh_q})
        slur_starts, slur_stops = _filter_valid_slurs(
            raw_slur_s,
            raw_slur_e,
            valid_v1_onsets,
            set(poly_rh.keys()),
            measure_ranges,
        )

    for m_idx, (m_start, m_len, beats, beat_type) in enumerate(measures, start=1):
        m_el = ET.SubElement(part, "measure", number=str(m_idx))
        m_end = m_start + m_len

        rh_in_m = [n for n in rh_q if n[0] < m_end and n[1] > m_start]
        lh_in_m = [n for n in lh_q if n[0] < m_end and n[1] > m_start]
        rh_has_incoming_tie = any(n[0] < m_start < n[1] for n in rh_in_m)
        lh_has_incoming_tie = any(n[0] < m_start < n[1] for n in lh_in_m)

        # 左手 (Staff 2) の音域に応じた音部記号切替 (前小節からのタイ継続中は維持しタイ終了後に切替)
        if lh_has_incoming_tie:
            desired_lh_clef = prev_lh_clef
        elif lh_in_m:
            lh_min = min(n[2] for n in lh_in_m)
            lh_max = max(n[2] for n in lh_in_m)
            if lh_min >= 55 and lh_max >= 64:
                desired_lh_clef = "G"
            elif lh_min < 52 or lh_max < 60:
                desired_lh_clef = "F"
            else:
                desired_lh_clef = prev_lh_clef
        else:
            desired_lh_clef = prev_lh_clef

        # この小節で有効な調
        m_keys = [c[2] for c in chords_div if m_start <= c[0] < m_end and c[2]]
        cur_fifths, cur_mode = (
            parse_key_signature(m_keys[0])
            if m_keys
            else (prev_fifths if prev_fifths is not None else 0, prev_mode or "major")
        )
        need_lh_clef_change = m_idx > 1 and desired_lh_clef != prev_lh_clef
        need_attr = (
            m_idx == 1
            or (cur_fifths, cur_mode) != (prev_fifths, prev_mode)
            or (beats, beat_type) != prev_ts
            or need_lh_clef_change
        )
        if need_attr:
            attr = ET.SubElement(m_el, "attributes")
            if m_idx == 1:
                ET.SubElement(attr, "divisions").text = str(DIVISIONS_PER_QUARTER)
            if m_idx == 1 or (cur_fifths, cur_mode) != (prev_fifths, prev_mode):
                key_el = ET.SubElement(attr, "key")
                ET.SubElement(key_el, "fifths").text = str(cur_fifths)
                ET.SubElement(key_el, "mode").text = cur_mode
                prev_fifths, prev_mode = cur_fifths, cur_mode
                key_count += 1
            if m_idx == 1 or (beats, beat_type) != prev_ts:
                time_el = ET.SubElement(attr, "time")
                ET.SubElement(time_el, "beats").text = str(beats)
                ET.SubElement(time_el, "beat-type").text = str(beat_type)
                prev_ts = (beats, beat_type)
            if m_idx == 1:
                ET.SubElement(attr, "staves").text = "2"
                c1 = ET.SubElement(attr, "clef", number="1")
                ET.SubElement(c1, "sign").text = "G"
                ET.SubElement(c1, "line").text = "2"
                c2 = ET.SubElement(attr, "clef", number="2")
                ET.SubElement(c2, "sign").text = desired_lh_clef
                ET.SubElement(c2, "line").text = "2" if desired_lh_clef == "G" else "4"
                prev_lh_clef = desired_lh_clef
            elif need_lh_clef_change:
                c2 = ET.SubElement(attr, "clef", number="2")
                ET.SubElement(c2, "sign").text = desired_lh_clef
                ET.SubElement(c2, "line").text = "2" if desired_lh_clef == "G" else "4"
                prev_lh_clef = desired_lh_clef

        # テンポ表記
        m_tempos = [(t, b) for t, b in tempos_div if m_start <= t < m_end]
        if m_tempos:
            latest_bpm = m_tempos[-1][1]
            if prev_bpm is None or abs(latest_bpm - prev_bpm) >= 0.1:
                _append_tempo_direction(m_el, latest_bpm)
                prev_bpm = latest_bpm
                tempo_count += 1

        # 8va (右手高音域: 上加線4本超 F6+/D5+, タイ継続境界は切替保留) 判定
        want_8va = active_8va
        if rh_has_incoming_tie:
            want_8va = active_8va
        elif not rh_in_m:
            want_8va = False
        else:
            rh_onset_map: dict[int, list[tuple[int, int, int]]] = {}
            for s_div, e_div, p_v, _vel in rh_in_m:
                cs = max(m_start, s_div)
                ce = min(m_end, e_div)
                if ce > cs:
                    rh_onset_map.setdefault(cs, []).append((ce - cs, p_v, 0))
            rh_onsets_m = sorted(rh_onset_map)
            if rh_onsets_m:
                first_ps = [it[1] for it in rh_onset_map[rh_onsets_m[0]]]
                if not active_8va and rh_onsets_m[0] <= m_start + DIVISIONS_PER_QUARTER:
                    if _should_start_8va_at(rh_onsets_m, rh_onset_map, 0):
                        want_8va = True
                elif active_8va and (min(first_ps) < 72 or max(first_ps) < 86):
                    want_8va = False
        if want_8va and not active_8va:
            _append_octave_shift(m_el, staff_num=1, shift_type="down", number=1)
            active_8va = True
        elif not want_8va and active_8va:
            _append_octave_shift(m_el, staff_num=1, shift_type="stop", number=1)
            active_8va = False

        # この小節内のコード進行を取得 (Staff 1 内の正確な拍位置へ配置)
        m_chords = [(t, ch) for t, ch, _ in chords_div if ch and m_start <= t < m_end]

        active_fifths = prev_fifths if prev_fifths is not None else 0
        rh_acc_tracker.begin_measure(active_fifths)
        lh_acc_tracker.begin_measure(active_fifths)
        prefer_flat = active_fifths < 0
        pedals_in_m = [(t, d) for t, d in pedals_div if m_start <= t < m_end]

        if m_idx in poly_rh:
            rh_v1, rh_v2 = poly_rh[m_idx]
            _, active_8va = _emit_staff_measure_content(
                m_el,
                staff_num=1,
                m_start_div=m_start,
                m_len_div=m_len,
                notes=rh_v1,
                prefer_flat=prefer_flat,
                chords_in_measure=m_chords,
                expr_by_key=rh_expr_map,
                grace_by_div=rh_grace_map,
                initial_octave_shift=active_8va,
                voice_str_override="1",
                stem_direction="up",
                beats=beats,
                beat_type=beat_type,
                fifths=active_fifths,
                chord_timeline=chord_timeline,
                acc_tracker=rh_acc_tracker,
                dyn_plan=dyn_plan,
                active_wedge=active_wedge,
                allow_midbar_switches=True,
                tie_spell_cache=tie_spell_cache,
            )
            bk_rh = ET.SubElement(m_el, "backup")
            ET.SubElement(bk_rh, "duration").text = str(m_len)
            _emit_staff_measure_content(
                m_el,
                staff_num=1,
                m_start_div=m_start,
                m_len_div=m_len,
                notes=rh_v2,
                prefer_flat=prefer_flat,
                beats=beats,
                beat_type=beat_type,
                fifths=active_fifths,
                chord_timeline=chord_timeline,
                acc_tracker=rh_acc_tracker,
                voice_str_override="2",
                stem_direction="down",
                allow_midbar_switches=False,
                tie_spell_cache=tie_spell_cache,
            )
        else:
            _, active_8va = _emit_staff_measure_content(
                m_el,
                staff_num=1,
                m_start_div=m_start,
                m_len_div=m_len,
                notes=rh_in_m,
                prefer_flat=prefer_flat,
                chords_in_measure=m_chords,
                expr_by_key=rh_expr_map,
                grace_by_div=rh_grace_map,
                initial_octave_shift=active_8va,
                beats=beats,
                beat_type=beat_type,
                fifths=active_fifths,
                chord_timeline=chord_timeline,
                acc_tracker=rh_acc_tracker,
                dyn_plan=dyn_plan,
                slur_starts=slur_starts,
                slur_stops=slur_stops,
                active_wedge=active_wedge,
                tie_spell_cache=tie_spell_cache,
            )
        backup = ET.SubElement(m_el, "backup")
        ET.SubElement(backup, "duration").text = str(m_len)

        # 8vb (左手低音域・ヘ音記号時のみ、単発跳躍過剰適用防止・タイ継続中は切替保留) 判定
        want_8vb = active_8vb and desired_lh_clef == "F"
        if desired_lh_clef == "G" or not lh_in_m:
            want_8vb = False
        elif lh_has_incoming_tie:
            want_8vb = active_8vb
        else:
            lh_onset_map: dict[int, list[tuple[int, int, int]]] = {}
            for s_div, e_div, p_v, _vel in lh_in_m:
                cs = max(m_start, s_div)
                ce = min(m_end, e_div)
                if ce > cs:
                    lh_onset_map.setdefault(cs, []).append((ce - cs, p_v, 0))
            lh_onsets_m = sorted(lh_onset_map)
            if lh_onsets_m:
                first_lps = [it[1] for it in lh_onset_map[lh_onsets_m[0]]]
                if not active_8vb and lh_onsets_m[0] <= m_start + DIVISIONS_PER_QUARTER:
                    if _should_start_8vb_at(lh_onsets_m, lh_onset_map, 0):
                        want_8vb = True
                elif active_8vb and (max(first_lps) > 52 or min(first_lps) > 38):
                    want_8vb = False
        if want_8vb and not active_8vb:
            _append_octave_shift(m_el, staff_num=2, shift_type="up", number=2)
            active_8vb = True
        elif not want_8vb and active_8vb:
            _append_octave_shift(m_el, staff_num=2, shift_type="stop", number=2)
            active_8vb = False

        if m_idx in poly_lh:
            lh_v5, lh_v6 = poly_lh[m_idx]
            prev_lh_clef, active_8vb = _emit_staff_measure_content(
                m_el,
                staff_num=2,
                m_start_div=m_start,
                m_len_div=m_len,
                notes=lh_v5,
                prefer_flat=prefer_flat,
                pedals_in_measure=pedals_in_m,
                expr_by_key=lh_expr_map,
                grace_by_div=lh_grace_map,
                initial_lh_clef=desired_lh_clef,
                initial_octave_shift=active_8vb,
                voice_str_override="5",
                stem_direction="up",
                beats=beats,
                beat_type=beat_type,
                fifths=active_fifths,
                chord_timeline=chord_timeline,
                acc_tracker=lh_acc_tracker,
                allow_midbar_switches=False,
                tie_spell_cache=tie_spell_cache,
            )
            bk_lh = ET.SubElement(m_el, "backup")
            ET.SubElement(bk_lh, "duration").text = str(m_len)
            _emit_staff_measure_content(
                m_el,
                staff_num=2,
                m_start_div=m_start,
                m_len_div=m_len,
                notes=lh_v6,
                prefer_flat=prefer_flat,
                initial_lh_clef=desired_lh_clef,
                voice_str_override="6",
                stem_direction="down",
                beats=beats,
                beat_type=beat_type,
                fifths=active_fifths,
                chord_timeline=chord_timeline,
                acc_tracker=lh_acc_tracker,
                allow_midbar_switches=False,
                tie_spell_cache=tie_spell_cache,
            )
        else:
            prev_lh_clef, active_8vb = _emit_staff_measure_content(
                m_el,
                staff_num=2,
                m_start_div=m_start,
                m_len_div=m_len,
                notes=lh_in_m,
                prefer_flat=prefer_flat,
                pedals_in_measure=pedals_in_m,
                expr_by_key=lh_expr_map,
                grace_by_div=lh_grace_map,
                initial_lh_clef=desired_lh_clef,
                initial_octave_shift=active_8vb,
                beats=beats,
                beat_type=beat_type,
                fifths=active_fifths,
                chord_timeline=chord_timeline,
                acc_tracker=lh_acc_tracker,
                counterpart_notes=rh_in_m,
                tie_spell_cache=tie_spell_cache,
            )

        # 最終小節で開いている 8va / 8vb / wedge を閉じる
        if m_idx == len(measures):
            if active_wedge[0]:
                _append_wedge_direction(m_el, "stop", staff_num=1)
                active_wedge[0] = False
            if active_8va:
                _append_octave_shift(m_el, staff_num=1, shift_type="stop", number=1)
                active_8va = False
            if active_8vb:
                _append_octave_shift(m_el, staff_num=2, shift_type="stop", number=2)
                active_8vb = False

        if len(preview_lines) < 16:
            ch_txt = ", ".join(c[1] for c in m_chords) if m_chords else "-"
            preview_lines.append(
                f"M{m_idx:03d} ({beats}/{beat_type}, {prev_bpm or 120.0:.0f}BPM) "
                f"| Chord: {ch_txt} | RH:{len(rh_in_m)} LH:{len(lh_in_m)}"
            )

    ET.indent(score, space="  ")
    xml_body = ET.tostring(score, encoding="unicode")
    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n'
    )
    out.write_text(header + xml_body + "\n", encoding="utf-8")

    return MusicXmlExportResult(
        output_path=out,
        measure_count=len(measures),
        note_count_rh=len(rh_q),
        note_count_lh=len(lh_q),
        chord_count=len(chords_div),
        pedal_count=len(pedals_div),
        tempo_count=tempo_count,
        key_count=key_count,
        expression_counts=expr_counts,
        preview_lines=preview_lines,
    )


def export_session_to_musicxml(
    *,
    port: int,
    rh_track_id: int,
    lh_track_id: int | None,
    output_path: str | Path,
    title: str = "Piano Score",
    composer: str = "SoundCraft",
    chord_source: str = "autosave",  # "session" | "autosave" | "json"
    chord_json_path: str = "",
    min_grid_div: int = 6,
    allow_triplets: bool = True,
    split_pitch: int = 60,
) -> MusicXmlExportResult:
    """SoundCraft セッションから左右手・テンポ・拍子・コード・ペダルを取得し MusicXML 書き出し。"""
    client = SoundCraftClient(port=int(port))
    session, _rh_tr, rh_notes = fetch_track_notes_for_split(client, int(rh_track_id))
    tpb = int(session.get("ticks_per_beat", DEFAULT_TICKS_PER_QUARTER) or DEFAULT_TICKS_PER_QUARTER)
    tempo_events = parse_tempo_events_from_session(session)
    beats, beat_type = get_session_meter(session)
    time_sig_events = [(0, beats, beat_type)]

    lh_notes: list[HandNote] | None = None
    if lh_track_id is not None and int(lh_track_id) != int(rh_track_id):
        _s2, _lh_tr, lh_notes = fetch_track_notes_for_split(client, int(lh_track_id))

    if not rh_notes and not lh_notes:
        raise ValueError(
            "選択したトラックに MIDI ノートが含まれていません。"
            "ノートを含む右手（または単一）MIDI トラックを選択し、"
            "「トラック更新」後に再実行してください。"
        )

    pedals = fetch_cc64_pedal_events(client, int(lh_track_id or rh_track_id))
    if chord_source == "session":
        chords = extract_chord_events_from_session(session)
    elif chord_source == "json":
        if not chord_json_path or not Path(chord_json_path).expanduser().is_file():
            raise FileNotFoundError(
                "指定されたコード解析 JSON が見つかりません。"
                "「参照...」から既存の .json ファイルを選択するか、"
                "コード/調ソースを「コード自動保存」または"
                "「SoundCraft セッションマーカー」に変更してください。"
            )
        chords = load_chord_events_from_json(chord_json_path)
    else:
        chords = load_chord_events_from_json(chord_json_path) if chord_json_path else []

    return build_musicxml_score(
        rh_notes=rh_notes,
        lh_notes=lh_notes,
        output_path=output_path,
        title=title,
        composer=composer,
        tempo_events=tempo_events,
        time_sig_events=time_sig_events,
        chord_events=chords,
        pedal_events=pedals,
        ticks_per_beat=tpb,
        min_grid_div=min_grid_div,
        allow_triplets=allow_triplets,
        split_pitch=split_pitch,
    )
