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
2. **スケッチ用 MIDI ファイル（単純な構成）**
   - **インストゥルメンタルトラック（Instrument）** として追加する（MIDI 内に含まれる各トラックがそれぞれ独立したインストゥルメンタルトラックとして取り込まれる。例：左右 2 トラックなら 2 トラック追加）。
3. **アレンジ用 MIDI ファイル（ある程度アレンジされた構成）**
   - **インストゥルメンタルトラック（Instrument）** として追加する（MIDI 内に含まれる各トラックがそれぞれ独立したインストゥルメンタルトラックとして取り込まれる。例：スケッチ・アレンジ各 2 トラックなら合計 4 トラック追加）。
4. **テンポ・トラック情報の読み取りと反映**
   - 選択された各 MIDI ファイルからテンポ情報（例：`mido` 等で `set_tempo` メタイベントを解析）およびノートを含むトラック情報（トラック名・ノート数）を読み取り、GUI 上に表示する。
   - ユーザーが SoundCraft に反映するテンポ（BPM）を GUI 上で決定・入力できる（どちらの MIDI のテンポを採用するか選択、または手入力で上書き可能）。
   - **初期状態**: 最初に選択された MIDI ファイルのテンポ情報を初期値として反映用テンポ欄にセットする。
   - 反映ボタン押下時、決定されたテンポを SoundCraft のテンポトラックに反映する。
5. **音源（インストゥルメント）の選択と自動設定（拡張要件）**
   - SoundCraft のコマンド（`engine.plugins`, `engine.vst3_plugins`, `engine.clap_plugins` 等）から利用可能なインストゥルメント音源（内蔵音源および `Ivory VST` 等の外部 VST3/CLAP/AU プラグイン）一覧を取得し、GUI 上で選択できるようにする。
   - 反映時、`mix.instrument` コマンドを用いて各インストゥルメンタルトラックへ選択した音源を自動割り当てする。
   - **外部音源の音色（プリセット／プラグインステート）の自動適用方針**:
     - `Ivory VST` 等の外部音源は、プラグインを挿しただけの初期状態では音色が未選択のため発音しない。
     - 初回のみ SoundCraft のプラグイン画面で音色を設定したトラックから **音源プリセット／プラグインステート**（`track.save_preset` または `mix.insert_state` による Base64 ステート）を保存できるようにする（例：`presets/` 配下に保存）。
       - ※ SoundCraft 上で外部プラグインの GUI を開くには、`Cmd + =`（`Window > Mix`）で Mix 画面を開き、トラック上部のプラグインスロットボタンをクリックして「**Open Plugin Editor**」を選択する。スロットが表示されていない場合は、メニューの **`View > Mix Window Views`（または `View > Edit Window Views`）で `Instruments` を有効**にすること。
     - 次回以降のインポート時は、GUI の音源選択から保存済みプリセットを選べるようにし、反映時に `track.load_preset`（または `mix.instrument` ＋ `mix.insert_state`）を自動適用して即座に発音できる状態にする。
6. **反映時トラック名の編集（拡張要件）**
   - 検出した各トラック（および必要に応じてオーディオトラック）について、SoundCraft に反映する際のトラック名を GUI 上で編集できるようにする（初期値は元の MIDI トラック名等を設定）。
   - 反映時、`track.rename` コマンドを用いて編集後のトラック名を SoundCraft へ適用する。

> [!NOTE]
> **実装時の確認事項（SoundCraft コマンド仕様）**
> - `file.import_midi` が作成するトラックの種別（`midi` か `instrument` か）を実装前に検証し、`instrument` トラックにならない場合は `track.new`（`kind: "instrument"`）で作成したトラックへ MIDI クリップを配置・インポートする手順を採用する。
> - SoundCraft でテンポを設定・変更するコマンド（`engine.commands` で `tempo` 関連コマンドを調査）を確認する。
> - `mix.instrument` による外部プラグイン（`vst3:...` 等）の割り当て、および `track.rename` の挙動を実機確認する。

### 3.2 UI 要件（QML）
- **接続設定**: SoundCraft Control Port 入力（デフォルト：`7801`）＋ 音源一覧取得／更新ボタン
- **ファイルパス指定**:
  - FLAC ファイルパス（テキスト入力 + ファイル選択ダイアログ `*.flac` / 音声ファイル）
  - スケッチ MIDI ファイルパス（テキスト入力 + ファイル選択ダイアログ `*.mid *.midi`）＋ **検出テンポ・検出トラック表示**
  - アレンジ MIDI ファイルパス（テキスト入力 + ファイル選択ダイアログ `*.mid *.midi`）＋ **検出テンポ・検出トラック表示**
- **トラック名・音源設定（拡張）**:
  - 検出された各トラックの反映後トラック名を入力・編集できる一覧 UI
  - 割り当てるインストゥルメント音源を選択できるドロップダウン（例：`Ivory VST`、`Subtractive Synth` 等）
- **テンポ設定**:
  - 反映用テンポ（BPM）の入力欄と、スケッチ MIDI / アレンジ MIDI のテンポをワンクリックで採用する選択 UI（初期値は最初に選択した MIDI のテンポ）
