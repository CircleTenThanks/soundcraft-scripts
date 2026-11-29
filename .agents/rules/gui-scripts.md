---
activation: always_on
---
# GUI スクリプト開発・コード品質ルール

Antigravity が `scripts/` 配下にユーザーが操作できる GUI ツールや共通スクリプトを作成・更新する際は、以下のルールを必ず遵守してください。

## 1. 技術スタックと依存管理
- GUI フレームワークには **Python + PySide6（Qt Quick / QML）** を採用する。
- パッケージ・仮想環境管理には `uv` とリポジトリルートの `pyproject.toml` を使用し、スクリプトの実行は `uv run ...` で再現可能にする。
- 依存パッケージを追加・更新する際は、PyPI や `uv` 等で**最新安定版**であることを確認した上でバージョンを指定する（アルファ・ベータ等のプレリリースは原則採用しない）。

## 2. UI（QML）とソースコード（Python）の対応関係
- UI の見た目・レイアウトは `.qml` ファイルに記述し、ビジネスロジックや `soundcraft-cli` 呼び出しは `.py` ファイルに分離する。
- **位置関係が直感的にわかる配置**にするため、各 GUI ツールは機能単位のディレクトリ（例：`scripts/<tool_name>/`）にまとめ、対応する Python ファイルと QML ファイルを同じディレクトリまたは明確なペアで配置する。
  - 例：`scripts/project_importer/app.py` と `scripts/project_importer/Main.qml`
  - 共通部品・共通ロジックは `scripts/common/`（例：`soundcraft_client.py`, `qml_host.py`, `components/`）に集約し、重複実装を避ける。
- QML から Python への操作は、`QObject` サブクラスの `@Property` / `@Slot` / `Signal` を介して明示的にバインドする。

## 3. リンタ・フォーマッタによる自動整形（AI に頼らない品質管理）
- Python・QML のコード整形や構文チェックを AI の手動修正に頼らない。
- ファイルを新規作成・編集した後は、必ず以下のツールを実行して自動整形と静的チェックを通すこと：
  - Python 整形・リント：`uv run ruff format .` および `uv run ruff check --fix .`
  - QML 整形：`uv run pyside6-qmlformat -i <qml_file>`
  - QML 静的解析：`uv run pyside6-qmllint <qml_file>`
- これらの設定（`ruff` のルール等）は `pyproject.toml` に集約し、必要に応じてタスクランナーやスクリプトから一括実行できるようにする。

## 4. 目視確認コマンドの提示
- GUI を実装・更新し、ユーザーが目視確認できる状態になったら、必ずその画面を起動するためのコマンド（例：`uv run python -m scripts.<tool_name>.app`）をチャットに提示すること。
