# docs 文書一覧

> 役割: `docs/` 配下の索引。各文書の冒頭にも役割と現行/旧版の区別を明記する。

現在の状態: 稼働版は v0.10.0（2026-12-16 health確認）。外部プロジェクト汎用化、
監督 AI 決定的パッチ（auto_promote含む）、git fetch/pull/push、リモート開発方式
A/C/B、マルチユーザー第2段階（割当・予約・家族限定実行解禁）は実装済み。
A/C/B等の実効可否は対象登録とローカル設定に依存する。認証後本番画面の
通し確認は未実施。詳細は [DEVELOPMENT.md](DEVELOPMENT.md)「現在の状態」と
[MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md) §6.3。

## 現行仕様・運用

| ファイル | 役割 |
| --- | --- |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 開発ジョブ・候補方式・外部プロジェクト対応・MCP/REST・検証・VRAM の操作仕様の正本。A/C/B の使い方は §12 |
| [STUDIO.md](STUDIO.md) | チャット本体・資料・長期記憶/RAG・推論制御・クラウド連携の仕様 |
| [MCP_REMOTE.md](MCP_REMOTE.md) | 自宅サーバー経由の外部接続（Web UI / MCP / IDE）の構成・手順・キー管理 |
| [VSCODE.md](VSCODE.md) | VS Code / Continue 連携の設計・設定・API |
| [CLAUDE.md](../CLAUDE.md) | 開発手順・コーディング規約・Git運用（ローカル管理） |
| [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) | 開発規約の詳細手順・文書管理 |
| [PRODUCT_PRINCIPLES.md](PRODUCT_PRINCIPLES.md) | 製品の目的・価値・設計原則の正本 |
| [USAGE_SCENARIOS.md](USAGE_SCENARIOS.md) | 利用目的・ワークフロー・達成条件の正本。設計・検証の起点 |
| [INVENTORY_20261218.md](INVENTORY_20261218.md) | 2026-12-18棚卸し結果と優先順位 |
| [DESIGN_RECORD.md](DESIGN_RECORD.md) | 確定した詳細設計・採用理由・受入条件（実装前に確定） |
| [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) | 実装チェックリスト・進捗・残作業 |
| [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) | 採用しなかった設計案と理由 |
| [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md) | ドラフト設計・比較検討・未決事項（設計確定時に移動、旧進捗記録は移行対象） |
| [REMOTE_DEVELOPMENT_DESIGN.md](REMOTE_DEVELOPMENT_DESIGN.md) | リモート開発方式 A（SSH）/ C（エージェント）/ B（GitHub SHA 検証）の詳細設計（実装済み、有効化はローカル設定依存） |
| [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md) | 独立権限・ユーザー情報空間・開発資源割当・横断参照の詳細設計（§6.3まで確定・実装済み、§7以降は将来設計） |
| [VERIFICATION.md](VERIFICATION.md) | 検証方法・結果・未確認事項の記録。実装の状態は IMPLEMENTATION_STATUS.md で管理する |
| [../local-ai-studio/CHANGELOG.md](../local-ai-studio/CHANGELOG.md) | 変更履歴。候補版は「候補・未リリース」と明記し、バージョン番号は再考前提 |

## 旧版記録（`archive/` 配下）

旧版の記録は現行文書と混ざらないよう `docs/archive/` 配下にのみ置く。
`docs/` 直下にある文書はすべて現行文書である。旧版記録は当時の証跡として
保持するもので、現行仕様の根拠にはしない。矛盾する場合は現行文書が優先する。

| ファイル | 役割 |
| --- | --- |
| [archive/RELEASE_073.md](archive/RELEASE_073.md) | v0.7.3 の更新手順（`upgrade073.py`）と当時の仕様。更新手順など現行文書にない固有情報があるため削除せず保管。現行仕様と矛盾する場合は DEVELOPMENT.md が優先 |
| [archive/verification/](archive/verification/README.md) | v0.7.3 時点の検証証跡（テスト結果・受入記録）の保管場所。証跡自体は変更しない。現行の実機確認は [VERIFICATION.md](VERIFICATION.md) で管理する |

削除済み: `v07_design.md`（v0.7 初期の未実装設計案。実装が別形で確定したため
2026-12-13 に削除。経緯は [DESIGN_RECORD.md](DESIGN_RECORD.md)「旧文書の扱い」）。
