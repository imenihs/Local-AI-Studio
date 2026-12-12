# v0.7.3 更新事項

統合版の操作・開発モード・MCP・workflow・可視化・制限事項は [RELEASE_073.md](RELEASE_073.md) を優先する。以下は旧版の設計・操作履歴。

# Local AI Studio v0.7.1 — 開発ジョブ・自己改修・MCP

## 1. 設計方針

v0.6.2を基準とし、未完成だったv0.7とv0.7.1の要件を統合した試作版。推論API、IDEのTool Calling、DB、ファイル添付、長期記憶、クラウド明示許可を維持する。

- 外部監督AI（ChatGPT/Codexなど）は要件・設計・監査・難問を担当する。
- Qwenは計画、編集対象・修正範囲の選択、原因候補の整理を担当する。
- Gemmaは独立した受入テスト条件の作成と差分レビューを担当する。
- Mellumはコードの生成と正確な文字列置換を担当する。コード実行は担当しない。
- Python側が権限・回数・終了状態・推論予算・ロックを制御する。

`studio07/context.py` が容量決定を担当し、`studio07/inference.py` は通信だけを行う。`jobs.py` は状態管理、`delegation.py` は役割・編集形式、`verification.py` は非実行の構文検査、`test_runner.py` は明示許可済みの試験、`vram.py` は実測、`integration.py` はAPI/MCPの受付を担当する。既存のWebチャットのオーケストレーションとコンテキスト推定・圧縮処理の一部はapp.pyに残して互換性を維持した。全面リファクタリングではない。

## 2. 更新と起動（Windows）

1. `stop.bat`で停止。既存フォルダ全体をバックアップ。特に `chats.sqlite3`、`config.json`、`api-key.txt`、`.venv`、モデルフォルダを維持する。
2. 既存 `config.json` を `config.v062.backup.json` などにコピーしてからZIPを上書き展開する。
3. PowerShellで以下を実行すると独自モデル名・既存コンテキスト設定などを優先してマージできる。

```powershell
.\.venv\Scripts\python.exe merge_config.py ..\backup\legacy\config.v062.backup.json
```

4. `config.json` の `development.enabled` を `true` にする。新規機能の初期値は安全のため無効。必要時だけ `development.allow_source_read` を `true` にする（ソース一覧/行範囲のREST/MCP取得を許可）。
5. `tools\install-guard.bat` を一度実行する。独立復旧ツールが親フォルダの `localai-supervisor\release_guard.py` に保存される。既存コピーは上書きしない。
6. `start.bat`で通常起動する。指定済みのプロジェクトローカルOllama・venvの起動方式は変更していない。依存ライブラリの追加はない。

既存DBはテーブル追加のみ。新規テーブルは `dev_jobs`、`agent_steps`、`verification_results`、`vram_measurements`。開発ジョブは再起動時に中断扱いになり、自動で再開・再適用しない。

## 3. Web UI / CLIで使う

Web UIの「開発ジョブ」から要求・既存ファイル・新規ファイルを指定して登録できる。画面を閉じてもサーバー上でジョブが続く（サーバーの稼働が必要）。再度「開発ジョブ」を開くと履歴・状態・差分を確認できる。

CLIの例（PowerShell、プロジェクトフォルダ内）:

```powershell
.\.venv\Scripts\python.exe dev_cli.py submit "IDEの応答終了理由の処理を調査し、必要な修正案を作成" app.py --wait
.\.venv\Scripts\python.exe dev_cli.py submit "小さなヘルパー関数を独立モジュールへ分離" app.py --new-file studio07/helper.py --wait
.\.venv\Scripts\python.exe dev_cli.py status JOB_ID
.\.venv\Scripts\python.exe dev_cli.py cancel JOB_ID
```

`--wait`なしはジョブIDを返して終了。待機中のCtrl+CはキャンセルAPIを呼ぶ。APIキーは既存 `api-key.txt` または `LOCALAI_API_KEY`。外部サーバーからは `LOCALAI_URL` または `--url` を設定する。登録済みのワークスペースを `--workspace` で指定可能。`development.workspaces` が未指定なら `self` が自分自身のプロジェクトルートになる。別プロジェクトを登録する場合は、ローカル設定で必要なルートだけを指定する。

