# インストール・起動・フォルダ構成

> 役割: 新規導入と起動停止操作・配置の正本。文書体系は [INDEX.md](INDEX.md)。

## 必要なもの

- Windows 10 / 11（`curl.exe` と `tar.exe` が標準で入っている版）
- NVIDIA GPU とドライバー（VRAM 8 GB で確認）
- Python 3.11 以降（Python 3.13 で確認）
- 空き容量: 既定の3モデルで約 23 GB、Ollama 本体で約 2.3 GB（zip を残す場合はさらに約 1.7 GB）

## はじめかた

1. ルートの [setup.bat](../setup.bat) を実行する。次をまとめて行い、2回目以降は済んだ手順を飛ばす。PC 全体への導入や PATH の変更はしない。
   - `local-ai-studio\.venv` を作り、[requirements.txt](../local-ai-studio/requirements.txt) を入れる（Python は `py -3` → `python` の順に探す。別の Python を使うときは `setup.bat -Python <python.exe のパス>`）
   - Ollama の Windows 版 zip を GitHub の公式リリースから `ollama\bin` に取得し、SHA-256 を照合する（既定は動作確認した版。`setup.bat -OllamaVersion latest` で最新版）
   - 設定の `models` にあるモデルのうち、未取得のものを `ollama pull` する（`-SkipModels` で省略）
2. [start.bat](../start.bat) で起動し、ブラウザーで `http://127.0.0.1:8765/` を開く。Ollamaとアプリはウインドウなし（非表示）で起動し、ログは `runtime\logs` に日時付き・日次ファイル（`studio-YYYY-MM-DD.log` / `ollama-<ポート>-YYYY-MM-DD.log`、追記、14日保持）で出る。MCPゲートウェイのログは `runtime\mcp-gateway\logs\gateway-YYYY-MM-DD.log`。起動結果はバージョン付きで通知され、`runtime\logs\startup.log` にも日時付きで残る。失敗時もフォルダやウインドウは開かず、通知にログの場所が出る。従来どおりウインドウで見たい場合は `start.bat --foreground`。初回起動時に作られる `local-ai-studio\api-key.txt` の値を「APIキー設定」に入力する。
3. 停止は [stop.bat](../stop.bat)、再起動は [reboot.bat](../reboot.bat)。スクリプトから呼ぶときは `setup.bat` / `stop.bat` / `reboot.bat` に `--no-pause` を付けるとキー入力待ちをしない。

## 設定・接続

ユーザ設定の保存規約は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md)、具体的な設定・移行操作は [DEVELOPMENT.md](DEVELOPMENT.md) を参照する。外部接続および認証は [MCP_REMOTE.md](MCP_REMOTE.md) と [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md) を参照する。

## モデル取得（手動の場合の旧構成例）

```powershell
ollama pull qwen3.5:9b
ollama pull gemma4:12b
ollama pull hf.co/JetBrains/Mellum2.1-12B-A2.5B-Instruct-GGUF:Q4_K_M
```

上記は従来構成の例であり、現在利用するモデルは配布設定とローカル設定を確認する。通常は setup.bat で取得する。

## 更新・保全

既存環境の更新前にデータ・設定・稼働環境を保全する。バックアップ・復旧の対象と手順は [BACKUP_RESTORE.md](BACKUP_RESTORE.md)。旧版からの更新記録は [INDEX.md](INDEX.md) の旧版資料を参照する。過去の動作確認済み環境・容量は現行版の必要条件を保証しない。モデルの現行設定は配布設定とローカル設定、実際の稼働状態で確認する。

## フォルダ構成

| フォルダ | 内容 |
| --- | --- |
| [docs/](./) | 操作、開発、更新の説明と検証記録 |
| [local-ai-studio/](../local-ai-studio/) | アプリ本体と設定（会話 DB もここに作られる） |
| [local-ai-studio/tests/](../local-ai-studio/tests/) | 回帰テスト（`.venv\Scripts\python.exe -m unittest discover -s tests -t .`） |
| [local-ai-studio/tools/](../local-ai-studio/tools/) | バッチから呼ぶセットアップ・起動・停止・運用補助スクリプト |
| [localai-supervisor/](../localai-supervisor/) | Studio 本体と別に動く復旧ガード |
| `runtime/` | 稼働用ファイル（git 管理外）。接続キーは `runtime/keys/`、中継の証明書とログは `runtime/mcp-gateway/` |
| `ollama/` | プロジェクト専用の Ollama とモデル（git 管理外、setup.bat が作る） |