- **アクション**:
  - 「SoundCraft に反映」ボタン（入力バリデーション後、バックグラウンドでコマンドを実行）
- **フィードバック**:
  - 実行中インジケータ（ボタン二重押し防止）
  - 実行ログ・エラーメッセージ表示パネル

### 3.3 初回検証対象（`work/` 配下の実データ）
実装完了後、以下の実ファイルを用いて動作確認を行う：
- FLAC: `work/HS18_06.flac`
- スケッチ MIDI: `work/HS18_06_sketch.mid`
- アレンジ MIDI: `work/HS18_06_arrange.mid`

### 3.4 運用手順（Ivory VST 使用時の音色設定フロー）
`../soundcraft/`（`0.21.0`）の VST3 `load_state` 仕様上、外部スクリプトからのプリセット復元時に Ivory 3 の `Piano Model` 選択が外れて `Edited` 状態になる場合があるため、以下の手順でインポートと音色設定を行う：

1. GUI（`uv run python -m scripts.project_importer.app`）を起動し、FLAC・スケッチ MIDI・アレンジ MIDI・トラック名・テンポを設定する。
2. 「使用音源」から `[VST3] Ivory VST (Synthogy, LLC)`（または `[Preset] ...`）を選択し、「SoundCraft に反映」を実行する。
3. SoundCraft で **`Cmd + =`**（`Window > Mix`）を押して Mix 画面を開く。
   - ※ スロットが表示されない場合は、メニュー **`View > Mix Window Views`**（または **`View > Edit Window Views`**）で **`Instruments`** を有効にする。
4. 各インストゥルメンタルトラック上部の **`Ivory VST`** スロットをクリックし、**「Open Plugin Editor」** を選択する。
5. 開いた Ivory 3 の画面で `Piano Model`（例：`i3 American Concert D`）や `Designs` のプリセットを選び直す（`Edited` になっている場合はリバート／再選択する）。
6. 設定完了後、SoundCraft 上で **`Cmd + S`**（`File > Save`）によりプロジェクトを保存する。

---

## 4. レベルアップ要件：FLAC テンポ解析とテンポトラック反映

基本機能の安定稼働後、FLAC 音声ファイルからテンポ（BPM）およびテンポ変化を解析し、SoundCraft のテンポトラックへ自動反映する機能を追加する。

### 4.1 解析・反映における重点課題と検討方針
1. **検出ブレによる頻繁なテンポ変更の抑制（チャタリング防止）**
   - ビートトラッキングの微小な誤差で 1 拍・1 小節ごとにテンポが小刻みに上下しないよう、以下の抑制策を検討・実装する：
     - 局所ビート間隔の平滑化（メディアンフィルタ／移動平均等）
     - 変化閾値・ヒステリシス（一定 BPM 以上かつ一定小節/拍数以上継続した場合のみテンポ変更とみなす）
     - 定常区間の代表テンポへの集約（クラスタリング・最頻値丸め）
2. **意図的なテンポ変化（例：アウトロのテンポダウン / リタルダンド）の正確な検出**
   - 過度な平滑化や固定テンポ丸めでアウトロ等の漸減（ritardando）が潰れないよう、以下を検討・実装する：
     - 連続的なビート間隔の単調増加／減少トレンド（傾き）の検出
     - 変化点検出（changepoint detection）や動的計画法を用いた「定常区間」と「加減速区間」の切り分け
     - 加減速区間における適切な分解能（小節／拍単位）でのテンポイベント生成と GUI 上でのプレビュー／調整機能
3. **ユーザーによる拍位置の手動調整インターフェース（Human-in-the-loop）**
   - 完全自動検出の誤りや微妙なニュアンスを人間が補正できるよう、QML 上に拍位置調整 UI を設ける：
     - 波形（またはタイムライン）上に自動検出された拍位置（ビートマーカー）を重ねて可視化
     - 拍位置のドラッグ移動・微調整・追加・削除、および区間ごとの手動テンポ固定／補間操作
     - 調整された拍位置からの BPM 再計算・リアルタイムプレビュー（必要に応じてクリック音付き試聴）を経て、確定後に SoundCraft のテンポトラックへ反映
     - クリック音付き試聴時は、楽曲（FLAC）に埋もれないよう**楽曲音量とクリック音量を個別に調節（スライダー／ミュート等）**できること

---

## 5. レベルアップ要件：単一トラック MIDI の左右手分離（5 本指・演奏可能性考慮）

左右の手が 1 つの MIDI トラックにまとまっている入力ファイルに対して、右手用・左手用の 2 トラックへ自動分離した上で SoundCraft へ取り込めるようにする。

- **分離アルゴリズムの考慮点**:
  - 単純な固定スプリットポイントだけでなく、**人間の片手（5 本指）で無理なく弾ける音域幅（例：1 オクターブ〜10 度程度）と同時発音数**を考慮した声部・手割り当て（動的計画法／コスト最小化など）を検討する。
  - ユーザーが必要に応じて GUI 上でスプリット境界や分離結果をプレビュー・微調整できるインターフェースを検討する。
