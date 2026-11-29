---
name: soundcraft-edit-bars
description: >-
  SoundCraftの特定トラック・特定小節（例：「トラック1の5小節目をこうしたい」）に対して、
  分割・削除・移動・オートメーション・エフェクト・MIDI編集を安全に行う手順書。
---

# 小節・拍指定でのトラック編集手順

## 手順

### 1. セッションと対象トラックの確認
- `session.inspect` を実行し、対象トラックの正確な `name` / `id`、`kind`（Audio か MIDI/Instrument か）、現在の `tempo` / `meter`、対象小節付近の `clips` を確認する。

### 2. 小節・拍の表記ルール
- 位置・範囲パラメータ（`at`, `start`, `end`）には `"bars_beats:<小節>|<拍>|<ティック>"` を使う。
  - 例：5小節目全体（4/4拍子）→ `start: "bars_beats:5|1|000"`, `end: "bars_beats:6|1|000"`
  - 例：5小節目の3拍目 → `at: "bars_beats:5|3|000"`
- サンプル位置を確認したい場合は `session.format_time` なども活用できる。

### 3. 目的別のコマンド選択

- **特定小節を切り出す・消す・複製する**
  - 分割：`edit.separate`（`{tracks, at}` または `{tracks, start, end}`）
  - カット / クリア：`edit.cut` / `edit.clear`（`{tracks, start, end}`）
  - 複製 / 反復：`edit.duplicate` / `edit.repeat`
  - 移動：`edit.move_clips`（`{clips, by|to, track?}`）
- **特定小節の音量・パン・パラメータを変える**
  - オートメーション書き込み：`automation.write_range`（`{track, param, start, end, value}`）
  - クリップ単位で音量調整：`edit.separate` で小節を切り出してから `clip.gain`（`{clips, db | delta_db}`）
- **特定小節にエフェクトや伸縮をかける**
  - `audiosuite.process`（`normalize`, `gain`, `time_stretch`, `pitch_shift`, 内蔵プラグイン等）
- **特定小節の MIDI ノートを編集する**
  - クリップ作成：`midi.new_clip`（`{track, start, end}`）
  - ノート一覧：`midi.notes`（`{clip}`）
  - 追加・編集・削除・移動：`midi.note_add`, `midi.note_edit`, `midi.note_delete`, `midi.notes_move`
  - ※ ノート位置 `start_ticks` / `length_ticks` はクリップ先頭からの相対ティック数（4分音符 = 480 ticks）で指定する。

### 4. 変更の検証
- 編集後、`session.inspect`（MIDI の場合は `clip.inspect` または `midi.notes`）で意図通りに反映されたか確認し、結果を日本語で報告する。
- 問題があれば `edit.undo` で元に戻せる。
