"""C方式（クライアントエージェント）のサーバー側基盤: エージェント管理とジョブキュー。

設計書 docs/REMOTE_DEVELOPMENT_DESIGN.md §5 に対応するロジッククラス。
HTTPハンドラは持たない。統合時に integration.py 側で配線する想定
（想定エンドポイントはモジュール末尾の ENDPOINT_PLAN を参照）。

- エージェントはPCごとに登録し、個別に失効できる。認証トークンは
  発行時に一度だけ平文を返し、保存は SHA-256 ハッシュのみ。
  MCP共通キーとは独立した資格情報である。
- ジョブは固定操作集合 OPERATIONS のみ。任意コマンドは受け付けない。
- lease（期限付き貸出）で二重実行を防ぐ。lease期限切れジョブは
  attempts上限（既定3回）まで再貸出できるが、上限到達後は実行済みか
  不明として failed（unknown）で確定し、無限に再貸出しない。
  結果が記録済みの操作（operation_id）は再実行させない。
- エージェント失効後も、既にlease済みジョブの結果記録だけは受け付けて
  終端化する（新規貸出・投入・heartbeatは従来どおり拒否）。
- 永続化は SQLite（標準ライブラリのみ）。再起動後も状態を復旧する。

操作名と結果dictの形はA方式と共通の前提で、ここで自前定義する。
統合時に remote_ops.py 側と合わせること。

結果dictの形:
    {"operation": str, "ok": bool, "data": dict,
     "error": {"kind": str, "message": str} | None}
error.kind は rejected / not_found / conflict / timeout / cancelled /
unavailable / execution_failed / unknown のいずれか。

階層整理メモ: 実装は機能別サブモジュール（protocol / registry / queue /
results / storage / server）に分割し、本モジュールは従来の公開APIを
再exportする入口として残す。既存の import パスはそのまま使える。
"""

# 公開APIの再export（従来参照され得るprivate名も互換のため含む）。実装の所在が変わっても
# ``from studio07.agent_server import AgentServer`` 等は従来どおり動く。
from .protocol import (_canonical, _hash_token, ENDPOINT_PLAN, ERROR_KINDS,
                       JOB_STATUSES,
                       MAX_ARGS_BYTES, MAX_RESULT_BYTES, OPERATIONS,
                       PROTOCOL_VERSION, AgentError, normalize_result)
from .server import AgentServer

__all__ = [
    'ENDPOINT_PLAN', 'ERROR_KINDS', 'JOB_STATUSES', 'MAX_ARGS_BYTES',
    'MAX_RESULT_BYTES', 'OPERATIONS', 'PROTOCOL_VERSION', 'AgentError',
    'AgentServer', 'normalize_result',
]
