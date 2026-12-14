# docs 文書一覧

> 役割: `docs/` 配下の索引。各文書の冒頭にも役割と現行/旧版の区別を明記する。

現在の状態: 稼働版は v0.7.3。リポジトリの作業ツリーには未リリース候補
（外部プロジェクト汎用化、v0.9.0 候補リベース、git_fetch/git_pull、
監督 AI 決定的パッチ、リモート開発方式 A/C/B 実装中）が入っている。
バージョン番号は再考前提。詳細は [DEVELOPMENT.md](DEVELOPMENT.md)「現在の状態」。

## 現行仕様・運用

| ファイル | 役割 |
| --- | --- |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 開発ジョブ・候補方式・外部プロジェクト対応・MCP/REST・検証・VRAM の操作仕様の正本。A/C/B の使い方は §12 末尾に追記予定 |
| [STUDIO.md](STUDIO.md) | チャット本体・資料・長期記憶/RAG・推論制御・クラウド連携の仕様 |
| [MCP_REMOTE.md](MCP_REMOTE.md) | 自宅サーバー経由の外部接続（Web UI / MCP / IDE）の構成・手順・キー管理 |
| [VSCODE.md](VSCODE.md) | VS Code / Continue 連携の設計・設定・API |
| [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) | 開発文書体系と設計→実装の進め方、ブランチ・承認ルールの正本 |
| [DESIGN_RECORD.md](DESIGN_RECORD.md) | 確定し実装された設計の記録 |
| [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) | 採用しなかった設計案と理由 |
| [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md) | 設計中・実装中の設計と工程チェックリスト（完了分は設計記録へ移動） |
| [REMOTE_DEVELOPMENT_DESIGN.md](REMOTE_DEVELOPMENT_DESIGN.md) | リモート開発方式 A（SSH）/ C（エージェント）/ B（GitHub SHA 検証）の詳細設計（実装中） |
| [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md) | 独立権限・ユーザー情報空間・開発資源割当・横断参照の詳細設計（候補・未反映） |
| [VERIFICATION.md](VERIFICATION.md) | 実機確認の項目・手順・結果記録。実装の状態は設計書側で管理し、本書では扱わない |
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
