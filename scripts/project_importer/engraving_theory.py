"""標準ピアノ浄書規則の音楽理論・記譜補助（異名同音・親切臨時記号・連桁・強弱・スラー・対位法）モジュール。"""

from __future__ import annotations

import re
from dataclasses import dataclass

DIVISIONS_PER_QUARTER = 48

_STEP_TO_PC: dict[str, int] = {
    "C": 0,
    "D": 2,
    "E": 4,
    "F": 5,
    "G": 7,
    "A": 9,
    "B": 11,
}
_STEP_ORDER = "CDEFGAB"
_SHARP_ORDER = "FCGDAEB"
_FLAT_ORDER = "BEADGCF"

_DEFAULT_SPELL_SHARP: list[tuple[str, int]] = [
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

_DEFAULT_SPELL_FLAT: list[tuple[str, int]] = [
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

_CHORD_TOKEN_RE = re.compile(r"^([A-G])([#b♯♭]?)(.*)$")

_DURATION_BEAM_LEVELS: dict[str, int] = {
    "eighth": 1,
    "16th": 2,
    "32nd": 3,
    "64th": 4,
}

_ACCIDENTAL_NAMES: dict[int, str] = {
    -2: "flat-flat",
    -1: "flat",
    0: "natural",
    1: "sharp",
    2: "double-sharp",
}


def key_alter_map(fifths: int) -> dict[str, int]:
    """調号 (fifths: -7..+7) における A〜G 各幹音の標準 alter (-1/0/+1) マップを返す。"""
    alters = {s: 0 for s in _STEP_ORDER}
    f = max(-7, min(7, int(fifths)))
    if f > 0:
        for s in _SHARP_ORDER[:f]:
            alters[s] = 1
    elif f < 0:
        for s in _FLAT_ORDER[:-f]:
            alters[s] = -1
    return alters


def _diatonic_pc_spell_map(fifths: int) -> dict[int, tuple[str, int]]:
    """調号構成音 7 音それぞれのピッチクラス -> (step, alter) 対応を返す。"""
    alters = key_alter_map(fifths)
    pc_map: dict[int, tuple[str, int]] = {}
    for step, alt in alters.items():
        pc = (_STEP_TO_PC[step] + alt) % 12
        pc_map[pc] = (step, alt)
    return pc_map


def chord_pc_spell_map(chord_name: str) -> dict[int, tuple[str, int]]:
    """コードネーム（例: G#7, Ebmaj7, Fm7b5）から構成音ピッチクラスの厳密綴りを推定する。"""
    cleaned = chord_name.strip().replace("♭", "b").replace("♯", "#")
    base = cleaned.split("/", 1)[0].strip()
    m = _CHORD_TOKEN_RE.match(base)
    if not m:
        return {}

    root_step = m.group(1)
    alt_str = m.group(2)
    suffix = m.group(3).strip()
    root_alt = 1 if alt_str == "#" else (-1 if alt_str == "b" else 0)
    root_pc = (_STEP_TO_PC[root_step] + root_alt) % 12
    root_idx = _STEP_ORDER.index(root_step)

    # 度数オフセット -> 半音数（ルート基準）
    is_minor = suffix.startswith("m") and not suffix.startswith("maj")
    is_dim = "dim" in suffix or "o" in suffix
    is_aug = "aug" in suffix or "+" in suffix
    is_sus4 = "sus4" in suffix
    is_sus2 = "sus2" in suffix

    degree_semitones: list[tuple[int, int]] = [(0, 0)]
    if is_sus4:
        degree_semitones.append((3, 5))
    elif is_sus2:
        degree_semitones.append((1, 2))
    elif is_minor or is_dim:
        degree_semitones.append((2, 3))
    else:
        degree_semitones.append((2, 4))

    if "b5" in suffix or "-5" in suffix or is_dim:
        degree_semitones.append((4, 6))
    elif is_aug or "#5" in suffix or "+5" in suffix:
        degree_semitones.append((4, 8))
    else:
        degree_semitones.append((4, 7))

    if "dim7" in suffix or "o7" in suffix:
        degree_semitones.append((6, 9))
    elif "maj7" in suffix or "M7" in suffix or "Δ7" in suffix:
        degree_semitones.append((6, 11))
    elif "7" in suffix or "9" in suffix or "11" in suffix or "13" in suffix:
        degree_semitones.append((6, 10))
    elif "6" in suffix:
        degree_semitones.append((5, 9))

    out: dict[int, tuple[str, int]] = {}
    for deg_offset, semis in degree_semitones:
        step = _STEP_ORDER[(root_idx + deg_offset) % 7]
        target_pc = (root_pc + semis) % 12
        diff = (target_pc - _STEP_TO_PC[step]) % 12
        if diff > 6:
            diff -= 12
        # ダブル臨時記号は実用的可読性のため採用せず通常スペルへ委ねる
        if abs(diff) <= 1:
            out[target_pc] = (step, diff)
    return out


def spell_midi_pitch(
    midi_pitch: int,
    *,
    fifths: int,
    chord_name: str = "",
    melody_direction: int = 0,
) -> tuple[str, int, int]:
    """調号・コード構成音・進行方向から (step, alter, octave) を厳密決定する。"""
    p = int(midi_pitch)
    pc = p % 12

    # 1. コード構成音としての文脈スペリング（例: G#7 の B#）
    if chord_name:
        chord_map = chord_pc_spell_map(chord_name)
        if pc in chord_map:
            step, alter = chord_map[pc]
            return step, alter, _calc_octave(p, step, alter)

    # 2. 現在の調号構成音（例: F# major の E#, Gb major の Cb）
    diatonic_map = _diatonic_pc_spell_map(fifths)
    if pc in diatonic_map:
        step, alter = diatonic_map[pc]
        return step, alter, _calc_octave(p, step, alter)

    # 3. 経過的非和声音は進行方向 (>0 上行=#, <0 下行=b) または調号極性に従う
    if melody_direction > 0:
        prefer_flat = False
    elif melody_direction < 0:
        prefer_flat = True
    else:
        prefer_flat = fifths < 0
    table = _DEFAULT_SPELL_FLAT if prefer_flat else _DEFAULT_SPELL_SHARP
    step, alter = table[pc]
    return step, alter, _calc_octave(p, step, alter)


def _calc_octave(midi_pitch: int, step: str, alter: int) -> int:
    """異名同音 (B#3=C4=60, Cb4=B3=59 等) に対して正しい表記オクターブを算出する。"""
    # (octave + 1) * 12 + _STEP_TO_PC[step] + alter == midi_pitch を解く
    base_val = midi_pitch - _STEP_TO_PC[step] - alter
    return int(round(base_val / 12.0)) - 1


def accidental_text(alter: int) -> str:
    """MusicXML <accidental> 要素のテキスト名を返す。"""
    return _ACCIDENTAL_NAMES.get(int(alter), "natural")


class MeasureAccidentalTracker:
    """小節を跨いだ臨時記号状態を追跡し、親切臨時記号 (Cautionary Accidentals) を判定する。"""

    def __init__(self, fifths: int) -> None:
        self._fifths = fifths
        self._key_alters = key_alter_map(fifths)
        self._prev_bar_altered: dict[tuple[int, str], int] = {}
        self._cur_bar_state: dict[tuple[int, str], int] = {}
        self._cur_bar_altered: dict[tuple[int, str], int] = {}

    def begin_measure(self, fifths: int) -> None:
        """新小節開始時に前小節の一時臨時記号情報を引き継ぐ。"""
        if fifths != self._fifths:
            # 転調直後は前小節の臨時記号をリセット（新調号が明示されるため）
            self._fifths = fifths
            self._key_alters = key_alter_map(fifths)
            self._prev_bar_altered = {}
        else:
            self._prev_bar_altered = dict(self._cur_bar_altered)
        self._cur_bar_state = {}
        self._cur_bar_altered = {}

    def check_note(
        self,
        octave: int,
        step: str,
        alter: int,
        *,
        is_tie_stop: bool,
    ) -> tuple[str | None, bool]:
        """音符に必要な (accidental_text, cautionary) を返す。"""
        key = (octave, step)
        key_alt = self._key_alters.get(step, 0)
        if is_tie_stop:
            return None, False

        if key in self._cur_bar_state:
            prev_alt_in_bar = self._cur_bar_state[key]
            if prev_alt_in_bar != alter:
                self._cur_bar_state[key] = alter
                if alter != key_alt:
                    self._cur_bar_altered[key] = alter
                return accidental_text(alter), False
            return None, False

        # 今小節で初出の音高
        self._cur_bar_state[key] = alter
        if alter != key_alt:
            self._cur_bar_altered[key] = alter
            return accidental_text(alter), False

        # 調号通りに戻った初出音が前小節で臨時変化していた場合は親切臨時記号を付与する
        if key in self._prev_bar_altered and self._prev_bar_altered[key] != alter:
            return accidental_text(alter), True
        return None, False


def beam_group_id(
    pos_in_bar: int,
    beats: int,
    beat_type: int,
    *,
    is_pure_eighth_run: bool = False,
) -> int:
    """拍子規則に基づく連桁グループ番号を返す（4/4・3/4・6/8 対応）。"""
    if beat_type == 8 and beats % 3 == 0:
        # 6/8, 9/8, 12/8 は付点4分 (72 div = 8分3個) 単位
        return pos_in_bar // (DIVISIONS_PER_QUARTER * 3 // 2)
    if beats == 4 and beat_type == 4 and is_pure_eighth_run:
        # 4/4 の純粋 8 分音符連続列は 1-2拍 (0..96) / 3-4拍 (96..192) の半小節単位
        return pos_in_bar // (DIVISIONS_PER_QUARTER * 2)
    return pos_in_bar // DIVISIONS_PER_QUARTER


def compute_beam_tags_for_sequence(
    items: list[dict[str, object]],
    *,
    beats: int,
    beat_type: int,
) -> list[dict[int, str]]:
    """連続する音符スロット列に対する各 <beam number="k"> タグ辞書リストを返す。

    items の各要素: {"pos": int, "dur": int, "type": str, "is_rest": bool, "break_before": bool}
    """
    n = len(items)
    result: list[dict[int, str]] = [{} for _ in range(n)]
    if n < 2:
        return result

    # 4/4 半小節内に 8 分音符 (dur=24) のみ連続する範囲を判定
    pure_eighth_halfbar: set[int] = set()
    if beats == 4 and beat_type == 4:
        for half_idx in (0, 1):
            lo = half_idx * (DIVISIONS_PER_QUARTER * 2)
            hi = lo + (DIVISIONS_PER_QUARTER * 2)
            in_half = [
                it for it in items if lo <= int(it["pos"]) < hi and not bool(it.get("break_before"))
            ]
            if len(in_half) >= 2 and all(
                not bool(it["is_rest"]) and str(it["type"]) == "eighth" and int(it["dur"]) == 24
                for it in in_half
            ):
                pure_eighth_halfbar.add(half_idx)

    # 連桁候補の連続区間へ分割
    segments: list[list[int]] = []
    cur_seg: list[int] = []
    cur_grp: int | None = None
    for idx, it in enumerate(items):
        p_type = str(it["type"])
        lvl = 0 if bool(it["is_rest"]) else _DURATION_BEAM_LEVELS.get(p_type, 0)
        pos = int(it["pos"])
        half_idx = pos // (DIVISIONS_PER_QUARTER * 2)
        grp = beam_group_id(
            pos,
            beats,
            beat_type,
            is_pure_eighth_run=(half_idx in pure_eighth_halfbar),
        )
        if lvl == 0 or bool(it.get("break_before")):
            if len(cur_seg) >= 2:
                segments.append(cur_seg)
            cur_seg = []
            cur_grp = None
            if lvl > 0 and bool(it.get("break_before")):
                cur_seg = [idx]
                cur_grp = grp
            continue
        if cur_grp is not None and grp == cur_grp:
            cur_seg.append(idx)
        else:
            if len(cur_seg) >= 2:
                segments.append(cur_seg)
            cur_seg = [idx]
            cur_grp = grp
    if len(cur_seg) >= 2:
        segments.append(cur_seg)

    for seg in segments:
        levels = [_DURATION_BEAM_LEVELS[str(items[i]["type"])] for i in seg]
        max_lvl = max(levels)
        for m_idx, global_idx in enumerate(seg):
            my_lvl = levels[m_idx]
            prev_lvl = levels[m_idx - 1] if m_idx > 0 else 0
            next_lvl = levels[m_idx + 1] if m_idx + 1 < len(seg) else 0
            tags: dict[int, str] = {}
            for lvl_num in range(1, min(my_lvl, max_lvl) + 1):
                has_prev = prev_lvl >= lvl_num
                has_next = next_lvl >= lvl_num
                if has_prev and has_next:
                    tags[lvl_num] = "continue"
                elif not has_prev and has_next:
                    tags[lvl_num] = "begin"
                elif has_prev and not has_next:
                    tags[lvl_num] = "end"
                else:
                    # 同一グループ内で上の桁だけ単独になる場合はフック方向を決定
                    tags[lvl_num] = "forward hook" if m_idx == 0 else "backward hook"
            result[global_idx] = tags
    return result


def synthesize_missing_pedals(
    raw_notes: list[tuple[int, int, int, int]],
    flattened_notes: list[tuple[int, int, int, int]],
    chord_divs: list[int],
) -> list[tuple[int, bool]]:
    """CC#64 ペダルが存在しない素材で長音切り詰めが生じた区間へ自動サステインペダルを補完する。"""
    if not raw_notes or not flattened_notes:
        return []
    # 同一開始位置・ピッチごとに切り詰め前後の終端差を確認
    flat_end_by_key: dict[tuple[int, int], int] = {(s, p): e for s, e, p, _v in flattened_notes}
    hold_spans: list[tuple[int, int]] = []
    for s_div, orig_e, p, _v in raw_notes:
        cut_e = flat_end_by_key.get((s_div, p))
        if cut_e is not None and orig_e - cut_e >= 24 and (orig_e - s_div) >= 48:
            hold_spans.append((s_div, orig_e))
    if not hold_spans:
        return []

    # 重なるペダル区間を結合し、コード変化境界でペダルを踏み替える
    hold_spans.sort()
    merged: list[list[int]] = []
    for s, e in hold_spans:
        if merged and s <= merged[-1][1] + 12:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])

    sorted_chords = sorted(set(chord_divs))
    events: list[tuple[int, bool]] = []
    for s, e in merged:
        if e - s < 48:
            continue
        cuts = [ct for ct in sorted_chords if s + 24 <= ct <= e - 24]
        pts = [s, *cuts, e]
        for idx in range(len(pts) - 1):
            seg_s, seg_e = pts[idx], pts[idx + 1]
            if seg_e - seg_s >= 24:
                events.append((seg_s, True))
                events.append((seg_e - 6, False))
    events.sort(key=lambda item: (item[0], 0 if not item[1] else 1))
    return events


