"""単一トラック MIDI の左右手分離（5 本指・音域幅・声部連結考慮）モジュール。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from scripts.common.soundcraft_client import SoundCraftClient
from scripts.project_importer.logic import assign_unique_track_colors
from scripts.project_importer.track_sync import (
    TICKS_PER_QUARTER,
    _parse_tempo_events,
    _sample_to_beats,
)


@dataclass
class HandNote:
    """左右手割り当て対象の 1 ノート情報。"""

    note_id: int
    clip_index: int
    clip_id: int
    note_index_in_clip: int
    abs_ticks: int
    start_ticks: int
    length_ticks: int
    pitch: int
    velocity: int
    hand: str = "RH"  # "RH" | "LH"
    overridden: bool = False


@dataclass(frozen=True)
class SplitWarning:
    """5 本指・音域幅制約を超過した箇所の警告情報。"""

    abs_ticks: int
    bar: int
    beat: int
    hand: str
    reason: str


@dataclass
class HandSplitPlan:
    """左右手分離の結果とプレビュー・反映用プラン。"""

    source_track_id: int
    source_track_name: str
    sample_rate: int
    bpm: float
    beats_per_bar: int
    split_pitch: int
    max_span: int
    max_fingers: int
    notes: list[HandNote]
    warnings: list[SplitWarning]
    total_ticks: int
    clip_ids: list[int]
    summary_text: str


def pitch_to_note_name(pitch: int) -> str:
    """MIDI ノート番号を音名文字列（例: 60 -> C4）に変換する。"""
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    octave = (pitch // 12) - 1
    return f"{names[pitch % 12]}{octave}"


def fetch_track_notes_for_split(
    client: SoundCraftClient,
    track_id: int,
    *,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], list[HandNote]]:
    """SoundCraft の指定 MIDI/Instrument トラックから全クリップ・全ノートを取得する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    session = client.session_inspect("summary")
    sr = int(session.get("sample_rate", 48000))
    tempo_events = _parse_tempo_events(session)

    tr = client.track_inspect(track_id)
    if tr.get("kind") not in {"instrument", "midi"}:
        raise ValueError(f"トラック {track_id} は MIDI/Instrument トラックではありません。")

    clips = tr.get("clips", [])
    notes: list[HandNote] = []
    nid = 0
    for c_idx, clip in enumerate(clips):
        clip_id = int(clip["id"])
        clip_start_samp = int(clip.get("start", 0))
        clip_start_ticks = round(
            _sample_to_beats(clip_start_samp, tempo_events, sr) * TICKS_PER_QUARTER
        )
        notes_res = client.execute("midi.notes", {"clip": clip_id})
        raw_notes = notes_res if isinstance(notes_res, list) else notes_res.get("notes", [])
        for n_idx, item in enumerate(raw_notes):
            start_t = int(item.get("start", item.get("start_ticks", 0)))
            len_t = max(1, int(item.get("length", item.get("length_ticks", 240))))
            pitch = int(item.get("pitch", 60))
            vel = int(item.get("velocity", 80))
            notes.append(
                HandNote(
                    note_id=nid,
                    clip_index=c_idx,
                    clip_id=clip_id,
                    note_index_in_clip=n_idx,
                    abs_ticks=clip_start_ticks + start_t,
                    start_ticks=start_t,
                    length_ticks=len_t,
                    pitch=pitch,
                    velocity=vel,
                )
            )
            nid += 1

    log(f"トラック「{tr.get('name', track_id)}」から {len(notes)} ノートを取得しました。")
    return session, tr, notes


