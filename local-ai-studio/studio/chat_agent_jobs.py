# -*- coding: utf-8 -*-
"""チャットエージェントの候補ジョブ投入・再試行。

submit_development_job / submit_candidate_patch / retry_development_job の
実行手順を持つ mixin。候補方式・決定的パッチ経路のみで、実ソースの
直接書き換え・auto_promote・remote は引数自体が無い（分割前と同一）。
"""
from .capability_registry import authorize_alias
from .chat_agent_confirmation import ApprovedTurn
from .chat_agent_definitions import access_level, allowed_tool_names
from .edit_mismatch import may_read
from .instruction_first import before_change
from .permission_status import effective_permission


class JobSubmitMixin:
    """候補ジョブの投入・候補編集・再試行。単体では使わず本体へ合成する。"""

    @staticmethod
    def _rules_for(scope, turn):
        """頼んだ本人と、そのチャットのプロジェクト（§92）。"""
        if getattr(scope, 'kind', None) != 'user' or not scope.owner_id:
            return None
        return {'user_id': scope.owner_id,
                'project_id': (turn or {}).get('project_id')}

    def _submit(self, scope, level, args, turn=None):
        workspace = self._workspace(args)
        self._require_workspace(scope, level, workspace)
        goal = args.get('goal')
        files = args.get('files')
        new_files = args.get('new_files', [])
        parent_id = args.get('parent_job_id')
        self._parent_workspace(scope, level, parent_id, workspace)
        summary = {'workspace': workspace, 'goal': goal, 'files': files,
                   'new_files': new_files, 'parent_job_id': parent_id,
                   'test_profile': args.get('test_profile'),
                   'instruction_decisions': args.get(
                       'instruction_decisions', [])}
        pending = self._operator_confirmation(
            scope, level, args, turn, 'submit_development_job', summary)
        if pending is not None:
            return pending
        # mode=auto 固定・auto_promote/remote なし。候補は needs_review
        # で止まり、予約・終了証拠は jobs.submit の既存経路が担う。
        # test_profile は名前だけを渡し、存在判定は投入側の既存検証。
        payload = {'goal': goal, 'files': files, 'new_files': new_files,
                   'workspace': workspace, 'mode': 'auto'}
        if parent_id:
            payload['parent_job_id'] = parent_id
        if args.get('test_profile'):
            payload['test_profile'] = args['test_profile']
        if args.get('instruction_decisions'):
            payload['instruction_decisions'] = args['instruction_decisions']
        owner_id = scope.owner_id if level == 'operator' else None
        result = self.jobs.submit(
            payload, owner_id=owner_id, rules_for=self._rules_for(scope, turn))
        return {**result, 'workspace': workspace,
                'parent_job_id': parent_id,
                'note': '候補ジョブを投入した。いまは作っている途中で、承認待ちでは'
                        'ない。完了後は get_development_job / '
                        'get_development_diff で状態と差分を確認できる。'
                        '正式反映は承認が必要で、このツールでは行わない。'
                        + self._how_to_check(result.get('id'))}

    def _how_to_check(self, job_id):
        """候補そのものを確かめる方法（§96）。道具が使えるときだけ伝える。

        これが無いと、モデルは直したつもりのコードを命令に書き写して試し、
        候補を確かめたと答えた（実モデルで確認）。
        """
        isolated = getattr(self.jobs, 'isolated', None)
        if isolated is None or not isolated.enabled():
            return ''
        return ('自分で選んだ命令で候補を確かめるときは、run_isolated_command '
                'に candidate_id: %s を付け、写しにあるファイルを動かす。'
                'コードを命令に書き写して試しても、候補を確かめたことには'
                'ならない。' % job_id)

    def _judge(self, scope):
        """今、このツールを使えるかを、実行と同じ規則で判定する関数を返す。"""
        def judge(name, args):
            if name not in allowed_tool_names(scope, self.config):
                raise ValueError('Tool not available')
            args, resources = self._resolve_target(
                scope, access_level(scope), name, args, None)
            known, known_error = self._agent_known()
            principals = None if getattr(scope, 'unrestricted', False) \
                else (['user:' + str(scope.owner_id)]
                      if getattr(scope, 'owner_id', None) else [])
            return authorize_alias(
                self.config, name, resources, extra_known_resources=known,
                known_error=known_error, principal_ids=principals)
        return judge

    def _mismatch_text(self, scope, error):
        """編集の場所が決まらない理由。中身は、今読める人にだけ見せる（§97）。"""
        return error.explain(may_read(error, self._judge(scope), self.config))

    def _rules_first(self, scope, level, turn, workspace, paths):
        """この応答でまだ見せていない指示書があれば、変更の前に返す（§100）。

        承認済みの実行は、頼む前に見せているので通す。ソースを読めない人には
        本文を出せないので、これまでどおり進める。
        """
        shown = turn.get('rules_shown') if isinstance(turn, dict) \
            and not isinstance(turn, ApprovedTurn) else None
        if shown is None or not effective_permission(
                self.config.get('development', {}), 'allow_source_read'):
            return None
        try:
            decision = self._judge(scope)('read_workspace_source', {
                'workspace': workspace, 'file': 'CLAUDE.md'})
        except ValueError:
            return None
        if not decision['allowed'] or decision.get('confirmation_required'):
            return None
        return before_change(
            self.config, self.jobs.base, self.jobs.workspace_root(workspace),
            paths, shown, turn.get('rules_tokens'),
            inside_only=level == 'operator')

    def _submit_patch(self, scope, level, args, turn=None):
        # 候補編集は決定的パッチ経路のみ。実ソース直接書き換え・
        # auto_promote・remote は引数自体が無く、検証は関係回帰固定。
        workspace = self._workspace(args)
        self._require_workspace(scope, level, workspace)
        goal = args.get('goal')
        files = args.get('files')
        new_files = args.get('new_files', [])
        parent_id = args.get('parent_job_id')
        self._parent_workspace(scope, level, parent_id, workspace)
        deleted = args.get('deleted_files', [])
        patches = args.get('patches')
        if not isinstance(patches, dict) or not (patches or deleted):
            raise ValueError('patches must be a non-empty object')
        first = self._rules_first(scope, level, turn, workspace, [
            *(files or []), *(deleted or [])])
        if first is not None:
            return first
        summary = {'workspace': workspace, 'goal': goal, 'files': files,
                   'new_files': new_files, 'parent_job_id': parent_id,
                   'deleted_files': deleted,
                   'patch_files': sorted(patches),
                   'instruction_decisions': args.get(
                       'instruction_decisions', [])}
        pending = self._operator_confirmation(
            scope, level, args, turn, 'submit_candidate_patch', summary)
        if pending is not None:
            return pending
        payload = {'goal': goal, 'files': files, 'new_files': new_files,
                   'workspace': workspace, 'mode': 'deterministic_patch',
                   'patches': patches, 'verification_level': 'related',
                   'local_review': False}
        if deleted:
            payload['deleted_files'] = deleted
        if parent_id:
            payload['parent_job_id'] = parent_id
        if args.get('instruction_decisions'):
            payload['instruction_decisions'] = args['instruction_decisions']
        owner_id = scope.owner_id if level == 'operator' else None
        result = self.jobs.submit(
            payload, owner_id=owner_id, rules_for=self._rules_for(scope, turn))
        return {**result, 'workspace': workspace,
                'parent_job_id': parent_id,
                'note': '決定的パッチ候補を投入した（実ソースは未変更、'
                        '関係回帰の検証後に needs_review で止まる）。'
                        + self._how_to_check(result.get('id'))}

    def _retry(self, scope, level, args, turn=None):
        self._require_own_job(scope, level, args['id'])
        self._require_job_resource('task.retry', args['id'])
        summary = {'id': args['id'], 'goal': args.get('goal')}
        pending = self._operator_confirmation(
            scope, level, args, turn, 'retry_development_job', summary)
        if pending is not None:
            return pending
        # overrides は goal（修正指示）だけに絞る。mode/auto_promote/
        # remote 等をモデル経由で差し替える経路を作らない。
        overrides = {}
        if args.get('goal'):
            overrides['goal'] = args['goal']
        result = self.jobs.retry(args['id'], overrides or None)
        return {**result, 'retry_of': args['id'],
                'note': '再試行ジョブを投入した。候補方式で needs_review '
                        'で止まる。'
                        + self._how_to_check(result.get('id'))}