@dataclass(frozen=True, slots=True)
class DynamicExpressionPlan:
    """ベロシティから推定した強弱記号・クレッシェンド/デクレッシェンド配置マップ。"""

    dynamics_by_div: dict[int, str]
    wedge_starts_by_div: dict[int, str]  # "crescendo" | "diminuendo"
    wedge_stops_at_div: set[int]


_DYN_THRESHOLDS: list[tuple[str, float, float]] = [
    ("pp", 0.0, 42.0),
    ("p", 42.0, 58.0),
    ("mp", 58.0, 74.0),
    ("mf", 74.0, 90.0),
    ("f", 90.0, 108.0),
    ("ff", 108.0, 128.0),
]


def _vel_to_dynamic(vel: float) -> str:
    if vel < 42:
        return "pp"
    if vel < 58:
        return "p"
    if vel < 74:
        return "mp"
    if vel < 90:
        return "mf"
    if vel < 108:
        return "f"
    return "ff"


def _vel_with_hysteresis(vel: float, current_dyn: str) -> str:
    """現在強弱の境界に ±4 のヒステリシスを持たせて小幅な揺れによる切替を防ぐ。"""
    if not current_dyn:
        return _vel_to_dynamic(vel)
    for name, lo, hi in _DYN_THRESHOLDS:
        if name == current_dyn:
            low_bound = lo - 4.0 if name != "pp" else -1.0
            high_bound = hi + 4.0 if name != "ff" else 999.0
            if low_bound <= vel < high_bound:
                return current_dyn
            break
    return _vel_to_dynamic(vel)


