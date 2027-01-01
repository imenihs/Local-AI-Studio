# 開発ジョブとMCPの使い方

> 役割: 開発ジョブ・候補・MCP/REST・外部ワークスペース・検証・VRAMの操作仕様。文書一覧は [INDEX.md](../INDEX.md)。設計条件・進捗・試験結果は各所管を参照する。旧版の実装記録に基づく既存操作仕様の一部は現行コードとの照合が必要。

稼働バージョン・ブランチ・権限・ジョブ状態はその時点の状態取得で確認する。

2026-12-19: 本書は現行操作仕様。固定工程・操作・件数上限の改訂は [全体共通.md](../設計/確定設計/全体共通.md) §23で確定した。改訂の実装・検証後に本書を同期する。

## 1. 設計方針と実装モード

Local AI Studio は自己改修専用ではない。登録した他プロジェクトも同じ候補方式で
コーディング・テスト・実行の対象になる（§9）。推論 API、IDE の Tool Calling、DB、
ファイル添付、長期記憶、クラウド明示許可は維持する（[チャットと推論.md](チャットと推論.md)）。

- 外部監督 AI（ChatGPT / Codex / Muse など）は要件・設計・監査・難問を担当する。
- Qwen は計画、編集対象・修正範囲の選択、原因候補の整理と、コードの生成・正確な文字列置換を担当する。コード実行は担当しない。
- Gemma は独立した受入テスト条件の作成と差分レビューを担当する。
- Python 側が権限・回数・終了状態・推論予算・ロックを制御する。
  モデルが提示したコマンドは実行しない。

実装モードは 4 つ。どのモードでも対象ファイル制限、候補隔離、ハッシュ検証、
構文検査、ローカル承認（§4）を維持し、本番ファイルへ直接書き込まない。

| モード | 仕様 |
| --- | --- |
| `auto` | Qwen 計画、Gemma テスト設計、Qwen 実装、必要に応じ Gemma レビュー。計画・テスト設計がタイムアウトした場合は明示的な代替条件で継続する。 |
| `direct` | 監督 AI が `plan` と `acceptance` を指定し、`code` 役割のモデル（既定は Qwen）へ直接委任。大きいファイルには `ranges` を指定する。既定でローカルレビュー省略、監督 AI による差分監査が必要。 |
| `patch` | 認証済み監督 AI が完全一致の置換アンカー、または新規ファイル全文を指定し、候補版のみを更新する（v0.7.3 から）。ローカル LLM の JSON 生成が失敗する場合の救済経路。有効化は `development.allow_supervisor_patch`。 |
| `deterministic_patch` | 監督 AI の正確な編集をローカルモデルを介さず候補へ適用し、構文検査と設定済み回帰試験まで回す（§10）。`patch` とは別経路で、有効化は `development.allow_deterministic_patch`。 |

モジュール分割: `studio/context.py` が容量決定、`studio/inference.py` は通信、
`jobs.py` は状態管理、`delegation.py` は役割・編集形式、`verification.py` は
非実行の構文検査、`test_runner.py` は明示許可済みの試験、`vram.py` は実測、
`integration.py` は API/MCP の受付、`project_instructions.py` は対象プロジェクトの
指示書収集を担当する。既存 Web チャットのオーケストレーションとコンテキスト
推定・圧縮処理の一部は `app.py` に残して互換性を維持した。全面リファクタリングではない。

## 2. 設定と起動（Windows）

導入・起動停止は [導入と起動.md](導入と起動.md)、保全・復旧は [バックアップと復旧.md](バックアップと復旧.md) を参照。開発機能まわりでは:

1. 停止して既存フォルダ全体をバックアップする。特に `chats.sqlite3`、
   `config.json`、`config.local.json`、`api-key.txt`、`.venv`、モデルフォルダを維持する。
2. 旧 `config.json` を退避してから上書き展開し、必要なら同梱の `merge_config.py` で
   独自モデル名・既存コンテキスト設定などを優先してマージする。
3. 開発機能は `config.json` / `config.local.json`（git 管理外、設置ごとの値）の
   `development` で制御する。権限系（`allow_source_read`、`allow_supervisor_patch`、
   `allow_deterministic_patch`、`allow_host_test_execution`、`git_tools`、
   `allow_git_commit`、`allow_git_pull` 等）はローカル設定でのみ変更でき、
   リモート API/MCP からは変更できない。現在の有効状態は
   `get_development_health` で確認する。
4. `tools\install-guard.bat` を一度実行する。独立復旧ツールが親フォルダの
   `localai-supervisor\release_guard.py` に保存される。既存コピーは上書きしない。
   更新は `/dev` の「稼働状況」で行う。本体と違うときだけ、知らせとボタンが出る。
5. `start.bat` で通常起動する。プロジェクトローカル Ollama・venv の起動方式は
   変更していない。

既存 DB はテーブル追加のみ（`dev_jobs`、`agent_steps`、`verification_results`、
`vram_measurements`、`dev_events` 等）。開発ジョブは再起動時に中断扱いになり、
自動で再開・再適用しない。

## 3. Web UI / CLI で使う

Web UI の「開発ジョブ」および独立画面 `/dev`（チャット画面の「開発管理」からも移動可）
で、要求・既存ファイル・新規ファイルを指定して登録できる。画面を閉じてもサーバー上で
ジョブが続く（サーバーの稼働が必要）。履歴検索、ジョブ一覧、段階、役割、実行中の
モデル、対象ファイル、途中ログ、終了理由、再試行、タイムアウト、差分、検証、
候補 Git 履歴を確認できる。

- `/dev` の「作業」で、1つの目的の調査と修正を、まとめて頼み、見て、止められる。
  - 「新しい作業」で、頼むことと、最初に調べるか直すかを選ぶ。続きは、作業を開いて頼む。
  - 「時間の合計の上限」を付けると、続きも合わせて、その時間を超えない。GPUの空き待ちは数えない。
  - 「すべて止める」と、動いているものが止まり、新しく始められなくなる。
    続けるときは「再開できるようにする」を押す。
  - チャットや外部のAIから始めたものも出る。チャットは、1つのチャットが1つの作業になる。
  - 目的を果たせたかは表示しない。回答や差分を見て確かめる。
- 返事が途中で切れたときは、出し直す前に、エラーに出た通信番号で探す。
  - `/dev` のジョブ検索か、`list_development_jobs` の `q` に番号を入れる。
  - 委任は、`list_delegation_sessions` の `http_request_id` で見分ける。
- `/dev` の「終わった承認の記録」で、承認・拒否した操作と結果を後から見られる（新しい50件まで）。
- `/dev` の「AIへの委任」で、専門モデルへの委任の状態を見て取り消せる。
  - 開くと、頼んだこと・終わった理由・回答（途中までのものも）が出る。
  - 取り消しても、途中までの回答は残る。
  - 委任先が動かした調査コマンドは、開くと「調査コマンド」に出る。
    「共通設定」で調査コマンドを許可し、対象を指定した委任だけが使う。
  - 終わった委任は、開いて「続きを頼む」で続けられる。元の目的と、確認できていないことを引き継ぐ。
  - 結果を使ったかどうかは「採否を記録」で残す。理由は、次に頼むときモデルに伝わる。
  - 出るのは、自分が始めた委任だけ。管理者には、共有キーでつないだAIが始めた委任も出る。
