# バックアップ・復旧手順（2026-12-16 担当V）

## 現状点検の結論

- 既存の保全は 0.7.3 移行前の手作業スナップショット
  （`backup/local-ai-studio-backup-before-073-*`）のみで、現行 DB・
  設定・承認待ち候補の定期バックアップと復旧手順は無かった。
- 監査ログ（90日）と worktree（7日）の保持期限は
  `local-ai-studio/studio/retention.py` にあるが、バックアップ自体の
  保持・検証は未整備だった。本書と `studio/backup.py` で補う。

## 何が守られ、何が守られないか

| 対象 | 扱い |
| --- | --- |
| `local-ai-studio/chats.sqlite3`（チャット・ジョブ・ユーザー等） | sqlite online backup で複写し integrity_check 済み |
| `config.json` / `config.local.json` | JSON 検証のうえ複写。**config.local.json を含むためバックアップ先自体を秘密情報として扱う** |
| 承認待ち候補（`dev_jobs.status='needs_review'` の `.localai-work/<id>/`） | manifest / promotion / candidate 配下を保全（上限 5000 ファイル・200MB、超過は skipped 記録） |
| 統合済み・失敗候補 | 含めない（git 履歴と DB 記録で足りる） |
| 秘密鍵（`api-key.txt`、`runtime/keys/`、OAuth 署名鍵等） | **複写しない**。復旧時は再発行し、接続側（Muse コネクタ等）を再登録する |
| ソースコード | 含めない。git（`feat/external-workspace` を push 済みであること）が正本 |
| 添付・アップロード実体 | 現行実装の保存先が DB 外にある場合は対象外。追加する場合は allowlist へ明示的に足すこと |

## バックアップ作成

アプリ稼働中でもよい（DB は online backup）。保存先はアプリ
ディレクトリの外（別ドライブ／別 PC への複写が望ましい）。
作成時に全ファイルの SHA-256 manifest と検証を通し、失敗した
作成物は残らない。既定で保持 14 日・最新 3 件は期限切れでも残す。

```powershell
cd 'D:\program\python\Local AI Studio\local-ai-studio'
.venv\Scripts\python.exe -m studio.backup --dest 'D:\backup\local-ai-studio' create
.venv\Scripts\python.exe -m studio.backup --dest 'D:\backup\local-ai-studio' list
.venv\Scripts\python.exe -m studio.backup --dest 'D:\backup\local-ai-studio' verify 'D:\backup\local-ai-studio\localai-backup-YYYYMMDD-HHMMSS'
```

### Web UI・定期実行（担当Y）

`/remote` の管理メニュー「バックアップ」で、保存先・保持期限
（最新 keep_min 件の保護を明示）・次回定期実行・直近の成否を確認し、
確認付きで手動作成できる。表示・作成は admin ロールでログインした
場合、または許可ネットワークからの直接アクセスのみ。

保存先は `local-ai-studio/config.local.json`（git 管理外）で指定する。
**未指定・不正な設定では作成せず、明示エラーで知らせる**
（既定の場所へ勝手に書かない）。変更は再起動なしで反映され、
定期実行は最大60秒で新しい設定を拾う。

```json
{
  "backup": {
    "destination": "D:/backups/local-ai-studio",
    "retention_days": 14,
    "keep_min": 3,
    "schedule_interval_hours": 24
  }
}
```

- `destination`: アプリフォルダ外の絶対パス（必須）。
- `retention_days` / `keep_min`: 既定 14 日・最新 3 件保護。
- `schedule_interval_hours`: 既定 24 時間ごと、0 で定期実行なし。
  アプリ内スレッドで実行し、手動作成と重なれば二重作成しない。
  失敗しても次回（間隔後）に再試行し、直近の失敗は画面に残る。
  アプリ停止中は実行されないため、長期間止める場合は上記 CLI を
  タスクスケジューラ等で日次実行する運用も併用できる。
- CLI の保持だけ変える場合は `--retention-days` / `--keep-min`、
  掃除を止める場合は `--no-prune`。

## 復旧

1. アプリと MCP ゲートウェイを停止する（稼働中の DB 置換はしない）。
2. 対象バックアップを `verify` する。通らないものからは復旧しない
   （restore 自体も検証を通らないと実行を拒否する）。
3. まず dry-run で計画を見る（`--confirm` 無し）。
4. `--confirm` 付きで実行する。現行 DB・設定は
   `local-ai-studio/.pre-restore-<時刻>/` へ退避されてから置き換わる。
   既存の候補ディレクトリは上書きされず skipped として報告される。
5. 鍵類を再発行し、接続側を再登録する。config.local.json の
   設置固有値（公開 URL・許可ネットワーク・権限フラグ）が現行の
   意図と合っているか確認する。古い設定で権限が広がっていないか
   特に `development.allow_*` を見る。
6. アプリを起動し、ヘルス（バージョン・active_jobs）とチャット・
   承認待ち候補の一覧が戻っていることを確認する。問題があれば
   停止して `.pre-restore-<時刻>/` から手で戻す。

```powershell
.venv\Scripts\python.exe -m studio.backup --dest 'D:\backup\local-ai-studio' restore 'D:\backup\local-ai-studio\localai-backup-YYYYMMDD-HHMMSS'
.venv\Scripts\python.exe -m studio.backup --dest 'D:\backup\local-ai-studio' restore 'D:\backup\local-ai-studio\localai-backup-YYYYMMDD-HHMMSS' --confirm
```

## 注意

- バックアップ先を git 管理下や公開フォルダへ置かない
  （config.local.json とチャット DB を含む）。
- 復旧は DB 全体を巻き戻す。バックアップ以降のチャット・ジョブ
  記録は失われる。部分復旧が必要な場合は DB を別名で取り出して
  手作業で移すこと。
- 検証は「複写が壊れていない」ことの確認であり、復旧訓練の代わり
  にはならない。四半期に一度、別フォルダへ restore して起動確認
  するのが望ましい（未実施）。
