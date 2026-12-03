# SoundCraft 主要コマンド日本語リファレンス

Control Protocol / MCP の `execute`（または `engine.execute`）から呼び出せる主なコマンドのまとめです。

## 位置・範囲・トラックの指定ルール

- **トラック指定**: トラック ID（数値）またはトラック名（文字列、例：`"Track 1"`）
- **クリップ指定**: クリップ ID（数値、`session.inspect` で取得）
- **位置指定（`at`, `start`, `end`, `length`）**:
  - サンプル数（整数、例：`96000`）
  - 秒（例：`{"seconds": 2.5}`）
  - 時間文字列（例：`"bars_beats:5|1|000"`, `"min_secs:0:12.500"`, `"timecode:00:00:10:00"`, `"samples:48000"`）

---

## 1. 状態確認（Query）

| コマンド ID | 説明 | 主なパラメータ |
|---|---|---|
| `session.inspect` | セッション全体（トラック・クリップ・テンポ・拍子・ソース等）を取得 | `{detail?: "summary"\|"full"}` |
| `track.inspect` | 特定トラックの詳細情報を取得 | `{track}` |
| `clip.inspect` | 特定クリップの詳細（MIDI の場合はノート一覧含む）を取得 | `{clip}` |
| `engine.commands` | 利用可能な全コマンド一覧とパラメータ仕様を取得 | `{filter?}` |
| `session.format_time` | サンプル位置を指定フォーマットの文字列に変換 | `{at, format?: "bars_beats"\|"min_secs"\|...}` |

---

## 2. クリップ・範囲編集（Edit / Clip）

| コマンド ID | 説明 | 主なパラメータ |
|---|---|---|
| `edit.undo` / `edit.redo` | 直前の操作を取り消し / やり直し | `{}` |
| `edit.select` | トラックや時間範囲、クリップを選択状態にする | `{tracks?, start?, end?, clips?}` |
| `edit.separate` | 指定位置または範囲境界でクリップを分割 | `{tracks?, at? \| start/end}` |
| `edit.separate_on_grid` | グリッド境界ごとにクリップを分割 | `{tracks?, start?, end?}` |
| `edit.separate_at_transients` | トランジェント（音の立ち上がり）位置で分割 | `{sensitivity?: 0..1}` |
| `edit.move_clips` | クリップを指定量または指定位置へ移動 | `{clips?, by?, to?, track?}` |
| `edit.cut` / `edit.clear` | 指定範囲を切り取り / 削除 | `{tracks?, start?, end?}` |
| `edit.duplicate` / `edit.repeat` | 指定範囲を複製 / 繰り返し | `{tracks?, start?, end?}` / `{count}` |
| `clip.gain` | クリップのゲイン（音量）を変更 | `{clips?, db \| delta_db}` |
| `clip.elastic_properties` | Elastic Audio トラック上のクリップを伸縮 | `{clips?, ratio?}` |
| `clip.remove_warp` | ワープ/伸縮を解除して元に戻す | `{clips?}` |

---

## 3. トラック・ミキサー・オートメーション（Track / Mix / Automation）