- 実モデルのストリーム由来イベントを SQLite へ記録する。入力・thinking・回答の本文は
  ローカルの本文ログ許可（`development.log_model_text`）時のみ記録する。本文ログの
  機密情報マスクは完全ではないため、機密情報を扱う場合は無効にする。
  トークン数・速度は終了時の Ollama 計測値と途中概算を区別する。保存件数の制限は設計ID Bを参照し、本文は抜粋する。
  推論のない決定的パッチにはモデル出力がない。
- ジョブの段階別制限時間、ストリーム無応答の上限（§11）、全体時間制限、GPU ロック、
  キャンセル、重複投入防止用の `client_request_id` を持つ。同時に複数ジョブを
  登録しても候補開発処理は順次実行する。再起動後は中断扱いにし、勝手に再実行しない。
- `parent_job_id` による候補継承。元の稼働版と候補版のハッシュを検証し、親候補を
  反映せずに複数段階の変更を積み上げられる。候補版の Git 履歴は別リポジトリに保存し、
  既存 Git や稼働版にコミットしない。Git 未導入ならその旨を表示する。
- 開発計画（workflow）の工程数・継承・代替経路・状態は設計ID B、決定的パッチとの互換条件は H、反映条件は A を参照する。`blocked` では再開または修正指示が必要。
- UI・CLI・REST・MCP から現在のジョブ、履歴、イベント、差分、候補ソース、計画を
  取得し、必要に応じて中止・再試行する。CLI のポーリング中断はサーバージョブを
  中止しない。明示的な cancel を使用する。

CLI の例（PowerShell、プロジェクトフォルダ内）:

```powershell
.\.venv\Scripts\python.exe dev_cli.py submit "IDEの応答終了理由の処理を調査し、必要な修正案を作成" app.py --wait
.\.venv\Scripts\python.exe dev_cli.py submit "小さなヘルパー関数を独立モジュールへ分離" app.py --new-file studio/helper.py --wait
.\.venv\Scripts\python.exe dev_cli.py status JOB_ID
.\.venv\Scripts\python.exe dev_cli.py cancel JOB_ID
# その他: health / list / submit-json request.json --wait / events ID / diff ID / workflow plan.json --wait
```

`--wait` なしはジョブ ID を返して終了。待機中の Ctrl+C はキャンセル API を呼ぶ。
API キーは既存 `api-key.txt` または `LOCALAI_API_KEY`。外部サーバーからは
`LOCALAI_URL` または `--url` を設定する。登録済みのワークスペースを `--workspace`
で指定可能。ワークスペース名・基準ディレクトリは設計ID Eを参照する（§9）。

```json
{
  "development": {
    "enabled": true,
    "allow_source_read": false,
    "workspaces": {
      "self": ".",
      "firmware": "D:/development/firmware"
    },
    "test_profiles": {},
    "max_delegations": 20,
    "max_revision_rounds": 2,
    "job_timeout_seconds": 1800,
    "allow_host_test_execution": false
  }
}
```

上記は `config.json` の該当部分の例。実際のパスに置換し、既存モデル設定は維持する。

ジョブのファイル数・編集範囲・サイズ境界は設計ID C/H/Vを参照する。
対象は相対 POSIX 形式（`studio/storage.py` など）で、新規ファイルも明示指定する。対応拡張子は PHP・TypeScript・SQL・Makefile 等
一般的なテキストソースを含む（`studio/jobs/paths.py` の `EXTS` / `SPECIAL_NAMES`）。
大きなファイルでは Qwen に連続した編集範囲を選ばせ、`code` 役割のモデルの出力は範囲内で
一意に一致する置換だけを採用する。複数箇所の大改造は小さなタスクに分ける。
ファイルの削除と改名は、パッチ方式のジョブだけでできる（§10）。
画面では、編集方法で「改名」を選び、元の名前と新しい名前を書く。中身も直すなら、
新しい名前で「置換」の行を足す。
任意コマンド・無制限の自律操作は、開発ジョブでは提供しない
（調査用のコマンドは、下の「隔離した調査コマンド」で別に使える）。既存回帰試験、設定、
DB、API キー、隠しフォルダ、外部へのリンクなどは編集対象から除外する。
ソース本文に埋め込まれた秘密までは自動検出できない。

処理フロー: 計画 → 独立テスト条件 → ファイル単位実装 → 構文検査（失敗時限定再試行）
→ 許可済み回帰試験（失敗時限定再修正）→ 差分レビュー → `needs_review`。
不完全な応答は既存の `checked()` で検出する。中間出力は正式版に反映しない。
上限に達した場合は失敗状態・取得可能な差分・ログを返して監督 AI や人間の判断を待つ。
GPU ロックは専門モデル呼出し単位で解放し、次モデルに引き継がない。
Web/IDE の従来推論も同じロックを使う。

## 4. 候補方式とロールバック（自己改修・外部プロジェクト共通）

稼働版（対象プロジェクトの実ソース）を書き換えず、別の候補ソースを生成する。

```text
親フォルダ/
  ollama/                       # 既存モデル・実行環境
  localai-supervisor/           # 独立ガード。AI本体と別
    release_guard.py
  local-ai-studio/              # 稼働版
    app.py, studio/, static/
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

候補版には本番 DB や API キーをコピーせず、自己改修の検証用にはクラウド・開発実行を
無効にした設定を別途生成する。候補を動かしても本番サーバーは別のソースを使い続ける。
候補のコードが検証に失敗しても、その場で稼働版を壊さない。

正式反映・承認の条件（決定的パッチの例外を含む）は [全体共通.md](../設計/確定設計/全体共通.md) §1、個別ユーザーの認可は [マルチユーザー設計.md](../設計/確定設計/マルチユーザー設計.md) を参照する。以下は独立ガードを使う操作手順。

PowerShell（プロジェクトフォルダ内、JOB_ID を置換）:

```powershell
# 候補の差分と検証内容を確認、APPROVE と入力してハッシュを確定
.\.venv\Scripts\python.exe ..\localai-supervisor\release_guard.py --base . approve JOB_ID

