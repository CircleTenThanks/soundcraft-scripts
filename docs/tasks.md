# 実装タスクリスト

[docs/requirements-project-setup-gui.md](requirements-project-setup-gui.md) に基づく実装タスク一覧です。
実装時は `.agents/rules/gui-scripts.md` および `.agents/skills/soundcraft-gui-script/SKILL.md` に従って作業してください。

---

## フェーズ 1：プロジェクト基盤・リンタ/フォーマッタ・CI/Dependabot 環境構築
- [ ] `pyproject.toml` を作成し、`uv` で最新安定版を確認した上で以下を管理対象に追加する
  - 依存パッケージ：`PySide6`（最新安定版）
  - 開発依存パッケージ：`ruff`（最新安定版）
  - `[tool.ruff]` 設定（line-length、lint ルール、format 設定）
- [ ] `uv sync` を実行し、`uv.lock` を生成して `.venv` が構築できること・`pyside6-qmlformat` / `pyside6-qmllint` / `ruff` が実行できることを確認する
- [ ] Python / QML を一括で自動整形・リントするコマンド（例：`scripts/lint.sh`）を作成する
- [ ] `.github/dependabot.yml` を作成する（`uv` および `github-actions` の定期更新）
- [ ] `.github/workflows/ci.yml` を作成する（ジョブ名 `lint-and-check` でフォーマット・リントを実行）
- [ ] `.github/workflows/dependabot-auto-merge.yml` を作成する（Dependabot PR の自動マージ設定）
- [ ] `.gitignore` を確認し、`.venv/` や `__pycache__/` 等が除外されていることを確認（必要なら追記）する
- [ ] フェーズ 1 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）
- [ ] （手動作業）GitHub リポジトリ設定で「Allow auto-merge」を有効化し、[`.github/rulesets/main-branch-protection.json`](../.github/rulesets/main-branch-protection.json) をインポートする

## フェーズ 2：共通 GUI 基盤（`scripts/common/`）の実装
- [ ] `scripts/common/soundcraft_client.py` を実装する
  - `soundcraft-cli app --port <port>` を呼び出すラッパークラス
  - `session_inspect()`, `execute(command, params)` 等のメソッドと例外処理
- [ ] `scripts/common/qml_host.py` を実装する
  - `QGuiApplication` / `QQmlApplicationEngine` 起動、コンテキストオブジェクト登録、`Main.qml` ロード共通処理
- [ ] `scripts/common/components/` 配下に汎用 QML コンポーネントを作成する
  - `FilePickerRow.qml`（ラベル + パス入力欄 + 参照ボタン + `FileDialog`）
  - `LogPanel.qml`（実行ログのスクロール表示）
- [ ] フェーズ 2 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

## フェーズ 3：SoundCraft コマンド仕様の実機確認と素材インポート GUI 実装
- [ ] 起動中の SoundCraft（ポート `7801`）に対して以下を実機確認する
  - `file.import_audio` による `.flac` インポート挙動
  - `file.import_midi` または `track.new`（`kind: "instrument"`）+ MIDI インポートの挙動
  - `mix.pan` のパラメータ形式（左右最大値の表現）
- [ ] `scripts/project_importer/logic.py` を実装する
  - FLAC をオーディオトラックへ追加、2 つの MIDI をそれぞれ別々のインストゥルメンタルトラックへ追加し、パンを左右に設定する処理
- [ ] `scripts/project_importer/app.py`（`QObject` ブリッジとエントリーポイント）および `scripts/project_importer/Main.qml` を実装する
  - ポート指定、FLAC / 左 MIDI / 右 MIDI のパス指定、反映ボタン、ログ表示
- [ ] フェーズ 3 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）

## フェーズ 4：検証・自動整形・ドキュメント仕上げ
- [ ] 一括整形・リントを実行し、警告・エラーがゼロであることを確認する
  - `uv run ruff format scripts/`
  - `uv run ruff check --fix scripts/`
  - `uv run pyside6-qmlformat -i ...`
  - `uv run pyside6-qmllint ...`
- [ ] GUI アプリを起動し、`work/HS18_06.flac`、`work/HS18_06_sketch.mid`、`work/HS18_06_arrange.mid` を指定して「反映」を実行する
- [ ] SoundCraft 側で `session.inspect`（および必要に応じて UI 目視）を行い、音声トラック 1 つ＋左右パンされたインストゥルメンタルトラック 2 つが正しく作成されていることを確認する
- [ ] フェーズ 4 のコミットメッセージ案をユーザーに提示する（`AGENTS.md` のコミット規約に従う）