| コマンド ID | 説明 | 主なパラメータ |
|---|---|---|
| `track.new` | トラックを新規作成 | `{kind?, name?, count?, format?}` |
| `track.rename` | トラック名を変更 | `{track, name}` |
| `track.duplicate` | トラック（音源・クリップ・オートメーション含む）を複製 | `{tracks?, playlists?, automation?, inserts?, sends?}` |
| `track.make_inactive` | トラックのアクティブ／非アクティブ（処理除外）を切り替え | `{tracks?, inactive?: bool}` |
| `track.save_preset` / `track.load_preset` | トラックの音源・ステートを JSON プリセットへ保存 / 復元 | `{track, path}` / `{tracks?, path}` |
| `track.color` | トラックの色（RGB またはパレット番号 0..15）を設定 | `{tracks?, color: [r,g,b] \| 0..15}` |
| `track.move` | トラックの並び順位置を移動 | `{track, to: index}` |
| `track.elastic` | Elastic Audio アルゴリズムを設定 | `{tracks?, algorithm}` |
| `mix.instrument` | インストゥルメンタルトラックへ音源プラグインを割り当て | `{track, plugin}` |
| `mix.volume` / `mix.pan` | トラックの音量（dB）・パンを設定 | `{tracks?, db}` / `{tracks?, pan}` |
| `mix.mute` / `mix.solo` | ミュート / ソロを切り替え | `{tracks?, value?: bool}` |
| `mix.insert` / `mix.insert_param` | プラグインの挿入 / パラメータ変更 | `{track?, slot?, plugin, params?}` |
| `automation.write_range` | 指定範囲にオートメーションを書き込む | `{track?, param, start?, end?, value}` |
| `automation.clear` | 指定範囲のオートメーションを削除 | `{track?, param?, start?, end?}` |
| `event.tempo_constant` | セッション（または指定範囲）の基準テンポ（一定）を設定（範囲指定時は区間内の既存テンポ変化を削除、範囲省略時は開始点のみ更新するため全置換時は `event.tempo_remove` の併用が必要） | `{bpm, start?, end?}` |
| `event.tempo` / `event.tempo_linear` / `event.tempo_remove` | 指定位置にテンポ変更 / 区間線形加減速を設定 / テンポ変更イベントを削除 | `{bpm, at}` / `{start, end, start_bpm, end_bpm}` / `{at}` |
| `event.meter` | 指定位置に拍子を設定 | `{numerator, denominator, at?}` |
| `event.add_key_change` | 指定位置へキーシグネチャ（調）を設定（※同一 `at` のみ上書きし他位置は保持される。全削除コマンドは未実装） | `{key, at?}` |
| `event.quantize` | MIDI クリップを指定グリッド・強さ・スウィングでクオンタイズ | `{grid?: "1/16"\|ticks, strength?, swing?, clips?}` |
| `markers.add` / `markers.edit` / `markers.delete` | マーカールーラー（`1..5`、`ruler=2` は `Chords` レーン共用）へのマーカー追加・色変更・削除 | `{name?, at?, kind?, ruler?}` / `{id, color?}` / `{id}` |
| `view.ruler` / `view.ruler_markers2` / `view.marker_ruler_lane_color` | ルーラー表示切替（`"chords"` / `"key"` 含む）・`Markers 2` 表示切替・レーン色分け表示切替（※`Markers 2..5` の任意改名コマンドは未実装） | `{ruler, visible?: bool}` / `{visible?: bool}` / `{value?: bool}` |

---

## 4. オフライン処理・MIDI・ファイル（AudioSuite / MIDI / File / Engine）

| コマンド ID | 説明 | 主なパラメータ |
|---|---|---|
| `engine.plugins` / `engine.vst3_plugins` / `engine.clap_plugins` | 利用可能な内蔵・VST3・CLAP プラグイン一覧を取得 | `{}` |
| `audiosuite.process` | オフラインエフェクトやタイムストレッチを実行 | `{plugin, params?, ...}`（`time_stretch`, `pitch_shift`, `gain`, `normalize` 等） |
| `midi.new_clip` | MIDI / インストゥルメントトラックに新規クリップ作成 | `{track, start?, end?\|length?}` |
| `midi.notes` | MIDI クリップ内のノート一覧（`notes` 配列：`start`, `length`, `pitch`, `velocity`）を取得 | `{clip}` |
| `midi.note_add` | ノートを追加（`start_ticks` はクリップ先頭基準） | `{clip, pitch, start_ticks, length_ticks?, velocity?}` |
| `midi.note_edit` / `midi.note_delete` | ノートの編集（配列順 `index` 指定） / 削除（`indices` 一括可） | `{clip, index, ...}` / `{clip, indices}` |
| `midi.notes_move` | 選択ノートを時間（ticks）や音程（semitones）で移動 | `{clip, indices, ticks?, semitones?}` |
| `file.import_audio` / `file.import_midi` / `file.import_video` | 音声 / MIDI / 動画ファイルを新規トラックとして取り込み | `{path, at?}` |
| `file.export_midi` | MIDI / インストゥルメントトラックを SMF（`.mid`、CC#64含む）として書き出し | `{path, tracks?}` |
| `file.bounce_mix` | ミックス全体を WAV / AIFF / FLAC に書き出し | `{path, format?, start?, end?, ...}` |
| `file.bounce_stems` | トラックごとにステム WAV を書き出し | `{dir, format?, start?, end?, ...}` |
