# -*- coding: utf-8 -*-
"""チャットエージェントの実行前確認。承認窓口への接続だけを担う（§72）。

確認が要る操作は承認要求（studio/approvals.py）として登録し、
confirmation_required と承認要求IDを返す。実行するのは、ログインした
本人が画面の承認ボタンで決定したときだけ。会話の文面、モデルが付けた
confirm=true、同意らしい言葉は、実行の根拠に使わない。

どの操作に確認が要るかは変えない（operator の投入・テスト・再試行、
候補の承認・却下、SSH/gitの書込、確認付き許可に設定した主体×操作）。
"""
from .approval_ranges import range_outcome, range_target
from .approvals import call_digest, readable, target_state


class ApprovedTurn(dict):
    """承認窓口が作る実行文脈。engine やモデルの入力からは作られない。"""

    def __init__(self, turn, digest, state):
        super().__init__(turn)
        self.digest = digest
        self.state = state


class ConfirmationMixin:
    """実行前確認の手順。単体では使わず本体へ合成する。"""

    # 自前の要約を作ってから確認する操作。それ以外を確認付き許可に
    # した場合は、引数をそのまま要約にする。
    _OWN_CONFIRMATION = frozenset({
        'submit_development_job', 'submit_candidate_patch',
        'retry_development_job', 'run_candidate_tests',
        'approve_candidate_job', 'reject_candidate_job',
        'git_commit', 'git_fetch', 'git_pull', 'git_push'})

    def _approval(self, scope, turn, tool, args, summary, body=None):
        """承認済みの実行なら None、まだなら承認要求の内容を返す。

        body は承認者に見せる本文を追加で返す関数（差分の全文など）。
        """
        turn = turn if isinstance(turn, dict) else {}
        connection = turn.get('development_connection')
        digest = call_digest(tool, args, connection)
        if isinstance(turn, ApprovedTurn):
            if turn.digest != digest:
                raise ValueError('承認した内容と実行内容が一致しません')
            return None
        if self.approvals is None:
            raise ValueError('承認窓口が接続されていないため実行できません')
        _, preview = target_state(tool, args, self.jobs, self.git_for)
        content = readable(args)
        if preview:
            content += '\n\n' + preview
        if body is not None:
            content += '\n\n' + body()
        context = {key: turn[key] for key in (
            'chat_id', 'turn_id', 'project_id',
            'development_connection') if key in turn}

        def run(state):
            # 承認後の再実行。権限・割当・所有者・拒否設定の判定を
            # 最初からやり直し、通った場合だけ操作へ進む。
            return self.execute(scope, tool, args,
                                turn=ApprovedTurn(context, digest, state))
        record = self.approvals.request(
            entry='chat', scope=scope, tool=tool, args=args,
            summary=summary, run=run,
            operation_id=self._operation_id(tool),
            resources=turn.get('_resources') or (),
            state=lambda: target_state(
                tool, args, self.jobs, self.git_for)[0],
            content=content, chat_id=turn.get('chat_id'),
            turn_id=turn.get('turn_id'), connection=connection,
            source=turn.get('chat_id') and 'chat:' + turn['chat_id'],
            target=lambda state: range_target(
                tool, args, state, turn.get('_resources') or (), connection,
                self.jobs, self.git_for))
        return self._approval_result(record)

    async def settle(self, scope, result, timeout):
        """「まとめて」の間の操作なら、実行まで進めて結果に差し替える（§93）。

        engine がツールの結果を受け取った直後に呼ぶ。それ以外は素通しする。
        """
        if not isinstance(result, dict) or not result.get('by_range'):
            return result
        return range_outcome(await self.approvals.settle(
            result['approval_request_id'], scope, timeout))

    @staticmethod
    def _approval_result(record):
        """モデルへ返す形。決着済みの要求なら、その結果を返す。"""
        result = {'status': 'confirmation_required',
                  'approval_request_id': record['id'],
                  'approval_status': record['status'],
                  'summary': record['summary']}
        if record['status'] == 'approved' and record['range_id']:
            return {**result, 'by_range': True}
        if record['status'] == 'pending':
            result['expires_in_seconds'] = record['expires_in_seconds']
            result['instruction'] = (
                'まだ実行していない。画面に承認カードを表示した。'
                'ユーザーへ要約を伝え、カードの「承認して実行」か「拒否」で'
                '決めてもらうこと。会話の返事では実行されず、同じ操作を'
                '呼び直しても実行されない。この操作に依存しない作業は'
                '続けてよい。')
            return result
        result.update(
            status={'executed': 'executed', 'failed': 'failed'}.get(
                record['status'], 'confirmation_required'),
            approval_label=record['status_label'],
            reason=record['reason'], approval_result=record['result'],
            instruction='この内容の承認要求は既に「%s」である。'
                        '再実行はしていない。' % record['status_label'])
        if record['status'] == 'failed':
            result['error'] = record['reason']
        return result

    def _operator_confirmation(self, scope, level, args, turn, tool,
                               summary):
        """operator の実行前確認。確認が要る場合は結果 dict、不要なら None。

        admin でも、確認付き許可に設定された操作なら確認する。
        """
        if level != 'operator' and not (
                isinstance(turn, dict) and turn.get('_confirm_by_policy')):
            return None
        return self._approval(scope, turn, tool, args, summary)

    def _policy_confirmation(self, scope, turn, tool, args):
        """自前の確認を持たない操作を、確認付き許可（§70）で確認する。"""
        return self._approval(scope, turn, tool, args, {
            'tool': tool,
            'args': {k: v for k, v in args.items()
                     if isinstance(v, (str, int, float, bool))},
            'arg_keys': sorted(args)})

    def _get_approval(self, scope, args):
        """承認要求の状態と結果を返す（読み取り専用）。"""
        if self.approvals is None:
            raise ValueError('承認窓口が接続されていません')
        return self.approvals.get(args['approval_request_id'], scope)