```json
{
  "development": {
    "enabled": true,
    "allow_source_read": false,
    "workspaces": {
      "self": "D:/ai/local-ai-studio",
      "firmware": "D:/development/firmware"
    },
    "max_delegations": 20,
    "max_revision_rounds": 2,
    "job_timeout_seconds": 1800,
    "allow_host_test_execution": false
  }
}
```

上記はconfig.jsonの該当部分の例。実際のパスに置換し、既存モデル設定は維持する。

1ジョブは既存＋新規を合計8ファイルまで。対象は相対POSIX形式（`studio07/jobs.py` など）で、既存200KB以下のテキストソース、新規ファイルも明示指定する。大きなファイルではQwenに連続した編集範囲を選ばせ、Mellumの出力は範囲内で一意に一致する置換だけを採用する。複数箇所の大改造は小さなタスクに分ける。ファイル削除・任意コマンド・無制限の自律操作は提供しない。既存回帰試験、設定、DB、APIキー、隠しフォルダ、外部へのリンクなどは編集対象から除外する。ソース本文に埋め込まれた秘密までは自動検出できない。

処理フロー：計画 → 独立テスト条件 → ファイル単位実装 → 構文検査（失敗時限定再試行） → 許可済み回帰試験（失敗時限定再修正） → 差分レビュー → `needs_review`。不完全な応答は既存のchecked()で検出。中間出力は正式版に反映しない。上限に達した場合は失敗状態・取得可能な差分・ログを返して監督AIや人間の判断を待つ。GPUロックは専門モデル呼出し単位で解放し、次モデルに引き継がない。Web/IDEの従来推論も同じロックを使う。

## 4. 自己改修とロールバック

稼働版を書き換えず、別の候補ソースを生成する。

```text
親フォルダ/
  ollama/                       # 既存モデル・実行環境
  localai-supervisor/           # 独立ガード。AI本体と別
    release_guard.py
  local-ai-studio/              # 稼働版
    app.py, studio07/, static/
    config.json, chats.sqlite3, api-key.txt
    .localai-work/
      JOB_ID/
        candidate/              # 改修対象（本体のソーススナップショット）
        manifest.json           # 変更対象と元ファイルのSHA-256
        changes.diff            # 全差分
        approved-result.json    # 承認した候補のSHA-256（承認後）
        backup/                 # 反映前のファイル（反映時）
        promotion.json          # 反映・復旧ジャーナル
```

候補版には本番DBやAPIキーをコピーせず、自己改修の検証用にはクラウド・開発実行を無効にした設定を別途生成する。候補を動かしても本番サーバーは別のソースを使い続ける。候補のコードが検証に失敗しても、その場で稼働版を壊さない。

**正式反映はローカルで一度だけ承認する。** ジョブ完了までは個別の編集・構文検査・許可済み試験ごとの承認を求めない。

PowerShell（プロジェクトフォルダ内、JOB_IDを置換）:

```powershell
# 候補の差分と検証内容を確認、APPROVE と入力してハッシュを確定
.\.venv\Scripts\python.exe ..\localai-supervisor\release_guard.py --base . approve JOB_ID

# 本番停止（stop.bat）後に反映
.\.venv\Scripts\python.exe ..\localai-supervisor\release_guard.py --base . promote JOB_ID
# その後 start.bat で起動
```

起動できない、または不具合があった場合は本番を停止し、別フォルダのガードで戻す。

```powershell
.\.venv\Scripts\python.exe ..\localai-supervisor\release_guard.py --base . rollback JOB_ID
```

反映時に元ファイル・候補ファイルのSHA-256を確認する。他の編集が入った場合は中止する。全対象をバックアップし、個別ファイルを置換する前にジャーナルを作る。新規ファイルもロールバック可能。ただしOSクラッシュへの完全なトランザクション保証、DBマイグレーションの巻き戻し、自動ヘルスチェックによる無停止切替は未実装。DBの更新を含む改修では別途DBのバックアップと移行計画が必要。ガードは本体から独立させるが、OSのアクセス権による完全な隔離ではない。

## 5. 自動検証の範囲と実行許可

| 検証 | v0.7.1 |
|---|---|
| Python構文 | ast.parseによる非実行検査 |
| JSON構文 | json.loadsによる非実行検査 |
| 受入テスト条件 | Gemmaで独立生成（設計案であり実行結果ではない） |
| 候補版Python回帰試験 | 明示的に有効化した場合のみ実行、失敗時は指定ファイル内で限定再修正 |
| C/C++/C#ビルド・実行 | VS Code側の既存環境で実行。サーバー側は未実施をunavailableと返す |
| 回路・PCB | Gemmaによるレビュー支援。SPICE/DRCの自動実行は未実装 |

