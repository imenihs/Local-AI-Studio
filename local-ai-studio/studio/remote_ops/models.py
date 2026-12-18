"""リクエスト/結果のデータ構造。

役割: 固定操作の入出力をJSON直列化可能な形で表し、操作ごとの
引数検証を行う。自由形式コマンドを表現できない形にすることが
安全上の要点であり、params への command/argv 等の混入もここで拒否する。
未実施（not_executed）を成功と区別する不変条件もここで守る。
"""
import re
from dataclasses import dataclass, field

from .masking import mask_secrets, sha256_text, truncate_log
from .protocol import (MAX_FILE_BYTES, MAX_FILES_PER_OP, ErrorKind, Operation,
                       OpStatus, RemoteOpError)
from .validation import (validate_job_id, validate_profile_name,
                         validate_relative_path, validate_sha)

# --- リクエスト/結果のデータ構造 ------------------------------------------
# JSON直列化可能。未実施（not_executed）は成功と明確に区別する。
# 読み取りでは path だけ（content=None）、適用では content 必須という
# 使い分け。expected_sha256 / expect_absent は上書き前の前提条件で、
# 想定と違う既存ファイルを黙って潰さないための入口チェックになる。
@dataclass
class FilePayload:
    """One explicit file carried by read/apply operations."""

    path: str
    content: str = None            # None when only naming a file to read
    sha256: str = None             # hash of ``content`` when present
    expected_sha256: str = None    # apply: hash the worktree file must have
    expect_absent: bool = False    # apply: file must not exist yet

    # 出口は self（検証済みとしてそのまま使える）。content があれば
    # UTF-8バイト数で上限判定し、sha256 未指定なら計算して埋める。
    # 指定済みハッシュと食い違えば BASE_MISMATCH で止める（前提崩れ）。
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

    # JSON入口。未知キーは黙って捨てず拒否する。ただしパス・内容・
    # ハッシュの検証はここでは行わないため、使う側で validate() が必要。
    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) - {
                'path', 'content', 'sha256', 'expected_sha256', 'expect_absent'}:
            raise RemoteOpError('Invalid file payload')
        return cls(path=data.get('path'), content=data.get('content'),
                   sha256=data.get('sha256'),
                   expected_sha256=data.get('expected_sha256'),
                   expect_absent=bool(data.get('expect_absent', False)))