def _enumerate_group_partitions(
    group: list[HandNote],
    max_fingers: int,
) -> list[tuple[tuple[HandNote, ...], tuple[HandNote, ...]]]:
    """同時発音グループに対する妥当な (RH, LH) 分割候補を列挙する。"""
    m = len(group)
    # ユーザーが固定したノート制約
    fixed_rh = {i for i, n in enumerate(group) if n.overridden and n.hand == "RH"}
    fixed_lh = {i for i, n in enumerate(group) if n.overridden and n.hand == "LH"}

    candidates: list[tuple[tuple[HandNote, ...], tuple[HandNote, ...]]] = []
    seen: set[tuple[tuple[int, ...], tuple[int, ...]]] = set()

    def _add(rh_idx: tuple[int, ...], lh_idx: tuple[int, ...]) -> None:
        if any(i in fixed_lh for i in rh_idx) or any(i in fixed_rh for i in lh_idx):
            return
        key = (rh_idx, lh_idx)
        if key not in seen:
            seen.add(key)
            candidates.append((tuple(group[i] for i in rh_idx), tuple(group[i] for i in lh_idx)))

    # 基本分割: 下から j 個を LH、残りを RH (非交差)
    for j in range(m + 1):
        lh_idx = tuple(range(j))
        rh_idx = tuple(range(j, m))
        _add(rh_idx, lh_idx)

    # 小グループ (m <= 6) では少しの交差や柔軟な内声分けも試す
    if 2 <= m <= 6:
        for mask in range(1 << m):
            lh_idx = tuple(i for i in range(m) if not (mask & (1 << i)))
            rh_idx = tuple(i for i in range(m) if (mask & (1 << i)))
            if len(lh_idx) > max_fingers + 1 or len(rh_idx) > max_fingers + 1:
                continue
            if lh_idx and rh_idx and group[lh_idx[-1]].pitch > group[rh_idx[0]].pitch + 2:
                continue
            _add(rh_idx, lh_idx)

    if not candidates:
        # 固定指定などで全候補が弾かれた場合は元の割り当てを維持
        rh_idx = tuple(i for i in range(m) if group[i].hand == "RH")
        lh_idx = tuple(i for i in range(m) if group[i].hand != "RH")
        candidates.append((tuple(group[i] for i in rh_idx), tuple(group[i] for i in lh_idx)))

    return candidates


def _hand_local_cost(
    pitches: list[int],
    *,
    is_rh: bool,
    split_pitch: int,
    max_span: int,
    comfortable_span: int,
    max_fingers: int,
) -> float:
    """片手分の同時発音数・音域幅(スパン)・基準音域との整合性コストを算出する。"""
    if not pitches:
        return 0.0
    cost = 0.0
    count = len(pitches)
    if count > max_fingers:
        cost += 4000.0 * (count - max_fingers)

    span = max(pitches) - min(pitches)
    if span > max_span:
        cost += 600.0 + 60.0 * (span - max_span)
    elif span > comfortable_span:
        cost += 3.5 * (span - comfortable_span)
    else:
        cost += 0.08 * span

    for p in pitches:
        if is_rh:
            if p < 48:
                # 右手への低音ベース域侵入は極めて異常なため保持音スパン回避より優先して抑止する
                cost += 300.0 + 35.0 * (48 - p)
            elif p < 55:
                cost += 12.0 * (55 - p)
            if p < split_pitch:
                cost += 1.2 * (split_pitch - p)
        else:
            if p >= 79:
                # 左手への超高音メロディ域侵入は右手に委ねるよう強く抑止する
                cost += 300.0 + 35.0 * (p - 79)
            elif p >= 72:
                cost += 18.0 * (p - 71)
            if p > split_pitch:
                cost += 1.2 * (p - split_pitch)
    return cost


