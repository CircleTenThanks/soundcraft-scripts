# 実装タスクリスト

[docs/requirements-project-setup-gui.md](requirements-project-setup-gui.md) に基づく実装タスク一覧です。
実装時は `.agents/rules/gui-scripts.md` および `.agents/skills/soundcraft-gui-script/SKILL.md` に従って作業してください。

---

## フェーズ 1：プロジェクト基盤・リンタ/フォーマッタ・CI/Dependabot 環境構築
- [x] `pyproject.toml` を作成し、`uv` で最新安定版を確認した上で以下を管理対象に追加する
  - 依存パッケージ：`PySide6`、`mido`（MIDI テンポ情報読み取り用）（いずれも最新安定版）
  - 開発依存パッケージ：`ruff`（最新安定版）
  - `[tool.ruff]` 設定（line-length、lint ルール、format 設定）
- [x] `uv sync` を実行し、`uv.lock` を生成して `.venv` が構築できること・`pyside6-qmlformat` / `pyside6-qmllint` / `ruff` が実行できることを確認する
- [x] Python / QML を一括で自動整形・リントするコマンド（例：`scripts/lint.sh`）を作成する
- [x] `.github/dependabot.yml` を作成する（`uv` および `github-actions` の定期更新）
- [x] `.github/workflows/ci.yml` を作成する（ジョブ名 `lint-and-check` でフォーマット・リントを実行）
- [x] `.github/workflows/dependabot-auto-merge.yml` を作成する（Dependabot PR の自動マージ設定）
- [x] `.gitignore` を確認し、`.venv/` や `__pycache__/` 等が除外されていることを確認（必要なら追記）する
- [x] フェーズ 1 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）
- [x] （手動作業）GitHub リポジトリ設定で「Allow auto-merge」を有効化し、[`.github/rulesets/main-branch-protection.json`](../.github/rulesets/main-branch-protection.json) をインポートする

## フェーズ 2：共通 GUI 基盤（`scripts/common/`）の実装
- [x] `scripts/common/soundcraft_client.py` を実装する
  - `soundcraft-cli app --port <port>` を呼び出すラッパークラス
  - `session_inspect()`, `execute(command, params)` 等のメソッドと例外処理
- [x] `scripts/common/qml_host.py` を実装する
  - `QGuiApplication` / `QQmlApplicationEngine` 起動、コンテキストオブジェクト登録、`Main.qml` ロード共通処理
- [x] `scripts/common/components/` 配下に汎用 QML コンポーネントを作成する
  - `FilePickerRow.qml`（ラベル + パス入力欄 + 参照ボタン + `FileDialog`）
  - `LogPanel.qml`（実行ログのスクロール表示）
- [x] フェーズ 2 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

## フェーズ 3：SoundCraft コマンド仕様の実機確認と素材インポート GUI 実装
- [x] 起動中の SoundCraft（ポート `7801`）に対して以下を実機確認する
  - `file.import_audio` による `.flac` インポート挙動
  - `file.import_midi` または `track.new`（`kind: "instrument"`）+ MIDI インポートの挙動
  - `mix.pan` のパラメータ形式（左右最大値の表現）
  - テンポ設定コマンド（`engine.commands` で `tempo` 関連コマンドを調査）の仕様と反映挙動
- [x] MIDI ファイルのテンポ・トラック情報読み取り機能を実装する（`mido` 等で `set_tempo` とノートを含むトラック名・ノート数を抽出）
- [x] `scripts/project_importer/logic.py` を実装する
  - FLAC をオーディオトラックへ追加、スケッチ MIDI とアレンジ MIDI をそれぞれ独立したインストゥルメンタルトラック群として追加する処理
  - 指定されたテンポを SoundCraft のテンポトラックに反映する処理
- [x] `scripts/project_importer/app.py`（`QObject` ブリッジとエントリーポイント）および `scripts/project_importer/Main.qml` を実装する
  - ポート指定、FLAC / スケッチ MIDI / アレンジ MIDI のパス指定、反映ボタン、ログ表示
  - 各 MIDI から読み取ったテンポ情報および検出トラック一覧の GUI 表示
  - SoundCraft へ反映するテンポの選択・入力 UI（初期状態は最初に選択した MIDI ファイルのテンポを採用）
- [x] フェーズ 3 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

## フェーズ 4：検証・自動整形・ドキュメント仕上げ
- [x] 一括整形・リントを実行し、警告・エラーがゼロであることを確認する
  - `uv run ruff format scripts/`
  - `uv run ruff check --fix scripts/`
  - `uv run pyside6-qmlformat -i ...`
  - `uv run pyside6-qmllint ...`
