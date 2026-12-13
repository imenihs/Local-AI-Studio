"""B方式連携のローカル設定（GitHubSourceConfig）。

役割:
- ローカル設定で与えられた値を、validation.py の検証を通して
  正規化した不変オブジェクトとして保持する。権限系フラグ
  （enabled / allow_check_execution）は初期無効であり、有効化は
  ローカル設定でのみ行う。ジョブやモデルがここを書き換える経路は
  作らない（frozen dataclass）。
- worktree_root が repository_root と重ならないこともここで保証
  する。検証用worktreeが既存作業ツリーを汚さないための前提条件
  であり、実行系はこの保証を前提に動く。
"""
import copy
from dataclasses import dataclass, field
from pathlib import Path

from ..retention import (DEFAULT_WORKTREE_RETENTION_DAYS,
                         validate_retention_days)
from .validation import (GitHubSourceError, _validate_profiles,
                         normalize_sha, validate_base_branch,
                         validate_branch_name, validate_github_repo,
                         validate_remote)

@dataclass(frozen=True)
class GitHubSourceConfig:
    """B方式連携のローカル設定。権限系はすべて初期無効。

    repository_root: 取得先オブジェクトを保持するローカルリポジトリ
        （通常のcloneでもbareでもよい）。既存作業ツリーがdirtyでも
        本モジュールはそこへ書き込まない。
    worktree_root: 検証用worktreeの配置先。repository_rootの内側・
        外側どちらに重なってもいけない（既存ツリーを汚さないため）。
    branch: プロジェクト固定の作業ブランチ名（例 feat/work。
        main/master不可）。機能ごとにブランチを増やさず、この1本で
        進め、マージ後に削除して次回同名で作り直す。
    base_branch: PRの宛先・基底ブランチ名（既定 main）。
    remote: remote名またはURL（userinfo付きURL不可）。
    base_sha: 基準コミットSHA。指定時は、取得したSHAがその子孫で
        あることを検証し、結果にも記録する。fetch_sha()の省略時の
        対象にもなる。
    enabled: 本連携全体の許可フラグ（初期False）。
    allow_check_execution: 取得コードの固定チェック実行の許可
        （初期False）。統合側で既存の二重opt-inを確認して立てる。
    test_profiles: 固定テストプロファイル（ローカル設定のみ）。
    verification_record_path: 検証記録JSONの保存先（任意）。
        未指定ならプロセス内メモリのみに保持する。
    worktree_retention_days: 検証用worktreeの保持日数（既定7日）。
        最終更新からこれを超え、変更が残っていないものだけが
        自動クリーンアップの対象になる。
    allow_github_write: GitHub側への書き込み（固定作業ブランチの
        作成・PR作成・マージ・ブランチ削除）の許可（初期False）。
        enabled とは別に、ローカル設定でのみ有効化する。実行には
        さらに呼び出しごとの confirm=true が必要（dry-run 除く）。
        認証は git の SSH鍵/資格情報ヘルパーと gh CLI 自身の
        ログインに委ね、PAT等は保存も受け取りもしない。
    github_repo: gh CLI 用の owner/repo（任意）。未指定なら remote
        URL から導出する。導出できない場合は PR 系操作を明示エラー
        にする（ブランチ作成・削除は git 経由で可能）。
    exit_record_path: 出口操作記録JSONの保存先（任意）。
        未指定ならプロセス内メモリのみに保持する。
    """
    repository_root: object
    worktree_root: object
    branch: str
    remote: str = 'origin'
    base_sha: object = None
    enabled: bool = False
    allow_check_execution: bool = False
    test_profiles: dict = field(default_factory=dict)
    verification_record_path: object = None
    git_timeout_seconds: int = 120
    max_log_chars: int = 12000
    max_diff_chars: int = 20000
    worktree_retention_days: int = DEFAULT_WORKTREE_RETENTION_DAYS
    base_branch: str = 'main'
    allow_github_write: bool = False
    github_repo: object = None
    exit_record_path: object = None

    def __post_init__(self):
        # frozen dataclassのため、検証と正規化はobject.__setattr__で行う。
        repo = Path(self.repository_root).expanduser().resolve()
        worktrees = Path(self.worktree_root).expanduser().resolve()
        if repo == worktrees or repo.is_relative_to(worktrees) \
                or worktrees.is_relative_to(repo):
            raise GitHubSourceError(
                'worktree_rootはrepository_rootと重ならない別ディレクトリにしてください')
        object.__setattr__(self, 'repository_root', repo)
        object.__setattr__(self, 'worktree_root', worktrees)
        object.__setattr__(self, 'branch', validate_branch_name(self.branch))
        object.__setattr__(self, 'base_branch',
                           validate_base_branch(self.base_branch))
        if self.branch == self.base_branch:
            raise GitHubSourceError(
                '作業ブランチと基底ブランチに同じ名前は使えません')
        object.__setattr__(self, 'allow_github_write',
                           bool(self.allow_github_write))
        object.__setattr__(self, 'github_repo',
                           validate_github_repo(self.github_repo))
        if self.exit_record_path is not None:
            object.__setattr__(self, 'exit_record_path',
                               Path(self.exit_record_path).expanduser().resolve())
        validate_remote(self.remote)
        object.__setattr__(self, 'remote', self.remote.strip())
        if self.base_sha is not None:
            object.__setattr__(self, 'base_sha', normalize_sha(self.base_sha, '基準SHA'))
        object.__setattr__(self, 'enabled', bool(self.enabled))
        object.__setattr__(self, 'allow_check_execution',
                           bool(self.allow_check_execution))
        object.__setattr__(self, 'test_profiles',
                           _validate_profiles(copy.deepcopy(self.test_profiles)))
        if self.verification_record_path is not None:
            object.__setattr__(self, 'verification_record_path',
                               Path(self.verification_record_path).expanduser().resolve())
        for label, value, lo, hi in (
                ('git_timeout_seconds', self.git_timeout_seconds, 5, 600),
                ('max_log_chars', self.max_log_chars, 1000, 100000),
                ('max_diff_chars', self.max_diff_chars, 1000, 100000)):
            if type(value) is not int or not lo <= value <= hi:
                raise GitHubSourceError(f'{label}は{lo}〜{hi}の整数で指定してください')
        try:
            object.__setattr__(self, 'worktree_retention_days',
                               validate_retention_days(
                                   self.worktree_retention_days,
                                   'worktree_retention_days'))
        except ValueError as e:
            raise GitHubSourceError(str(e)) from None