# 本番停止（stop.bat）後に反映
.\.venv\Scripts\python.exe ..\localai-supervisor\release_guard.py --base . promote JOB_ID
# その後 start.bat で起動
```

反映した後に不具合があれば、`/dev` のジョブ詳細で「反映を元に戻す」を押す。
戻した後は再起動が必要。次の点に注意する。

- 反映の途中で Studio が落ちると、一覧に「要復旧（反映が途中）」と出る。同じボタンで戻せる。
- 反映の後に変更したファイルがあると、何も書かずに止まる。画面にファイル名と控えの場所が出る。
- 自動適用で作られた Git のコミットは残る。戻した内容は、未コミットの変更になる。

Studio を起動できない場合は、本番を停止し、別フォルダのガードで戻す。

```powershell
.\.venv\Scripts\python.exe ..\localai-supervisor\release_guard.py --base . rollback JOB_ID
```

反映時に元ファイル・候補ファイルの SHA-256 を確認する。他の編集が入った場合は中止する。
全対象をバックアップし、個別ファイルを置換する前にジャーナルを作る。新規ファイルも
ロールバック可能。外部プロジェクトの候補反映では Local AI Studio の停止は不要
（自己反映時のみ停止確認する）。ただし OS クラッシュへの完全なトランザクション保証、
DB マイグレーションの巻き戻し、自動ヘルスチェックによる無停止切替は未実装。
DB の更新を含む改修では別途 DB のバックアップと移行計画が必要。ガードは本体から
独立させるが、OS のアクセス権による完全な隔離ではない。

## 5. 自動検証の範囲と実行許可

| 検証 | 現行仕様 |
| --- | --- |
| Python / JSON / TOML / XML・SVG 構文 | 非実行検査（`ast.parse` / `json.loads` / `tomllib` / `ElementTree`） |
| その他の言語（PHP 等） | 非実行パーサなしのため `unavailable`。固定テストプロファイル（例: `php -l`）や対象プロジェクトのツールチェーンで確認する |
| 受入テスト条件 | Gemma で独立生成（設計案であり実行結果ではない） |
| 候補版回帰試験 | 明示的に有効化した場合のみ実行。自己ワークスペースは固定コマンド、外部ワークスペースは固定テストプロファイル（§9）。失敗時は指定ファイル内で限定再修正 |
| C/C++/C# ビルド・実行 | VS Code 側の既存環境、または固定テストプロファイルで実行。未実施は `unavailable` / skipped と返す |
| 回路・PCB | Gemma によるレビュー支援。SPICE/DRC の自動実行は未実装 |

初期状態では生成コードを実行しない。構文検査を通過しただけでは全体 PASS にしない。
未実施の試験は skipped / partial と表示し、合格とは見なさない。回帰試験をローカルで
無人実行させる場合、**候補コードは自宅 PC のユーザー権限で実行される。作業フォルダの
分離はセキュリティサンドボックスではない。** 悪意あるコード、外部由来の未確認コード、
秘密情報のある環境では専用 VM や隔離環境を使用する。実行許可をリモート API から
変更することはできない。

信頼できる開発環境でのみ、次の 2 つを両方行う（どちらか一方では実行しない）。

1. `local-ai-studio/config.local.json` の `development.allow_host_test_execution` を `true` にする。
2. `local-ai-studio/start.local.bat`（git 管理外。`start.bat` が起動時に読み込む）に次の 1 行を書く。

```bat
set "LOCALAI_ENABLE_UNSANDBOXED_TESTS=1"
```

再起動後、`get_development_health`（`/api/v1/dev/health`）の
`host_test_execution_enabled` が `true` になる。`host_test_execution_requires_opt_in`
は「明示的な許可が必要な機能」という固定の表示で、常に `true`。

自己ワークスペースの実行コマンドは `python -m unittest discover -v` 固定で、
自己改修の候補版で実行する。外部ワークスペースは §9 の固定テストプロファイルだけを
実行できる。タイムアウト・取消時は子プロセスを停止する（Windows の子孫停止は
ベストエフォート）。固定コマンドでもテスト自体が任意コードを実行できるので、
設定を安易に ON にしないこと。通常の自動検証は構文検査のみ。

既存テストの編集許可（`development.allow_existing_test_edits`）の目的は `CLAUDE.md` の安全原則に従う。
テストを対象に含むジョブでは、同じ内容を全工程のモデルへ渡す（`studio/jobs/paths.py` の `TEST_EDIT_RULE`）。

## 6. REST API

既存 API と OpenAI 互換 API は変更しない。追加 API はいずれも Bearer 認証を使用する。

| Method | Path | 内容 |
| --- | --- | --- |
| POST | `/api/v1/delegate` | `{role,prompt}` 専門モデルへの直接委任（planning, code, design, review, test_design, general） |
| GET | `/api/v1/dev/delegations` | 委任の一覧（`limit` は1〜100、既定10） |
| GET | `/api/v1/dev/delegations/{id}` | 委任の状態、終わった理由、回答 |
| POST | `/api/v1/dev/delegations/{id}/cancel` | 実行中の委任の取り消し |
| POST | `/api/v1/dev/delegations/{id}/continue` | 終わった委任の続き（`prompt`） |
| POST | `/api/v1/dev/delegations/{id}/outcome` | 採否の記録（`outcome`・`reason`） |
| GET/POST | `/api/v1/dev/works` | 作業の一覧・作成（`goal`・`acceptance`・`workspace`・`budget_seconds`） |
| GET | `/api/v1/dev/works/{id}` | 作業の状態、つながるもの、時間の合計 |
| POST | `/api/v1/dev/works/{id}/cancel` | 動いているものを全部止め、新しく始められなくする |
| POST | `/api/v1/dev/works/{id}/reopen` | 止めた作業で、また頼めるようにする |
| POST | `/api/v1/dev/works/{id}/budget` | 時間の合計の上限を変える（`budget_seconds`。`null` で外す） |
| POST | `/api/v1/verify` | `{name,text}` 非実行の構文検査 |
| POST | `/api/v1/dev/jobs` | `{goal,files,new_files?,deleted_files?,workspace?,mode?,plan?,acceptance?,ranges?,patches?,local_review?,parent_job_id?,client_request_id?,test_profile?}` 開発ジョブ登録 |
| GET | `/api/v1/dev/jobs` | ジョブ一覧（状態・検索で絞り込み、ページング） |
| GET | `/api/v1/dev/jobs/{id}` | 状態、段階、レビュー、検証、差分概要 |
| DELETE | `/api/v1/dev/jobs/{id}` | キャンセル |
| GET | `/api/v1/dev/jobs/{id}/events` | イベント取得（増分） |
| GET | `/api/v1/dev/jobs/{id}/diff?offset=0&limit=12000` | 全差分をページ単位取得（文字オフセット） |
| GET | `/api/v1/dev/jobs/{id}/source` | 候補ソースの行範囲取得 |
| POST | `/api/v1/dev/jobs/{id}/retry` | 失敗・取消・中断ジョブの再試行 |
| GET/POST | `/api/v1/dev/workflows` | 開発計画の一覧・登録 |
| GET/POST/DELETE | `/api/v1/dev/workflows/{id}`（`/resume` 含む） | 個別状態・再開・中止 |
| GET | `/api/v1/dev/health` | バージョン・有効機能・キュー状態 |
| GET | `/api/v1/dev/workspaces/{workspace}/files` | 許可したソース一覧（最大 500 件） |
| POST | `/api/v1/dev/read-source` | `{workspace,file,start,end}` 許可した行範囲取得（最大 400 行、24000 文字） |
| GET | `/api/v1/vram` | GPU 実測・Ollama ロード状態 |
| POST | `/api/v1/vram/benchmark` | `{model,num_ctx,kind?}` 実測プローブ（§8） |
| GET | `/api/v1/vram/history` | 最新 30 件の測定結果 |
| POST | `/mcp` | MCP 互換 JSON-RPC（ステートレス Streamable HTTP） |

## 7. MCP / 外部監督 AI

`/mcp` は `initialize`、`ping`、`tools/list`、`tools/call` を実装した簡易アダプタ。
ローカル MCP クライアント用に標準入出力ブリッジ `mcp_bridge.py` も同梱する。
REST API のクライアントは直接呼んでもよい。外部接続の OAuth は中継側で提供する
（[外部接続.md](外部接続.md) 参照）。

VS Code / Codex などの stdio MCP サーバーとして、実際の絶対パスで Python と
ブリッジを指定する。クライアント設定書式は利用中のバージョンの説明を参照する。

```json
{
  "command": "D:/ai/local-ai-studio/.venv/Scripts/python.exe",
  "args": ["D:/ai/local-ai-studio/mcp_bridge.py"]
}
```

主要ツール（正確な一覧と引数は `tools/list` が正）:

- 委任: `delegate_planning`, `delegate_code`, `delegate_design`, `delegate_review`,
  `delegate_test_design`（依頼文中の公開 URL は取得して本文を渡し、`web_sources` に返す。
  `workspace` を指定すると対象プロジェクトの `CLAUDE.md` / `AGENTS.md` / `Agents.md`
  （`files` の親ディレクトリ分を含む）を注入し、SHA-256 を `project_instructions` に返す。
  矛盾や読めない指示書があっても調査は続き、`project_instruction_unresolved` に出る。
  省略時は注入なし）
- 作業: `start_work`, `list_works`, `get_work`, `cancel_work`。
  - 返った `work_id` を、委任・ジョブ・開発計画・調査コマンドの引数に付けると、1つにまとまる。
  - `budget_seconds` で時間の合計に上限を付けられる。残りに合わせて短くなると `work_budget` に出る。
  - 止めた作業を戻すことと、上限を変えることは、`/dev` で本人が行う。
- ジョブ: `submit_development_job`, `submit_supervisor_patch`（§10）,
  `list_development_jobs`, `get_development_job`, `get_development_events`,
  `get_development_diff`, `read_candidate_source`, `retry_development_job`,
  `cancel_development_job`, `get_development_health`
- 候補のテスト: `run_candidate_tests` で始め、`get_candidate_test_result` で結果を読む。
  - `tests` に、候補の中のテストの名前を並べる（例: `tests.test_x.Class.test_y`）。
    省略すると、固定プロファイルか、変更に関係するテストを動かす。
  - 合格は `pass` だけ。`partial` は、スキップか見つからない名前がある。
  - 名前で選べるのは Studio 自身の候補。管理者がつないだ接続で使える。
  - 結果は `/dev` の「検証・Git」と、正式反映の承認カードに出る。
- ワークフロー: `submit_development_workflow`, `list_development_workflows`,
  `get_development_workflow`, `resume_development_workflow`,
  `cancel_development_workflow`
- ソース・検査: `list_workspace_files`, `read_workspace_source`
  （ローカルで明示許可した場合のみ）, `verify_code`
- 隔離した調査: `run_isolated_command`（許可した場合のみ。下の「隔離した調査コマンド」）
  - 長い処理: `background: true` で始め、`get_isolated_command` と `cancel_isolated_command` で扱う
- git: `git_status`, `git_log`, `git_diff`, `git_commit`, `git_fetch`, `git_pull`
  （§9。[外部接続.md](外部接続.md) の「MCP の git ツール」も参照）
- Web: `read_web_page`, `summarize_web_page`（[チャットと推論.md](チャットと推論.md) 参照）
- VRAM・診断: `get_vram_status`, `get_vram_history`, `get_vram_policy`,
  `benchmark_vram`, `get_ide_diagnostics`
- リモート開発（§12）: `remote_status`, `ssh_operation`, `ssh_plan`,
  `agent_submit_operation`, `agent_list_jobs`, `agent_cancel_job`, `github_verify_sha`,
  `github_exit_status`, `github_create_work_branch`, `github_create_pull_request`,
  `github_merge_pull_request`, `github_delete_work_branch`

`get_development_job` の `contract` に、変えるファイル・試験の有無・今できる操作と、できない理由が入る。
`operations` の `tools` が空の操作は、`/dev` で本人が行う。

MCP からの正式反映は、`allow_auto_promote` を有効にした決定的パッチの自動反映だけ（§10）。
ホストの任意シェル実行はできない。推奨監督フロー: 設計と受入条件を決定
→ ジョブ登録 → 状態確認 → 必要な差分ページだけ取得 → 監査 → 次の指示または正式反映。
ローカルの作業履歴をクラウドに自動送信する処理はない。クラウド利用時は API/MCP で
取得した内容がクラウド側に渡るため、NDA や機密情報を確認すること。ジョブ結果の
確認は接続したクライアント側の責務。サーバーは自動的に外部 AI の会話を再開したり、
無断で外部へ送信したりしない。

本番 API キーを外部 AI に渡さず、環境変数 `LOCALAI_MCP_API_KEY` に別のランダムな
キーを設定できる（そのキーは `/mcp` にだけ有効）。接続を許可する範囲はローカル設定で
制限する。外部接続には認証されたプライベート経路または対応する安全な MCP トンネルを
使用し、生の Ollama/API を公開しない。既存 API キーも同等のアクセスを持つので管理すること。

ChatGPT Web からのカスタム MCP の利用可否はアカウント・プラン・機能に依存する。
自宅 PC の localhost はクラウドから直接到達できないため、[外部接続.md](外部接続.md)
の中継＋OAuth 構成を使う。Continue でコマンドの承認が毎回出る問題は原因未特定で、
無条件の承認回避は行わない（[VSCode連携.md](VSCode連携.md) の旧互換アダプタを参照）。開発ジョブは Continue を通らず候補ソースの変更・検証をするため、
同問題に依存しない。

### 隔離した調査コマンド

AI が自分で選んだコマンド（集計・検索・突き合わせなど）を、使い捨ての環境で動かす。
初期値は無効。

使い始める手順:

1. Studio が動いている PC のブラウザで `http://127.0.0.1:8765/remote#settings` を開く。
   トップ画面からは、アカウントのメニューの「システム設定（他PC設定）」→ 左の「共通設定」。
