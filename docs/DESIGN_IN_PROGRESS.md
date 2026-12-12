# 設計中

> 役割: 検討中・実装中の設計と工程チェックリストの管理。**現行の進捗記録**。
> 完了分は [DESIGN_RECORD.md](DESIGN_RECORD.md) へ移動する。文書一覧は [README.md](README.md)。

検討中・実装中の設計と、その工程の管理ファイルである。実装と検証が完了した項目は、内容を [DESIGN_RECORD.md](DESIGN_RECORD.md) へ移動し、ここからは削除する。やめた設計は [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) へ移す。進め方は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) を参照。

## 外部プロジェクト開発方式 A（SSH）・C（クライアントエージェント）・B（GitHub SHA 検証）

状態: 実装中（2026-12-13 開始）。作業ツリーに A（`studio07/remote_ops.py` /
`ssh_executor.py` / `remote_agent.py`）、C（`studio07/agent_server.py` /
`agent/client_agent.py`）、B（`studio07/github_source.py`）と MCP 入口
（`studio07/remote_service.py`、`remote_status` 等）が入っているが、
**実機検証は未了**であり、工程チェックは実機確認が済むまで付けない。
使い方は [DEVELOPMENT.md](DEVELOPMENT.md) §12 に追記予定。

Local AI Studio が外部プロジェクトを開発するときの実行方式を設計する。構築順は A → C → B。設計の前提は次のとおり固定する。

- 設計資料の追加・更新先は Local AI Studio プロジェクトのみ。外部プロジェクトに独自の文書体系を追加しない。
- 外部プロジェクトでは、そのプロジェクトの `CLAUDE.md` / `AGENTS.md` / `Agents.md`（編集対象の親ディレクトリ含む）を読み、その開発規約に従う。指示の SHA を記録し、矛盾・取得不能の場合は停止する。
- 3方式を別々に作らず、共通基盤（Source Adapter / Execution Adapter / 共通 Job 管理 / プロジェクト指示書管理 / Git・候補管理 / テスト結果・ログ / 認証・権限管理）を先に置く。既存の `studio07/jobs.py`、`workflows.py`、`integration.py` を活用し、全面作り直しはしない。
- 対象 PC への任意シェル実行は行わず、固定された操作だけを許可する。既存作業ツリーには触らず、独立した隔離領域へ差分を適用する。

設計書本体: [REMOTE_DEVELOPMENT_DESIGN.md](REMOTE_DEVELOPMENT_DESIGN.md)

### A: SSH 方式

LAN 内対象 PC へ SSH 接続し、指示書とソースを取得、ローカル LLM で改修、対象 PC の独立 worktree へ差分適用、対象 PC 上でテストし、差分と結果を回収する。SSH 鍵認証、専用の非 sudo 実行ユーザー推奨、初期は LAN 内限定、対象 PC に追加パッケージを入れず既存の SSH・Git・Python・PHP を利用する。

- [ ] A0: SSH 接続・環境調査（認証・接続確認）
- [ ] A1: リモートソース取得（指定ファイルと指示書を取得）
- [ ] A2: 隔離作業領域（既存作業ツリー不変）
- [ ] A3: 差分適用・検査（対象 PC 上で実行成功）
- [ ] A4: 障害・復旧（通信断・キャンセル・再開を確認）

### C: クライアントエージェント方式

A の実行機構を共通化してから開発する。対象 PC から Local AI Studio へ HTTPS 外向き接続のみで、対象 PC 側に受信ポートを開けない。PC ごとに認証・失効可能とし、ジョブの重複実行防止、再起動後の状態復旧、キャンセル・更新機能を持つ。エージェントは専用フォルダと専用 venv に収め、システムの Python やライブラリは変更しない。

- [ ] C1: Python エージェント（専用環境で起動）
- [ ] C2: HTTPS 通信（外向き接続・認証・失効）
- [ ] C3: Linux 実機（A と同じ試験を通過）
- [ ] C4: Windows 対応（Windows 実機試験）

### B: GitHub 直接編集方式

GitHub 上の作業ブランチを直接編集し、対象 PC が指定 SHA を取得して独立 worktree で実行・検証する方式。従来の「ローカル clone を編集して差分転送」案は却下済み（[REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) 参照）。編集主体は監督 AI の GitHub 連携であり、Local AI Studio は GitHub 認証情報を保存しない。`studio07/github_source.py` が指定 SHA の取得・一致検証・独立 worktree での固定チェック・結果の SHA 紐付けを担う（実装中、実機検証未了）。

- [ ] B1: 指定 SHA の取得と一致検証（実リポジトリで確認）
- [ ] B2: 独立 worktree での固定チェック実行と結果の SHA 紐付け（実機確認）

## 運用

- 工程が完了したらチェックを付け、実装と検証が終わった設計の内容は [DESIGN_RECORD.md](DESIGN_RECORD.md) へ移動する。移動した項目は本ファイルから削除する。
- 部分的に完了した場合は、完了部分だけを設計記録へ移し、残りの範囲を本ファイルに明記する。
- 設計方針を変更した場合は、旧方針を [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) に理由つきで記録してから本ファイルを更新する。