def estimate_dynamics_and_wedges(
    rh_notes: list[tuple[int, int, int, int]],
) -> DynamicExpressionPlan:
    """ベロシティ推移からセクション強弱 (pp〜ff) と重複しない wedge をバランス良く推定する。"""
    if not rh_notes:
        return DynamicExpressionPlan({}, {}, set())

    by_t: dict[int, list[int]] = {}
    for s, _e, _p, vel in rh_notes:
        by_t.setdefault(s, []).append(int(vel))
    onsets = sorted(by_t)
    if len(onsets) < 4:
        return DynamicExpressionPlan({}, {}, set())

    raw_vels = [float(max(by_t[t])) for t in onsets]
    # 3点移動平均（wedge 探索用の滑らかなローカル勾配）
    smooth_vels: list[float] = []
    for k_idx in range(len(raw_vels)):
        lo = max(0, k_idx - 1)
        hi = min(len(raw_vels), k_idx + 2)
        smooth_vels.append(sum(raw_vels[lo:hi]) / float(hi - lo))

    # 1 小節幅 (前後 ±96 div = 4拍ウィンドウ) の局所平均（セクション強弱判定用）
    section_vels: list[float] = []
    half_win = DIVISIONS_PER_QUARTER * 2
    for t in onsets:
        vals = [raw_vels[k] for k, tk in enumerate(onsets) if abs(tk - t) <= half_win]
        section_vels.append(sum(vals) / float(max(1, len(vals))))

    # 1. 明確なクレッシェンド / デクレッシェンド (3拍〜2小節・差 >= 18) を確定し相互離隔 2 拍以上
    wedge_starts: dict[int, str] = {}
    wedge_stops: set[int] = set()
    wedge_spans: list[tuple[int, int]] = []
    w_idx = 0
    while w_idx + 3 < len(onsets):
        if wedge_spans and onsets[w_idx] < wedge_spans[-1][1] + (DIVISIONS_PER_QUARTER * 2):
            w_idx += 1
            continue
        best_j = -1
        best_kind = ""
        v0 = smooth_vels[w_idx]
        for j in range(min(len(onsets) - 1, w_idx + 10), w_idx + 2, -1):
            span_div = onsets[j] - onsets[w_idx]
            if span_div < DIVISIONS_PER_QUARTER * 3 or span_div > DIVISIONS_PER_QUARTER * 8:
                continue
            dv = smooth_vels[j] - v0
            if dv >= 18.0 and all(
                smooth_vels[k + 1] >= smooth_vels[k] - 3.0 for k in range(w_idx, j)
            ):
                best_j = j
                best_kind = "crescendo"
                break
            if dv <= -18.0 and all(
                smooth_vels[k + 1] <= smooth_vels[k] + 3.0 for k in range(w_idx, j)
            ):
                best_j = j
                best_kind = "diminuendo"
                break
        if best_j > w_idx:
            wedge_starts[onsets[w_idx]] = best_kind
            wedge_stops.add(onsets[best_j])
            wedge_spans.append((onsets[w_idx], onsets[best_j]))
            w_idx = best_j + 1
        else:
            w_idx += 1

    # 2. セクション強弱記号 (pp〜ff): ±4 ヒステリシス + 最小 2 小節 (出戻り 4 小節) + wedge 1拍回避
    guard_pad = DIVISIONS_PER_QUARTER

    def _overlaps_wedge(t_div: int) -> bool:
        return any((ws - guard_pad) <= t_div <= (we + guard_pad) for ws, we in wedge_spans)

    dynamics_by_div: dict[int, str] = {}
    last_dyn = ""
    prev_dyn = ""
    last_dyn_div = -9999
    min_change_gap = DIVISIONS_PER_QUARTER * 8  # 通常変化は最小 2 小節 (8拍)
    min_return_gap = DIVISIONS_PER_QUARTER * 16  # 同水準への出戻り (f->mf->f) は最小 4 小節 (16拍)
    for dyn_idx, t in enumerate(onsets):
        if _overlaps_wedge(t):
            continue
        if not last_dyn:
            d0 = _vel_to_dynamic(section_vels[dyn_idx])
            dynamics_by_div[t] = d0
            last_dyn = d0
            last_dyn_div = t
            continue
        d = _vel_with_hysteresis(section_vels[dyn_idx], last_dyn)
        if d == last_dyn:
            continue
        req_gap = min_return_gap if d == prev_dyn else min_change_gap
        if (t - last_dyn_div) >= req_gap:
            dynamics_by_div[t] = d
            prev_dyn = last_dyn
            last_dyn = d
            last_dyn_div = t

    return DynamicExpressionPlan(dynamics_by_div, wedge_starts, wedge_stops)