初期状態では生成コードを実行しない。構文検査を通過しただけでは全体PASSにしない。回帰試験をローカルで無人実行させる場合、**候補コードは自宅PCのユーザー権限で実行される。作業フォルダの分離はセキュリティサンドボックスではない。** 悪意あるコード、外部由来の未確認コード、秘密情報のある環境では専用VMや隔離環境を使用する。実行許可をリモートAPIから変更することはできない。

信頼できる開発環境でのみ、次の2つを両方行う（どちらか一方では実行しない）。

1. `local-ai-studio/config.local.json` の `development.allow_host_test_execution` を `true` にする。
2. `local-ai-studio/start.local.bat`（git 管理外。start.bat が起動時に読み込む）に次の1行を書く。

```bat
set "LOCALAI_ENABLE_UNSANDBOXED_TESTS=1"
```

再起動後、`get_development_health`（`/api/v1/dev/health`）の `host_test_execution_enabled` が `true` になる。`host_test_execution_requires_opt_in` は「明示的な許可が必要な機能」という固定の表示で、常に `true`。

実行コマンドは `python -m unittest discover -v` 固定。自己改修の候補版で実行する。タイムアウト・取消時は子プロセスを停止する（Windowsの子孫停止はベストエフォート）。固定コマンドでもPythonテスト自体が任意コードを実行できるので、設定を安易にONにしないこと。通常の自動検証は構文検査のみ。C/C#のビルド・テストは既存のIDEに任せる。

## 6. REST API

既存APIとOpenAI互換APIは変更しない。追加APIはいずれもBearer認証を使用する。

| Method | Path | 内容 |
|---|---|---|
| POST | `/api/v1/delegate` | `{role,prompt}` 専門モデルへの直接委任（planning, code, design, review, test_design, general） |
| POST | `/api/v1/verify` | `{name,text}` 非実行の構文検査 |
| POST | `/api/v1/dev/jobs` | `{goal,files,new_files?,workspace?}` 開発ジョブ登録 |
| GET | `/api/v1/dev/jobs` | 最新30件の状態 |
| GET | `/api/v1/dev/jobs/{id}` | 状態、段階、レビュー、検証、差分概要 |
| DELETE | `/api/v1/dev/jobs/{id}` | キャンセル |
| GET | `/api/v1/dev/jobs/{id}/diff?offset=0&limit=12000` | 全差分をページ単位取得（文字オフセット） |
| GET | `/api/v1/dev/workspaces/{workspace}/files` | 許可したソース一覧（最大500件） |
| POST | `/api/v1/dev/read-source` | `{workspace,file,start,end}` 許可した行範囲取得（最大400行、24000文字） |
| GET | `/api/v1/vram` | GPU実測・Ollamaロード状態 |
| POST | `/api/v1/vram/benchmark` | `{model,num_ctx}` 短時間の実測プローブ |
| GET | `/api/v1/vram/history` | 最新30件の測定結果 |
| POST | `/mcp` | MCP互換JSON-RPC（旧世代のステートレスStreamable HTTP） |

## 7. MCP / 外部監督AI / Continue

`/mcp`は `initialize`、`ping`、`tools/list`、`tools/call` を実装した簡易アダプタ。ローカルMCPクライアント用に標準入出力ブリッジ `mcp_bridge.py` も同梱。REST APIのクライアントは直接呼んでもよい。正式なMCP SDK・OAuth・最新2026-07-28の完全準拠・各クライアント実接続は未検証。

VS Code/Codexなどのstdio MCPサーバーとして、実際の絶対パスでPythonとブリッジを指定する。クライアント設定書式は利用中のバージョンの説明を参照する。

```json
{
  "command": "D:/ai/local-ai-studio/.venv/Scripts/python.exe",
  "args": ["D:/ai/local-ai-studio/mcp_bridge.py"]
}
```

主要ツール:
- `delegate_code`, `delegate_design`, `delegate_review`, `delegate_planning`, `delegate_test_design`
- `submit_development_job`, `get_development_job`, `get_development_diff`, `cancel_development_job`
- `list_workspace_files`, `read_workspace_source`（ローカルで明示許可した場合のみ）
- `verify_code`, `get_vram_status`