def evaluate_split_warnings(
    notes: list[HandNote],
    *,
    max_span: int = 14,
    max_fingers: int = 5,
    beats_per_bar: int = 4,
) -> list[SplitWarning]:
    """現在の割り当てにおいて 5 本指や最大音域幅を超過する箇所を検出する。"""
    if not notes:
        return []

    ordered = sorted(notes, key=lambda n: (n.abs_ticks, n.pitch))
    groups: list[list[HandNote]] = []
    for n in ordered:
        if groups and n.abs_ticks - groups[-1][0].abs_ticks <= 30:
            groups[-1].append(n)
        else:
            groups.append([n])

    warnings: list[SplitWarning] = []
    for g in groups:
        g_t = g[0].abs_ticks
        # グループ開始時刻でまだ鳴り続けているノートも含めてチェック
        active = [
            n
            for n in ordered
            if n.abs_ticks <= g_t + 30 and n.abs_ticks + n.length_ticks > g_t + 15
        ]
        for hand_label in ("RH", "LH"):
            pitches = [n.pitch for n in active if n.hand == hand_label]
            if not pitches:
                continue
            reasons: list[str] = []
            if len(pitches) > max_fingers:
                reasons.append(f"同時発音 {len(pitches)} 音 (> {max_fingers}本指)")
            span = max(pitches) - min(pitches)
            if span > max_span:
                reasons.append(f"音域幅 {span} 半音 (> {max_span}半音)")
            if reasons:
                beat_idx = g_t // TICKS_PER_QUARTER
                bar = beat_idx // max(1, beats_per_bar) + 1
                beat = beat_idx % max(1, beats_per_bar) + 1
                warnings.append(
                    SplitWarning(
                        abs_ticks=g_t,
                        bar=bar,
                        beat=beat,
                        hand=hand_label,
                        reason=" / ".join(reasons),
                    )
                )
    return warnings


