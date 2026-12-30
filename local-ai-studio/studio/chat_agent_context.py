# -*- coding: utf-8 -*-
"""チャットエージェントの文脈引き継ぎ・完了通知照会。

履歴中のジョブIDから実状態を引き直した前ジョブ要約と、完了通知
ポーリング用の状態照会を持つ mixin。本人判定は operator で毎回行う。
"""
import re

from .chat_agent_definitions import access_level, allowed_tool_names
from .chat_records import for_model as records_for_model


class ContextMixin:
    """前ジョブ要約と完了通知照会。単体では使わず本体へ合成する。"""

    # --- 文脈引き継ぎ・完了通知用の照会 ---
    @staticmethod
    def extract_job_ids(messages):
        """履歴中のツール実行記録からジョブIDを新しい順に抜く。"""
        found = []
        for message in reversed(messages or []):
            content = message.get('content') if isinstance(message, dict) \
                else None
            if not isinstance(content, str):
                continue
            for job_id in reversed(re.findall(
                    r'ジョブID: ([0-9a-f]{32})', content)):
                if job_id not in found:
                    found.append(job_id)
        return found

    def context_summary(self, scope, messages):
        """前ジョブの差分・結果・決定事項要約を次ターン用に組み立てる。

        履歴に残るジョブIDから実状態を引き直すため、モデル任せで
        状態が古いままにならない。本人判定は operator で毎回行う。
        """
        level = access_level(scope)
        if level is None or not allowed_tool_names(scope, self.config):
            return ''
        lines = []
        for job_id in self.extract_job_ids(messages)[:3]:
            try:
                self._require_own_job(scope, level, job_id)
                summary = self._job_summary(self.jobs.get(job_id))
            except Exception:
                continue
            verification = summary.get('verification') or {}
            regressions = verification.get('regressions') or {}
            decision = ''
            if (summary.get('promotion') or {}).get('status') == 'promoted':
                decision = '、決定: 正式反映済み'
            elif self._is_rejected(job_id):
                decision = '、決定: 却下記録あり'
            lines.append(
                '- ジョブID: %s、状態: %s、変更: %s、検証: %s'
                '（回帰: %s、件数: %s）、diff_hash: %s%s、次: %s' % (
                    job_id, summary.get('status'),
                    ', '.join(summary.get('changed_files') or []) or '未確定',
                    verification.get('status'),
                    regressions.get('status'),
                    regressions.get('test_count'),
                    (summary.get('diff_hash') or '')[:12],
                    decision, summary.get('next_action')))
        if not lines:
            return ''
        return ('\n【前ジョブ要約】以下は履歴のジョブの現在状態である。'
                '差分本文は get_development_diff、詳細は '
                'get_development_job で確認すること。\n'
                + '\n'.join(lines))

    @staticmethod
    def extract_approval_ids(messages):
        """履歴中のツール実行記録から承認要求IDを新しい順に抜く。"""
        found = []
        for message in reversed(messages or []):
            content = message.get('content') if isinstance(message, dict) \
                else None
            if isinstance(content, str):
                for request_id in reversed(re.findall(
                        r'承認要求ID: ([0-9a-f]{32})', content)):
                    if request_id not in found:
                        found.append(request_id)
        return found

    def history_for_model(self, scope, messages):
        """過去の記録を、モデルの発言から分けて渡す（§117）。"""
        def find(request_id):
            if self.approvals is None or access_level(scope) is None:
                return None
            try:
                return self.approvals.get(request_id, scope)
            except ValueError:
                return None
        return records_for_model(messages, find)

    def approval_waiting(self, scope, messages):
        """このチャットに、本人の決定を待っているカードがあるか（§117）。"""
        if self.approvals is None or access_level(scope) is None:
            return False
        for request_id in self.extract_approval_ids(messages)[:3]:
            try:
                if self.approvals.get(request_id, scope)['status'] == 'pending':
                    return True
            except ValueError:
                continue
        return False

    def approval_summary(self, scope, messages):
        """履歴の承認要求の現在状態を次ターン用に組み立てる（§72）。

        承認後の実行は会話の外で進むため、結果をモデルへ渡さないと
        「まだ承認待ち」と誤って答える。本人の要求だけを引く。
        """
        if self.approvals is None or access_level(scope) is None:
            return ''
        lines = []
        for request_id in self.extract_approval_ids(messages)[:3]:
            try:
                record = self.approvals.get(request_id, scope)
            except ValueError:
                continue
            lines.append('- 承認要求ID: %s、操作: %s、状態: %s%s' % (
                request_id, record['tool'], record['status_label'],
                '、理由: ' + record['reason'] if record['reason'] else ''))
        if not lines:
            return ''
        return ('\n【承認要求の現在状態】実行結果の詳細は '
                'get_approval_request で確認すること。これは前の依頼の記録で、'
                '新しく頼まれた操作のカードは、ツールを呼ぶまで出ない。\n'
                + '\n'.join(lines))

    def job_statuses(self, scope, job_ids, test_run_ids=(),
                     execution_ids=()):
        """完了通知ポーリング用。権限外・未知は黙って除外する。"""
        level = access_level(scope)
        if level is None or not allowed_tool_names(scope, self.config):
            return {'jobs': [], 'test_runs': [], 'executions': []}
        jobs = []
        for job_id in list(job_ids or ())[:10]:
            if not isinstance(job_id, str):
                continue
            try:
                self._require_own_job(scope, level, job_id)
                jobs.append(self._job_summary(self.jobs.get(job_id)))
            except Exception:
                continue
        test_runs = []
        for test_run_id in list(test_run_ids or ())[:10]:
            try:
                test_runs.append(self._test_result(
                    scope, level, {'test_run_id': test_run_id}))
            except Exception:
                continue
        executions = []
        # admin 以外は、自分が裏で動かした調査コマンドだけが返る。
        for execution_id in list(execution_ids or ())[:10]:
            if not isinstance(execution_id, str):
                continue
            try:
                executions.append(self._execution_result(
                    scope, level, {'execution_id': execution_id},
                    brief=True))
            except Exception:
                continue
        return {'jobs': jobs, 'test_runs': test_runs,
                'executions': executions}
