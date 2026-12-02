# 実装タスクリスト

[docs/requirements-project-setup-gui.md](requirements-project-setup-gui.md) に基づく実装タスク一覧です。
実装時は `.agents/rules/gui-scripts.md` および `.agents/skills/soundcraft-gui-script/SKILL.md` に従って作業してください。

---

## フェーズ 1：プロジェクト基盤・リンタ/フォーマッタ・CI/Dependabot 環境構築
- [x] `pyproject.toml` を作成し、`uv` で最新安定版を確認した上で以下を管理対象に追加する
  - 依存パッケージ：`PySide6`、`mido`、`librosa`、`numpy`、`scipy`、`soundfile`（いずれも最新安定版）
  - 開発依存パッケージ：`ruff`（最新安定版）
  - `[tool.ruff]` 設定（line-length、lint ルール、format 設定）
- [x] `uv sync` を実行し、`uv.lock` を生成して `.venv` が構築できること・`pyside6-qmlformat` / `pyside6-qmllint` / `ruff` が実行できることを確認する
- [x] Python / QML を一括で自動整形・リントするコマンド（`scripts/lint.sh`）を作成する
- [x] `.github/dependabot.yml` を作成する（`uv` および `github-actions` の定期更新）
- [x] `.github/workflows/ci.yml` を作成する（ジョブ名 `lint-and-check` でフォーマット・リントを実行）
- [x] `.github/workflows/dependabot-auto-merge.yml` を作成する（Dependabot PR の自動マージ設定）
- [x] `.gitignore` を確認し、`.venv/` や `__pycache__/`、`work/` 等が除外されていることを確認する
- [x] （手動作業）GitHub リポジトリ設定で「Allow auto-merge」を有効化し、[`.github/rulesets/main-branch-protection.json`](../.github/rulesets/main-branch-protection.json) をインポートする

## フェーズ 2：共通 GUI 基盤（`scripts/common/`）の実装
- [x] `scripts/common/soundcraft_client.py` を実装する
  - `soundcraft-cli app --port <port>` を呼び出すラッパークラス
  - `session_inspect()`, `track_inspect()`, `execute(command, params, timeout=...)`, `ensure_connected()`, `restart()` 等のメソッドと例外処理
- [x] `scripts/common/qml_host.py` を実装する
  - `QGuiApplication` / `QQmlApplicationEngine` 起動、コンテキストオブジェクト登録、`Main.qml` ロード共通処理
- [x] `scripts/common/components/` 配下に汎用 QML コンポーネントを作成する
  - `FilePickerRow.qml`（ラベル + パス入力欄 + 参照ボタン + `FileDialog`）
  - `LogPanel.qml`（実行ログのスクロール表示 + クリアボタン）
  - `TimelineRuler.qml`（時間目盛り・プレイヘッド・クリックシーク・上下ドラッグズームの共通ルーラー）

## フェーズ 3：SoundCraft コマンド仕様確認と素材インポート機能（音源・トラック名・プリセット・初期音量）
- [x] 起動中の SoundCraft（ポート `7801`）に対して以下を実機確認する
  - `file.import_audio` / `file.import_midi` による取り込み挙動
  - `engine.plugins` / `engine.vst3_plugins` / `engine.clap_plugins` からのインストゥルメント音源一覧取得
  - `mix.instrument`、`mix.volume`、`track.rename`、`track.save_preset` / `track.load_preset` の実機挙動
- [x] MIDI ファイルのトラック情報読み取り機能を実装する（`mido` でノートを含むトラック名・ノート数を抽出）
- [x] `scripts/project_importer/logic.py` を実装する
  - FLAC をオーディオトラックへ、スケッチ/アレンジ MIDI を独立したインストゥルメンタルトラック群へ取り込む処理
  - 利用可能な音源一覧取得、保存済みプリセット（`presets/`）の管理・読み込み・ステート復元、トラック名変更、および FLAC/MIDI 初期音量（既定 `-20.0 dB` / `0.0 dB`）の自動設定