def split_notes_two_hands(
    notes: list[HandNote],
    *,
    split_pitch: int = 60,
    max_span: int = 14,
    max_fingers: int = 5,
    comfortable_span: int = 12,
    chord_tolerance_ticks: int = 30,
    beats_per_bar: int = 4,
) -> tuple[list[HandNote], list[SplitWarning]]:
    """5 本指・手の音域幅・声部連続性を考慮した DP によりノートを右手/左手へ分離する。"""
    if not notes:
        return [], []

    # 元の note_id 順に戻せるよう作業用コピーを作る
    sorted_notes = sorted(
        [replace(n) for n in notes],
        key=lambda n: (n.abs_ticks, n.pitch, n.note_id),
    )

    groups: list[list[HandNote]] = []
    for n in sorted_notes:
        if groups and n.abs_ticks - groups[-1][0].abs_ticks <= chord_tolerance_ticks:
            groups[-1].append(n)
        else:
            groups.append([n])

    # DP 状態: グループ idx における各分割候補 k
    # state_data[idx][k] = (rh_notes, lh_notes, rh_center, lh_center)
    all_partitions: list[list[tuple[tuple[HandNote, ...], tuple[HandNote, ...]]]] = [
        _enumerate_group_partitions(g, max_fingers) for g in groups
    ]

    num_groups = len(groups)
    dp_cost: list[list[float]] = []
    prev_choice: list[list[int]] = []
    # 各状態に「その時点の直近 RH/LH 重心」を保持する
    centers: list[list[tuple[float, float]]] = []

    default_rh_c = float(split_pitch + 7)
    default_lh_c = float(split_pitch - 7)

    # 初期グループ (idx = 0)
    c0: list[float] = []
    p0: list[int] = []
    ctr0: list[tuple[float, float]] = []
    for rh_tup, lh_tup in all_partitions[0]:
        rh_p = [n.pitch for n in rh_tup]
        lh_p = [n.pitch for n in lh_tup]
        cost = _hand_local_cost(
            rh_p,
            is_rh=True,
            split_pitch=split_pitch,
            max_span=max_span,
            comfortable_span=comfortable_span,
            max_fingers=max_fingers,
        ) + _hand_local_cost(
            lh_p,
            is_rh=False,
            split_pitch=split_pitch,
            max_span=max_span,
            comfortable_span=comfortable_span,
            max_fingers=max_fingers,
        )
        c0.append(cost)
        p0.append(-1)
        rh_c = float(sum(rh_p) / len(rh_p)) if rh_p else default_rh_c
        lh_c = float(sum(lh_p) / len(lh_p)) if lh_p else default_lh_c
        ctr0.append((rh_c, lh_c))
    dp_cost.append(c0)
    prev_choice.append(p0)
    centers.append(ctr0)

    # 遷移 (idx = 1 .. num_groups - 1)
    for g_idx in range(1, num_groups):
        cur_t = groups[g_idx][0].abs_ticks
        prev_t = groups[g_idx - 1][0].abs_ticks
        dt = max(60, cur_t - prev_t)
        time_weight = min(2.0, 480.0 / dt)

        row_cost: list[float] = []
        row_prev: list[int] = []
        row_ctr: list[tuple[float, float]] = []

        # 直前グループの中で現在時刻まで鳴り続けている音の位置を記録
        prev_held_mask = [(n.abs_ticks + n.length_ticks) > (cur_t + 15) for n in groups[g_idx - 1]]

        for rh_tup, lh_tup in all_partitions[g_idx]:
            rh_p = [n.pitch for n in rh_tup]
            lh_p = [n.pitch for n in lh_tup]
            base_local = _hand_local_cost(
                rh_p,
                is_rh=True,
                split_pitch=split_pitch,
                max_span=max_span,
                comfortable_span=comfortable_span,
                max_fingers=max_fingers,
            ) + _hand_local_cost(
                lh_p,
                is_rh=False,
                split_pitch=split_pitch,
                max_span=max_span,
                comfortable_span=comfortable_span,
                max_fingers=max_fingers,
            )

            rh_c_cur = float(sum(rh_p) / len(rh_p)) if rh_p else None
            lh_c_cur = float(sum(lh_p) / len(lh_p)) if lh_p else None

            best_tot = 1e18
            best_pk = 0
            best_pair_ctr = (default_rh_c, default_lh_c)

            for pk, (prh_tup, plh_tup) in enumerate(all_partitions[g_idx - 1]):
                prh_c, plh_c = centers[g_idx - 1][pk]
                trans = 0.0
                if rh_c_cur is not None:
                    trans += 0.65 * time_weight * abs(rh_c_cur - prh_c)
                if lh_c_cur is not None:
                    trans += 0.65 * time_weight * abs(lh_c_cur - plh_c)

                # 直前グループから持続中の保持音と結合したスパン・指数の制約を評価
                if any(prev_held_mask):
                    prh_ids = {n.note_id for n in prh_tup}
                    plh_ids = {n.note_id for n in plh_tup}
                    held_rh_p = [
                        n.pitch
                        for i, n in enumerate(groups[g_idx - 1])
                        if prev_held_mask[i] and n.note_id in prh_ids
                    ]
                    held_lh_p = [
                        n.pitch
                        for i, n in enumerate(groups[g_idx - 1])
                        if prev_held_mask[i] and n.note_id in plh_ids
                    ]
                    if held_rh_p and rh_p:
                        comb_rh = held_rh_p + rh_p
                        if len(comb_rh) > max_fingers:
                            trans += min(260.0, 200.0 * (len(comb_rh) - max_fingers))
                        rh_sp = max(comb_rh) - min(comb_rh)
                        if rh_sp > max_span:
                            trans += min(260.0, 120.0 + 20.0 * (rh_sp - max_span))
                    if held_lh_p and lh_p:
                        comb_lh = held_lh_p + lh_p
                        if len(comb_lh) > max_fingers:
                            trans += min(260.0, 200.0 * (len(comb_lh) - max_fingers))
                        lh_sp = max(comb_lh) - min(comb_lh)
                        if lh_sp > max_span:
                            trans += min(260.0, 120.0 + 20.0 * (lh_sp - max_span))

                tot = dp_cost[g_idx - 1][pk] + base_local + trans
                if tot < best_tot:
                    best_tot = tot
                    best_pk = pk
                    best_pair_ctr = (
                        rh_c_cur if rh_c_cur is not None else prh_c,
                        lh_c_cur if lh_c_cur is not None else plh_c,
                    )

            row_cost.append(best_tot)
            row_prev.append(best_pk)
            row_ctr.append(best_pair_ctr)

        dp_cost.append(row_cost)
        prev_choice.append(row_prev)
        centers.append(row_ctr)

    # バックトラックして各ノートの割り当てを確定
    best_last = min(range(len(dp_cost[-1])), key=lambda k: dp_cost[-1][k])
    chosen_indices = [0] * num_groups
    chosen_indices[-1] = best_last
    for g_idx in range(num_groups - 2, -1, -1):
        chosen_indices[g_idx] = prev_choice[g_idx + 1][chosen_indices[g_idx + 1]]

    assigned_by_id: dict[int, HandNote] = {}
    for g_idx, k in enumerate(chosen_indices):
        rh_tup, lh_tup = all_partitions[g_idx][k]
        for n in rh_tup:
            n.hand = "RH"
            assigned_by_id[n.note_id] = n
        for n in lh_tup:
            n.hand = "LH"
            assigned_by_id[n.note_id] = n

    result_notes = [assigned_by_id[n.note_id] for n in notes]
    warnings = evaluate_split_warnings(
        result_notes,
        max_span=max_span,
        max_fingers=max_fingers,
        beats_per_bar=beats_per_bar,
    )
    return result_notes, warnings