- [x] GUI アプリを起動し、`work/HS18_06.flac`、`work/HS18_06_sketch.mid`、`work/HS18_06_arrange.mid` を指定して「反映」を実行する
- [x] SoundCraft 側で `session.inspect`（および必要に応じて UI 目視）を行い、音声トラック 1 つ＋スケッチ／アレンジ各 MIDI の独立したインストゥルメンタルトラック群（計 4 トラック等）が正しく作成されていることを確認する
- [x] フェーズ 4 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 4.5（GUI 拡張）：音源選択・トラック名編集機能の実装
- [x] SoundCraft 側のコマンド仕様を実機確認する
  - `engine.plugins` / `engine.vst3_plugins` / `engine.clap_plugins` からのインストゥルメント音源一覧取得
  - `mix.instrument` による外部プラグイン（例：`Ivory VST`）の割り当て挙動
  - `track.rename` によるトラック名変更の挙動
- [x] `scripts/project_importer/logic.py` を拡張する
  - 利用可能な音源一覧取得ロジックの実装
  - インポート後のインストゥルメンタルトラックに対する音源設定（`mix.instrument`）およびトラック名変更（`track.rename`）の実装
- [x] `scripts/project_importer/app.py` および `Main.qml` を拡張する
  - 音源一覧の取得・更新ボタンと音源選択用ドロップダウン（`ComboBox` 等）の追加
  - 検出した各 MIDI トラック（および必要に応じて FLAC トラック）の反映後トラック名を編集できる入力 UI の追加
- [x] `./scripts/lint.sh --check` の通過および実機（`work/` 素材＋ `Ivory VST` 指定・トラック名変更）での動作確認を行う
- [x] フェーズ 4.5 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 4.6（GUI 拡張）：外部音源プリセット／ステート保存・自動適用
- [x] SoundCraft の `track.save_preset` / `track.load_preset` および `mix.insert_state` の実機挙動（`Ivory VST` の音色選択状態が保存・復元できるか）を検証する
- [x] 保存済みプリセット管理機能（例：`presets/` 配下への保存・一覧読み込み）を `scripts/project_importer/logic.py` に実装する
- [x] GUI（`app.py` / `Main.qml`）に以下を追加する
  - 起動中の SoundCraft トラックから現在の音源ステートをプリセットとして保存する UI（プリセット名入力＋保存ボタン）
  - 「使用音源」ドロップダウンに保存済みプリセットを表示し、反映時に音色込みで自動適用する機能
- [x] `./scripts/lint.sh --check` の通過および `Ivory VST` で実際に音色がロード・発音されることの実機確認を行う
- [x] フェーズ 4.6 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 5（レベルアップ）：FLAC テンポ解析とテンポトラック反映
- [x] 音声テンポ解析ライブラリの選定と `pyproject.toml` への追加（例：`librosa`, `soundfile`, `numpy` 等の最新安定版を確認して追加）
- [x] テンポ検出アルゴリズムの検討・PoC 検証（`work/HS18_06.flac` 等を使用）
  - **チャタリング抑制策の検証**: 平滑化（メディアンフィルタ／移動平均）、変化閾値・最小継続拍数、定常区間の代表テンポ集約により、検出ブレによる頻繁なテンポ変更を防ぐ
  - **漸減・加減速区間の追従策の検証**: アウトロ等のテンポダウン（ritardando）を潰さずに検出できるよう、傾き・変化点検出と段階的テンポイベント生成を設計・検証する
- [x] SoundCraft のテンポトラックへ複数テンポイベントを書き込むコマンド仕様の確認と実装
- [x] ユーザーによる拍位置の手動調整インターフェースを設計・実装する
  - 波形／タイムライン上に検出された拍位置マーカーを可視化する QML コンポーネントの作成
  - 拍位置の追加・削除・移動（微調整）および調整結果からの BPM 再計算ロジックの実装
  - クリック音（メトロノーム）付きの試聴・プレビュー機能（楽曲とクリック音の個別音量調節・ミュート機能を含む）の設計と実装
- [x] GUI（`Main.qml` / `app.py`）に「FLAC からテンポ解析」機能・拍位置調整ビュー・反映 UI を統合する
- [x] リンタ・自動整形の実行および実データ（`work/HS18_06.flac`）での動作確認を行う
- [x] フェーズ 5 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 5.5（GUI / アルゴリズム改善）：Cubase 風ルーラー操作とクリック同期精度向上
- [x] `BeatTimelineView.qml`（および `TempoAnalysisView.qml`）の操作領域を分離する
  - 波形上部に専用ルーラー領域を追加し、上下ドラッグでのズームイン／アウトとクリックでのシークを実装する
  - 波形領域を拍位置調整専用（移動・追加・削除のみ）に変更し、カーソル変化・掴み判定のヒットマージンを十分に広げる（例：±16px）