def estimate_phrase_slurs(
    notes: list[tuple[int, int, int, int]],
) -> tuple[set[int], set[int]]:
    """休符・和音連打・同音反復を除外し、滑らかな旋律レガートのみにスラーを付与する。"""
    if not notes:
        return set(), set()
    by_t: dict[int, list[tuple[int, int, int, int]]] = {}
    for item in notes:
        by_t.setdefault(item[0], []).append(item)
    onsets = sorted(by_t)
    if len(onsets) < 4:
        return set(), set()

    slur_starts: set[int] = set()
    slur_stops: set[int] = set()

    def _top_pitch(t: int) -> int:
        return max(it[2] for it in by_t[t])

    phrase: list[int] = [onsets[0]]
    for t in onsets[1:]:
        prev_t = phrase[-1]
        prev_items = by_t[prev_t]
        cur_items = by_t[t]
        prev_end = min(it[1] for it in prev_items)
        gap = t - prev_end
        # 休符あり (gap > 0)、3音以上の和音連続、同音連打、10半音以上の大跳躍でフレーズを区切る
        prev_top = _top_pitch(prev_t)
        cur_top = _top_pitch(t)
        is_melodic_step = 0 < abs(cur_top - prev_top) <= 7
        is_melody_line = len(cur_items) == 1 and len(prev_items) == 1
        if (
            gap <= 0
            and is_melodic_step
            and is_melody_line
            and len(phrase) < 8
            and (t - phrase[0]) <= DIVISIONS_PER_QUARTER * 6
        ):
            phrase.append(t)
        else:
            _commit_slur_phrase(phrase, by_t, slur_starts, slur_stops)
            phrase = [t]
    _commit_slur_phrase(phrase, by_t, slur_starts, slur_stops)
    return slur_starts, slur_stops


