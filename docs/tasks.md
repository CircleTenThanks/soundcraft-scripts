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
- [x] Cubase 同等クオンタイズ調整および MIDI クリーンアップエンジン（`midi_quantizer.py`）を実装する
  - グリッド音価（`1/1`〜`1/64`・付点・3 連）、反復クオンタイズ強さ（Strength `%`）、スウィング（`%`）、非破壊保護範囲（Non-Quantize `ticks`）、ランダム揺らぎ（`ticks`）、長さクオンタイズを実装する
  - 同一ピッチ重複ノート整理（開始位置が早いノート優先 → 同時なら長さ大優先 → 長さも同じならベロシティ大優先）を実装する
  - サステイン（`CC#64`）併用による `16 分音符` 限度のノート長短縮と、`file.export_midi` / `file.import_midi` による既存 `CC#64` 踏み替えとの競合回避・元の音色維持統合を実装する
  - 同時発音ノートのオクターブ内折り畳み（移動先に既に音がある場合は外れ音を削除）および確定コード進行を考慮した 5 音超過時の支障ない音削除を実装する
- [x] MIDI クオンタイズ＆整形 UI（`MidiQuantizeView.qml` / `quantize_bridge.py`）を実装し、`Main.qml` へ統合する
- [x] 複数テスト MIDI（重複・既存 CC#64 あり・5 音超過・オクターブ外音含む）での検証および `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 12：再生 UI 統一・操作/先読みログ強化・精密分割＆Chord Editor 刷新
> コードトラックの精密な作成・修正と全タブの操作一貫性を確保するため、データセット収録・自動生成（フェーズ 13〜14）に先立って実装する。

- [x] **【最優先・観測性確保】** 全タブ UI 操作ログ（`*_ops.jsonl`）網羅および分割／結合・先読み詳細ログ（`*_exec.log`）強化を行う（`session_logger.py` / `chord_bridge.py` / 各タブブリッジ）
  - タブ切替・素材インポート以外のタブ（コード検出、テンポ解析、左右手分離、同期、クオンタイズ）の全ボタン押下・分割/結合・コード適用・再生操作・パラメータ変更を `*_ops.jsonl` へ記録する
  - コード分割・結合・先読み更新時に、分割前後の小数拍・秒位置、適用された学習ルール（分割比率／小節オフセット／進行連鎖）、および右側更新対象・スキップ理由を `*_exec.log` へ詳細出力する
- [x] **共通プレイヤーバー（`PlaybackTransportBar.qml`）実装および下側統一配置**を行う（`scripts/common/components/` / `TempoAnalysisView.qml` / `ChordAnalysisView.qml` 等）
  - `ChordAnalysisView.qml` の再生・音量バーをタイムライン／ルーラー**下側**へ移動し、`TempoAnalysisView.qml` と上下配置を統一する
  - 「再生 (Space)」等の文字表記を廃止し、アイコンボタン（先頭へ戻る `⏮`・1 小節戻る `⏪`・再生/一時停止 `▶/⏸`・停止 `⏹`・1 小節進む `⏩`）へ置き換え、`Space` 等のショートカット案内はホバー時 `ToolTip` のみで表示する
  - オーディオ音量・クリック音音量（＋コード音量）・ミュートおよび現在時間／総時間を共通バー内にレスポンシブ配置する
- [x] **小数拍精密分割・先読み修正およびホバー拍グリッド一発分割 UI** を実装する（`chord_analyzer.py` / `chord_bridge.py` / `ChordAnalysisView.qml`）
  - 整数 `beat` のみの分割・先読み制約を解消し、小数拍（`1/2` 拍＝8 分・付点位置や `1/4` 拍）の境界時刻・小節内オフセット分割パターンを保持・学習できるようデータ構造と `apply_edit_trend_ahead` を再設計する
  - 一度先読み分割/結合された未確定右側区間（`predicted_by_edit=True`）が、左側の追加修正・分割結合やり直し時に追従再計算されるよう修正する
  - コードトラック上でカーソルホバー時に選択中スナップグリッド（`1拍` / `1/2拍（付点対応）` / `1/3拍` / `1/4拍`）の縦ガイド線と拍位置プレビューを描画し、クリック一発で精密分割できるインターフェースを追加する