- [x] クリック音とテンポイベントの不自然な乖離・急変を防ぐ仕組みを `tempo_analyzer.py` に実装する
  - 確定テンポイベント列に基づく定常区間の拍位置グリッド再構築（クリック音とテンポトラックの同期）
  - 単発の異常拍間隔（倍テンポ／半テンポ等の外れ値）の抑制・補間ロジック
- [x] `./scripts/lint.sh --check` の通過および実データ（`work/HS18_06.flac`）での試聴・操作確認を行う
- [x] フェーズ 5.5 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 5.6（仕様変更）：テンポトラック・拍子トラック・1 拍目ベース編集の実装
- [x] データモデル・テンポ計算ロジックを `tempo_analyzer.py` / `tempo_bridge.py` に実装する
  - 拍子トラックモデル（デフォルト `4/4`）と 1 拍目（小節頭）インデックス管理
  - テンポマーカー（先頭固定・削除不可の初期四角＋ 1 拍目スナップ追加・削除・左右ドラッグによる前後テンポ連動計算）
  - 区間ビート平均テンポ自動検出（外れ値除外・整数丸め）と小数点対応の手動テンポ編集
  - 次の四角を目標テンポとする加減速（漸減／漸増）遷移オプションと SoundCraft テンポトラック反映（`event.tempo_constant` / `event.tempo` / `event.tempo_linear` 等の仕様確認含む）
- [x] QML タイムライン（`BeatTimelineView.qml` / `TempoAnalysisView.qml`）を刷新する
  - 上から「ルーラー」「拍子トラック（4/4）」「テンポトラック（左端に常時 `+`/`-` ボタン、四角マーカー配置・選択・左右ドラッグ）」「波形＆目安拍線（1 拍目のみドラッグ可）」の 4 段構成を実装する
  - 選択中の四角マーカーに対するテンポ検出・編集・加減速オプション UI を、試聴しながら調整しやすい位置に配置する
- [x] `./scripts/lint.sh --check` の通過および実データ（`work/HS18_06.flac`）での試聴・ドラッグ連動・SoundCraft 反映確認を行う
- [x] フェーズ 5.6 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 6（レベルアップ）：単一トラック MIDI の左右手分離（5 本指考慮）
- [x] 1 トラックに統合された MIDI ノートを、人間の 5 本指で演奏可能な音域幅・同時発音数を考慮して右手・左手へ分離するアルゴリズムを設計・実装する
- [x] 分離前後のトラック数・ノート割り当てをプレビュー／微調整できる GUI を検討・追加し、SoundCraft へ 2 トラックとしてインポートできるようにする
- [x] フェーズ 6 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

---

## フェーズ 7（レベルアップ）：トラック同期タブ（1 拍ごとの類似度計測・2 倍スケーリング・欠落検出）
- [x] SoundCraft の MIDI ノートスケーリング（`midi.notes` / `midi.note_edit` 等）および `file.bounce_stems` / `edit.separate` / `edit.move_clips` / `batch` の実機コマンド仕様を確認する
- [x] `scripts/project_importer/`（または共通同期モジュール）に同期解析・編集ロジックを実装する
  - 基準トラック／複数調整対象トラックの取得とミックス書き出し（`file.bounce_mix` / `file.bounce_stems`）
  - 選択された調整対象トラック群の全ノートを 2 倍（または 0.5 倍）にスケーリングするオプション処理
  - 1 拍ごとの音声類似度計測・ズレ量算出・欠落区間検出と Dry-Run 計画生成
  - ユーザー承認後の `edit.separate` / `edit.move_clips` による全対象トラックへの一括同期反映処理
- [x] 新規タブ用の QML（例：`TrackSyncView.qml`）およびブリッジ（例：`sync_bridge.py`）を実装し、`Main.qml` へ統合する
  - 基準トラックのコンボボックス選択・複数調整対象トラックのチェックボックス選択＋一覧更新ボタン
  - ノート 2 倍スケーリングオプション、解析実行ボタン、Dry-Run レポート表示、同期反映ボタン
- [x] `./scripts/lint.sh --check` の通過および実データ（`work/HS18_06.flac` と MIDI トラック）での動作確認を行う
- [x] フェーズ 7 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）