推奨監督フロー：設計と受入条件を決定 → ジョブ登録 → 状態確認 → 必要な差分ページだけ取得 → 監査 → 次の指示または正式反映。ローカルの作業履歴をクラウドに自動送信する処理はない。クラウド利用時はAPI/MCPで取得した内容がクラウド側に渡るため、NDAや機密情報を確認すること。ジョブ結果の確認は接続したクライアント側の責務。サーバーは自動的にChatGPTの会話を再開したり、無断でOpenAIへ送信したりしない。

本番APIキーを外部AIに渡さず、環境変数 `LOCALAI_MCP_API_KEY` に別のランダムなキーを設定できる（そのキーは `/mcp` にだけ有効）。接続を許可する範囲はローカル設定で制限する。外部接続には認証されたプライベート経路または対応する安全なMCPトンネルを使用し、生のOllama/APIを公開しない。既存APIキーも同等のアクセスを持つので管理すること。

ChatGPT WebからのカスタムMCPの利用可否はアカウント・プラン・機能に依存する。公式ヘルプ: https://help.openai.com/ja-jp/articles/12584461-connecting-custom-mcp-servers-in-chatgpt 。自宅PCのlocalhostはクラウドから直接到達できない。フルMCP接続を利用できない場合は、Codex/Continueのstdio MCPか、別途課金のOpenAI APIを使う監督クライアントを利用する。本ZIPにはクラウド監督ループを自動的に常駐させる機能は含めていない。

Continueでコマンドの承認が毎回出る問題の原因は未特定。開発ジョブはContinueを通らず候補ソースの変更・検証をするため、同問題に依存しない。従来のContinueエージェントツールをすべて自動承認する改変は行わない。

## 8. VRAMの実測と推論条件

Web UI「GPU計測」またはREST APIで `nvidia-smi` のGPU全体使用量・空き容量とOllama `/api/ps` のロード済みモデルサイズ・GPU割当量・コンテキスト長を取得する。取得不能な項目はnullまたはエラー表示。GPU割当との差分はCPU割当の目安であって層数の実測ではない。

短時間プローブは、指定num_ctxでロードして96トークン以内の生成を試し、推論メトリクスとサンプリングしたピークVRAMを記録する。全コンテキストを実際に埋める長時間の負荷試験ではない。結果を見て実機で許容する上限を決めたら、既存 `max_context`・`model_context_limits` と `vram_management.verified_context_limits` を設定する。共通プランナーが最小の上限を使用する。

```json
"vram_management": {
  "gpu_index": 0,
  "verified_context_limits": {"qwen": 16384}
}
```

数値は設定例で、GTX1080に対して保証する値ではない。未測定なら空のままにする。Ollamaの自動オフロードを維持し、実測を根拠としないGPU層数変更や `api/pull` は行わない。測定結果から自動的に安定最大コンテキストを認定する機能・強制CPUオフロード制御は未実装。

## 9. 試験と残課題

`python -m unittest discover -v`：旧v0.6.2の19件＋v0.7.1の11件。模擬LLM/模擬GPUの試験であり、実GPU、Windowsのプロセス停止、Continue/Codex/ChatGPTのMCP実接続、ブラウザ操作は未検証。JavaScript構文検査とZIP検査は実施。実機のモデル応答・速度・コンテキスト・JSON形式への指示追従性は、まず小規模なジョブで評価すること。


## 10. 他プロジェクトの開発（外部ワークスペース）

Local AI Studioは自己改修専用ではない。`development.workspaces` に登録した
他プロジェクトも、同じ候補方式でコーディング・テスト・実行の対象になる。

```json
"development": {
  "workspaces": {"self": ".", "officekeep": "D:/development/officekeep"},
  "test_profiles": {
    "officekeep": {"default": {
      "commands": [["php", "-l", "src/Foo.php"], ["vendor/bin/phpunit"]],
      "timeout_seconds": 300
    }}
  }
}
```

- ジョブは `workspace` 名で対象を指定する。相対パスはアプリのフォルダ基準。
- 対象プロジェクトの `CLAUDE.md` / `AGENTS.md` / `Agents.md`（ルートと編集対象の
  親ディレクトリ）を読み、計画・実装・レビューのプロンプトへ注入する。
  SHA-256はmanifestと結果に記録される。見つからない場合はその旨を明示する。
  Local AI Studio専用の文書を対象プロジェクトへ生成しない。指示ファイルは
  安全原則（候補方式・承認なし正式反映禁止・任意コマンド禁止）を上書きできない。
