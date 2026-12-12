# verification（旧版検証記録）

> 役割: v0.7.3 時点の検証証跡の保管場所。`docs/archive/` 配下の
> **旧版記録**であり、現行文書ではない。
> 作業ツリー候補（汎用化・決定的パッチ・リモート方式 A/C/B・
> タイムアウト分類等）の検証結果ではない。現行仕様は
> [DEVELOPMENT.md](../../DEVELOPMENT.md)、文書一覧は [README.md](../../README.md)。

| ファイル | 内容 |
| --- | --- |
| `TEST_RESULTS.txt` | v0.7.3 統合版のパッケージ環境での回帰試験結果（52 件 PASS、模擬モデル/GPU。Windows 実機・GTX 1080・実 Ollama・Continue 実機・MCP トンネル再検出は未実施） |
| `acceptance-073-20261212-123902.jsonl` | 2026-12-12 の v0.7.3 受入確認記録（health、候補ジョブ、workflow、リモート MCP 切替等） |

証跡ファイル自体は当時の記録として変更しない。現行の実機確認の項目と
結果は [VERIFICATION.md](../../VERIFICATION.md) で管理し、本フォルダには
追加しない。
