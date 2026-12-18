"""固定操作プロトコルの語彙と上限。

役割: 操作名・状態・エラー種別と各種上限という、他モジュールが共有する
最小の定義だけを持つ。ここに検証や実行のロジックは置かない（循環importと
責務の肥大を避けるため）。上限は安全側の制約であり、緩める変更は
設計書と合わせて行うこと。
"""
from enum import Enum

# --- 上限（既存ローカルジョブの上限を踏襲） -------------------------------
MAX_FILES_PER_OP = 8          # design 4.4: 1 job, 8 explicit files
MAX_FILE_BYTES = 200_000      # design 3.2 / 4.4: 1 file, 200 KB
MAX_LIST_FILES = 500
MAX_LOG_CHARS = 12_000        # same tail cap as test_runner.py
MAX_PATH_CHARS = 400
MAX_PAGE_BYTES = 65_536       # T-14: 1ページ転送上限（調査予算とは別）
MAX_SEARCH_HITS = 50          # T-14: 検索一致の1回返却上限
MAX_AUDIT_ENTRIES = 1000      # メモリ内監査エントリの上限（古いものから落とす）


class Operation(str, Enum):
    """The fixed operation set (design 4.2, A-OP1..A-OP12)."""

    PROBE = 'probe'
    REPO_STATE = 'repo_state'
    READ_INSTRUCTIONS = 'read_instructions'
    LIST_FILES = 'list_files'
    READ_FILES = 'read_files'
    READ_FILE_PAGE = 'read_file_page'  # T-14 バイト単位ページ取得
    SEARCH_TEXT = 'search_text'        # T-14 全文検索（リテラル）
    CREATE_WORKTREE = 'create_worktree'
    APPLY_FILES = 'apply_files'
    RUN_CHECKS = 'run_checks'
    COLLECT_DIFF = 'collect_diff'
    REMOVE_WORKTREE = 'remove_worktree'
    CANCEL_CHECKS = 'cancel_checks'
    # 保持期限切れworktreeの自動破棄。保持日数はローカルconfig
    # （全体設定またはSSHターゲット個別設定）だけで決まり、呼び出し側は
    # 指定できない。job_idを渡した場合はそのジョブを現在ジョブとして除外する。
    CLEANUP_EXPIRED_WORKTREES = 'cleanup_expired_worktrees'


# Operations that only read the target; everything else writes or executes,
# but only inside the isolated worktree (never the existing working tree).
READ_ONLY_OPERATIONS = frozenset({
    Operation.PROBE, Operation.REPO_STATE, Operation.READ_INSTRUCTIONS,
    Operation.LIST_FILES, Operation.READ_FILES, Operation.COLLECT_DIFF,
    Operation.READ_FILE_PAGE, Operation.SEARCH_TEXT,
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