- [x] `scripts/project_importer/app.py`（`QObject` ブリッジとエントリーポイント）および `scripts/project_importer/Main.qml` を実装する
  - ポート指定、起動/再起動、FLAC / スケッチ MIDI / アレンジ MIDI のパス指定、反映ボタン、共通ログ表示
  - 検出した各トラックの反映後名称編集 UI、音源ドロップダウン、一括適用ボタン、初期音量設定、プリセット新規保存 UI

## フェーズ 4：検証・自動整形・実機確認
- [x] `./scripts/lint.sh` および `./scripts/lint.sh --check` を通過させる
- [x] GUI アプリを起動し、`work/HS18_06.flac`、`work/HS18_06_sketch.mid`、`work/HS18_06_arrange.mid`（`Ivory VST` / プリセット・トラック名・初期音量指定）で SoundCraft への反映を確認する

---

## フェーズ 5：FLAC テンポ解析・拍調整タブの実装
- [x] 音声テンポ解析・クリック付き試聴基盤を実装する（`tempo_analyzer.py` / `audio_preview.py` / `tempo_bridge.py`）
  - FLAC からのビート検出・外れ値抑制・区間平均テンポ検出（自動検出は整数、手動編集は小数点対応）
  - 拍子モデル（`4/4` 既定、`3/4`・`6/8` 対応）、テンポマーカー（先頭固定・1 拍目スナップ追加・削除・左右ドラッグ連動）、加減速（漸減／漸増）遷移計算
  - 楽曲・クリック音それぞれの音量調節およびミュート付きリアルタイム試聴（`Space` キー再生／停止トグル対応）
- [x] SoundCraft テンポトラック・拍子・非破壊頭合わせ反映を実装する
  - `event.tempo_constant` / `event.tempo` / `event.tempo_linear` / `event.meter` による反映
  - 先頭 1 拍目が `0` 秒より後ろにある場合に冒頭をカットせず次の小節 1 拍目（例：2 小節目 1 拍目）へ `edit.move_clips` で合わせ、後続テンポ時刻シフトおよび `edit.select` での選択解除を実行
- [x] QML タイムライン（`BeatTimelineView.qml` / `TempoAnalysisView.qml`）を実装する
  - 上から「共通ルーラー（`TimelineRuler.qml`）」「拍子トラック」「テンポトラック（左端に常時 `+`/`-` ボタン、四角マーカー配置・選択・左右ドラッグ）」「波形＆目安拍線（1 拍目のみドラッグ可、十分なヒットマージン）」の 4 段構成を実装
  - 四角マーカー選択時の区間テンポ自動検出・手動編集・加減速オプション UI を配置
- [x] `./scripts/lint.sh --check` の通過および実データ（`work/HS18_06.flac`）での試聴・操作・SoundCraft 反映確認を行う

---

## フェーズ 6：左右手分離タブ（単一トラック MIDI・5 本指考慮）の実装
- [x] 5 本指・最大音域幅・保持音・手の跳躍コストを考慮した動的計画法（DP）による左右手分離ロジック（`hand_splitter.py`）を設計・実装する
  - `track.duplicate` / `track.rename` / `midi.note_delete` 一括削除による 2 トラック生成（元トラック自動ミュート対応）
- [x] 左右手分離タブ（`HandSplitView.qml` / `split_bridge.py`）を実装し、`Main.qml` / `app.py` へ統合する
  - SoundCraft の MIDI/Instrument トラック一覧取得・選択 UI
  - 基準境界・最大音域幅・指上限・出力トラック名の設定およびローカル即時再計算
  - 共通ルーラー（`TimelineRuler.qml`）連動のピアノロールプレビュー（RH/LH 色分け・手動変更枠・制約超過警告表示）と、クリック反転・小節範囲一括割当・リセットによる微調整 UI