def build_split_summary(
    track_name: str,
    notes: list[HandNote],
    warnings: list[SplitWarning],
    *,
    split_pitch: int,
    max_span: int,
    max_fingers: int,
) -> str:
    """分離結果と演奏可能性チェックのサマリー文を生成する。"""
    rh_notes = [n for n in notes if n.hand == "RH"]
    lh_notes = [n for n in notes if n.hand == "LH"]
    overridden = sum(1 for n in notes if n.overridden)

    rh_range = (
        f"{pitch_to_note_name(min(n.pitch for n in rh_notes))}〜"
        f"{pitch_to_note_name(max(n.pitch for n in rh_notes))}"
        if rh_notes
        else "-"
    )
    lh_range = (
        f"{pitch_to_note_name(min(n.pitch for n in lh_notes))}〜"
        f"{pitch_to_note_name(max(n.pitch for n in lh_notes))}"
        if lh_notes
        else "-"
    )

    lines = [
        f"対象: {track_name} | 基準境界: {pitch_to_note_name(split_pitch)} ({split_pitch}) | "
        f"最大スパン: {max_span}半音 / 指上限: {max_fingers}本",
        f"総ノート: {len(notes)} | 右手 (RH): {len(rh_notes)} ({rh_range}) | "
        f"左手 (LH): {len(lh_notes)} ({lh_range}) | 手動変更: {overridden}個",
        f"制約超過警告: {len(warnings)} 箇所",
    ]
    for w in warnings[:6]:
        lines.append(f"  - 小節 {w.bar}.{w.beat} [{w.hand}]: {w.reason}")
    if len(warnings) > 6:
        lines.append(f"  ... 他 {len(warnings) - 6} 箇所")
    return "\n".join(lines)


def build_hand_split_plan(
    session: dict[str, Any],
    track: dict[str, Any],
    notes: list[HandNote],
    *,
    split_pitch: int = 60,
    max_span: int = 14,
    max_fingers: int = 5,
) -> HandSplitPlan:
    """トラック情報とノート列から左右手分離プランを構築する。"""
    sr = int(session.get("sample_rate", 48000))
    tempos = session.get("tempo", [])
    bpm = float(tempos[0]["bpm"]) if tempos else 120.0
    meters = session.get("meter", [])
    bpb = int(meters[0].get("numerator", 4)) if meters else 4
    source_tid = int(track["id"])
    source_name = str(track.get("name", f"Track {source_tid}"))
    clip_ids = [int(c["id"]) for c in track.get("clips", [])]

    assigned, warnings = split_notes_two_hands(
        notes,
        split_pitch=split_pitch,
        max_span=max_span,
        max_fingers=max_fingers,
        beats_per_bar=bpb,
    )
    total_ticks = max(
        (n.abs_ticks + n.length_ticks for n in assigned),
        default=TICKS_PER_QUARTER * bpb,
    )
    summary = build_split_summary(
        source_name,
        assigned,
        warnings,
        split_pitch=split_pitch,
        max_span=max_span,
        max_fingers=max_fingers,
    )
    return HandSplitPlan(
        source_track_id=source_tid,
        source_track_name=source_name,
        sample_rate=sr,
        bpm=bpm,
        beats_per_bar=bpb,
        split_pitch=split_pitch,
        max_span=max_span,
        max_fingers=max_fingers,
        notes=assigned,
        warnings=warnings,
        total_ticks=total_ticks,
        clip_ids=clip_ids,
        summary_text=summary,
    )


