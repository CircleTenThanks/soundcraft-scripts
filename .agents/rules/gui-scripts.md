---
activation: always_on
---
# GUI スクリプト開発・コード品質ルール

Antigravity が `scripts/` 配下にユーザーが操作できる GUI ツールや共通スクリプトを作成・更新する際は、以下のルールを必ず遵守してください。

## 1. 技術スタックと依存管理
- GUI フレームワークには **Python + PySide6（Qt Quick / QML）** を採用する。
- パッケージ・仮想環境管理には `uv` とリポジトリルートの `pyproject.toml` を使用し、スクリプトの実行は `uv run ...` で再現可能にする。
- 依存パッケージを追加・更新する際は、PyPI や `uv` 等で**最新安定版**であることを確認した上でバージョンを指定する（アルファ・ベータ等のプレリリースは原則採用しない）。

## 2. 単一統合 GUI 構成・重複実装禁止・アイコン統一ルール
- **単一統合アプリケーション方針**: 機能追加のたびに別々の GUI ツールを増やすのではなく、1 つの統合 GUI（`scripts/project_importer/`）に**カテゴリ別・検索可能なナビゲーションメニュー（タグ検索対応・未実装の計画機能含む）**を備え、その配下へ画面別モジュール（`*View.qml` と `*_bridge.py`）として機能を追加・分離する。タブ（`TabBar`）の乱立は禁止する。
- **UI とロジックの分離**: UI レイアウトは `.qml` に記述し、ビジネスロジックや `soundcraft-cli` 呼び出しは Python 側（`*_bridge.py` / 機能モジュール）へ分離し、`QObject` の `@Property` / `@Slot` / `Signal` で明示バインドする。
  - 例：`scripts/project_importer/app.py` と `scripts/project_importer/Main.qml`、機能画面 `scripts/project_importer/*View.qml` と `scripts/project_importer/*_bridge.py`
  - 共通部品・共通ロジックは `scripts/common/`（例：`soundcraft_client.py`, `qml_host.py`, `session_logger.py`, `midi_utils.py`, `components/`, `icons/`）に集約し、重複実装を避ける。
- **共通化徹底・重複実装禁止（再発防止）**:
  - SoundCraft CLI 連携・セッションテンポ解析・MIDI 時間伸縮／クリップ長整合付き反映（SMF 変換経由等）・テンポ/マーカー/キー上書き前削除・タイムライン再生・共通コンポーネントは必ず `scripts/common/` へ集約する。
  - 各機能ファイルで同種処理を再実装してはならない。不具合修正や仕様変更を行う際は、リポジトリ内の同種実装を横断検索した上で共通モジュール側で一元解決すること。
- **UI アイコン統一（絵文字廃止）**:
  - 再生記号（`▶`, `⏸`, `⏹`, `⏮` 等）や折りたたみ記号（`▼`, `▶`）、絵文字など OS・フォント依存の文字表現を UI ボタン・ラベルに使用しない。
  - `scripts/common/icons/` に統一デザインパッケージ（Material Symbols / Lucide 等の SVG アイコン群）を配置し、QML 側の `icon.source` または共通アイコンコンポーネントで色・サイズを統一描画する。
- **検索ワードログとタグ改善**:
  - メニュー検索バーへ入力された検索クエリ・ヒット件数・遷移先を `SessionLogger`（`*_ops.jsonl`）に記録し、定期保守時に検索タグの改善・拡張へ活用する。

## 3. リンタ・フォーマッタによる自動整形（AI に頼らない品質管理）
- Python・QML のコード整形や構文チェックを AI の手動修正に頼らない。
- ファイルを新規作成・編集した後は、必ず以下のツールを実行して自動整形と静的チェックを通すこと：
  - Python 整形・リント：`uv run ruff format .` および `uv run ruff check --fix .`
  - QML 整形：`uv run pyside6-qmlformat -i <qml_file>`
  - QML 静的解析：`uv run pyside6-qmllint <qml_file>`
- これらの設定（`ruff` のルール等）は `pyproject.toml` に集約し、必要に応じてタスクランナーやスクリプトから一括実行できるようにする。

## 4. 目視確認コマンドの提示
- GUI を実装・更新し、ユーザーが目視確認できる状態になったら、必ずその画面を起動するためのコマンド（例：`uv run python -m scripts.<tool_name>.app`）をチャットに提示すること。