2. 「隔離を確認」を押す。「最後の確認: 成立」と出れば使える。
3. 「AIが選んだ調査コマンドの実行を許可する」にチェックを入れる。
4. 画面の上に変更点が出る。内容を見て「設定を保存」を押す。
5. チャットや外部AIに、ふつうに調査を頼む。モデルが必要なときに使う。

| 項目 | 内容 |
| --- | --- |
| 必要なもの | WSL2 の Linux（bash・python3・git）。ソース読取の許可 |
| 対象 | 登録済みのローカルワークスペース。SSH・エージェントの対象では使えない |
| 読めるもの | ソースの写しだけ。秘密ファイル・設定・`.git` は入らない |
| できないこと | 元のファイルの変更、通信、Windows のプログラムや `.venv` の実行 |
| 時間 | 省略時20秒、最大120秒。チャットではツールの時間上限より10秒短い |
| 長い処理 | AIが裏で動かす。開発ジョブ1件と同じ時間（既定30分）まで。1件ずつ |
| 結果の見方 | `status` が `completed` でも、成否は `exit_code` で見る |

長い処理の様子は、`http://127.0.0.1:8765/dev` の「長い調査コマンド」で見る。

- 開くと、そこまでの出力と、終わり方が出る。動いている間は「取り消し」で止められる。
- 1件も無い間は、この欄は出ない。
- 出力は直近の10件だけ読める。Studio を再起動すると消える。

