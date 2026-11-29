# 要件定義：SoundCraft GUI スクリプト基盤 & 素材インポート GUI

## 1. 背景と目的

現在 `work/` 配下にあるような楽曲制作素材（例：`HS18_06.flac`、`HS18_06_sketch.mid`、`HS18_06_arrange.mid`）を、起動中の SoundCraft セッションへ定型構成で簡単に取り込めるようにする。
あわせて、今後も [prompts/examples.md](../prompts/examples.md) のようなプロンプトからユーザーが GUI 操作できるスクリプトを追加していけるよう、**QML + Python（PySide6）による共通 GUI 基盤**と**ツールによる自動整形・リント環境**を整備する。

---

## 2. 全体アーキテクチャ要件

### 2.1 技術スタック
- **言語 / ランタイム**: Python 3 + `uv`（`pyproject.toml` で依存関係・ツール設定を一元管理）
- **GUI フレームワーク**: PySide6（Qt Quick / **QML**）
- **SoundCraft 連携**: `/Users/makio/Git/CircleTenThanks/soundcraft/target/release/soundcraft-cli`（`--port <port>` 経由でのコマンド実行、環境変数等でパス上書き可能にする）

### 2.2 UI とソースコードの位置関係
- 1 つのツールにつき `scripts/<tool_name>/` ディレクトリを切り、画面定義（`Main.qml`）と Python 側ブリッジ（`app.py`）・ロジック（`logic.py`）を同じ場所に配置して対応関係を明確にする。
- 共通機能は `scripts/common/` に集約する：
  - `soundcraft_client.py`: `soundcraft-cli` ラッパー（`session.inspect`, `engine.execute`, エラーハンドリング）
  - `qml_host.py`: QML エンジン初期化・コンテキスト登録・起動ヘルパー
  - `components/`: 共通 QML コンポーネント（ファイル選択行 `FilePickerRow.qml`、ログ出力パネル `LogPanel.qml` 等）

### 2.3 自動整形・リンタ要件（AI に頼らないコード品質維持）
- 手動や AI の目視に頼らず、以下のツールを `pyproject.toml` に組み込み、コマンド一発で整形・検証できるようにする：
  - Python: `ruff`（`ruff format` / `ruff check --fix`）
  - QML: PySide6 同梱の `pyside6-qmlformat` / `pyside6-qmllint`
- 一括実行用スクリプト（例：`scripts/lint.sh` またはタスク定義）を用意する。

### 2.4 依存管理・CI・Dependabot 自動マージ要件
- 採用するライブラリ・GitHub Actions は、導入時点で**最新安定版**であることを確認してバージョンを指定する。
- **Dependabot（`.github/dependabot.yml`）**: `uv`（Python 依存）および `github-actions` の更新 PR を自動作成する。
- **CI ワークフロー（`.github/workflows/ci.yml`）**: PR / `main` への push 時に `ruff` および `pyside6-qmlformat` / `pyside6-qmllint` によるチェック（ジョブ名：`lint-and-check`）を実行する。
- **Dependabot 自動マージ（`.github/workflows/dependabot-auto-merge.yml`）**: `dependabot[bot]` が作成した PR について、CI が通過したら自動マージ（`gh pr merge --auto --squash`）を有効化する。
- **GitHub Repository Ruleset（`.github/rulesets/main-branch-protection.json`）**: `main` ブランチ保護および `lint-and-check` ステータスチェックを必須化しつつ、Dependabot の自動マージを妨げない構成（`required_approving_review_count: 0`）を GitHub へインポート可能な JSON として提供する。

---

## 3. 素材インポート GUI（`project_importer`）機能要件

### 3.1 対象素材と SoundCraft 上の目標構成
ユーザーが指定する 3 つのファイルを、現在開いている SoundCraft セッションに以下の構成で追加する：

1. **FLAC ファイル（音声素材）**
   - **音声トラック（Audio）** として追加する（`file.import_audio` 等を使用）。
   - 配置位置はプロジェクト先頭（または現在の開始位置 `0` / `bars_beats:1|1|000`）。
2. **MIDI ファイル 1（左トラック用）**
   - **インストゥルメンタルトラック（Instrument）** として追加する。
   - パン（`mix.pan`）を **左（L）** に設定する。
3. **MIDI ファイル 2（右トラック用）**
   - **インストゥルメンタルトラック（Instrument）** として追加する。
   - パン（`mix.pan`）を **右（R）** に設定する。

> [!NOTE]
> **実装時の確認事項（SoundCraft コマンド仕様）**
> - `file.import_midi` が作成するトラックの種別（`midi` か `instrument` か）を実装前に検証し、`instrument` トラックにならない場合は `track.new`（`kind: "instrument"`）で作成したトラックへ MIDI クリップを配置・インポートする手順を採用する。
> - `mix.pan` に渡す値のレンジ（例：`-1.0`〜`1.0` や `-100`〜`100`）を `engine.commands` / 実機テストで確認した上で定数・UI に反映する。

### 3.2 UI 要件（QML）
- **接続設定**: SoundCraft Control Port 入力（デフォルト：`7801`）
- **ファイルパス指定**:
  - FLAC ファイルパス（テキスト入力 + ファイル選択ダイアログ `*.flac` / 音声ファイル）
  - 左（L）MIDI ファイルパス（テキスト入力 + ファイル選択ダイアログ `*.mid *.midi`）
  - 右（R）MIDI ファイルパス（テキスト入力 + ファイル選択ダイアログ `*.mid *.midi`）
- **アクション**:
  - 「SoundCraft に反映」ボタン（入力バリデーション後、バックグラウンドでコマンドを実行）
- **フィードバック**:
  - 実行中インジケータ（ボタン二重押し防止）
  - 実行ログ・エラーメッセージ表示パネル

### 3.3 初回検証対象（`work/` 配下の実データ）
実装完了後、以下の実ファイルを用いて動作確認を行う：
- FLAC: `work/HS18_06.flac`
- MIDI（左・右いずれかとして指定）: `work/HS18_06_sketch.mid`, `work/HS18_06_arrange.mid`
