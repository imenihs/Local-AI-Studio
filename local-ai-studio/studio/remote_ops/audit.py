"""監査ログ。

役割: リモート操作の開始/終了/拒否を、許可したメタデータのみで記録する。
ファイル本文・資格情報・鍵パスは記録しない。書込失敗時は例外を上げ、
呼び出し側が fail-closed（記録できない操作は実行しない）にできる形を保つ。
ファイルは日次分割（``<stem>-YYYY-MM-DD.jsonl``）で、保持期間
（既定14日）を過ぎた日次ファイルだけを削除する。日付なしの旧形式
ファイルは既存ログとして消さず、追記もしない（retention.py 参照）。
"""
import threading
from datetime import datetime
from pathlib import Path

from ..retention import (DEFAULT_AUDIT_RETENTION_DAYS, append_daily_jsonl,
                         dated_log_path, validate_retention_days)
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

    def __init__(self, path=None, max_entries=MAX_AUDIT_ENTRIES,
                 retention_days=DEFAULT_AUDIT_RETENTION_DAYS, clock=None):
        if type(max_entries) is not int or max_entries < 1:
            raise ValueError('max_entries must be a positive int')
        # path は基準パス。実ファイルは日付付き（current_path）。
        self.path = Path(path) if path else None
        self.entries = []
        self.max_entries = max_entries
        self.retention_days = validate_retention_days(
            retention_days, 'audit_retention_days')
        # clock はテスト用の時刻注入。既定はローカル現在時刻。
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._lock = threading.Lock()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def current_path(self, moment=None):
        """当日の日次監査ファイルのパス（path 未指定なら None）。"""
        if not self.path:
            return None
        return dated_log_path(self.path, (moment or self._clock()).date())

    def record(self, event, operation, job_id=None, status=None,
               duration_ms=None, target_sha=None, target=None, detail=None):
        moment = self._clock()
        entry = {'ts': moment.strftime('%Y-%m-%dT%H:%M:%S%z'),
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
                # 日次ファイルへ追記し、保持期間切れだけを掃除する。
                append_daily_jsonl(self.path, entry, self.retention_days,
                                   moment=moment)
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
        detail = result.error_message
        # worktree自動破棄は「何を消したか」を監査に残す（ジョブIDは
        # 検証済み識別子のみで、ファイル本文や秘密は含まない）。
        cleanup = None
        data = getattr(result, 'data', None)
        if isinstance(data, dict):
            if request.operation is Operation.CLEANUP_EXPIRED_WORKTREES:
                cleanup = data
            elif isinstance(data.get('worktree_cleanup'), dict):
                cleanup = data['worktree_cleanup']
        if cleanup is not None:
            summary = ('worktree_cleanup status=%s removed=%s skipped=%d '
                       'retention_days=%s' % (
                           cleanup.get('status', result.status.value
                                       if isinstance(result.status, OpStatus)
                                       else result.status),
                           cleanup.get('removed', []),
                           len(cleanup.get('skipped', [])),
                           cleanup.get('retention_days')))
            detail = (detail + '; ' + summary) if detail else summary
        return self.record('finished', request.operation, request.job_id,
                           status=result.status, duration_ms=result.duration_ms,
                           target_sha=result.target_sha or request.base_sha,
                           target=target,
                           detail=detail)

    def refused(self, request, message, target=None):
        return self.record('refused', request.operation, request.job_id,
                           status=OpStatus.REFUSED, target=target,
                           target_sha=request.base_sha, detail=message)