AI は、自分が作った候補も同じ環境で確かめられる。

- 今のソースに候補の変更を重ねた写しで動く。元のファイルも候補も変わらない。
- 何を動かしたかは、`/dev` で候補を選び、「検証・Git」タブの「AIが選んだ確認」で見る。
- 終了コード 0 は、命令が正常に終わったことだけを示す。テストの合否は、同じタブの
  「検証結果」で見る。

「使えません」と出たら、括弧の中の理由を見る。WSL が原因なら、`wsl -l -v` で
Linux が入っているかを確かめる。隔離を確認できない間は、許可していても実行しない。

### 操作の許可（止める・毎回確認する）

AI や利用者にさせたくない操作を、画面から止める。何も設定しなければ、今までどおり動く。

1. adminロールの利用者でログインして、`http://127.0.0.1:8765/remote#permissions` を開く。
   トップ画面からは、「システム設定（他PC設定）」→ 左の「操作の許可」。
2. 「設定を追加」で範囲・対象・操作・効き方を選び、「一覧へ反映」を押す。
   期限を入れると、その時刻に自動で元へ戻る。
3. 変更点を見て「許可の設定を保存」を押す。再起動しなくても、すぐに効く。
4. 元に戻すときは、「今の設定」の行の「外す」を押して保存する。

| 範囲 | 使いみちの例 |
| --- | --- |
| 操作を1つ選ぶ | だれにも push をさせない |
| 機能をまとめて止める | 外部サイトの読み取りを全部止める |
| 対象を決める | あるSSH接続先でだけ、実行を止める |
| Gitのブランチを決める | `main` への push だけ、毎回自分が承認する |
| Gitのリモートを決める | `backup` という送信先への push だけを止める |
| 利用者・入口を決める | つないだAI（MCP）の push だけ、毎回自分が承認する |

- ブランチ名は `main` のように書く。`origin/` は付けない。push は送り先のブランチで判定する。
- 同じリポジトリを別の名前でも登録しているときは、1つの名前で止めれば全部に効く。
- 対象の作業の閲覧（`task.read`）を止めると、その作業は一覧と検索にも出なくなる。
  「毎回確認」にしたときも同じ。消えたわけではなく、設定を外すと戻る。
- 「毎回確認」は、機能のまとめ以外で選べる。承認は `/dev` かチャットのカードで行う。
- 「毎回確認」にした操作は、画面のボタンを押しても、すぐには実行されない。
  `/dev` の「承認待ち」にカードが出るので、内容を見て「承認して実行」を押す。
- 閲覧とモデルへの委任を「毎回確認」にすると、画面とAPIからは使えなくなる。
- 同じ操作が続くときは、カードの「許可する範囲」で「1時間まとめて」か「今日のうちはまとめて」を選べる。
  - 選んだ間は、同じ操作・同じ対象・同じチャット（または接続）の依頼を、中身を見ずに実行する。
  - 選択は毎回「今回だけ」から始まる。
  - 正式反映、ファイルを消す候補、`main` への push などには、選択が出ない。
- まとめて許可している操作は、「承認待ち」の下に一覧で出る。
  - 残り時間・使った回数・実行した操作を見られる。
  - 期限を変える、やめる、ができる。
- 終わった承認の記録は、監査ログと同じ保持日数で消える。
- 全部の機能を止めても、この画面は使える。同じ画面から元に戻せる。
- 保存すると、承認待ちの操作は失効する。必要なら、もう一度頼み直す。
- Studioの状態を見る操作は止められない。

## 8. VRAM の実測と推論条件

`/dev` の「GPU / IDE 接続診断」または REST/MCP で `nvidia-smi` の GPU 全体使用量・空き容量と
Ollama `/api/ps` のロード済みモデルサイズ・GPU 割当量・コンテキスト長を取得する
（Ollama 2 台構成では両方の分を表示する。[チャットと推論.md](チャットと推論.md) 参照）。
取得不能な項目は null またはエラー表示。GPU 割当との差分は CPU 割当の目安であって
層数の実測ではない。

`/api/v1/vram/benchmark` または `benchmark_vram` で明示的に model、num_ctx、
kind（short / full）を指定する。short はロードと短時間生成の測定であり、
コンテキスト認証には使用しない。full は実測トークン数・生成速度・サンプル時の
空き VRAM・モデルダイジェスト・GPU UUID・ドライバの一致を条件とする。指定長に
十分到達しない、実測情報が取得不能、空き VRAM 不足、失敗・期限切れの測定は
自動選択に使わない。同一環境の有効な full 結果から最大の許容コンテキストを選び、
手動上限（既存 `max_context`・`model_context_limits` と
`vram_management.verified_context_limits`。共通プランナーが最小の上限を使用）を
超えない。新しい結果がない場合は従来の手動上限で動く（実測保証なし）。
実測ログと適用上限を MCP/REST/画面から確認可能。自動ポリシーは定期的に再評価されるが、
GPU 負荷試験は勝手に起動しない。GPU メモリは離散サンプリングであり、瞬間ピークの
完全保証ではない。

```json
"vram_management": {
  "gpu_index": 0,
  "verified_context_limits": {"qwen": 16384}
}
```

数値は設定例で、GTX 1080 に対して保証する値ではない。未測定なら空のままにする。
Ollama の自動オフロードを基本とし、実測を根拠としない GPU 層数変更や `api/pull` は
行わない。qwen・gemma・mellum は、ほかのアプリが GPU メモリを使っているとき、
実測した値から GPU に載せる層を減らす（自律作業設計 §13.1）。
測定結果から自動的に安定最大コンテキストを認定する機能は未実装。

## 9. 他プロジェクトの開発（外部ワークスペース）

`development.workspaces` に登録した他プロジェクトも、同じ候補方式で対象になる。

```json
"development": {
  "workspaces": {"self": ".", "my-project": "D:/development/my-project"},
  "test_profiles": {
    "my-project": {"default": {
      "commands": [["php", "-l", "src/Foo.php"], ["vendor/bin/phpunit"]],
      "timeout_seconds": 300
    }}
  }
}
```

- ジョブは `workspace` 名で対象を指定する。相対パスはアプリのフォルダ基準。
- 対象プロジェクトの `CLAUDE.md` / `AGENTS.md` / `Agents.md`（ルートと編集対象の
  親ディレクトリ）を読み、計画・実装・レビューのプロンプトへ注入する。
  SHA-256 は manifest と結果に記録される。見つからない場合はその旨を明示する。
  肯定/否定・必須/禁止・数値・形式の矛盾は機械で見つける。言い換えや文脈による
  矛盾は見つけられず、`none_detected` は矛盾なしを意味しない。