- [x] 実 MIDI データ（`work/HS18_06_sketch.mid`）・モック・`./scripts/lint.sh --check` での動作検証を行う

---

## フェーズ 7：トラック同期タブ（階層的アライメント・2 倍スケーリング・位置微調整）の実装
- [x] SoundCraft の MIDI ノート編集（`midi.notes` / `midi.note_edit`）および安全書き出し（`track.make_inactive` + `file.bounce_mix` / `edit.separate` / `edit.move_clips` / `edit.select`）の仕様確認と実装を行う（`track_sync.py`）
  - 複数調整対象トラックのチェック選択と、VST3 並列デッドロックを回避する 1 トラックずつ書き出し／MIDI 高速合成・加算ミックス
  - 選択された対象トラック群の全ノートに対する 2.0 倍 / 0.5 倍スケーリング機能
  - 階層的・前方拡張アライメント（冒頭区間全体スライド→小節単位境界検出→拍単位境界精密化・先頭非分割）と Dry-Run 計画生成（`work/sync_plan.json`）
  - 同期反映後の位置微調整オプション（オーディオオンセット合わせ推奨 / 4分・8分・16分音符グリッド平均 / なし）および選択解除
- [x] トラック同期タブ（`TrackSyncView.qml` / `sync_bridge.py`）を実装し、`Main.qml` へ統合する
- [x] `./scripts/lint.sh --check` の通過および実データ（`work/HS18_06.flac` と MIDI トラック）での動作確認を行う

---

## フェーズ 8：マルチ形式インポート・自動トラック更新・固有カラー・任意テンポ補正
- [x] 全機能共通：新規・複製トラックに対する固有カラー割り当て（`logic.py` 等）を実装する
  - `track.save_preset` または管理キャッシュでセッション内既存トラックの使用色を把握し、`track.color` で重複しない RGB カラーを自動設定する
- [x] 全タブ共通：タブ切り替え時の最新トラック一覧自動取得（`Main.qml`）を実装する
  - タブ切替イベントで対象タブ（テンポ解析 / 左右手分離 / トラック同期 / コード検出等）の `refreshTracks()` を自動実行する
- [x] 素材インポートタブを動的マルチファイル・対応全形式インポートへ刷新する（`Main.qml` / `app.py` / `logic.py`）
  - 初期 1 行のパス入力＋「+（追加）」ボタンで行を増減できる動的 UI を実装する
  - 拡張子に応じて音声（`file.import_audio`）・MIDI（`file.import_midi`）・動画（`file.import_video`）を自動判別し、適切なトラック種別で取り込む
  - 取り込んだ**すべてのオーディオトラック**へ初期音量（`mix.volume`）を一括適用し、新規作成トラックへ固有カラーを設定する
- [x] 音声テンポ解析・拍調整タブで任意のオーディオトラックを選択できるよう拡張する（`tempo_bridge.py` / `TempoAnalysisView.qml`）
  - タブ切替時自動取得されたセッション内オーディオトラック一覧コンボボックスから解析対象を選択できるようにする
- [x] 左右手分離タブの追加順改善と固有カラー適用を実装する（`hand_splitter.py`）
  - `track.duplicate` の挿入仕様を踏まえ、タイムライン上で上から「右手 → 左手」の順に並ぶよう複製順／`track.move` を調整し、固有カラーを設定する
- [x] トラック同期タブの任意録音テンポ補正と進捗表示を実装する（`track_sync.py` / `sync_bridge.py` / `TrackSyncView.qml`）
  - 録音時 BPM 入力から `factor = session_bpm / recorded_bpm` で聞こえ方を変えずテンポ設定に合わせる補正モードを追加する
  - `scale_tracks_midi_notes` 実行中にノート処理進捗（`%`）を実行ログへ出力する
- [x] `./scripts/lint.sh --check` の通過および実データ（`work/HS18_06.flac` 等）でのマルチインポート・カラー・順序・テンポ補正確認を行う

---