- [x] **コード編集右パネルを Cubase 準拠 3 タブ構成（`Detected` / `Editor` / `Chord Assistant`）へ刷新**する（`chord_analyzer.py` / `chord_bridge.py` / `ChordAnalysisView.qml`）
  - 意味が分かりにくかった `Proximity` / `Circle of Fifths` / `List (Cadence)` タブを廃止する
  - **`Editor` タブ**: `Root Note`・`Chord Type`（`maj`/`min`/`dim`/`sus4`/`sus2`/`aug`）・`Tensions`（`7`/`j7`/`b9`/`9`/`#9`/`11`/`b5/#11`/`#5/b13`/`6/13` 複数組合せ）・`Bass Note` の 4 列セレクタと構成音ハイライト付き鍵盤プレビュー（即時試聴・適用・履歴移動対応）を実装する
  - **`Chord Assistant` タブ**: 選択区間の前方（左側）の確定コード進行と現在キー・既出進行から音楽理論（ダイアトニック機能・II-V-I・ドミナント解決・代理コード・ベース順次進行等）に基づき次のコード候補を推論・一覧表示する機能を実装する
- [x] 一連の自動テスト（小数拍付点分割・先読み追従再計算・Chord Editor コード構築・Chord Assistant 前方進行予測・全タブ操作ログ記録）、実音声確認、および `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 13：アレンジパターン＆ベロシティ抑揚データセット収録基盤の実装
- [x] 収録前の必須準備チェックを実装する（基準オーディオ・同期および左右手分離済み RH/LH MIDI・コード/キーマーカーまたは JSON の欠如時はエラー中断）
- [x] 基準音声＋左右手 MIDI＋確定コード・キー・テンポマップから小節／コード区間ごとのパターンを切り出し正規化する `pattern_dataset.py` を実装する
  - コードルート基準の相対半音オフセット表現（キーチェンジ再利用対応）と拍正規化時刻への変換
  - 基準音声の音響特徴ベクトル（RMS・オンセット密度・スペクトル重心・帯域比）抽出
  - `datasets/piano_arrange/` 配下へのインクリメンタル追記登録・インデックス管理・削除・統計出力
- [x] アレンジパターンとは独立してベロシティの抑揚付け方パターン（拍位置・旋律起伏・コード機能・原曲 RMS 変化と強弱／アクセント勾配）を抽出・蓄積する抑揚データセット（`datasets/velocity_dynamics/`）を実装する
- [x] データセット収録・管理 UI（事前チェック結果表示・1 ボタン全小節追記・登録曲管理）を実装する
- [x] 複数曲パターン／抑揚登録・移調復元・前提エラー処理テストおよび `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 14：メニュー刷新（検索・予定枠）・アイコン統一・共通ロジック統合＆上書き修正
> 単一統合アプリへの方針転換に伴い、今後の機能拡張や配列の肥大化で迷わない UI 構造と、同種処理の重複による不具合再発を防ぐ共通基盤（`scripts/common/`）を先に確立する。

- [x] **共通 MIDI／テンポ操作基盤（`scripts/common/midi_utils.py`）の実装と重複処理統合**
  - `file.export_midi` → Python `mido` 変換（ノート開始/長さと `CC#64` 等コントロールの同時伸縮・クリップ末尾計算）→ `file.import_midi` による **クリップ長（`clip.length`）自動再計算付き変換** を共通ヘルパー化する
  - `track_sync.py` の `scale_tracks_midi_notes`（逐次 `midi.note_edit` による `120→129 BPM` 末尾ノート欠落・`CC#64` 未追従・長時間処理）を共通ヘルパーへ統合し、`midi_quantizer.py` / `piano_transcriber.py` 等と SMF 処理を共有化する
  - セッション実効 BPM・テンポマップ・拍子取得ヘルパーを共通化し、`sync_bridge.py` 内で参照テンポが食い違い `sync_plan.json` が `120 BPM` で解析される不整合を解消する
- [x] **テンポ／コード／キー SoundCraft 反映時の「既存削除→上書き」徹底＆レーン名可視化**
  - `tempo_analyzer.py` でテンポ反映前に `session.inspect` + `event.tempo_remove`（または範囲指定 `event.tempo_constant`）で既存テンポイベントを全削除してから新規書き込みを行う共通処理を導入する
  - `chord_analyzer.py` で既存マーカー全削除＋再書き込みを維持しつつ、`view.ruler` により SoundCraft ネイティブの `"chords"`（見出し `Chords`・`ruler=2` 共用）と `"key"`（見出し `Key`・`s.key_signatures` 表示）を有効化する（※`Markers 2..5` 改名不可および `event.add_key_change` の全削除コマンド未実装という SoundCraft 本体制約も UI/ログで明確案内する）
- [x] **UI アイコンの絵文字廃止＆統一 SVG アイコンパッケージ導入（`scripts/common/icons/`）**
  - Material Symbols / Lucide 等の統一 SVG アイコン群を `scripts/common/icons/` に配置し、`PlaybackTransportBar.qml`・`Main.qml`・各画面の文字記号／絵文字（`⏮`, `▶`, `⏸`, `⏹`, `▼` 等）をすべてベクターアイコンへ置き換える
