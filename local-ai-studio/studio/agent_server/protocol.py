"""C方式プロトコルの語彙と結果の形。

役割: 固定操作名・ジョブ状態・エラー種別・上限と、結果dictの正規化。
任意コマンドを表現できない操作集合に閉じることが安全上の要点。
HTTP配線は持たず、統合時に integration.py 側で写像する前提。
"""
import hashlib
import json

OPERATIONS = (
    'probe', 'repo_state', 'read_instructions', 'list_files', 'read_files',
    'read_file_page', 'search_text',
    'create_worktree', 'apply_files', 'run_checks', 'collect_diff',
    'remove_worktree', 'cancel_checks',
)
JOB_STATUSES = ('pending', 'leased', 'running', 'done', 'failed', 'cancelled')
ERROR_KINDS = ('rejected', 'not_found', 'conflict', 'timeout', 'cancelled',
               'unavailable', 'execution_failed', 'unknown')
PROTOCOL_VERSION = 1

MAX_ARGS_BYTES = 1024 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024


class AgentError(ValueError):
    """kind付きのエラー。HTTP配線時にステータスへ写像する想定。"""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'))


def normalize_result(operation, result):
    """結果dictを共通の形に整える。不正な形は rejected。"""
    if not isinstance(result, dict):
        raise AgentError('rejected', 'result must be an object')
    ok = result.get('ok')
    if not isinstance(ok, bool):
        raise AgentError('rejected', 'result.ok must be a boolean')
    data = result.get('data') or {}
    if not isinstance(data, dict):
        raise AgentError('rejected', 'result.data must be an object')
    error = result.get('error')
    if ok:
        error = None
    else:
        if not isinstance(error, dict) or error.get('kind') not in ERROR_KINDS:
            error = {'kind': 'execution_failed',
                     'message': str((error or {}).get('message') or 'operation failed')}
        else:
            error = {'kind': error['kind'],
                     'message': str(error.get('message') or '')[:2000]}
    return {'operation': operation, 'ok': ok, 'data': data, 'error': error}


# 統合時に integration.py へ配線する想定エンドポイント（本モジュールでは未実装）。
# 認証は Authorization: Bearer <agent token> + X-Agent-Id: <agent_id>。
# 監督AI向けMCP共通キーとは経路・認証を分けること（設計書 §5.2/§5.3）。
ENDPOINT_PLAN = (
    'POST /api/v1/agent/poll        {wait_seconds, agent_version} -> {job|null}   (next_job)',
    'POST /api/v1/agent/heartbeat   {job_id?, lease_id?, agent_version} -> {cancel_requested, lease_expires_at}',
    'POST /api/v1/agent/jobs/{job_id}/running {lease_id} -> {job}                (mark_running)',
    'POST /api/v1/agent/jobs/{job_id}/result  {lease_id, result} -> {job}        (report_result)',
)