## フェーズ 9：コード検出＆コードトラック・候補試聴タブの実装
- [x] ビート同期クロマ解析＋ビタビ平滑化によるコード検出・代替コード候補ランキングエンジン（`chord_analyzer.py`）を実装する
  - 最尤コード進行・調推定および各区間の類似スコア上位候補／近親・代理コード候補を算出する
- [x] ピアノ和音プレビューシンセサイザを `audio_preview.py`（または専用モジュール）へ追加し、任意コード名／構成音の即時試聴に対応する
- [x] 共通ルーラー（`TimelineRuler.qml`）連動のコードトラック＆コードアシスタント風 UI（`ChordAnalysisView.qml` / `chord_bridge.py`）を実装し、`Main.qml` へ統合する
  - タブ切替時のオーディオトラック自動取得・対象選択
  - コードトラッククリックでの和音試聴および候補リスト（スコアバー付き：検出候補・近親／代理コード等）表示・クリック試聴・確定編集
  - 小節内境界の分割・結合操作および確定コード進行 JSON の保存・エクスポート
- [x] 実音声（`work/HS18_06.flac`）での検出・候補試聴・修正確認および `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 10：UI/UX 不具合修正・再生音量統一・構造化操作＆実行ログ基盤
- [x] 横スクロールバー非表示不具合を修正する（`TimelineScrollView.qml` / 各タイムラインビュー）
  - 再生中・停止中（`autoFollow=false` 含む）を問わず、拡大時に `contentWidth` / `implicitWidth` が連動して横スクロールバーが必ず表示されるようにする
- [x] 全画面のウインドウ幅（最小 `820px`）におけるボタン・コントロールの右はみ出しを解消する（`ChordAnalysisView.qml` / `HandSplitView.qml` / `TempoAnalysisView.qml` / `TrackSyncView.qml` / `Main.qml`）
  - 長い `RowLayout` を `Flow` レイアウトや適切な行分割へ見直し、画面幅に収まるレスポンシブ配置へ修正する
- [x] 再生機能を持つ全インターフェースでオーディオ音量とクリック音量を個別調節できるよう統一する（`ChordAnalysisView.qml` / `chord_bridge.py` / `audio_preview.py` 等）
  - コード検出＆編集タブ等の再生コントロールにも楽曲音量・クリック音量のスライダとミュートを追加する
- [x] 構造化セッション操作ログ・実行ログ基盤（`scripts/common/session_logger.py`）を実装し、`app.py` / 各ブリッジへ統合する
  - アプリ起動ごとに `logs/` 配下へタイムスタンプ付き別ファイル（操作ログ・実行ログ）を生成し、全行へミリ秒精度タイムスタンプおよび処理経過時間（`elapsed_ms`）を出力する
  - 操作ログに各ボタンクリック／操作回数および曖昧な表現の文脈特定に必要な操作対象・パラメータ変更・直前操作を記録する
  - 実行ログにスクリプト処理・コマンド呼び出し・エラー（ユーザー起因含む）と直前操作を記録する
  - ログ数が上限を超えた古いファイルを `.gz` 圧縮するローテーション処理と、操作回数／エラー集計ユーティリティを実装する
- [x] `./scripts/lint.sh --check` の通過および全タブの表示・スクロール・ログ出力・圧縮動作を確認する

---

## フェーズ 11：Cubase 同等クオンタイズ調整＆MIDI クリーンアップ機能の実装
- [ ] Cubase 同等クオンタイズ調整および MIDI クリーンアップエンジン（`midi_quantizer.py`）を実装する
  - グリッド音価（`1/1`〜`1/64`・付点・3 連）、反復クオンタイズ強さ（Strength `%`）、スウィング（`%`）、非破壊保護範囲（Non-Quantize `ticks`）、ランダム揺らぎ（`ticks`）、長さクオンタイズを実装する
  - 同一ピッチ重複ノート整理（開始位置が早いノート優先 → 同時なら長さ大優先 → 長さも同じならベロシティ大優先）を実装する
  - サステイン（`CC#64`）併用による `16 分音符` 限度のノート長短縮と、`file.export_midi` / `file.import_midi` による既存 `CC#64` 踏み替えとの競合回避・元の音色維持統合を実装する
  - 同時発音ノートのオクターブ内折り畳み（移動先に既に音がある場合は外れ音を削除）および確定コード進行を考慮した 5 音超過時の支障ない音削除を実装する
