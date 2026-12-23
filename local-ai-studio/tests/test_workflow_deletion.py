# -*- coding: utf-8 -*-
"""開発計画の段階での削除と、指示書の判断（実行能力設計 §87、A-02）。"""
import asyncio
import re
import unittest

from studio.capability_principals import use_principal_ids
from studio.promotion import promote_candidate
from studio.workflows import Workflows
from tests import test_candidate_deletion as jobs_case

EDIT = jobs_case.EDIT


def stage(**kw):
    return {'goal': '整理', 'workspace': 'project', 'mode': 'patch',
            'plan': '指示', 'acceptance': '条件', 'local_review': False,
            'files': [], 'new_files': [], 'patches': {}, **kw}


class WorkflowDeletionTest(unittest.TestCase):
    write = jobs_case.DeletionTest.write
    live = jobs_case.DeletionTest.live

    def setUp(self):
        jobs_case.DeletionTest.setUp(self)
        self.workflows = Workflows(self.jobs)

    def run_plan(self, *steps, **kw):
        async def scenario():
            plan = self.workflows.submit(
                {'title': '計画', 'steps': list(steps), **kw})
            for _ in range(3000):
                row = self.workflows.get(plan['id'])
                if row['status'] not in ('queued', 'running') \
                        and plan['id'] not in self.workflows.active:
                    return row
                await asyncio.sleep(0.01)
            self.fail('workflow timed out')
        return asyncio.run(scenario())

    def refused(self, message, *steps, **kw):
        with self.assertRaisesRegex(ValueError, message):
            self.workflows.submit(
                {'title': '計画', 'steps': list(steps), **kw})
        # 断った計画は残さない。
        self.assertEqual(self.workflows.list(), [])

    def test_rename_then_edit_then_delete_reaches_the_final_candidate(self):
        before = self.live()
        plan = self.run_plan(
            stage(new_files=['c.py'], deleted_files=['a.py'],
                  patches={'c.py': {'from': 'a.py', 'edits': []}}),
            stage(files=['c.py'], patches={'c.py': EDIT}),
            stage(deleted_files=['b.py']))
        self.assertEqual(plan['status'], 'completed', plan)
        self.assertEqual(plan['steps'][0]['deleted_files'], ['a.py'])
        # 承認するまで、元のファイルは変わらない。
        self.assertEqual(self.live(), before)
        job = self.jobs.get(plan['final_candidate_job_id'])
        self.assertEqual(sorted(job['result']['deleted_files']),
                         ['a.py', 'b.py'])
        promote_candidate(self.base, job['id'], job['result']['diff_hash'])
        self.assertEqual(self.live(), {
            'c.py': b'VALUE = 2\r\nOTHER = 10\r\n'})

    def test_conditions_are_checked_before_the_plan_starts(self):
        gone = {'deleted_files': ['a.py']}
        self.refused('patch の段階だけ', stage(mode='direct', **gone))
        self.refused('patch の段階だけ', stage(
            **gone, fallback={'mode': 'direct'}))
        self.refused('remote', stage(**gone, remote={
            'method': 'ssh', 'target': 'x', 'profile': 'p',
            'base_sha': 'a' * 40}))
        self.refused('Duplicate', stage(
            files=['A.py'], patches={'A.py': EDIT}, **gone))
        self.refused('1–8', stage(deleted_files=[
            'f%d.py' % i for i in range(9)]))
        self.refused('1–8', stage(deleted_files='a.py'))
        # 後ろの段階だけに条件違反があっても、先の段階を始めない。
        self.refused('patch の段階だけ',
                     stage(files=['b.py'], patches={'b.py': EDIT}),
                     stage(mode='direct', **gone))

    def test_denied_operation_and_caller_stop_the_plan_at_the_entry(self):
        dev = self.config['development']
        dev['capability_operations'] = {'candidate.delete_path': False}
        self.refused('共通判定で停止', stage(deleted_files=['a.py']))
        dev.pop('capability_operations')
        dev['capability_principal_operations'] = {
            'service:mcp_key': {'candidate.delete_path': False}}
        with use_principal_ids(['service:mcp_key']):
            self.refused('共通判定で停止', stage(deleted_files=['a.py']))

    def test_plan_decision_is_used_by_every_stage(self):
        (self.project / 'CLAUDE.md').write_text(
            'タブ文字を使うこと\n', encoding='utf-8')
        (self.project / 'AGENTS.md').write_text(
            'タブ文字は禁止\n', encoding='utf-8')
        steps = (stage(files=['a.py'], patches={'a.py': EDIT}),
                 stage(files=['b.py'], patches={'b.py': EDIT}))
        held = self.run_plan(*steps)
        self.assertEqual(held['status'], 'blocked', held)
        ident = re.search(r'\[([0-9a-f]{12})\]', held['error'])[1]
        decisions = [{'id': ident, 'decision': 'AGENTS.md に従う'}]
        plan = self.run_plan(*steps, instruction_decisions=decisions)
        self.assertEqual(plan['status'], 'completed', plan)
        self.assertEqual(plan['instruction_decisions'], decisions)
        for part in plan['state']['stages']:
            made = self.jobs.get(part['attempts'][-1]['id'])['result']
            self.assertEqual(
                [d['id'] for d in made['project_instruction_decisions']],
                [ident])

    def test_malformed_decision_is_refused_at_the_entry(self):
        self.refused('instruction_decisions', stage(
            files=['a.py'], patches={'a.py': EDIT}),
            instruction_decisions=[{'id': 'x', 'decision': 'y'}])


if __name__ == '__main__':
    unittest.main()
