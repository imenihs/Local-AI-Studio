"""GitHubSource本体（状態の所有と各責務モジュールの合成）。

役割:
- 状態（config / git実行ファイル / lock / fetch検証済みSHA集合 /
  検証記録）をここで一元的に所有し、責務ごとの操作をmixinとして
  合成する。取得・検証は git_fetch.py、worktree操作は
  worktree.py、固定チェックと監査記録は checks.py、入力検証は
  validation.py、設定は config.py が担う。
- mixin方式にしたのは、従来の単一クラス時代とメソッド解決・
  ロック・状態共有の挙動を変えずに責務だけを分けるためである。
  各mixinは独自の状態や __init__ を持たない。
- 公開APIはパッケージの __init__.py から再exportする。利用側は
  従来どおり `from studio07.github_source import GitHubSource`
  の形で使える。
"""
import shutil
import threading

from .checks import ChecksMixin
from .config import GitHubSourceConfig
from .git_fetch import GitFetchMixin
from .validation import (GitHubSourceError, _redact, validate_remote,
                         validate_japanese_commit_message)
from .worktree import WorktreeMixin


class GitHubSource(GitFetchMixin, WorktreeMixin, ChecksMixin):
    """指定SHAの取得・独立worktreeでの検証・監査記録を担う。

    push/merge/pull/checkout/commit等のmainや既存ツリーを変更する
    操作は意図的に存在しない。fetchは専用名前空間のref
    （refs/localai/github-source/<branch>）とFETCH_HEADだけを更新し、
    既存作業ツリー・現在のブランチには触らない。
    """

    def __init__(self, config):
        if not isinstance(config, GitHubSourceConfig):
            raise GitHubSourceError('GitHubSourceConfigを指定してください')
        self.config = config
        self.exe = shutil.which('git')
        self.lock = threading.Lock()
        # このプロセスでfetch検証済みのSHA。再起動後は作業ブランチref
        # の祖先であること、または再fetchで裏付け直す。
        self._fetched_shas = set()
        self._records = {}  # sha -> [検証記録, ...]（古い順）
        self._load_records()

    # --- 基本情報 -----------------------------------------------------
    def describe(self):
        """設定の要約（秘密情報は含まない）。未許可でも参照できる。"""
        cfg = self.config
        return {'branch': cfg.branch, 'remote': _redact(cfg.remote),
                'remote_kind': validate_remote(cfg.remote),
                'base_sha': cfg.base_sha, 'enabled': cfg.enabled,
                'allow_check_execution': cfg.allow_check_execution,
                'repository_root': str(cfg.repository_root),
                'worktree_root': str(cfg.worktree_root),
                'test_profiles': sorted(cfg.test_profiles),
                'verification_record_path': (
                    str(cfg.verification_record_path)
                    if cfg.verification_record_path else None)}

    @staticmethod
    def validate_commit_message(message):
        return validate_japanese_commit_message(message)

    def _require_enabled(self):
        if not self.config.enabled:
            raise GitHubSourceError(
                'GitHub検証連携は無効です（ローカル設定でenabledを有効化してください）')
        if not self.exe:
            raise GitHubSourceError('git実行ファイルが見つかりません')