# 固定操作1件のリクエスト。operation は列挙型でしか表せず、自由形式
# コマンドの置き場所を持たない。生成（__post_init__）は型の正規化だけで、
# 引数の妥当性は validate() を通して初めて保証される。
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

    # 操作ごとの必須引数・上限・禁止キーをここで一括判定する関所。
    # paths / directory は検証済みの値へその場で正規化して書き戻す。
    # 不正は RemoteOpError（種別付き）で止め、部分的に通すことはしない。
    def validate(self):
        """Per-operation argument validation. Raises RemoteOpError."""
        op = self.operation
        if self.job_id is not None:
            validate_job_id(self.job_id)
        if self.base_sha is not None:
            validate_sha(self.base_sha)
        if op is Operation.LIST_FILES:
            if set(self.params) - {'directory', 'contains'}:
                raise RemoteOpError('list_files accepts directory and contains only')
            if 'contains' in self.params:
                terms = self.params['contains']
                if not isinstance(terms, list) or not 1 <= len(terms) <= 4 or any(
                    not isinstance(t, str) or not 2 <= len(t.strip()) <= 64 or not t.isprintable()
                    for t in terms):
                    raise RemoteOpError('contains requires 1-4 literal strings of 2-64 characters')
        if op is Operation.READ_FILES and set(self.params) - {'paths'}:
            raise RemoteOpError('read_files accepts paths only')
        # T-14: ページ取得・全文検索の引数検証。型は bool を int と
        # 誤認しないよう type() で厳密に見る。安全境界（秘密・symlink・
        # ルート外）は対象PC側と二重に強制する。
        if op is Operation.READ_FILE_PAGE:
            if set(self.params) - {'path', 'offset_bytes', 'limit_bytes'}:
                raise RemoteOpError(
                    'read_file_page accepts path, offset_bytes, limit_bytes only')
            if not isinstance(self.params.get('path'), str):
                raise RemoteOpError('read_file_page requires params.path')
            self.params['path'] = validate_relative_path(self.params['path'])
            offset = self.params.get('offset_bytes', 0)
            limit = self.params.get('limit_bytes', 16384)
            if type(offset) is not int or offset < 0:
                raise RemoteOpError('offset_bytes must be a non-negative integer')
            if type(limit) is not int or not 1 <= limit <= 65536:
                raise RemoteOpError('limit_bytes must be an integer 1-65536')
            self.params['offset_bytes'] = offset
            self.params['limit_bytes'] = limit
        if op is Operation.SEARCH_TEXT:
            if set(self.params) - {'terms', 'directory', 'max_hits', 'cursor'}:
                raise RemoteOpError(
                    'search_text accepts terms, directory, max_hits, cursor only')
            terms = self.params.get('terms')
            if not isinstance(terms, list) or not 1 <= len(terms) <= 4 or any(
                    not isinstance(t, str) or not 2 <= len(t.strip()) <= 64
                    or not t.isprintable() for t in terms):
                raise RemoteOpError(
                    'terms requires 1-4 literal strings of 2-64 characters')
            max_hits = self.params.get('max_hits', 50)
            if type(max_hits) is not int or not 1 <= max_hits <= 50:
                raise RemoteOpError('max_hits must be an integer 1-50')
            self.params['max_hits'] = max_hits
            if self.params.get('cursor') is not None and (
                    not isinstance(self.params['cursor'], str)
                    or len(self.params['cursor']) > 500):
                raise RemoteOpError('cursor must be a string up to 500 characters')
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
        # 適用は前提を最も厳しくする: 固定した base_sha、1件以上の
        # ファイル、重複パス禁止、各ファイルの上書き前提が必須。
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
        if op is Operation.CLEANUP_EXPIRED_WORKTREES:
            # 保持日数はローカルconfigだけで決める。paramsやfilesで
            # 削除範囲を広げたり対象を指定したりできないよう、引数は
            # 現在ジョブ除外用のjob_idだけに限る。
            if self.params:
                raise RemoteOpError(
                    'cleanup_expired_worktrees takes no params; retention '
                    'days come from local config only', ErrorKind.REFUSED)
            if self.files:
                raise RemoteOpError(
                    'cleanup_expired_worktrees takes no files',
                    ErrorKind.REFUSED)
        # No free-form command text may ride along in any operation.
        # 保持日数も同様に、どの操作でも呼び出し側から指定させない
        # （create_worktree時の自動破棄の範囲を広げさせないため）。
        for key in ('command', 'argv', 'shell', 'env',
                    'retention_days', 'worktree_retention_days'):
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


# 固定操作1件の結果。status が成否の正本で、exit_code や log の
# 有無から成功を推測しない。refused（送る前に拒否）と
# not_executed（実行されなかった）は failed とも区別して残す。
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

    # 文字列で来た operation / status / error_kind を列挙型へ戻し、
    # log の切り詰めと error_message の秘密マスクを生成時に必ず通す。
    # 異常応答でも結果オブジェクト自体は壊さず、後段で扱える形にする。
    def __post_init__(self):
        if isinstance(self.operation, str) and not isinstance(self.operation, Operation):
            self.operation = Operation(self.operation)
        if isinstance(self.status, str) and not isinstance(self.status, OpStatus):
            self.status = OpStatus(self.status)
        if isinstance(self.error_kind, str) and not isinstance(self.error_kind, ErrorKind):
            self.error_kind = ErrorKind(self.error_kind)
        self.log, truncated = truncate_log(self.log or '')
        self.log_truncated = bool(self.log_truncated or truncated)
        # 異常応答で型が崩れていても後段（監査エラー付与等）で落ちない。
        if not isinstance(self.data, dict):
            self.data = {}
        if not isinstance(self.file_hashes, dict):
            self.file_hashes = {}
        if self.error_message:
            self.error_message = mask_secrets(str(self.error_message))[:1000]

    # succeeded は SUCCEEDED のときだけ真。executed は「実際に走ったか」
    # で、成功・失敗・時間切れ・取消を含む。未実施を合格と読まない。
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

    # 遠隔側応答の入口。必須キー欠落や未知の列挙値は、操作の失敗では
    # なく PROTOCOL エラーとして区別する（応答形式そのものが壊れている）。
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
