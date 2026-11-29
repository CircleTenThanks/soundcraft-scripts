---
name: soundcraft-sync-audio
description: >-
  SoundCraft上の2つのトラック（例：オーディオ音源とインストゥルメンタルトラック）を1拍ずつトレースし、
  前後の類似度を計測しながらズレや欠落区間を検出して同期を取るための手順書。
---

# 1拍ごとの類似度計測によるトラック同期手順

SoundCraft には PCM 波形を直接返す MCP コマンドがないため、**外部 Python スクリプトでの音声解析** と **SoundCraft コマンドでのクリップ編集** を組み合わせて同期を行います。

## 手順

### 1. セッション情報の取得
- `session.inspect`（`detail: "full"`）を実行し、以下を確認する：
  - `sample_rate`、`tempo`、`meter`
  - 基準トラック（例：トラック1）と同期対象トラック（例：トラック2）の `id`, `name`, `kind`, `clips`
  - `sources[]` の `path` と `loaded`

### 2. 解析用 WAV の準備
- トラックが単一オーディオクリップで未編集なら `sources[].path` を直接参照できる。
- **インストゥルメンタルトラック（MIDI）** や、複数クリップ・エフェクトを含むトラックを解析する場合は、`file.bounce_stems` で `work/stems/` 配下に WAV を書き出す（書き出し範囲は `start` / `end` で指定可能）。

### 3. Python スクリプトで 1 拍ごとの類似度・ズレ・欠落を解析
`scripts/` 配下に Python スクリプトを作成し、以下を実装して実行する：
1. 基準トラックと対象トラックの WAV を読み込む（`soundfile` / `librosa` / `numpy` / `scipy` 等）。
2. テンポ・拍子・サンプルレートから 1 拍あたりのサンプル長を算出し、基準トラックを 1 拍ごとのウィンドウに分割する。
3. 各拍について、対象トラックの前後探索範囲（例：±数拍〜欠落を考慮した範囲）をスライディングしながら類似度（正規化相互相関、オンセットエンベロープ相関、クロマ特徴量のコサイン類似度など）を計算する。
4. 類似度が閾値を超える最適マッチ位置（オフセット）と、閾値未満の「欠落区間（マッチなし）」を特定し、結果を `work/sync_plan.json` に出力する。

### 4. 同期計画のレビュー（Dry-Run）
- `work/sync_plan.json` の要約（何小節目・何拍目が何 ms / 何サンプルズレているか、どの区間が欠落しているか、何個のクリップ分割・移動を行うか）をユーザーに提示し、実行確認を取る。

### 5. SoundCraft への編集反映
確認後、`batch`（または `soundcraft-cli`）で以下を実行する：
1. `edit.separate`: 対象トラックのクリップを、ズレが変化する境界（または拍境界）のサンプル位置で分割する。
   - パラメータ例：`{"tracks": ["Track 2"], "at": 96000}`
2. 分割後の新しいクリップ ID を `session.inspect`（または `track.inspect`）で確認する。
3. `edit.move_clips`: 各クリップを目標位置へ移動する。
   - パラメータ例：`{"clips": [clip_id], "to": target_sample}` または `{"clips": [clip_id], "by": delta_samples}`
4. テンポの微差を伸縮で吸収する必要がある場合は、`track.elastic` で Elastic Audio を有効にした上で `clip.elastic_properties`（または `audiosuite.process` の `time_stretch`）を適用する。

### 6. 事後確認
- `session.inspect` でクリップの重複や意図しない空白がないか確認する。
- 必要に応じて `file.bounce_mix` で確認用ミックスを `work/` に書き出したり、`ui.screenshot` でタイムラインの見た目を確認する。