def apply_hand_split_to_soundcraft(
    client: SoundCraftClient,
    plan: HandSplitPlan,
    *,
    rh_track_name: str,
    lh_track_name: str,
    mute_source: bool = True,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[int, int]:
    """元トラックを複製して不要ノートを削除し、2 トラックとして SoundCraft へ反映する。"""

    def log(msg: str) -> None:
        if log_cb is not None:
            log_cb(msg)

    if not plan.notes:
        raise ValueError("分離対象のノートがありません。")

    if client.ensure_connected():
        log(f"SoundCraft を起動しました (port={client.port})")

    # track.duplicate は複製元の直後へ挿入するため、先に LH・次に RH の順で複製して
    # タイムライン上で上から「右手 (RH) → 左手 (LH)」の順に並ぶようにする
    lh_res = client.execute("track.duplicate", {"tracks": [plan.source_track_id]})
    rh_res = client.execute("track.duplicate", {"tracks": [plan.source_track_id]})
    lh_tid = int(lh_res["tracks"][0])
    rh_tid = int(rh_res["tracks"][0])

    rh_name = rh_track_name.strip() or f"{plan.source_track_name} (RH)"
    lh_name = lh_track_name.strip() or f"{plan.source_track_name} (LH)"
    client.execute("track.rename", {"track": rh_tid, "name": rh_name})
    client.execute("track.rename", {"track": lh_tid, "name": lh_name})
    assign_unique_track_colors(client, [rh_tid, lh_tid], log_cb=log)
    log(f"トラック複製・作成完了: RH={rh_name}(id:{rh_tid}), LH={lh_name}(id:{lh_tid})")

    rh_tr = client.track_inspect(rh_tid)
    lh_tr = client.track_inspect(lh_tid)
    rh_clips = rh_tr.get("clips", [])
    lh_clips = lh_tr.get("clips", [])

    # クリップインデックス単位で、それぞれ不要側のノートインデックスを一括削除する
    by_clip: dict[int, list[HandNote]] = {}
    for note in plan.notes:
        by_clip.setdefault(note.clip_index, []).append(note)

    rh_kept = 0
    lh_kept = 0
    for c_idx, clip_notes in by_clip.items():
        if c_idx < len(rh_clips):
            rh_clip_id = int(rh_clips[c_idx]["id"])
            drop_for_rh = sorted(n.note_index_in_clip for n in clip_notes if n.hand != "RH")
            if drop_for_rh:
                client.execute(
                    "midi.note_delete",
                    {"clip": rh_clip_id, "indices": drop_for_rh},
                )
            rh_kept += len(clip_notes) - len(drop_for_rh)

        if c_idx < len(lh_clips):
            lh_clip_id = int(lh_clips[c_idx]["id"])
            drop_for_lh = sorted(n.note_index_in_clip for n in clip_notes if n.hand != "LH")
            if drop_for_lh:
                client.execute(
                    "midi.note_delete",
                    {"clip": lh_clip_id, "indices": drop_for_lh},
                )
            lh_kept += len(clip_notes) - len(drop_for_lh)

    if mute_source:
        client.execute("mix.mute", {"tracks": [plan.source_track_id], "value": True})
        log(f"元トラック (id:{plan.source_track_id}) をミュートしました。")

    log(
        f"左右手分離を SoundCraft へ反映しました: "
        f"{rh_name}={rh_kept} notes / {lh_name}={lh_kept} notes"
    )
    return rh_tid, lh_tid
