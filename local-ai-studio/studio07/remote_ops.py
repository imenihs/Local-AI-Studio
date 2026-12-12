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
"""
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath

# --- 上限（既存ローカルジョブの上限を踏襲） -------------------------------
MAX_FILES_PER_OP = 8          # design 4.4: 1 job, 8 explicit files
MAX_FILE_BYTES = 200_000      # design 3.2 / 4.4: 1 file, 200 KB
MAX_LIST_FILES = 500
MAX_LOG_CHARS = 12_000        # same tail cap as test_runner.py
MAX_PATH_CHARS = 400


class Operation(str, Enum):
    """The fixed operation set (design 4.2, A-OP1..A-OP11)."""

    PROBE = 'probe'
    REPO_STATE = 'repo_state'
    READ_INSTRUCTIONS = 'read_instructions'
    LIST_FILES = 'list_files'
    READ_FILES = 'read_files'
    CREATE_WORKTREE = 'create_worktree'
    APPLY_FILES = 'apply_files'
    RUN_CHECKS = 'run_checks'
    COLLECT_DIFF = 'collect_diff'
    REMOVE_WORKTREE = 'remove_worktree'
    CANCEL_CHECKS = 'cancel_checks'


# Operations that only read the target; everything else writes or executes,
# but only inside the isolated worktree (never the existing working tree).
READ_ONLY_OPERATIONS = frozenset({
    Operation.PROBE, Operation.REPO_STATE, Operation.READ_INSTRUCTIONS,
    Operation.LIST_FILES, Operation.READ_FILES, Operation.COLLECT_DIFF,
})


class OpStatus(str, Enum):
    SUCCEEDED = 'succeeded'
    FAILED = 'failed'              # executed, but did not succeed
    REFUSED = 'refused'            # rejected by validation / permission
    NOT_EXECUTED = 'not_executed'  # never ran (skipped, nothing to do, ...)
    TIMEOUT = 'timeout'
    CANCELLED = 'cancelled'


class ErrorKind(str, Enum):
    VALIDATION = 'validation'
    REFUSED = 'refused'            # permission / policy refusal
    UNREACHABLE = 'unreachable'    # connection failure
    AUTH = 'auth'                  # authentication / host-key failure
    BASE_MISMATCH = 'base_mismatch'
    TIMEOUT = 'timeout'
    CANCELLED = 'cancelled'
    REMOTE_ERROR = 'remote_error'
    PROTOCOL = 'protocol'          # malformed response from the target


class RemoteOpError(ValueError):
    """Validation/policy error carrying a machine-readable kind."""

    def __init__(self, message, kind=ErrorKind.VALIDATION):
        super().__init__(message)
        self.kind = kind


# --- 秘密マスク ------------------------------------------------------------
# ログ・監査・結果に鍵値らしき文字列を残さないための最終防衛線。
_SECRET_PATTERNS = [
    # PEM private key blocks
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----',
                re.S), '<redacted-private-key>'),
    # Authorization headers / bearer tokens
    (re.compile(r'(?i)\b(authorization\s*[:=]\s*)(?:bearer|basic|token)\s+\S+'),
     r'\1<redacted>'),
    (re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}'), 'Bearer <redacted>'),
    # key=value / key: value for secret-looking keys
    (re.compile(r'(?i)\b(api[-_]?key|access[-_]?token|auth[-_]?token|token|secret|'
                r'password|passwd|credential|private[-_]?key)\b(\s*[:=]\s*)'
                r'("[^"]*"|\'[^\']*\'|\S+)'),
     r'\1\2<redacted>'),
    # Well-known token shapes
    (re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b'), '<redacted>'),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), '<redacted>'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), '<redacted>'),
    (re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'), '<redacted>'),
]


def mask_secrets(text, extra_values=()):
    """Mask secret-looking strings. Extra exact values (known keys) first.

    Commit SHAs and SHA-256 hashes are intentionally left intact: they are
    the binding identifiers this protocol relies on, not secrets.
    """
    if not text:
        return text or ''
    out = str(text)
    for value in extra_values or ():
        if value and len(str(value)) >= 8:
            out = out.replace(str(value), '<redacted>')
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def truncate_log(text, limit=MAX_LOG_CHARS):
    """Return (masked, capped log text, truncated flag). Keeps the tail."""
    masked = mask_secrets(text or '')
    if len(masked) <= limit:
        return masked, False
    return masked[-limit:], True


def sha256_text(text):
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()


# --- パス検証 --------------------------------------------------------------
# 作業ルート外脱出（../・絶対パス・シンボリックリンク）と秘密ファイルを拒否。
# Aligned with git_tools.DENY_* and test_runner snapshot rules, plus the
# SSH-specific entries from design 4.6 (.ssh, credentials, key files).
DENY_PARTS = {'.git', '.ssh', 'runtime', 'backup', 'ollama', '.venv', 'venv',
              'secrets', 'credentials', '.localai-work', '__pycache__',
              'node_modules'}
DENY_NAMES = {'api-key.txt', 'config.json', 'config.local.json',
              'chats.sqlite3', '.netrc', '.npmrc', '.pypirc'}
DENY_SUFFIXES = ('.pem', '.key', '.pfx', '.p12', '.sqlite3', '.sqlite3-wal',
                 '.sqlite3-shm', '.sqlite3-journal', '.keystore')
_SECRET_NAME = re.compile(r'(secret|credential|password|api[-_]?key)', re.I)
_KEY_FILE = re.compile(r'^id_(rsa|ed25519|ecdsa|dsa)(\..*)?$', re.I)


def is_secret_path(path):
    """True when a relative path names a secret/runtime/generated file."""
    p = PurePosixPath(str(path).replace('\\', '/'))
    name = p.name.lower()
    if any(part.lower() in DENY_PARTS for part in p.parts):
        return True
    if name in DENY_NAMES or name.endswith(DENY_SUFFIXES):
        return True
    if name.startswith('.env'):
        return True
    if _KEY_FILE.match(name) or _SECRET_NAME.search(name):
        return True
    return False


def validate_relative_path(path):
    """Validate and normalize a target-relative POSIX path.

    Refuses absolute paths, ``..``/``.``/empty components, backslashes,
    drive letters, control characters, option-like leading dashes and
    secret files. Returns the normalized path string.
    """
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise RemoteOpError('Each path must be a non-empty string')
    if '\\' in path or '//' in path or path.startswith('./') \
            or '/./' in path or path.endswith('/.') or '\x00' in path \
            or any(ord(c) < 0x20 for c in path):
        raise RemoteOpError('Paths must be plain POSIX relative paths: ' + path)
    p = PurePosixPath(path)
    if (p.is_absolute() or ':' in path.split('/')[0] or path.startswith('-')
            or any(part in ('', '.', '..') for part in p.parts)):
        raise RemoteOpError(
            'Paths must be relative, without ".." or options: ' + path)
    if is_secret_path(path):
        raise RemoteOpError('Refusing secret, runtime or generated file: ' + path,
                            ErrorKind.REFUSED)
    return str(p)


def resolve_within_root(root, relative, must_exist=False):
    """Resolve ``relative`` under a local ``root``, refusing symlink escapes.

    Used by local adapters and tests; the remote agent performs the same
    check on the target. Every existing component must not be a symlink,
    and the resolved path must stay inside the resolved root.
    """
    rel = validate_relative_path(relative)
    root = Path(root).resolve()
    current = root
    for part in PurePosixPath(rel).parts:
        current = current / part
        if current.is_symlink():
            raise RemoteOpError('Refusing symbolic link in path: ' + relative,
                                ErrorKind.REFUSED)
    resolved = (root / rel).resolve()
    if not resolved.is_relative_to(root):
        raise RemoteOpError('Path escapes the working root: ' + relative,
                            ErrorKind.REFUSED)
    if must_exist and not resolved.exists():
        raise RemoteOpError('Path does not exist: ' + relative)
    return resolved


_JOB_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_PROFILE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_SHA = re.compile(r'^[0-9a-f]{40}$|^[0-9a-f]{64}$')


def validate_job_id(job_id):
    if not isinstance(job_id, str) or not _JOB_ID.match(job_id):
        raise RemoteOpError('job_id must be 1-64 chars of [A-Za-z0-9_-]')
    return job_id


def validate_profile_name(name):
    if not isinstance(name, str) or not _PROFILE_NAME.match(name):
        raise RemoteOpError('test profile name must be 1-64 chars of [A-Za-z0-9_-]')
    return name


def validate_sha(sha, field_name='base_sha'):
    if not isinstance(sha, str) or not _SHA.match(sha):
        raise RemoteOpError(field_name + ' must be a full hex commit SHA')
    return sha


# --- リクエスト/結果のデータ構造 ------------------------------------------
# JSON直列化可能。未実施（not_executed）は成功と明確に区別する。
@dataclass
class FilePayload:
    """One explicit file carried by read/apply operations."""

    path: str
    content: str = None            # None when only naming a file to read
    sha256: str = None             # hash of ``content`` when present
    expected_sha256: str = None    # apply: hash the worktree file must have
    expect_absent: bool = False    # apply: file must not exist yet

    def validate(self, require_content=False):
        validate_relative_path(self.path)
        if require_content and not isinstance(self.content, str):
            raise RemoteOpError('apply_files needs content for: ' + self.path)
        if self.content is not None:
            if len(self.content.encode('utf-8')) > MAX_FILE_BYTES:
                raise RemoteOpError('File exceeds %d bytes: %s'
                                    % (MAX_FILE_BYTES, self.path))
            digest = sha256_text(self.content)
            if self.sha256 is not None and self.sha256 != digest:
                raise RemoteOpError('Content hash mismatch for: ' + self.path,
                                    ErrorKind.BASE_MISMATCH)
            self.sha256 = digest
        if self.expected_sha256 is not None:
            if not re.fullmatch(r'[0-9a-f]{64}', self.expected_sha256):
                raise RemoteOpError('expected_sha256 must be a SHA-256 hex digest')
            if self.expect_absent:
                raise RemoteOpError('expected_sha256 and expect_absent conflict: '
                                    + self.path)
        return self

    def to_dict(self):
        return {'path': self.path, 'content': self.content,
                'sha256': self.sha256, 'expected_sha256': self.expected_sha256,
                'expect_absent': bool(self.expect_absent)}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) - {
                'path', 'content', 'sha256', 'expected_sha256', 'expect_absent'}:
            raise RemoteOpError('Invalid file payload')
        return cls(path=data.get('path'), content=data.get('content'),
                   sha256=data.get('sha256'),
                   expected_sha256=data.get('expected_sha256'),
                   expect_absent=bool(data.get('expect_absent', False)))


@dataclass
class OpRequest:
    """One fixed-operation request. ``params`` holds only validated values."""

    operation: Operation
    job_id: str = None
    base_sha: str = None           # pinned commit SHA, when relevant
    params: dict = field(default_factory=dict)
    files: list = field(default_factory=list)   # list[FilePayload]

    def __post_init__(self):
        if isinstance(self.operation, str) and not isinstance(self.operation, Operation):
            try:
                self.operation = Operation(self.operation)
            except ValueError:
                raise RemoteOpError('Unknown operation: %r' % (self.operation,),
                                    ErrorKind.REFUSED)
        self.files = [f if isinstance(f, FilePayload) else FilePayload.from_dict(f)
                      for f in (self.files or [])]
        self.params = dict(self.params or {})

    def validate(self):
        """Per-operation argument validation. Raises RemoteOpError."""
        op = self.operation
        if self.job_id is not None:
            validate_job_id(self.job_id)
        if self.base_sha is not None:
            validate_sha(self.base_sha)
        paths = self.params.get('paths')
        if paths is not None:
            if not isinstance(paths, list) or len(paths) > MAX_FILES_PER_OP:
                raise RemoteOpError('paths must list at most %d files'
                                    % MAX_FILES_PER_OP)
            self.params['paths'] = [validate_relative_path(p) for p in paths]
        if self.params.get('directory') is not None:
            self.params['directory'] = validate_relative_path(
                self.params['directory'])
        if op in (Operation.CREATE_WORKTREE, Operation.APPLY_FILES,
                  Operation.RUN_CHECKS, Operation.COLLECT_DIFF,
                  Operation.REMOVE_WORKTREE, Operation.CANCEL_CHECKS):
            if self.job_id is None:
                raise RemoteOpError(op.value + ' requires job_id')
        if op is Operation.CREATE_WORKTREE and self.base_sha is None:
            raise RemoteOpError('create_worktree requires a pinned base_sha')
        if op is Operation.APPLY_FILES:
            if self.base_sha is None:
                raise RemoteOpError('apply_files requires a pinned base_sha',
                                    ErrorKind.BASE_MISMATCH)
            if not 1 <= len(self.files) <= MAX_FILES_PER_OP:
                raise RemoteOpError('apply_files needs 1-%d files'
                                    % MAX_FILES_PER_OP)
            seen = set()
            for payload in self.files:
                payload.validate(require_content=True)
                if payload.path in seen:
                    raise RemoteOpError('Duplicate file: ' + payload.path)
                seen.add(payload.path)
                if payload.expected_sha256 is None and not payload.expect_absent:
                    raise RemoteOpError(
                        'apply_files needs expected_sha256 or expect_absent: '
                        + payload.path, ErrorKind.BASE_MISMATCH)
        if op is Operation.READ_FILES:
            if not paths:
                raise RemoteOpError('read_files requires params.paths')
        if op is Operation.READ_INSTRUCTIONS and paths is None:
            self.params['paths'] = []
        if op is Operation.RUN_CHECKS:
            validate_profile_name(self.params.get('profile'))
        # No free-form command text may ride along in any operation.
        for key in ('command', 'argv', 'shell', 'env'):
            if key in self.params:
                raise RemoteOpError('Free-form %r is not allowed in fixed '
                                    'operations' % key, ErrorKind.REFUSED)
        return self

    def to_dict(self):
        return {'operation': self.operation.value, 'job_id': self.job_id,
                'base_sha': self.base_sha, 'params': self.params,
                'files': [f.to_dict() for f in self.files]}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise RemoteOpError('Request must be a JSON object')
        return cls(operation=data.get('operation'), job_id=data.get('job_id'),
                   base_sha=data.get('base_sha'), params=data.get('params') or {},
                   files=data.get('files') or [])


@dataclass
class OpResult:
    """Outcome of one fixed operation.

    ``status`` distinguishes succeeded / failed / refused / not_executed /
    timeout / cancelled. Only ``succeeded`` means success; in particular a
    check that never ran is ``not_executed``, never a pass.
    """

    operation: Operation
    status: OpStatus
    exit_code: int = None
    duration_ms: int = None
    target_sha: str = None                 # HEAD / base SHA observed
    file_hashes: dict = field(default_factory=dict)  # path -> sha256
    log: str = ''
    log_truncated: bool = False
    error_kind: ErrorKind = None
    error_message: str = None
    data: dict = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.operation, str) and not isinstance(self.operation, Operation):
            self.operation = Operation(self.operation)
        if isinstance(self.status, str) and not isinstance(self.status, OpStatus):
            self.status = OpStatus(self.status)
        if isinstance(self.error_kind, str) and not isinstance(self.error_kind, ErrorKind):
            self.error_kind = ErrorKind(self.error_kind)
        self.log, truncated = truncate_log(self.log or '')
        self.log_truncated = bool(self.log_truncated or truncated)
        if self.error_message:
            self.error_message = mask_secrets(str(self.error_message))[:1000]

    @property
    def succeeded(self):
        return self.status is OpStatus.SUCCEEDED

    @property
    def executed(self):
        return self.status in (OpStatus.SUCCEEDED, OpStatus.FAILED,
                               OpStatus.TIMEOUT, OpStatus.CANCELLED)

    def to_dict(self):
        return {'operation': self.operation.value, 'status': self.status.value,
                'exit_code': self.exit_code, 'duration_ms': self.duration_ms,
                'target_sha': self.target_sha,
                'file_hashes': dict(self.file_hashes), 'log': self.log,
                'log_truncated': self.log_truncated,
                'error_kind': self.error_kind.value if self.error_kind else None,
                'error_message': self.error_message, 'data': self.data}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise RemoteOpError('Result must be a JSON object', ErrorKind.PROTOCOL)
        try:
            return cls(operation=data['operation'], status=data['status'],
                       exit_code=data.get('exit_code'),
                       duration_ms=data.get('duration_ms'),
                       target_sha=data.get('target_sha'),
                       file_hashes=data.get('file_hashes') or {},
                       log=data.get('log') or '',
                       log_truncated=bool(data.get('log_truncated')),
                       error_kind=data.get('error_kind'),
                       error_message=data.get('error_message'),
                       data=data.get('data') or {})
        except (KeyError, ValueError) as e:
            raise RemoteOpError('Malformed operation result: %s' % e,
                                ErrorKind.PROTOCOL)

    @classmethod
    def refused(cls, operation, message, kind=ErrorKind.REFUSED):
        return cls(operation=operation, status=OpStatus.REFUSED,
                   error_kind=kind, error_message=message)

    @classmethod
    def not_executed(cls, operation, message):
        return cls(operation=operation, status=OpStatus.NOT_EXECUTED,
                   error_message=message)


# --- 監査ログ --------------------------------------------------------------
# 開始/終了/拒否を記録。本文・秘密・鍵パスは記録しない。
class AuditLog:
    """Append-only JSONL audit record of remote operations.

    Only whitelisted metadata is recorded (operation, job, outcome,
    duration, target SHA). File contents, request parameters, credentials
    and key paths are never written; free-text detail is masked and capped.
    With no ``path`` the entries are kept in memory (tests, dry runs).
    """

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.entries = []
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
            self.entries.append(entry)
            if self.path:
                with self.path.open('a', encoding='utf-8') as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + '\n')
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


# --- dry-run計画 -----------------------------------------------------------
# 実行前に操作列と影響範囲を提示する。何も実行しない。
_IMPACT = {
    Operation.PROBE: ('read', '対象PCの環境（OS/Git/Python/PHP）を確認する'),
    Operation.REPO_STATE: ('read', 'ブランチ・HEAD・未コミット変更を確認する'),
    Operation.READ_INSTRUCTIONS: ('read', '対象プロジェクトの指示ファイルを読む'),
    Operation.LIST_FILES: ('read', '許可されたソース一覧を取得する'),
    Operation.READ_FILES: ('read', '明示ファイルを読み取る'),
    Operation.CREATE_WORKTREE: ('write-isolated',
                                '基準SHAから独立worktreeを作成する（既存作業ツリー不変）'),
    Operation.APPLY_FILES: ('write-isolated',
                            '候補ファイルをworktree内にのみ適用する'),
    Operation.RUN_CHECKS: ('execute-isolated',
                           'worktree内で固定テストプロファイルを実行する'),
    Operation.COLLECT_DIFF: ('read', 'worktreeの差分を回収する'),
    Operation.REMOVE_WORKTREE: ('write-isolated', 'worktreeを破棄する'),
    Operation.CANCEL_CHECKS: ('execute-isolated', '実行中の検査を停止する'),
}


@dataclass
class PlanStep:
    operation: Operation
    impact: str
    description: str
    paths: list = field(default_factory=list)
    mutates_existing_tree: bool = False   # invariant: always False

    def to_dict(self):
        return {'operation': self.operation.value, 'impact': self.impact,
                'description': self.description, 'paths': list(self.paths),
                'mutates_existing_tree': self.mutates_existing_tree}


@dataclass
class DryRunPlan:
    target: str
    base_sha: str
    steps: list = field(default_factory=list)

    def to_dict(self):
        return {'target': self.target, 'base_sha': self.base_sha,
                'dry_run': True,
                'steps': [s.to_dict() for s in self.steps]}

    def render(self):
        lines = ['dry-run plan for target %r (base_sha=%s); nothing is executed'
                 % (self.target, self.base_sha or 'unpinned')]
        for i, step in enumerate(self.steps, 1):
            suffix = ' [' + ', '.join(step.paths) + ']' if step.paths else ''
            lines.append('%d. %s (%s): %s%s' % (i, step.operation.value,
                                                step.impact, step.description,
                                                suffix))
        lines.append('既存作業ツリーへの書込: なし')
        return '\n'.join(lines)


def plan_for_requests(requests, target=None):
    """Build a dry-run plan from validated requests without executing them."""
    steps = []
    base_sha = None
    for request in requests:
        request.validate()
        base_sha = base_sha or request.base_sha
        impact, description = _IMPACT[request.operation]
        paths = list(request.params.get('paths') or [])
        paths += [f.path for f in request.files]
        steps.append(PlanStep(operation=request.operation, impact=impact,
                              description=description, paths=paths))
    return DryRunPlan(target=target, base_sha=base_sha, steps=steps)


def standard_plan(job_id, files, profile=None, base_sha=None, target=None,
                  remove_worktree=False):
    """Dry-run plan for the standard flow of design 4.5."""
    validate_job_id(job_id)
    paths = [validate_relative_path(p) for p in files]
    requests = [
        OpRequest(Operation.PROBE, job_id=job_id),
        OpRequest(Operation.REPO_STATE, job_id=job_id),
        OpRequest(Operation.READ_INSTRUCTIONS, job_id=job_id,
                  params={'paths': paths}),
        OpRequest(Operation.READ_FILES, job_id=job_id, params={'paths': paths}),
    ]
    if base_sha is not None:
        validate_sha(base_sha)
        requests.append(OpRequest(Operation.CREATE_WORKTREE, job_id=job_id,
                                  base_sha=base_sha))
        requests.append(OpRequest(
            Operation.APPLY_FILES, job_id=job_id, base_sha=base_sha,
            files=[FilePayload(path=p, content='', expect_absent=False,
                               expected_sha256='0' * 64) for p in paths]))
        if profile is not None:
            requests.append(OpRequest(Operation.RUN_CHECKS, job_id=job_id,
                                      base_sha=base_sha,
                                      params={'profile': profile}))
        requests.append(OpRequest(Operation.COLLECT_DIFF, job_id=job_id,
                                  base_sha=base_sha))
        if remove_worktree:
            requests.append(OpRequest(Operation.REMOVE_WORKTREE, job_id=job_id,
                                      base_sha=base_sha))
    return plan_for_requests(requests, target=target)
