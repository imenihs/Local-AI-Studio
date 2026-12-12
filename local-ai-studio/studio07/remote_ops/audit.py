"""監査ログ。

役割: リモート操作の開始/終了/拒否を、許可したメタデータのみで記録する。
ファイル本文・資格情報・鍵パスは記録しない。書込失敗時は例外を上げ、
呼び出し側が fail-closed（記録できない操作は実行しない）にできる形を保つ。
"""
import json
import threading
import time
from pathlib import Path

from .masking import mask_secrets
from .protocol import MAX_AUDIT_ENTRIES, Operation, OpStatus

# --- 監査ログ --------------------------------------------------------------
# 開始/終了/拒否を記録。本文・秘密・鍵パスは記録しない。
class AuditLog:
    """Append-only JSONL audit record of remote operations.

    Only whitelisted metadata is recorded (operation, job, outcome,
    duration, target SHA). File contents, request parameters, credentials
    and key paths are never written; free-text detail is masked and capped.
    With no ``path`` the entries are kept in memory (tests, dry runs).
    """

    def __init__(self, path=None, max_entries=MAX_AUDIT_ENTRIES):
        if type(max_entries) is not int or max_entries < 1:
            raise ValueError('max_entries must be a positive int')
        self.path = Path(path) if path else None
        self.entries = []
        self.max_entries = max_entries
        self._lock = threading.Lock()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event, operation, job_id=None, status=None,
               duration_ms=None, target_sha=None, target=None, detail=None):
        entry = {'ts': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                 'event': event,
                 'operation': operation.value if isinstance(operation, Operation)
                 else str(operation),
                 'job_id': job_id, 'target': target,
                 'status': status.value if isinstance(status, OpStatus) else status,
                 'duration_ms': duration_ms, 'target_sha': target_sha,
                 'detail': mask_secrets(detail)[:500] if detail else None}
        with self._lock:
            # ファイル書込を先に行う。失敗したら例外を上げ、メモリにも
            # 「記録済み」の幻影を残さない（呼び出し側は fail-closed）。
            if self.path:
                with self.path.open('a', encoding='utf-8') as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + '\n')
            self.entries.append(entry)
            # 長期稼働でもメモリが無限に増えないよう上限で頭打ちにする。
            excess = len(self.entries) - self.max_entries
            if excess > 0:
                del self.entries[:excess]
        return entry

    def started(self, request, target=None):
        return self.record('started', request.operation, request.job_id,
                           target=target, target_sha=request.base_sha)

    def finished(self, request, result, target=None):
        return self.record('finished', request.operation, request.job_id,
                           status=result.status, duration_ms=result.duration_ms,
                           target_sha=result.target_sha or request.base_sha,
                           target=target,
                           detail=result.error_message)

    def refused(self, request, message, target=None):
        return self.record('refused', request.operation, request.job_id,
                           status=OpStatus.REFUSED, target=target,
                           target_sha=request.base_sha, detail=message)