- 指示書に矛盾や読めないものがあると、ジョブは変更を保留して失敗になる。進め方:
  1. エラーに出た番号と場所を見て、対象の指示書を読む。
  2. どちらに従うかを決め、`instruction_decisions` に
     `[{"id": "番号", "decision": "判断と理由"}]` を付けて出し直す。
     `/dev` では「再試行設定」の「指示書の判断」に `番号: 判断と理由` と書く。
     開発計画は、残りの工程を「新しい開発計画」に入れ、同じ欄に判断を書く。
     「継承する候補ジョブID」には、最後に完成した候補を入れる。
  3. 候補ができたら、判断と差分を見て承認する（自動反映はできない）。
- 候補を作った後に指示書が変わると、正式反映は断られる。候補を継承して作り直す。
- Local AI Studio 専用の文書を対象プロジェクトへ生成しない。指示ファイルは
  候補・承認・実行の安全境界（設計ID A/H/J/M）を上書きできない。
- 編集対象は PHP・TypeScript・SQL・Makefile 等、一般的なテキストソースに対応。
  秘密ファイルは除く。名前に `token` や `password` が付くソースは使えるが、値が直接書かれていると断る。
  断られたときは、示された行の値を `.env` などへ移す。
- テストは `development.test_profiles` にローカル設定した固定コマンド列
  （argv 形式、シェル不可）だけを実行できる。ジョブは `test_profile` 名で
  選択するだけ（省略時は `default`）。実行には従来どおり
  `allow_host_test_execution` と `LOCALAI_ENABLE_UNSANDBOXED_TESTS=1` の
  二重の明示許可が必要。プロファイル未設定のワークスペースではテストは
  skipped となり、その理由が結果に明示される。候補には対象プロジェクトの
  限定スナップショットが使われる（除外の条件は設計ID G）。ディスクの空きが
  足りないときは、写さずに断る。5MB を超えるファイルは写さない。
- SSH で直接改修するプロジェクト（OfficeKeep）は、ここでいう外部プロジェクトの
  登録には当たらない。登録が無い間、`test_profiles` は空のままでよい。
- 外部プロジェクト登録手順: ワークスペース登録と同時に、そのプロジェクトの
  テストコマンドを `config.local.json` の `development.test_profiles` へ固定
  プロファイルとして定義し、実ジョブを1回回してプロファイル実行と結果記録を
  確認するまでを登録作業とする。定義を忘れると検証は構文検査のみ＋skipped
  明示になり、候補の合否判断が弱くなる。外部ワークスペース未登録の間は
  `test_profiles` が空なのが正常であり、自己ワークスペース向けのダミー
  プロファイルは定義しない（自己検証の固定コマンド経路を弱めるため）。
- MCP の `git_status` / `git_log` / `git_diff` / `git_commit` / `git_fetch` /
  `git_pull` は `workspace` 引数で登録済みワークスペースのリポジトリを指定
  できる。省略時は従来どおり Local AI Studio 自身のリポジトリ。
  `git_fetch` / `git_pull` は `development.allow_git_pull`（初期値 false）の
  明示許可が必要で、remote・ブランチ・オプション引数は受け付けない。
  `git_pull` は fast-forward のみで、作業ツリーが完全にクリーンなときだけ
  実行される。`git_push` は `development.allow_git_push`（初期値 false）と
  `confirm=true` が必要。reset・checkout・amend は提供しない。
- 候補反映の条件と停止要否は §4 と設計ID Aを参照。

### MCPのGit操作契約

| ツール | 内容 |
| --- | --- |
| `git_status` | ブランチと変更ファイルの一覧 |
| `git_log` | 最近のコミット（最大50件） |
| `git_diff` | 未コミットの差分、`staged`、または `commit` 指定のコミット。`offset` / `limit` で分割取得 |
| `git_commit` | `paths` に挙げた変更ファイルだけをコミットする。メッセージの末尾に `Via: Local AI Studio MCP` を付ける |
| `git_fetch` | 設定済み remote を prune 付きで fetch する。remote・ブランチ引数は受け付けない |
| `git_pull` | 現在ブランチの upstream を fast-forward のみで pull する。作業ツリーが完全にクリーンなときだけ実行される |
| `git_push` | 現在ブランチを設定済みの送り先へ送る。`expected_head` に検証したコミットの完全なSHAを渡すと、違うときは送らない |

- `runtime`・`backup`・`ollama`・`.venv`・`.git` 以下、`api-key.txt`、`.env*`、`.sqlite3*`・`.pem`・`.key` などはコミットを拒否する。
- 接続用キーの値を含むファイルはコミットを拒否し、差分や状態の出力ではキーの値を伏せる。
- 他で `git add` 済みのファイルは、`paths` に入れない限りコミットに含めない。
- `paths` / `path` はワークスペースルート相対（`self` なら `local-ai-studio/` 相対で、
  リポジトリルート相対ではない）。状態・差分・ログもワークスペース配下に限定される
  （pull / revert のクリーン判定だけはリポジトリ全体）。
- `development` の `"git_tools"` で全体を、`"allow_git_commit"` でコミットだけ、`"allow_git_pull"` で fetch/pull を有効・無効にする。既定はいずれも `false`。有効にするときは config.local.json に書く（変更後は Studio を再起動）。状態は `get_development_health` の `git_tools_enabled` / `git_commit_enabled` / `git_pull_enabled` で確認できる。

## 10. 監督 AI 向け決定的パッチ（MCP 経由の正確な編集）

監督 AI が正確な編集内容を指定し、ローカルモデルを介さず候補へそのまま
適用する経路。MCP ツール `submit_supervisor_patch`、または
`submit_development_job` の `mode: "deterministic_patch"` で使う。
GitHub への push を介さず、ローカルの候補として編集・検証まで進められる。
v0.7.3 の `patch` モード（§1）とは別の経路である。

有効化はローカル設定の明示許可制（初期値無効）。

```json
"development": {
  "allow_deterministic_patch": true,
  "supervisor_patch_max_files": 32
}
```

- 引数: `goal`、`files`、`patches` が必須。`patches` はファイルごとに
  既存ファイルは `{"edits": [{"old": "...", "new": "..."}]}`（`old` は
  適用先内容に完全一致で 1 回だけ現れること）、新規ファイルは
  `new_files` に挙げて `{"content": "..."}`。`workspace`、
  `parent_job_id`、`client_request_id`、`test_profile`、`plan`、
  `acceptance` は任意（`plan` / `acceptance` 省略時は自動補完）。
- 返事の `project_instructions` に、その変更に効く指示書の場所と SHA-256 が入る。
  まだ読んでいなければ `read_workspace_source` で読み、合わない所を直して出し直す。
- チャットのAIが `submit_candidate_patch` か `git_commit` を使うときは、
  先に指示書を渡す。画面には「未実行（先に指示書を確認）」と出て、AIが続ける。
- `old` が1か所に決まらないときは、何も変えずにエラーを返す。
  - 何番目の編集か、見つからないのか複数あるのかを書く。
  - 同じファイルを読める接続には、近い行の番号・違う文字・今の中身も返す。
  - 直すときは、`old` に変える行だけを入れると、書き写しの誤りが減る。
  - 改行は `\n` でも `\r\n` でもよい。元のファイルの改行のまま書き出す。
