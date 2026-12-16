# Local AI Studio

Windows PC の GPU で動かす、単一ユーザー用のローカル AI 作業環境。Ollama 上の複数モデル（Qwen・Gemma・Mellum）を使い分けるチャット Web UI、プロジェクト・ルール・資料の管理、VS Code（Continue）向けの OpenAI 互換 API、MCP サーバーを1つにまとめている。GTX 1080（8 GB）で動作を確認している。

## 必要なもの

- Windows 10 / 11（`curl.exe` と `tar.exe` が標準で入っている版）
- NVIDIA GPU とドライバー（VRAM 8 GB で確認）
- Python 3.11 以降（Python 3.13 で確認）
- 空き容量: 既定の3モデルで約 23 GB、Ollama 本体で約 2.3 GB（zip を残す場合はさらに約 1.7 GB）

## はじめかた

1. ルートの [setup.bat](setup.bat) を実行する。次をまとめて行い、2回目以降は済んだ手順を飛ばす。PC 全体への導入や PATH の変更はしない。
   - `local-ai-studio\.venv` を作り、[requirements.txt](local-ai-studio/requirements.txt) を入れる（Python は `py -3` → `python` の順に探す。別の Python を使うときは `setup.bat -Python <python.exe のパス>`）
   - Ollama の Windows 版 zip を GitHub の公式リリースから `ollama\bin` に取得し、SHA-256 を照合する（既定は動作確認した版。`setup.bat -OllamaVersion latest` で最新版）
   - 設定の `models` にあるモデルのうち、未取得のものを `ollama pull` する（`-SkipModels` で省略）
2. [start.bat](start.bat) で起動し、ブラウザーで `http://127.0.0.1:8765/` を開く。Ollamaとアプリはウインドウなし（非表示）で起動し、ログは `runtime\logs` に日時付き・日次ファイル（`studio-YYYY-MM-DD.log` / `ollama-<ポート>-YYYY-MM-DD.log`、追記、14日保持）で出る。MCPゲートウェイのログは `runtime\mcp-gateway\logs\gateway-YYYY-MM-DD.log`。起動結果はバージョン付きで通知され、`runtime\logs\startup.log` にも日時付きで残る。失敗時もフォルダやウインドウは開かず、通知にログの場所が出る。従来どおりウインドウで見たい場合は `start.bat --foreground`。初回起動時に作られる `local-ai-studio\api-key.txt` の値を「APIキー設定」に入力する。
3. 停止は [stop.bat](stop.bat)、再起動は [reboot.bat](reboot.bat)。スクリプトから呼ぶときは `setup.bat` / `stop.bat` / `reboot.bat` に `--no-pause` を付けるとキー入力待ちをしない。

## 設定

- 既定値は [local-ai-studio/config.json](local-ai-studio/config.json)（読み取り専用。実行時に書き換えない）。設置ごとの値は同じフォルダの `config.local.json`（git 管理外）に書くと、キー単位で上書きされる。Web UI の設定保存も常に `config.local.json` へ書く。旧版で `config.json` へ書かれた設定は `local-ai-studio/migrate_config_local.py` で移行できる（手順は [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)）。
- 外部（スマホ・外出先・ChatGPT・VS Code）から使うときは、HTTPS のリバースプロキシと自宅PCの中継を使う。手順は [docs/MCP_REMOTE.md](docs/MCP_REMOTE.md)。
- 操作と機能の説明は [docs/STUDIO.md](docs/STUDIO.md)、VS Code 連携は [docs/VSCODE.md](docs/VSCODE.md)、開発ジョブと MCP は [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

## 安全上の前提

- 単一ユーザー用。API キーを持つ人はすべての会話・資料にアクセスできる。共用サーバーや複数人での利用は想定していない。
- Studio 本体は `127.0.0.1` だけで待ち受ける。外部公開は中継（用途別の接続キー、送信元プロキシの限定、Origin 確認）を通す構成だけを想定している。
- 会話と添付はローカルの SQLite に暗号化せず保存する。バックアップも機密として扱う。
- 開発用の機能（git ツール、モデル出力の本文ログなど）は既定で無効。

## フォルダ構成

| フォルダ | 内容 |
| --- | --- |
| [docs/](docs/) | 操作、開発、更新の説明と検証記録 |
| [local-ai-studio/](local-ai-studio/) | アプリ本体と設定（会話 DB もここに作られる） |
| [local-ai-studio/tests/](local-ai-studio/tests/) | 回帰テスト（`.venv\Scripts\python.exe -m unittest discover -s tests -t .`） |
| [local-ai-studio/tools/](local-ai-studio/tools/) | バッチから呼ぶセットアップ・起動・停止・運用補助スクリプト |
| [localai-supervisor/](localai-supervisor/) | Studio 本体と別に動く復旧ガード |
| `runtime/` | 稼働用ファイル（git 管理外）。接続キーは `runtime/keys/`、中継の証明書とログは `runtime/mcp-gateway/` |
| `ollama/` | プロジェクト専用の Ollama とモデル（git 管理外、setup.bat が作る） |

## ライセンス

[MIT License](LICENSE)。同梱の MathJax（`local-ai-studio/static/tex-svg.js`）は Apache License 2.0（[MATHJAX-LICENSE](local-ai-studio/static/MATHJAX-LICENSE)）。
