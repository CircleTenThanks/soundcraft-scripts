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