- ファイルを消すときは、`deleted_files` に名前を挙げる（`patches` は不要）。
- 改名は、古い名前を `deleted_files`、新しい名前を `new_files` に入れる。
  `patches` には `{"from": "古い名前", "edits": []}` を書く。中身も直すなら
  `edits` に書く。
- 開発計画で消す・改名するときは、`patch` 方式の段階（§1）を使う。代替経路も
  `patch` 方式にする。
- 消す候補は、必ず差分を見て承認する。`auto_promote` と `remote` は使えない。
- ローカルモデルは一切使わない。`local_review: true` は拒否される。
  適用後は構文検査と、設定済みの回帰試験（自己ワークスペースの固定
  回帰、外部ワークスペースの固定テストプロファイル）まで回し、
  `needs_review` で止まる。結果の `model_used` は `false`。
- ファイル数・編集数の境界は設計ID H（通常モードは C）を参照する。設定名は `supervisor_patch_max_files`。
- `parent_job_id` には `needs_review` 候補に加え、候補がディスクに
  残っている `failed` ジョブも指定できる。候補が残っていない場合は
  明示エラーになる。
- 基準ずれの扱い: 親候補の基準から実ソースが変わっている場合、
  編集対象ファイルは現在の実ソースへ編集を適用する（`old` が実ソースに
  完全一致で 1 回だけ現れなければ明示エラーで停止）。編集対象でない
  継承ファイルは継承を落とし、古い候補で新しい実ソースを巻き戻さない。
  結果の `parent_reconciliation`（`superseded` / `dropped`）に記録される。
- 候補・正式反映の例外条件は設計ID A/H（全体共通.md）、認可はマルチユーザー詳細設計を参照。現行の秘密保護・編集境界は維持する。
- `get_development_health` の `deterministic_patch_enabled` と
  `supervisor_patch_max_files` で有効状態を確認できる。
- `deterministic_patch` は単発のジョブだけで使える。開発計画の段階では `patch` を使う。

## 11. タイムアウト・待機・失敗分類

採用設計は設計ID I。現在の実効値は設定・コード・状態取得で確認し、旧候補版の状態を現在値としない。

- Ollamaストリームの無通信タイムアウトの採用値は設計ID I（`studio/inference.py` の `MODEL_IDLE_TIMEOUT_SECONDS`）。
  現在のモデル状態と最終活動からの経過秒数を開発ジョブ詳細に表示する。
- GPU 待ち（`waiting_gpu`）、モデル準備・入力処理、生成中、モデル無応答を区別する。
  GPU 待ちをモデル無応答と誤分類しない。
- チャットのAIは、頼んだジョブが終わるまで待ってから続きをする。待つ間は経過秒数が出る。
  待つ時間の合計は `job_timeout_seconds` まで。AIの作業時間（既定300秒）には数えない。
- 作成中のジョブの差分は「作成中の途中経過」と出る。正式反映の前に、完成した差分を取り直す。
- GPU の順番を待った時間は、工程とジョブの期限に数えない。待ちの合計が
  `job_timeout_seconds` に達したら、`gpu_wait_timeout` で終わる。
- 失敗原因を分類して日本語で表示する: モデル無通信
  （`model_idle_timeout`）、役割別ステップ期限（`step_timeout`）、
  ジョブ全体の時間上限（`job_timeout`）、その他（`step_error`）。
  原因と手動復旧の案内を表示し、自動再試行や再起動後の自動再開は行わない。
- 初回モデル出力までの時間と、thinking / content のどちらが先に出たかの記録、
  試行単位の計測リセット（v0.8.0 候補分）も同じ候補群に含まれる。
  経緯は `local-ai-studio/CHANGELOG.md` を参照。

## 12. リモート開発方式 A / C / B

接続方式・隔離・固定操作・構築順は設計ID J（[外部プロジェクト開発方式.md](../設計/確定設計/外部プロジェクト開発方式.md)）、出口は設計ID O、認可条件はマルチユーザー設計を参照する。実装状態・実機確認は所管管理文書で確認する。

### 使い方（実装済み）

有効化はローカルconfigの `development.remote` のみ。初期値はすべて無効。
MCPからは変更できない。Web UI `/remote` の設定セクションから変更できるが、
**許可ネットワークからの直接アクセス、または admin ロールのユーザ
セッション（プロキシ経由含む）の場合だけ**許可する。候補の正式反映と
Web UI git 操作も同じゲートである。個別ユーザーの権限境界はマルチユーザー詳細設計に従う。許可範囲の実値は
ローカルconfigの `development.remote.config_allowed_networks` でのみ変更できる
（Web UIからは変更できない。公開ネットワークは指定できない）。既定は
`localhost` だけで、LAN・VPNから操作する場合は次のように明示し、再起動する。

```json
{"development": {"remote": {"config_allowed_networks": ["localhost", "192.0.2.0/24"]}}}
```

（`192.0.2.0/24` は例。設置先の範囲に置き換える。）
送信元IPは直接接続のもので判定し、`X-Forwarded-For` は信頼しない。
プロキシ経由の operator/chat セッションは、中継で送信元が localhost に
見えても拒否される（中継は署名付きマーカーで申告する）。未ログインは
従来どおり許可ネットワーク直接アクセスのみ。ユーザ管理だけは従来どおり
ローカル管理のみで、admin セッションのプロキシ経由でも変更できない。
既存の Bearer 認証も併せて必要で、画面では変更点を見てから保存する。変更は
`runtime/remote-settings-audit-YYYY-MM-DD.jsonl`（日次分割、保持期間は
`development.remote.audit_retention_days`、保持契約は設計ID Pを参照）へ記録される
（鍵パス・トークンは記録しない）。日付なしの旧形式ファイルは消さず追記もしない。
保存先は常に `config.local.json`（git 管理外のユーザ設定）だけで、
配布 `config.json` は読み取り専用として実行時に一切書き換えない。
既存の `config.local.json` の他項目を壊さないようマージし、
バックアップ（`config.local.json.bak-日時`、git 管理外、新しい10件まで残す）を作ってから
原子的に書き込む。配布側にだけ定義された SSH対象 / GitHubソースを
削除した場合は、`config.local.json` 側に墓標（`null`）を書いて
マージで復活しないようにする。保存後は再起動なしで反映される。
SSH秘密鍵はパスだけを扱い中身は読まない。

旧版で `config.json` へ書かれてしまったユーザ設定（`git pull` が
「Working tree is not clean」で止まる状態）は、移行ツールで
`config.local.json` へ移してから配布ファイルを復元する。ツールは
配布既定値との差分だけを移し、有効設定が変わらないことを検証してから
書き込む（値は表示せずキー名だけ出す）。`config.json` 自体は書かない。

```powershell
cd local-ai-studio
.\.venv\Scripts\python.exe migrate_config_local.py          # dry-run
.\.venv\Scripts\python.exe migrate_config_local.py --apply  # localへ書き込み
cd ..
git checkout -- local-ai-studio/config.json                 # 配布既定値を復元
```

古い `config.json.bak-*` はユーザ設定（鍵パス等）を含むため、移行確認後に
削除する（git 管理外にしてある）。
エージェントの登録・失効も同画面からでき、平文トークンは発行時に一度だけ表示される。
保持期間は同画面で変更できる。監査ログの保持契約・既定値は設計ID Pを参照する。

