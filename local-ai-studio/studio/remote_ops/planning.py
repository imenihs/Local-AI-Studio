"""dry-run計画の構築。

役割: 実行前に操作列と影響範囲（読み取り/隔離書込/隔離実行）を提示する。
ここでは何も実行しない。既存作業ツリーを変更しない不変条件を
計画の形（mutates_existing_tree=False）として明示する。
"""
from dataclasses import dataclass, field

from .models import FilePayload, OpRequest
from .protocol import Operation
from .validation import validate_job_id, validate_relative_path, validate_sha

# --- dry-run計画 -----------------------------------------------------------
# 実行前に操作列と影響範囲を提示する。何も実行しない。
_IMPACT = {
    Operation.PROBE: ('read', '対象PCの環境（OS/Git/Python/PHP）を確認する'),
    Operation.REPO_STATE: ('read', 'ブランチ・HEAD・未コミット変更を確認する'),
    Operation.READ_INSTRUCTIONS: ('read', '対象プロジェクトの指示ファイルを読む'),
    Operation.LIST_FILES: ('read', '許可されたソース一覧を取得する'),
    Operation.READ_FILES: ('read', '明示ファイルを読み取る'),
    Operation.READ_FILE_PAGE: ('read', '明示ファイルの指定バイト範囲を読む'),
    Operation.SEARCH_TEXT: ('read', '許可範囲をリテラル全文検索する'),
    Operation.CREATE_WORKTREE: ('write-isolated',
                                '基準SHAから独立worktreeを作成する（既存作業ツリー不変。'
                                '作成前に保持期限切れworktreeを自動破棄し、結果を返す）'),
    Operation.APPLY_FILES: ('write-isolated',
                            '候補ファイルをworktree内にのみ適用する'),
    Operation.RUN_CHECKS: ('execute-isolated',
                           'worktree内で固定テストプロファイルを実行する'),
    Operation.COLLECT_DIFF: ('read', 'worktreeの差分を回収する'),
    Operation.REMOVE_WORKTREE: ('write-isolated', 'worktreeを破棄する'),
    Operation.CANCEL_CHECKS: ('execute-isolated', '実行中の検査を停止する'),
    Operation.CLEANUP_EXPIRED_WORKTREES: (
        'write-isolated',
        '保持期限（ローカルconfig。既定7日）を過ぎた変更なし・実行中でない'
        'worktreeだけを破棄する。dirty・locked・未登録・現在ジョブは残す'),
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
