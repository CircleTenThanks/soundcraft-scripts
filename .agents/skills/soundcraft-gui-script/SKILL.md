---
name: soundcraft-gui-script
description: >-
  SoundCraft を操作するユーザー向け GUI スクリプト（Python + PySide6 / QML）を
  共通基盤の上で作成・整形・検証するための手順書。
---

# SoundCraft GUI スクリプト作成・運用手順

`prompts/examples.md` のような依頼に応じて、ユーザーが GUI 上でパスやパラメータを指定して SoundCraft に反映できるスクリプトを作成・実行する際の手順です。

## 1. ディレクトリ構成の標準

UI（QML）とロジック（Python）の対応関係がひと目でわかるよう、以下の構成に従います。

```text
scripts/
├── common/                     # 全 GUI ツールで再利用する共通基盤
│   ├── soundcraft_client.py    # soundcraft-cli 呼び出し・JSON パース・エラー処理
│   ├── qml_host.py             # PySide6 QGuiApplication / QQmlApplicationEngine 起動ヘルパー
│   └── components/             # 共通 QML コンポーネント（ファイル選択行、ログパネル等）
└── <tool_name>/                # 個別ツール（例: project_importer）
    ├── app.py                  # エントリーポイント & QObject ブリッジ（@Property / @Slot）
    ├── logic.py                # SoundCraft 操作ロジック（app.py が肥大化する場合に分離）
    └── Main.qml                # app.py と対になる画面定義
```

## 2. 実装の基本パターン

### 2.1 Python 側（ロジック & SoundCraft 連携）
1. `scripts/common/soundcraft_client.py` を利用し、`soundcraft-cli app --port <port> ...` を呼び出す（直接 `subprocess` を各ツールに散在させない）。
2. 反映処理を実行する前に、可能な限り `session.inspect` で現在のセッション状態を確認する。
3. QML へ公開する状態・操作は `QObject` サブクラス（`Bridge` 等）にまとめ、`@Property`（notify シグナル付き）、`@Slot`、およびログ・進捗通知用 `Signal` を定義する。
4. 重い処理や CLI 連続実行で UI スレッドが固まらないよう、必要に応じてバックグラウンドスレッド（`QThread` / `concurrent.futures`）で実行し、結果のみシグナルで QML に返す。

### 2.2 QML 側（UI レイアウト）
1. 1 つの画面に対して 1 つの対応する `.qml` ファイル（`Main.qml`）を同じディレクトリに配置する。
2. ファイルパス選択やログ表示など汎用的な部品は `scripts/common/components/` の共通コンポーネントを利用する。
3. ボタン押下時は Python 側の `@Slot` を呼び出すだけにとどめ、ビジネスロジックを QML の JavaScript 内に書かない。
4. **初期ウィンドウサイズでの横はみ出し防止（必須）**: 初期ウィンドウ幅（`1120px` / サイドバー除外後 `約 850px`）や最小幅（`820px`）で要素が右へ隠れないよう、項目が多い横列には `Flow` を用い、`StackLayout` 配下のビュー、`Flow`、`wrapMode` 付き `Label`、枠付き案内 `Rectangle`、`PlaybackTransportBar` には `Layout.fillWidth: true` と併せて `Layout.preferredWidth: 0`・`Layout.minimumWidth: 0` を設定し、`implicitWidth` 膨張による右切れを防ぐ。変更後は `QT_QPA_PLATFORM=offscreen` で `Main.qml` を起動して全ページの描画幅・右端座標を検証する。

## 3. 自動整形と静的チェック（必須）

コード編集後は、AI による目視調整ではなく、必ず以下のコマンドを実行してフォーマットとリントを通します。

```sh
# Python の自動フォーマットとリント修正
uv run ruff format scripts/
uv run ruff check --fix scripts/

# QML の自動フォーマットと静的解析
uv run pyside6-qmlformat -i scripts/**/*.qml
uv run pyside6-qmllint scripts/**/*.qml
```

> [!NOTE]
> `pyproject.toml` にツール設定やスクリプト定義がある場合は、リポジトリ標準のチェックコマンド（例：`scripts/lint.sh` や `uv run ...`）を優先して実行してください。

## 4. 動作確認手順

1. SoundCraft が `--control <port>` 付きで起動していることを確認する（`uv run` 実行前に `soundcraft-cli app --port 7801 session.inspect '{"detail":"summary"}'` 等で疎通確認）。
2. GUI アプリを起動する（例：`uv run python -m scripts.<tool_name>.app`）。
3. 画面上でパラメータ入力・ボタン押下を行い、SoundCraft 側のタイムラインや `session.inspect` の結果が期待通りに変化していることを確認する。
4. ユーザーが目視確認できる状態になったら、起動コマンド（`uv run python -m scripts.<tool_name>.app` 等）をチャットに提示する。