反映・却下・失敗から14日たった候補は、変えていない写しだけを自動で消す。

- 差分・変えたファイル・記録は残る。継承と、反映を元に戻す操作も使える。
- その候補のテストは動かせなくなる。もう一度確かめるときは、新しいジョブで作り直す。
- 日数は「共通設定」の「保持期間」で変える。前回消した量と、次の時刻も出る。

同画面の「監査ログ」では、他PCの操作・設定の変更・資源の割当・ログインと利用者の変更を、まとめて検索できる。GitHub検証用worktreeは
`worktree_retention_days`（既定7日、ソース個別指定が優先）で、最終更新から
期限を過ぎ、変更が残っておらず、実行中（lock中・明示active）でないものだけが
worktree作成時に自動削除される。エージェント（C）側は対象PC設定の
`worktree_retention_days`（既定7日）で、作成時刻から期限を過ぎ、検査実行中で
なく変更の残っていないものだけが起動時・作成時に自動削除される。
SSH（A）側も固定操作 `cleanup_expired_worktrees` とworktree作成時の自動実行で
同じ保持規則を適用する（SSHターゲット個別 `worktree_retention_days` が全体設定
より優先。dirty/locked/未登録/実行中/現在ジョブは除外し、削除失敗・判定不能は
失敗として明示する）。

```json
"remote": {
  "config_allowed_networks": ["localhost"],
  "allow_ssh": false,
  "ssh_targets": {"my-project": {"host": "target.example.invalid", "user": "dev",
    "key_file": "C:/keys/id_ed25519", "project_root": "/home/dev/my-project",
    "allowed": true, "test_profiles": {"default": {"commands": [["php", "-l", "index.php"]]}}}},
  "agent": {"enabled": false, "lease_seconds": 120},
  "allow_github_source": false,
  "github_sources": {"my-project": {"repository_root": "D:/repos/my-project",
    "worktree_root": "D:/repos/worktrees", "branch": "feat/work",
    "base_branch": "main", "allow_github_write": false,
    "github_repo": "owner/my-project"}}
}
```

- A: MCP `remote_status` で状態確認、`ssh_plan` でdry-run計画（何も送信しない）、
  `ssh_operation` で固定操作を1件実行する。基準SHAは `repo_state` で固定し、
  不一致の差分適用は拒否される。監査ログは `runtime/remote-audit-YYYY-MM-DD.jsonl`（保持契約は設計ID P）。
- C: エージェント登録・失効は Web UI `/remote` の設定セクション
  （許可ネットワーク直接アクセス、または admin ログイン時）から行う。登録と同時に
  配置バンドル（`client_agent.pyz`、設定、Windows/Linux用install/start/stop/status
  スクリプト、README、チェックサム）を生成でき、トークンは設定ファイル以外へ
  出さない。対象PCではユーザ権限の常駐登録（Windowsタスクスケジューラ／
  Linux systemd user）を使い、二重起動防止と日時付きログを持つ。検査プロセスは
  Windows Job Objectでツリーごと停止する。MCP `agent_submit_operation` で固定操作を
  投入し、`agent_list_jobs` / `agent_cancel_job` で確認・キャンセルする。
  チャットの開発接続で「エージェント」を選ぶと、そのPCのソースについて聞ける（読むだけ）。
  対象PC側は外向きHTTPSのみで、受信ポートは開けない。署名なし自動更新はしない。
- ジョブ本体への組み込み: 開発ジョブに任意の `remote`
  （`method: ssh|agent`、登録済み対象、固定テストプロファイル、必須 `base_sha`）を
  指定すると、候補生成後にサーバ側固定列
  `probe→repo_state→read_instructions→create_worktree→apply_files→run_checks→collect_diff→remove_worktree`
  を実行し、結果をジョブへ束縛する。任意操作列・任意コマンドは受け付けない。
  リモート不合格・未実施はジョブ失敗となり、`auto_promote` とは併用できない。
  GitHub方式は未コミット候補を適用できないため、push後の `github_verify_sha` を使う。
- データ所有者分離: チャット/プロジェクト/タスクはユーザ不変IDで所有者を記録し、
  非adminは自分のデータだけにアクセスできる。他人のIDは404で存在を漏らさない。
  持ち主の無い開発の記録は、管理者と共有資格に見える。チャットの引き継ぎはユーザー管理かローカル管理CLI
  （`assign-owner` / `assign-unowned`）の明示操作のみ。ユーザ管理自体は従来どおり
  ローカル管理のみで、adminセッションのプロキシ経由では変更できない。
- B: 作業ブランチはプロジェクトごとに1本固定（ソース設定 `branch`、例
  `feat/work`）で、機能ごとに増やさない。編集は監督AIのGitHub連携等で行い、
  PATは保存しない。MCP `github_verify_sha` で指定SHAを取得し、独立worktreeで
  固定テストプロファイルを実行する。結果はSHAとジョブIDに紐付き、未実施は
  合格にならない。出口実行は `github_exit_status`（状態確認）、
  `github_create_work_branch`（基底SHA固定・同名があれば停止）、
  `github_create_pull_request` / `github_merge_pull_request`（検証合格記録
  SHA+job_id と束縛、競合は自動解決せず停止、gh CLI 自身のログインを使用）、
  `github_delete_work_branch`（マージ済み証拠がある場合だけ、失敗は明示。
  次回は同名で作り直す）。書き込みはソース設定 `allow_github_write`
  （初期無効）+ `confirm=true` の二重ゲートで、`dry_run=true` は事前条件
  確認のみ。マージ後SHAの再検証と、対象PCへの反映（デプロイ）は別途行う。
- Web UI: `/remote` で対象・接続方式・ジョブ・検証結果・安全実行状態を確認し、
  許可範囲内の操作（dry-run、固定操作、ジョブ投入・キャンセル、SHA検証、B出口実行）と、
  設定管理（SSH/エージェント/GitHubの有効化・登録・失効）ができる。
  中継経由でも開けるが、ロール判定がかかり（chat不可、operatorは操作のみ）、
  設定管理は admin ログイン時だけ許可される。

安全機構: SSH・エージェントは固定操作のみ（任意シェル禁止）、パス脱出・秘密ファイル・
シンボリックリンク拒否、基準SHA固定、既存作業ツリー不変（独立worktree）、
タイムアウト・キャンセル、監査ログ（秘密情報は記録しない）、
未実施・失敗を成功扱いしない。

## 13. 試験

回帰試験は `local-ai-studio/tests/` の unittest（模擬 LLM / 模擬 GPU を含む）。
実行は開発ジョブの検証と同じく `local-ai-studio/` から `python -m unittest tests.test_x` とし、
テスト同士の参照は `from tests.<名前> import` と書く。`tests/` を起点に実行すると、
ジョブの検証だけで起きる失敗を見逃す。
作業ツリーの候補（汎用化・決定的パッチ・リモート方式・タイムアウト分類等）には
対応するテストファイルが追加されている。実機確認の項目・手順・結果は
[動作確認.md](../管理/動作確認.md) で管理する。
