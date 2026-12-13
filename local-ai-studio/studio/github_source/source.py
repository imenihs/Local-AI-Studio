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
  従来どおり `from studio.github_source import GitHubSource`
  の形で使える。
"""
import shutil
import threading

from .checks import ChecksMixin
from .config import GitHubSourceConfig
from .git_fetch import GitFetchMixin
from .validation import (GitHubSourceError, _redact, normalize_sha,
                         validate_branch_name, validate_remote,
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


    def exit_plan(self, branch, base_sha, job_id, base_branch='main'):
        """B方式の出口計画 (dry-run)。何も実行せず固定手順だけを返す。

        ブランチ作成→編集→PR→レビュー→マージ→ブランチ削除→再検証の
        順序と、各段階の実行主体・失敗時の扱いを明示する。競合は
        自動解決せず、人の判断で止める。push/merge等の実行はここでは
        行わない (GitHub側操作は承認付きの別経路)。
        """
        branch = validate_branch_name(branch)
        if branch in ('main', 'master') or branch == base_branch:
            raise GitHubSourceError('作業ブランチに基底ブランチ名は使えません: ' + branch)
        base = normalize_sha(base_sha, 'base SHA')
        steps = [
            {'step': 'create_branch', 'actor': 'github',
             'detail': f'基底SHA {base} から作業ブランチ {branch} を作成する',
             'on_failure': '同名ブランチがあれば上書きせず停止し、判断を仰ぐ'},
            {'step': 'edit', 'actor': 'supervisor',
             'detail': '作業ブランチへ決定的パッチで編集し、機能ごとにコミットする',
             'on_failure': 'コミット単位で revert して戻す'},
            {'step': 'verify_sha', 'actor': 'local',
             'detail': 'fetch_sha で先端SHAを取得・検証し、独立worktreeで固定テストを実行する',
             'on_failure': '検証不合格のSHAはPRに進めない。not_run は合格ではない'},
            {'step': 'pull_request', 'actor': 'github',
             'detail': f'{branch} から {base_branch} へのPRを作成し、検証記録 (SHA+job_id) を添付する',
             'on_failure': 'PR作成失敗時はブランチを残したまま明示エラーにする'},
            {'step': 'review', 'actor': 'human',
             'detail': '差分と検証範囲を確認してレビューする。形式承認にしないため検証範囲を明示する',
             'on_failure': '差し戻しは作業ブランチへ追加コミットで対応する'},
            {'step': 'merge', 'actor': 'human',
             'detail': 'レビュー後にマージする。競合がある場合は自動解決せず停止し、人の判断を仰ぐ',
             'on_failure': '競合解消は人が行い、解消後のSHAを再検証してからマージする'},
            {'step': 'delete_branch', 'actor': 'github',
             'detail': f'マージ完了後に作業ブランチ {branch} を削除する',
             'on_failure': '削除失敗は明示し、残存ブランチを一覧で確認できるようにする'},
            {'step': 'reverify', 'actor': 'local',
             'detail': 'マージ後SHAを fetch_sha + 独立worktreeで再検証し、対象PCへの反映は別途承認する',
             'on_failure': '再検証不合格なら revert PR で戻す。デプロイ承認と分離する'},
        ]
        return {'branch': branch, 'base_branch': base_branch,
                'base_sha': base, 'job_id': job_id, 'steps': steps,
                'conflict_policy': 'never_auto_resolve',
                'executed': False}
