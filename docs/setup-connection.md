# SoundCraft と Antigravity の接続セットアップガイド

## 1. ArtCraft Launcher 版で繋がらない理由

ArtCraft Launcher 等から通常起動した `/Applications/SoundCraft.app` では、以下の理由により Antigravity から起動中のプロジェクトを直接操作できません。

1. `SoundCraft.app/Contents/MacOS/` 内に `soundcraft-cli` が同梱されていない。
2. 通常起動の GUI アプリは制御用 TCP ポート（`--control`）を開いていない。

そのため、Antigravity から GUI で開いているプロジェクトを操作するには、**`../soundcraft/` リポジトリからビルドしたバイナリを `--control` 付きで起動**します。

---

## 2. ビルドと起動手順

`~/Git/CircleTenThanks/soundcraft` ディレクトリで以下を実行します。

```sh
# 1. リリースビルド（初回のみ時間がかかります）
cargo build --release -p soundcraft -p soundcraft-cli

# 2. GUI アプリを固定の制御ポート（例: 7801）付きで起動
./target/release/soundcraft --control 7801
```

> [!TIP]
> `--control 0` を指定すると空きポートが自動選択され、コンソールに `SOUNDCRAFT_CONTROL_PORT=<ポート番号>` が出力されます。固定ポート（例：`7801`）にしておくと MCP 設定を書き換えずに済むため便利です。

---

## 3. Antigravity（MCP）または CLI からの接続

### 方法 A：MCP サーバーとして登録する
Antigravity の MCP 設定に、`soundcraft-cli mcp --connect 7801` を登録します（パスは実際のビルド先に合わせてください）。

```json
{
  "mcpServers": {
    "soundcraft-live": {
      "command": "/Users/makio/Git/CircleTenThanks/soundcraft/target/release/soundcraft-cli",
      "args": ["mcp", "--connect", "7801"]
    }
  }
}
```

### 方法 B：CLI（`soundcraft-cli app`）から直接叩く
MCP を登録しなくても、Antigravity のコマンド実行機能から直接 `soundcraft-cli app --port 7801 ...` を呼び出すことも可能です。

```sh
# セッション状態の確認
/Users/makio/Git/CircleTenThanks/soundcraft/target/release/soundcraft-cli app --port 7801 session.inspect '{"detail":"summary"}'

# コマンド実行例（トラック1の5小節目で分割）
/Users/makio/Git/CircleTenThanks/soundcraft/target/release/soundcraft-cli app --port 7801 engine.execute '{"command":"edit.separate","params":{"tracks":["Track 1"],"at":"bars_beats:5|1|000"}}'
```