- [x] **タブ廃止 → カテゴリ別検索可能メニュー（予定ブランク画面・タグ検索・検索語ログ）の実装**
  - `TabBar` を廃止し、要件定義 第 2.2.1 節の **6 カテゴリ構成** の左サイドメニュー（`AppNavigationMenu.qml`）と `PlaceholderView.qml`（未実装予定機能のブランク枠）を実装する
  - 「MIDI テンポ倍率・速度変換」をカテゴリ「3. MIDI 編集・演奏整形」直下の独立メニュー項目（`MidiScaleView.qml` 等）として切り出し、見つけやすさを改善する
  - メニュー名・カテゴリ・タグ配列（過去のプロンプト語彙反映）に対する部分一致リアルタイム検索と、検索クエリ／ヒット件数／選択メニュー ID の `*_ops.jsonl`（`event: "menu_search"`）記録を `session_logger.py` へ組み込む
- [x] 自動テスト（`120→129 BPM` および `2.0x` 両方での末尾ノート／`CC#64` 完全保持・クリップ長整合、テンポ上書き、タグ検索・検索語ログ記録）および `./scripts/lint.sh --check` 通過・実機確認を行う

---

## フェーズ 15：コード検出・既出確定区間からの類似コード＆長さ同時提案機能
- [x] 選択中の未確定区間と音響特徴（クロマ／ベース）・長さが類似する楽曲内の既出確定コード区間を探索し、右パネル（`Detected` / 既出確定提案欄）へ参照小節番号・確定長（拍数）・類似度付きで提示するロジックを実装する（`chord_analyzer.py`）
- [x] 提案された既出確定コードを選択・適用した際、コード名だけでなく**参照元の確定済み長さ（小数拍含む）も現在区間へ同時に反映**（余剰分の分割・後続未確定境界の自動調整・Undo 対応）する機能を実装する（`chord_analyzer.py` / `chord_bridge.py` / `ChordAnalysisView.qml`）
- [ ] 類似既出コード＋長さ同時反映の自動テスト・実音声確認および `./scripts/lint.sh --check` 通過を確認する（自動テスト・実データ JSON 検証・`./scripts/lint.sh --check` 通過済み、実機 UI 目視確認待ち）

---

## フェーズ 16：データセット収録の刷新（未分離/混在MIDI対応・アルペジオオフセット・試聴パターンMIDI出力）
> ユーザー自身が各パターンを聴いてデータセット品質を選別できるよう、フェーズ 13 の収録基盤を出力形式・入力制約ともに抜本刷新してからフェーズ 17（自動生成）へ進む。

- [x] 収録入力条件の見直しと複数／未分離 MIDI 統合（`pattern_dataset.py` / `dataset_bridge.py` / `DatasetManagerView.qml`）
  - 収録前提から「左右手分離済み（RH/LH）必須チェック」を撤廃し、単一の未分離ピアノ MIDI トラックまたは複数トラックを同時選択してマージ統合入力できるよう改修する（RH/LH 分離済み入力も継続許容、既定で主旋律マスクを有効化し高音メロディライン／指定主旋律トラックを除外）
- [x] アルペジオ／先行装飾音込み切り出し＆2 小節目頭基準オフセットアルゴリズムの実装（`pattern_dataset.py`）
  - 対象小節の 1 拍目へ連続的に流れ込む前小節末尾のアルペジオ・分散和音・装飾音をオンセット間隔・サステインから遡り検出し、パターン一体として抽出する
  - 書き出しパターン MIDI の **2 小節目 1 拍目（`target_bar_start_beat = 4.0` @ 4/4）** に本来の小節頭が揃い、先行アルペジオが 1 小節目末尾に配置され前方が無音空白となるオフセット補正を実装する
- [x] 個別試聴可能パターン `.mid` 群＆元音源関連メタデータ出力と UI 試聴選別機能の実装
  - `datasets/piano_arrange/clips/` 配下へ各パターンを単体 `.mid` として書き出し、元音源との紐づけメタデータ（コード・キー・転調文脈・雰囲気／音響特徴・オフセット情報・確認ステータス `approved/pending/rejected`）を保存する
  - `DatasetManagerView.qml` に個別パターン `.mid` の再生試聴機能および `approved` / `rejected`（除外）・削除 UI を実装する
- [ ] 先行アルペジオ保持・2 小節目頭基準ズレなしテスト・複数/未分離トラック収録テストおよび `./scripts/lint.sh --check` 通過を確認する（自動テスト・`./scripts/lint.sh --check` 通過済み、SoundCraft 実機収録・試聴目視確認待ち）

---

