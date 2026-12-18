# Local AI Studio 文書 INDEX（唯一の参照入口）

**このファイルを最初に読む。** 作業の目的に応じて必要な正本を辿る。すべての資料を一律に読むことや、一覧以外の追加調査を禁止することはしない。

## 正本と参照先

同じ情報の正本を複数に作らない。ここは参照関係と設計ID台帳の正本であり、各設計・状態・検証結果そのものは下記の所管文書を正とする。

| 文書 | 責務 |
| --- | --- |
| [PRODUCT_PRINCIPLES.md](PRODUCT_PRINCIPLES.md) | 製品の目的・価値・設計原則 |
| [USAGE_SCENARIOS.md](USAGE_SCENARIOS.md) | 利用目的・ワークフロー・達成条件 |
| [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) | 開発規約・コーディング・Git・工程管理 |
| [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md) | ドラフト設計・未決事項 |
| [DESIGN_RECORD.md](DESIGN_RECORD.md) | 確定設計・採用理由・受入条件（個別詳細設計への参照を含む） |
| [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) | 実装チェックリスト・根拠・残作業 |
| [VERIFICATION.md](VERIFICATION.md) | 動作確認チェックリスト・検証証跡 |
| [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) | 却下案・理由・再検討条件 |

初回起票から確定・実装・動作確認・却下まで不変IDを使う。規約は DEVELOPMENT_PROCESS.md を参照する。
README.md は本INDEXへの案内のみ。リポジトリ直下の CLAUDE.md はGit管理する開発者・AI向けの導入概要（製品・仕組み・環境・作業の全体像）とし、詳細の参照先は本INDEXに一本化する。具体的な規約・条件・仕様値・現在の工程状態を概要に複製しない。

## 個別設計・操作仕様

| 文書 | 所管 |
| --- | --- |
| [INSTALLATION.md](INSTALLATION.md) | 導入・起動停止・フォルダ配置 |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 開発ジョブ・候補・MCP/REST・検証・VRAMの個別操作仕様 |
| [STUDIO.md](STUDIO.md) | チャット・資料・長期記憶/RAG・推論・クラウド連携の個別仕様 |
| [CHAT_AGENT_DESIGN.md](../local-ai-studio/docs/CHAT_AGENT_DESIGN.md) | チャット内ツール・承認・実行・継続文脈の詳細設計 |
| [UI_LAYOUT.md](../local-ai-studio/docs/UI_LAYOUT.md) | UIの入口・配置・分類の詳細設計 |
| [MCP_REMOTE.md](MCP_REMOTE.md) | 外部接続・MCP構成 |
| [VSCODE.md](VSCODE.md) | IDE連携 |
| [REMOTE_DEVELOPMENT_DESIGN.md](REMOTE_DEVELOPMENT_DESIGN.md) | A/C/B接続方式の詳細設計 |
| [REMOTE_UX_DESIGN.md](REMOTE_UX_DESIGN.md) | 外部開発画面UX詳細設計 |
| [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md) | 独立権限・情報空間・開発資源割当の詳細設計（設計済みと未決範囲を区別） |
| [CAPABILITY_AUTH_DESIGN.md](CAPABILITY_AUTH_DESIGN.md) | D/M/N/ADの機能別公開・主体/対象/操作認可・承認・移行の確定設計 |
| [EXECUTION_CAPABILITIES_DESIGN.md](EXECUTION_CAPABILITIES_DESIGN.md) | A/C/E/H/J/O/V/Y/AKの対象・実行契約・取得・候補・Git・検証の確定設計 |
| [AUTONOMOUS_WORK_DESIGN.md](AUTONOMOUS_WORK_DESIGN.md) | B/C/G/K/I/T/ADの可変作業セッション・専門委任・文脈/予算の確定設計 |
| [BACKUP_RESTORE.md](BACKUP_RESTORE.md) | バックアップ・復元 |
| [LOCAL.md](LOCAL.md) | 設置固有情報（ローカル専用・Git管理外） |
| [../local-ai-studio/CHANGELOG.md](../local-ai-studio/CHANGELOG.md) | リリース変更履歴（設計や実装状態の正本ではない） |
| [AGENT_HANDOFF.md](AGENT_HANDOFF.md) | 引継ぎ情報（過去の記録。最新状態は所管の管理文書で確認） |

稼働バージョン、権限・接続可否、実行状態はその時点のステータスと設定を取得して確認する。旧版や候補記録の版番号を現在値とみなさない。
2026-12-18の [棚卸し記録](INVENTORY_20261218.md) は当時の証跡。課題はドラフト／実装／確認管理へ移管済みであり、棚卸し記録を現在の状態管理には用いない。
旧版・過去の証跡は [archive/](archive/) とGit履歴を参照する。旧リリース・旧試験は [archive/RELEASE_073.md](archive/RELEASE_073.md)・[archive/verification/](archive/verification/) に集約する。旧文書が現行仕様と矛盾する場合は所管の現行正本を優先し、不一致を調査する。

## 不変設計ID台帳

採番・並べ替え・不変IDの規約は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) §2 を正とする。本台帳は採番済みIDの正本。
ここにはIDと識別用名称だけを持ち、採否・実装・確認状態は所管文書に置く。移管時に既存設計・課題に対し一度だけ採番した。次回の起票は末尾の次の未使用IDから行う。

| 設計ID | 識別用名称 |
| --- | --- |
| A | 候補ソース・承認・反映管理 |
| B | ジョブ状態・ワークフロー |
| C | モデル役割・委任 |
| D | MCP公開範囲 |
| E | ワークスペース登録 |
| F | ソース構造 |
| G | 外部プロジェクト指示書 |
| H | 監督AI決定的パッチ |
| I | 時間管理・失敗分類・版管理 |
| J | 外部開発SSH/エージェント |
| K | 旧指示矛盾検出・データ所有者分離 |
| L | 起動・運用品質 |
| M | 独立権限・マルチユーザー情報空間 |
| N | 外部プロジェクト開発画面UX |
| O | GitHub出口設計 |
| P | 監査ログ保持 |
| Q | 日本語コメント |
| R | 機能単位のソース分割 |
| S | 文書体系・同期 |
| T | AI主導調査・推論基盤 |
| U | 候補棚卸し・却下理由 |
| V | ソース・文書のサイズ境界 |
| W | 設定・公開物の分離 |
| X | ブランチ・main統合 |
| Y | 固定テストプロファイルの実効確認 |
| Z | 変更履歴・版管理整理 |
| AA | バックアップ・復元 |
| AB | モデル更新 |
| AC | 画像・ファイル添付 |
| AD | 実モデル・チャット・推論・外部接続 |
| AE | IDE連携 |
| AF | 全回帰・環境差検証 |
| AG | 旧固定ロール全閲覧案 |
| AH | 所有者列だけで完全分離する案 |
| AI | GitHub従来clone編集案 |
| AJ | 外部へ固有文書体系持込み案 |
| AK | 対象PC任意シェル案 |
| AL | 既存作業ツリー直接適用案 |
| AM | 全面作り直し案 |

## 移管時の注意

旧記録を現行の実装完了・検証合格に読み替えない。旧状態の再照合は IMPLEMENTATION_STATUS.md、未確認項目は VERIFICATION.md で管理する。移管前の原文は直前Git履歴に残る。新規の採番・工程状態更新は関係文書と同じ変更に含める。
