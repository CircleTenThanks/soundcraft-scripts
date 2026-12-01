# soundcraft-scripts

SoundCraft（`../soundcraft/`）を Antigravity や外部スクリプトから操作・自動化するためのドキュメント、ルール、スキル、および作業用リポジトリです。

## 前提（なぜ別リポジトリにしているか）

- `../soundcraft/` は SoundCraft（Rust 製 DAW）本体のソースコードです。
- 本リポジトリは **DAW 本体のコードには手を加えず**、以下を組み合わせて作業するための場所です：
  1. SoundCraft の Control Protocol / MCP / `soundcraft-cli` によるプロジェクト操作
  2. Python 等の外部スクリプトによる音声解析（類似度計測・欠落検出など）

> [!IMPORTANT]
> ArtCraft Launcher 等でインストールされた `/Applications/SoundCraft.app` には `soundcraft-cli` が同梱されておらず、制御用ポート（`--control`）も開いていません。Antigravity から GUI で開いているプロジェクトを操作するには、`../soundcraft/` からビルドしたバイナリを `--control` 付きで起動して接続します。詳細は [docs/setup-connection.md](docs/setup-connection.md) を参照してください。

## ディレクトリ構成

- `AGENTS.md`: Antigravity に対する常時適用ルール
- `.agents/rules/`: 自動化・コマンド実行・GUI スクリプト開発時の詳細ルール
- `.agents/skills/`: タスク別スキル（1拍ごとの同期、小節単位の編集、GUI スクリプト作成など）
- `docs/`: 日本語ドキュメント
  - [docs/setup-connection.md](docs/setup-connection.md): ビルド・接続手順
  - [docs/commands-reference.md](docs/commands-reference.md): 主要コマンド日本語リファレンス
  - [docs/requirements-project-setup-gui.md](docs/requirements-project-setup-gui.md): GUI 基盤・素材インポート GUI 要件定義
  - [docs/tasks.md](docs/tasks.md): 実装タスクリスト
- `prompts/`: Antigravity への実践プロンプト例（[prompts/examples.md](prompts/examples.md)）
- `scripts/`: 音声解析・同期計算・GUI ツール用の Python / QML スクリプト置き場
  - プロジェクト素材インポーター起動: `uv run python -m scripts.project_importer.app`
  - 静的チェック・自動整形: `./scripts/lint.sh`（チェックのみ: `./scripts/lint.sh --check`）
- `presets/`: 外部音源プリセット JSON の保存先
- `work/`: 一時書き出し WAV・解析結果・インポート素材用（`.gitignore` 対象）