## フェーズ 17：パターン＆抑揚データセットによるピアノアレンジ自動生成機能の実装
- [x] 生成前の必須準備チェックを実装する（元のオーディオ・単純な主旋律 MIDI・ベース MIDI・コード/キー検出および同期の欠如時はエラー中断）
- [x] 主旋律とベースの骨格を保ちつつ蓄積パターン MIDI データセット（`approved` 対象）からコード・音響/雰囲気特徴に合うアレンジパターン列を検索・移調・接続する `arrange_generator.py` を実装する
  - コード適合度・音響特徴類似度・移調自然さ・声部連結滑らかさ（DP 遷移コスト）による最適パターン選択
  - 各パターン `.mid` の `target_bar_start_beat` / `lead_in_beats` を基準とした、先行アルペジオの前小節末尾へのシームレス接続（小節頭ズレ防止）
  - 独立収録したベロシティ抑揚データセットを用いた、元音源の盛り上がりに合う抑揚の自動付与
  - フェーズ 11 の重複整理・オクターブ・5 本指制約・サステイン最適化、および必要に応じたフェーズ 6（左右手分離）の後処理適用に対応
- [x] アレンジ自動生成画面（`ArrangeGeneratorView.qml` / `arrange_bridge.py`）を実装し、統合メニューのブランク枠から本画面へ接続する
  - 小節単位での生成パターン確認・試聴（オーディオ/クリック音量調節付き）・別候補差し替え UI
  - SoundCraft への新規トラック出力（左右手分離時は右手→左手順・固有カラー・音源プリセット適用）
- [ ] 実データセットを用いた自動生成・抑揚付与・SoundCraft 出力確認および `./scripts/lint.sh --check` 通過を確認する（`./scripts/lint.sh --check` およびオフスクリーン統合・QML テスト通過済み、SoundCraft 実機確認待ち）

---

## フェーズ 18：主旋律・ベース骨格抽出＆検証画面（`melody_bass`）の実装
> フェーズ 17（ピアノアレンジ自動生成）の必須前提である「単純な主旋律 MIDI」「ベース MIDI」を、既存・採譜 MIDI から効率よく準備・検証できるようにするため、未実装機能の中で最優先で着手する。

- [x] 主旋律・ベース骨格抽出＆検証エンジン（`melody_bass_extractor.py`）を実装する
  - 単一／複数 MIDI トラックを読み込み（`midi_utils.py` / `hand_splitter.py` の共通ノート構造を活用）、音高・スカイライン・声部連続性に基づく主旋律ライン候補抽出と、最低音・コード進行（`chord_analyzer.py`）整合に基づくベースライン候補抽出を行う
  - 小節ごとの骨格充足率（主旋律／ベース欠落小節の検出）と検証レポート生成を実装する
- [x] 主旋律・ベース骨格抽出＆検証 UI（`MelodyBassView.qml` / `melody_bass_bridge.py`）を実装し、`app.py` / `Main.qml` の `melody_bass` 枠へ接続する
  - `TimelineRuler.qml` / `TimelineScrollView.qml` 連動ピアノロールで抽出結果（主旋律・ベース・伴奏除外ノート）を色分け表示し、ノート単位／小節範囲で役割をワンクリック切替・微調整できるようにする
  - `<元トラック名> (Melody)` / `<元トラック名> (Bass)` として SoundCraft へ新規トラック出力（固有カラー設定）し、`state/melody_bass.json`（＋必要時 `cache/`）へ編集状態を自動保存・復元する
- [x] **【追加方針対応】** 主旋律・ベース骨格抽出（`MelodyBassView.qml` / `melody_bass_bridge.py`）および左右手分離（`HandSplitView.qml` / `split_bridge.py`）などノートプレビューを持つ UI へ、`PlaybackTransportBar.qml` によるノート音試聴再生機能を追加する（抽出音・原曲との聴き比べ対応）
- [ ] `NEXT_MENU_MAP` 導線連携（`transcribe` / `quantize` → `melody_bass` → `arrange_gen`）、抽出・役割編集・状態復元テスト、および `./scripts/lint.sh --check` 通過を確認する（自動テスト・オフスクリーン QML 検証・`./scripts/lint.sh --check` 通過済み、SoundCraft 実機出力確認待ち）

---

## フェーズ 19：ベロシティ・抑揚単独適用画面（`velocity_apply`）の実装
> 要件定義 第 9.1(4) 節対応。蓄積済み `datasets/velocity_dynamics/` と `pattern_dataset.py` の抑揚適用ロジックを共通利用し、既存のピアノ MIDI へ自然な強弱表情のみを後付けできるようにする。

- [x] 抑揚単独適用モジュール（`velocity_applicator.py`）を実装する
  - 重複実装を避け、`pattern_dataset.py`（`VelocityDynamicsStore`, `extract_segment_audio_features`, `apply_velocity_dynamics_pattern`）および `midi_utils.py`（SMF 経由の `CC#64` 保持・クリップ長維持再取り込み）を共通利用する
  - 対象 MIDI トラック（単一または RH/LH 複数選択）＋基準オーディオ＋コード進行から小節別ダイナミクス適合パターンを選出し、適用強度倍率（`0〜200%`）・最低/最高ベロシティ下限上限を反映できるようにする