- 編集対象はPHP・TypeScript・SQL・Makefile等、一般的なテキストソースに対応。
  秘密ファイル等の除外は従来どおり。
- テストは `development.test_profiles` にローカル設定した固定コマンド列
  （argv形式、シェル不可）だけを実行できる。ジョブは `test_profile` 名で
  選択するだけ（省略時は `default`）。実行には従来どおり
  `allow_host_test_execution` と `LOCALAI_ENABLE_UNSANDBOXED_TESTS=1` の
  二重の明示許可が必要。プロファイル未設定のワークスペースではテストは
  skippedとなり、その理由が結果に明示される。候補には対象プロジェクトの
  限定スナップショット（秘密ファイル・DB・.git・シンボリックリンク除外、
  5000ファイル/100MB上限）が使われる。
- MCPの `git_status` / `git_log` / `git_diff` / `git_commit` / `git_fetch` /
  `git_pull` は `workspace` 引数で登録済みワークスペースのリポジトリを指定
  できる。省略時は従来どおりLocal AI Studio自身のリポジトリ。
  `git_fetch` / `git_pull` は `development.allow_git_pull`（初期値false）の
  明示許可が必要で、remote・ブランチ・オプション引数は受け付けない。
  `git_pull` は fast-forward のみで、作業ツリーが完全にクリーンなときだけ
  実行される。
- 正式反映は従来どおり `release_guard` のローカル承認のみ。外部プロジェクトの
  候補反映ではLocal AI Studioの停止は不要（自己反映時のみ停止確認する）。

## 11. 監督AI向け決定的パッチ（MCP経由の正確な編集）

監督AIが正確な編集内容を指定し、ローカルモデルを介さず候補へそのまま
適用する経路。MCPツール `submit_supervisor_patch`、または
`submit_development_job` の `mode: "deterministic_patch"` で使う。
GitHubへのpushを介さず、実機の候補として編集・検証まで進められる。

有効化はローカル設定の明示許可制（初期値無効）。

```json
"development": {
  "allow_deterministic_patch": true,
  "supervisor_patch_max_files": 32
}
```

- 引数: `goal`、`files`、`patches` が必須。`patches` はファイルごとに
  既存ファイルは `{"edits": [{"old": "...", "new": "..."}]}`（`old` は
  適用先内容に完全一致で1回だけ現れること）、新規ファイルは
  `new_files` に挙げて `{"content": "..."}`。`workspace`、
  `parent_job_id`、`client_request_id`、`test_profile`、`plan`、
  `acceptance` は任意（`plan` / `acceptance` 省略時は自動補完）。
- ローカルモデルは一切使わない。`local_review: true` は拒否される。
  適用後は構文検査と、設定済みの回帰試験（自己ワークスペースの固定
  回帰、外部ワークスペースの固定テストプロファイル）まで回し、
  `needs_review` で止まる。結果の `model_used` は `false`。
- ファイル数上限は `supervisor_patch_max_files`（初期値32、1〜64で
  ローカル変更可能）。他のモードは従来どおり8ファイルまで。
  1ファイルの編集は最大64件まで。
- `parent_job_id` には `needs_review` 候補に加え、候補がディスクに
  残っている `failed` ジョブも指定できる。候補が残っていない場合は
  明示エラーになる。
- 基準ずれの扱い: 親候補の基準から実ソースが変わっている場合、
  編集対象ファイルは現在の実ソースへ編集を適用する（`old` が実ソースに
  完全一致で1回だけ現れなければ明示エラーで停止）。編集対象でない
  継承ファイルは継承を落とし、古い候補で新しい実ソースを巻き戻さない。
  結果の `parent_reconciliation`（`superseded` / `dropped`）に記録される。
- 安全原則は従来どおり。候補方式、正式反映は `release_guard` の
  ローカル承認のみ、任意コマンド実行なし、秘密ファイル・DB・設定の
  編集除外、権限系設定はローカルconfigのみ。
- `get_development_health` の `deterministic_patch_enabled` と
  `supervisor_patch_max_files` で有効状態を確認できる。
- ワークフローのステージとしては未対応（単発ジョブのみ）。