- [ ] MIDI クオンタイズ＆整形 UI（`MidiQuantizeView.qml` / `quantize_bridge.py`）を実装し、`Main.qml` へ統合する（プレビュー再生時の音量・クリック音量個別調整含む）
- [ ] 複数テスト MIDI（重複・既存 CC#64 あり・5 音超過・オクターブ外音含む）での検証および `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 12：アレンジパターン＆ベロシティ抑揚データセット収録基盤の実装
- [ ] 収録前の必須準備チェックを実装する（基準オーディオ・同期および左右手分離済み RH/LH MIDI・コード/キーマーカーまたは JSON の欠如時はエラー中断）
- [ ] 基準音声＋左右手 MIDI＋確定コード・キー・テンポマップから小節／コード区間ごとのパターンを切り出し正規化する `pattern_dataset.py` を実装する
  - コードルート基準の相対半音オフセット表現（キーチェンジ再利用対応）と拍正規化時刻への変換
  - 基準音声の音響特徴ベクトル（RMS・オンセット密度・スペクトル重心・帯域比）抽出
  - `datasets/piano_arrange/` 配下へのインクリメンタル追記登録・インデックス管理・削除・統計出力
- [ ] アレンジパターンとは独立してベロシティの抑揚付け方パターン（拍位置・旋律起伏・コード機能・原曲 RMS 変化と強弱／アクセント勾配）を抽出・蓄積する抑揚データセット（`datasets/velocity_dynamics/`）を実装する
- [ ] データセット収録・管理 UI（事前チェック結果表示・1 ボタン全小節追記・登録曲管理）を実装する
- [ ] 複数曲パターン／抑揚登録・移調復元・前提エラー処理テストおよび `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 13：パターン＆抑揚データセットによるピアノアレンジ自動生成タブの実装
- [ ] 生成前の必須準備チェックを実装する（元のオーディオ・単純な主旋律 MIDI・ベース MIDI・コード/キー検出および同期の欠如時はエラー中断）
- [ ] 主旋律とベースの骨格を保ちつつ蓄積データセットからコード・音響特徴に合うアレンジパターン列を検索・移調・接続する `arrange_generator.py` を実装する
  - コード適合度・音響特徴類似度・移調自然さ・声部連結滑らかさ（DP 遷移コスト）による最適パターン選択
  - 独立収録したベロシティ抑揚データセットを用いた、元音源の盛り上がりに合う抑揚の自動付与
  - フェーズ 11 の重複整理・オクターブ・5 本指制約・サステイン最適化の仕上げ適用に対応
- [ ] アレンジ自動生成タブ（`ArrangeGeneratorView.qml` / `arrange_bridge.py`）を実装し、`Main.qml` へ統合する
  - 小節単位での生成パターン確認・試聴（オーディオ/クリック音量調節付き）・別候補差し替え UI
  - SoundCraft への新規 RH/LH トラック出力（右手→左手順・固有カラー・音源プリセット適用）
- [ ] 実データセットを用いた自動生成・抑揚付与・SoundCraft 出力確認および `./scripts/lint.sh --check` 通過を確認する

---

## 運用・定期保守タスク：UI 使用頻度＆エラーログ見直し
- [ ] 【定期】`logs/` に蓄積された操作ログ（ボタンクリック／操作回数）および実行エラーログを集計・確認し、使用頻度の少ないボタンやユーザーエラーが多い UI の見直し検討内容をこのセクションへ追記更新する（各フェーズ完了後または一定利用ごとに実施）