- [x] ベロシティ・抑揚単独適用 UI（`VelocityApplyView.qml` / `velocity_bridge.py`）を実装し、`app.py` / `Main.qml` の `velocity_apply` 枠へ接続する
  - 小節単位での原曲盛り上がり・適用前後のベロシティ平均/強弱カーブ比較表示、および `PlaybackTransportBar.qml` による原曲＋抑揚反映後 MIDI の同時試聴を提供する
  - 調整パラメータ・適用結果を `state/velocity_apply.json` へ自動保存・復元し、SoundCraft へ新規トラック出力（固有カラー・元トラックミュート選択可）する
- [ ] `NEXT_MENU_MAP` 導線連携、適用前後比較・`CC#64` 保持テスト、および `./scripts/lint.sh --check` 通過を確認する（自動テスト・全再生分岐・オフスクリーン QML 検証・`./scripts/lint.sh --check` 通過済み、SoundCraft 実機出力確認待ち）

---

## フェーズ 20：4K 高解像度環境でのタイムライン再生高速化（プレイヘッド分離・可視範囲描画）
> 実現性：極高（根本原因特定済み）。現状は再生中 20〜30fps で全幅 `Canvas.requestPaint()` を実行して数千ノート＋4K ピクセルを再描画しているため CPU/GPU 負荷が限界に達している。プレイヘッドを軽量 `Rectangle` に分離するだけで再生中の `Canvas` 再描画負荷をほぼゼロに削減できる。

- [x] 全タイムラインビュー（`BeatTimelineView.qml`, `ChordAnalysisView.qml`, `HandSplitView.qml`, `MelodyBassView.qml`, `VelocityApplyView.qml`）の `Canvas` から `onPlaybackChanged` 時の `requestPaint()` を撤去する
  - プレイヘッド赤縦線を独立した軽量 `Rectangle`（`PlayheadOverlay.qml`＋`TimelineRuler.qml`）へ分離する
- [x] `audio_preview.py`（`AudioClickPreviewPlayer`）の `positionChanged` 発火頻度を適切に間引き（約 35ms 間隔・有意変化時のみ通知）、UI スレッドへの負荷を抑制する
- [ ] 4K 最大化状態（または高解像度オフスクリーン描画負荷テスト）での再生フレームレート・音飛びゼロおよび `./scripts/lint.sh --check` 通過を確認する（`./scripts/lint.sh --check`・4K サイズ 200 回シーク負荷テスト通過済み、実機 4K ディスプレイ目視確認待ち）

---

## フェーズ 21：起動即表示＋非同期状態復元＆ロード中インジケータの実装
> 実現性：高。ウィンドウ表示前に同期実行していた音声読込・大容量 JSON ロードを `Main.qml` 表示後の非同期ワーカーへ移し、1 秒未満でのウィンドウ表示と明示的なロード状態表示を実現する。

- [x] `app.py` および各ブリッジ（`ChordAnalysisBridge`, `TempoAnalysisBridge`, `HandSplitBridge`, `MelodyBassBridge`, `VelocityApplyBridge` 等）の起動時復元を 2 段階（軽量同期初期化＋重い音声/JSON 復元の遅延非同期ロード）へリファクタリングする
  - `Main.qml` 表示直後に `QTimer.singleShot(0, ...)` ＋ ワーカースレッドで前回復元・トラック一覧取得を実行し、完了順に UI へ反映する