def _commit_slur_phrase(
    phrase: list[int],
    by_t: dict[int, list[tuple[int, int, int, int]]],
    slur_starts: set[int],
    slur_stops: set[int],
) -> None:
    if len(phrase) < 4:
        return
    if any(len(by_t[t]) >= 2 for t in phrase):
        return
    top_pitches = [by_t[t][0][2] for t in phrase]
    # 音域が狭い上下反復や単調パターンを除外し、歌う旋律フレーズのみ採用する
    if len(set(top_pitches)) < 3 or (max(top_pitches) - min(top_pitches)) < 3:
        return
    if (phrase[-1] - phrase[0]) < DIVISIONS_PER_QUARTER * 2:
        return
    slur_starts.add(phrase[0])
    slur_stops.add(phrase[-1])


def split_contrapuntal_measure_voices(
    notes_in_measure: list[tuple[int, int, int, int]],
    m_start_div: int,
    m_len_div: int,
) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]] | None:
    """明確な独立2声部（2分音符以上の保続声部＋別音域の動く声部）のみ 2 声部へ分離する。

    該当しない通常小節では None を返し、第 11.1 節の単一声部方針を維持する。
    """
    m_end_div = m_start_div + m_len_div
    clipped = [
        (max(m_start_div, s), min(m_end_div, e), p, v)
        for s, e, p, v in notes_in_measure
        if min(m_end_div, e) > max(m_start_div, s)
    ]
    if len(clipped) < 4:
        return None

    long_notes = [n for n in clipped if (n[1] - n[0]) >= DIVISIONS_PER_QUARTER * 2]
    short_notes = [n for n in clipped if (n[1] - n[0]) < DIVISIONS_PER_QUARTER * 2]
    if not long_notes or len(short_notes) < 2:
        return None

    # 保続声部群と移動声部群の間で時間重複があり、かつ音域が交差せず 3 半音以上分離しているか判定
    long_p_min = min(n[2] for n in long_notes)
    long_p_max = max(n[2] for n in long_notes)
    short_p_min = min(n[2] for n in short_notes)
    short_p_max = max(n[2] for n in short_notes)

    has_overlap = any(
        max(ln[0], sn[0]) < min(ln[1], sn[1]) for ln in long_notes for sn in short_notes
    )
    if not has_overlap:
        return None

    # 下声保続 + 上声動き vs 上声保続 + 下声動き
    if long_p_max + 3 <= short_p_min:
        upper, lower = short_notes, long_notes
    elif short_p_max + 3 <= long_p_min:
        upper, lower = long_notes, short_notes
    else:
        return None

    # 同一時刻に極端に重なる重複は第11.1節どおり避け、動く側も同一オンセット終端を揃える
    if not upper or not lower:
        return None
    return upper, lower
