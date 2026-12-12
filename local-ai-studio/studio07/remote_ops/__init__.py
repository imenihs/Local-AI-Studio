"""Common fixed-operation protocol for remote development (A: SSH, later C: agent).

Design: docs/REMOTE_DEVELOPMENT_DESIGN.md sections 2, 3.2 and 4.2.

This module is transport-independent. It defines the *only* operations a
remote target may be asked to perform, the request/result data structures
(JSON serializable), path and secret-file validation shared by every
adapter, secret masking for logs, an audit log, and dry-run plan building.

Safety rules carried over from the existing local mechanisms
(git_tools.py / test_runner.py / project_instructions.py):

- Fixed operations only. No arbitrary shell command is ever represented
  here; a job may only name an operation and supply validated arguments.
- Relative POSIX paths only. Absolute paths, ``..`` escapes, drive
  letters, option-like leading dashes and symlink escapes are refused.
- Secret files (.env, api-key.txt, *.pem, id_rsa, ...) are refused for
  both reading and writing.
- "Not executed" is a distinct outcome and is never reported as success
  (``OpResult.succeeded`` is true only for ``OpStatus.SUCCEEDED``).
- Logs are length-capped and masked for secret-looking strings before
  they are stored or returned.

階層整理メモ: 実装は機能別サブモジュール（protocol / masking / validation /
models / audit / planning）に分割し、本モジュールは従来の公開APIを
再exportする入口として残す。既存の import パスはそのまま使える。
"""

# 公開APIの再export（従来参照され得るprivate名も互換のため含む）。実装の所在が変わっても
# ``from studio07.remote_ops import OpRequest`` 等は従来どおり動く。
from .audit import AuditLog
from .masking import _SECRET_PATTERNS, mask_secrets, sha256_text, truncate_log
from .models import FilePayload, OpRequest, OpResult
from .planning import _IMPACT, DryRunPlan, PlanStep, plan_for_requests, standard_plan
from .protocol import (MAX_AUDIT_ENTRIES, MAX_FILE_BYTES, MAX_FILES_PER_OP,
                       MAX_LIST_FILES, MAX_LOG_CHARS, MAX_PATH_CHARS,
                       READ_ONLY_OPERATIONS, ErrorKind, Operation, OpStatus,
                       RemoteOpError)
from .validation import (_JOB_ID, _KEY_FILE, _PROFILE_NAME, _SECRET_NAME, _SHA,
                         DENY_NAMES, DENY_PARTS, DENY_SUFFIXES,
                         is_secret_path, resolve_within_root, validate_job_id,
                         validate_profile_name, validate_relative_path,
                         validate_sha)

__all__ = [
    'AuditLog', 'DENY_NAMES', 'DENY_PARTS', 'DENY_SUFFIXES', 'DryRunPlan',
    'ErrorKind', 'FilePayload', 'MAX_AUDIT_ENTRIES', 'MAX_FILE_BYTES',
    'MAX_FILES_PER_OP', 'MAX_LIST_FILES', 'MAX_LOG_CHARS', 'MAX_PATH_CHARS',
    'OpRequest', 'OpResult', 'OpStatus', 'Operation', 'PlanStep',
    'READ_ONLY_OPERATIONS', 'RemoteOpError', 'is_secret_path', 'mask_secrets',
    'plan_for_requests', 'resolve_within_root', 'sha256_text', 'standard_plan',
    'truncate_log', 'validate_job_id', 'validate_profile_name',
    'validate_relative_path', 'validate_sha',
]