- [x] `Main.qml` に起動・復元中のステータスオーバーレイ／バナー（`BusyIndicator`＋「前回の作業状態を復元中...」メッセージ）を追加し、起動直後から操作可能状態への遷移を視覚化する
- [x] 起動時間計測・非同期復元中の UI 無応答ゼロ検証および `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 22：リアルピアノ試聴音源（SF2 / macOS DLS / ベロシティ連動シンセ）対応
> 実現性：高。macOS 標準の `gs_instruments.dls`（AudioToolbox / CoreAudio）または任意配置 `.sf2`（`FluidSynth`）での高品質レンダリングと、フォールバック用のベロシティ連動マルチ倍音シンセを `midi_utils.py` に統合する。

- [x] `scripts/common/midi_utils.py` の `render_midi_file_to_wav` を拡張する
  - ユーザー配置のピアノ `.sf2`（`SoundFont` + `FluidSynth`）または macOS 標準 DLS 音源（`gs_instruments.dls` 等）を用いたピアノ WAV レンダリング経路を実装する（利用不可時は自動フォールバック）
  - フォールバック用の Python シンセを強化し、ベロシティに応じた高次倍音フィルタ（弱打は丸く、強打は明るく鋭いハンマーアタック）・音域別減衰・簡易ステレオ/ルーム共鳴を導入して抑揚差を聴き分けやすくする
- [x] `VelocityApplyView` / `ArrangeGeneratorView` / `MelodyBassView` / `HandSplitView` 等の試聴合成が共通経路経由でリアルピアノ音になること、および既存の冒頭無音保持（`trim_leading_silence_sec=None`）が維持されることをテストする
- [x] `./scripts/lint.sh --check` 通過と試聴音質の実耳確認を行う

---

## フェーズ 23：MusicXML / 楽譜エクスポート画面（`musicxml_export`）の実装
> 要件定義 第 2.2.1 節対応。制作フローの最終成果物として、確定済みテンポ・拍子・調・コード・左右手 MIDI から譜面ソフト（MuseScore / Dorico 等）互換の MusicXML を書き出す。

- [x] 譜面生成ライブラリ選定および MusicXML エクスポータ（`musicxml_exporter.py`）を実装する
  - Python 最新安定版ライブラリまたは軽量標準 XML 生成方式を選定（導入時は `uv` で最新安定版を確認）
  - 確定テンポマップ・拍子（`4/4` / `3/4` / `6/8`）・転調キー（調号）・コードネーム（`<harmony>`）・RH/LH 大譜表（ト音記号／ヘ音記号）・タイ・連符・`CC#64` ペダル表記を出力し、未分離トラック選択時は `hand_splitter.py` を共通利用して自動 RH/LH 分離にも対応する
- [x] MusicXML エクスポート UI（`MusicXmlExportView.qml` / `musicxml_bridge.py`）を実装し、`app.py` / `Main.qml` の `musicxml_export` 枠へ接続する
  - RH/LH トラック選択、コードソース選択（SoundCraft マーカー / `cache/chords_*.json` / `cache/chord_autosave.json`）、譜面タイトル・作曲者・最小音価量子化設定、出力先ダイアログ（既定 `work/`）、小節プレビュー要約、および `state/musicxml_export.json` 状態復元を実装する
- [x] `NEXT_MENU_MAP` 導線連携（`arrange_gen` / `split` / `chord` → `musicxml_export`）、XML 構造・大譜表・転調/コード/ペダル出力テスト、および `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 23.5：ピアノ浄書品質改善（`docs/piano-engraving-rules.md` 第 11 節対応）
> [piano-engraving-rules.md](file:///Users/makio/Git/CircleTenThanks/soundcraft-scripts/docs/piano-engraving-rules.md#L110-L157) の確定方針に基づき、MuseScore 3 実譜面で確認された宙ぶらりんタイ・上加線過多・過密和音を解消する。

- [x] 宙ぶらりんタイ根絶と単一声部整理・小節全休符・拍境界タイ分割を実装する
  - 次オンセットによる切り詰め後の終端位置で `tie_start` を再判定し、他音・休符を飛び越えるタイを禁止する（長音と動きの重なりは単一声部で切り詰め＋`CC#64` ペダル表現へ委ねる）
  - 空小節は拍子に関わらず `<rest measure="yes"/>` とし、4/4 中央（2〜3拍目間）を跨ぐ不自然な長音・付点音は拍境界でタイ分割する
- [x] 小節途中での音部記号切替およびクロススタッフ／再配分による加線過多解消を実装する
  - 1 小節内で低音ベース後に高音域（`C4` 以上）が続く場合、拍境界で `<clef number="2">` を `G2` へ切り替え（低音復帰で `F4` へ戻す）
  - 右手に空きがある中〜高音域左手音型は右手へ再配分または `<staff>1</staff>` で出力し、6〜15 本の加線過多を解消する
- [x] 演奏可能性基準（片手 4〜5 音・通常 12 半音目標／最大 14 半音・両手合計 8 音目標）を強化する
- [x] 第 2 回実譜面確認に基づく追加浄書改善（`docs/piano-engraving-rules.md` 第 11.4 節）を実施する
  - 左右手逆転（`< C3` の右手混入 / `>= G5`・高音和音の左手混入）を `hand_splitter.py`（レジスタペナルティ強化）＋ `_enforce_playable_hands`（反逆転サニティパス）で根絶する
  - `_flatten_single_voice_notes` で同一オンセット構成音の終端を統一し、休符直前のタイ不整合（`before_rest`）をゼロにする
  - 小節頭に前小節からのタイ継続音がある場合は `clef` / `8va` / `8vb` の開始・解除を保留し、かつ `8va` 発動閾値を上加線 4 本付近（`F6 = 89` 以上）へ引き上げる
- [x] 宙ぶらりんタイ 0 件・音価厳密一致・運指上限・加線削減の自動テストおよび `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 24：操作ログ・検索ワード統計ビューア（`log_analytics`）の実装
> 要件定義 第 2.2.1 節および 第 2.5 節対応。定期的な UI・検索タグ見直しをアプリ内で即座に集計・確認できるようにする。

- [x] `scripts/common/session_logger.py` の集計機能を拡張する（専用パーサーを別実装せず共通基盤へ一元化）
  - 既存の `summarize_ui_usage` を拡張し、`logs/`（`.jsonl` / `.jsonl.gz` / `.log` / `.log.gz`）から画面別・ボタン別の使用頻度、**`menu_search`（ヒット 0 件ワード・検索直後の選択メニュー遷移）**、エラー発生時の直前操作コンテキストを集計できるようにする
- [x] 統計ビューア UI（`LogAnalyticsView.qml` / `analytics_bridge.py`）を実装し、`app.py` / `Main.qml` の `log_analytics` 枠へ接続する
  - セッション期間フィルタ、機能/ボタン別使用頻度ランキング、未ヒット検索ワード一覧（追加候補タグ提案付き）、エラーログ抜粋表示、および `docs/tasks.md` 運用見直し欄向けの Markdown レポートコピー出力を実装する（`state/log_analytics.json` 復元対応）
- [x] `.jsonl` / `.gz` 混在ログ集計テスト・QML ロード検証・`./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 25：標準ピアノ浄書規則の高度化・未実装項目対応（`docs/piano-engraving-rules.md` 準拠）
> [piano-engraving-rules.md](file:///Users/makio/Git/CircleTenThanks/soundcraft-scripts/docs/piano-engraving-rules.md) における「未実装・拡張候補」「一部実装」項目を段階的に実装し、商用浄書レベルの視認性・理論的正確さを実現する。

- [x] 異名同音スペリング高度化と親切臨時記号を実装する（第 6.2 節・第 6.3 節）
  - 調号の `#`/`b` 一括綴りから拡張し、各調の構成音（`F# major` の `E#`、`Gb major` の `Cb` 等）および直前コード構成音・経過進行（上行 `#`/下行 `b`）に基づくコンテキスト依存の異名同音スペリングを実装する
  - 前小節で臨時記号が付いた同音高が次小節に現れた際に、`<accidental cautionary="yes">natural</accidental>` 等の親切臨時記号を自動付与する
- [x] `<beam>` タグの明示的出力と連桁グループ化を実装する（第 5.4 節）
  - レンダラ依存を排除し、`4/4`（拍単位／1-2拍・3-4拍単位）および `6/8`（付点4分＝8分3個単位）等の拍子規則に沿った `<beam number="...">begin/continue/end</beam>` を出力する
- [x] `8vb` 側の単発跳躍過剰適用防止と `CC#64` ペダル連携強化を実装する（第 3.3 節・第 4.4 節）
  - `8va` と同様に `8vb` でも 1〜2 音の瞬間的低音跳躍には付与せず、一定拍数・音数以上の低音パッセージにのみ適用する
  - `CC#64` イベントが存在しない素材での長音切り詰め時における自動ペダル補完や離鍵タイミング整合を改善する
- [x] クロススタッフ記譜および対位法的多声部（`voice 2` / `voice 6`）・声部交差視認性を実装する（第 1.2 節・第 2.3 節・第 7.2 節）
  - 中音域で左右手をまたぐアルペジオ／伴奏音型に対し、音部記号切替に代わる `<staff>1/2</staff>` 混在のクロススタッフ連桁を出力する
  - 保続音＋動きの単一声部方針を基本としつつ、明らかな独立対位法・声部交差箇所で `voice 2` / `voice 6` を安全に活用できるオプションを検討・実装する
- [x] MIDI ベロシティに基づく強弱記号・スラー自動推定を実装する（第 9.3 節）
  - ベロシティ推移から `pp`〜`ff`・`<wedge>`（cresc./dim.）およびフレーズ境界に応じた `<slur type="start/stop"/>` を推定出力する
- [x] 各拡張機能の出力検証テストおよび `./scripts/lint.sh --check` 通過を確認する

---

## フェーズ 26：転調換算対応・誤検出復旧＆全体共通 Undo/Redo 基盤の実装
> 要件定義 第 2.2 節および 第 7.2 節対応。`logs/session_20261205_165129_ops.jsonl` / `cache/chord_autosave.json` の確認結果に基づく強化。

- [x] 転調後の既出進行・既出確定提案における移調換算（`chord_analyzer.py` / `chord_bridge.py` / `ChordAnalysisView.qml`）
  - `recommend_next_chords_from_context`（進行予測タブ）および `find_similar_confirmed_chords`（既出確定提案）において、`key_segments` に基づくキー差 `shift`（転調前後の半音差）を考慮し、転調前の確定進行・コード・音響スコアベクトルを転調後キーへ移調換算して候補提示・適用できるようにする
  - 進行予測タブ (`Chord Assistant`) 使用時でも、転調換算対応の既出確定コード＋長さ提案をスムーズに選択・適用できる UI 導線を整える
- [x] 共通 Undo / Redo 統合基盤（`scripts/common/undo_manager.py`）と全体ヘッダー UI（`Main.qml` / `app.py`）の実装
  - `UndoRedoManager` を `scripts/common/` へ新設し、`Main.qml` 共通ヘッダーに常設の「元に戻す / 進める」ボタン（`undo.svg` / `redo.svg`）＋グローバルショートカット（`Cmd/Ctrl+Z`, `Cmd/Ctrl+Shift+Z`）を配置する
  - 素材インポート・テンポ解析・トラック同期・左右手分離・クォンタイズ・コード編集・主旋律ベース・ベロシティ・アレンジ生成の各ブリッジを共通 Undo/Redo 基盤へ接続する
- [x] 「コード検出」「テンポ解析」等の上書き誤操作防止・復旧仕組みの実装
  - 既存編集・検出結果が存在する場合に確認ダイアログを表示し、実行前に自動世代バックアップ（`cache/backups/`）および共通 Undo 履歴へ直前状態を退避することで、誤って再検出を押してもワンクリック・ショートカットで復旧できるようにする
- [x] 転調換算・誤検出復旧・全体 Undo/Redo・オフスクリーン UI 検証および `./scripts/lint.sh --check` 通過を確認する

---

## 運用・定期保守タスク：UI 使用頻度・検索ワード＆エラーログ見直し
- [ ] 【定期】`logs/` に蓄積された操作ログ（ボタンクリック／操作回数）・**メニュー検索ワードログ（`menu_search`：検索語・ヒット 0 件・検索直後の遷移）**・実行エラーログを集計・確認し、使用頻度の少ない機能／ボタン、追加すべき検索タグ、およびユーザーエラーが多い UI の見直し検討内容をこのセクションへ追記更新する（各フェーズ完了後または一定利用ごとに実施）
  - *2026-12-05 見直し結果（`logs/session_20261205_164224_*`, `165129_*` 分析）*:
    - `164224` では先読み上書き (`G# -> G#7`) を先読み前 (`G#`) に手動で戻す操作が複数回繰り返されていたため、`rejected_predictions` のフィードバック学習・抑止を強化。
    - `165129` では全 286 操作のうち約 200 操作で 1〜151 区間まで編集後、`beat 448`（`C# major` → `G major` 転調区間）編集時に転調前の既出進行が進行予測に出ず、さらに 17:07:47 に誤って `analyzeChords` を押下して直前編集が上書きされた（かつ `undoLastChordEdit` が 0 回で他画面を含め Undo/Redo 導線が不統一）。フェーズ 26 で転調換算・再検出確認＆Undo/バックアップ復旧・全画面共通 Undo/Redo 基盤で解消する。
  - *2026-12-02 見直し結果（`logs/session_20261202_220135_*` 分析）*:
    - `ops.jsonl` にタブ切替・素材インポート以外（コード検出・テンポ解析等の操作）が出力されておらず、操作経緯の追跡に不足があった。
    - `_exec.log` と `work/chords_chord_track_2.json` の照合により、ユーザーがコード区間で「分割→再分割→結合」を連続実行し付点タイミング（1.5拍+2.5拍）を作成していたが、整数拍ベースの先読み・分割によりタイミングずれ・先読み不反映が起きていたことを確認。フェーズ 12 で精密分割・一発ホバー分割・ログ詳細化・Chord Editor/Assistant 刷新として解消する。
  - *2026-12-03 見直し結果（`logs/session_20261203_083305_*` および `work/sync_plan.json` 分析）*:
    - `ops.jsonl`（08:34:23〜08:34:36）でユーザーが MIDI ノート倍率補正を探すために「トラック同期→左右手分離→コード検出→MIDI クオンタイズ→コード検出→トラック同期」と連続でタブを彷徨っていたことを確認。タブ廃止＋カテゴリ別検索可能メニュー（＋「MIDI テンポ倍率・速度変換」の独立項目化＆タグ検索）で解決する（フェーズ 14）。
    - `_exec.log`（08:34:41〜08:35:52）および `sync_plan.json` の照合により、① `midi.note_edit` 逐次処理が 3,841 ノートで約 71 秒かかり且つ `clip.length` 未更新により末尾ノート欠落が発生すること、② `sync_bridge.py` 内のテンポ取得不整合で補正時 `129 BPM`・同期時 `120 BPM` と乖離していたことを確認。共通 `midi_utils.py` への統合で解消する（フェーズ 14）。
