# -*- coding: utf-8 -*-
"""変更を作るAIに、対象の指示書を先に見せる（自律作業設計 §4.2・§100、K-01）。"""
import json
import unittest
from unittest.mock import patch

from studio import instruction_first
from studio.ownership import Scope
from tests.test_candidate_check import CandidateBase

RULE = '# 決まり\n- 金額は切り捨てる\n'
PATCH = {'goal': '直す', 'files': ['sample.py'], 'patches': {
    'sample.py': {'edits': [{'old': 'return 1', 'new': 'return 2'}]}}}


class ChatChangeTest(CandidateBase):
    def setUp(self):
        super().setUp()
        self.dev['allow_deterministic_patch'] = True
        self.dev['workspaces'] = {'self': '.'}
        self.rules = self.base / 'CLAUDE.md'
        self.rules.write_text(RULE, encoding='utf-8')
        self.turn = {'chat_id': 'c', 'turn_id': 't', 'user_text': '直して',
                     'rules_shown': set(), 'rules_tokens': 4000}

    def call(self, name='submit_candidate_patch', scope=None, **args):
        # 投入は、チャットと同じくアプリのイベントループの上で行う。
        return self.c.portal.call(lambda: self.jobs.chat_agent.execute(
            scope or Scope('shared'), name, args or PATCH, self.turn))

    def count(self):
        return len(self.jobs.list(50, 0, None, None))

    def test_rules_come_first_and_the_second_call_runs(self):
        first = self.call()
        self.assertEqual(first['status'], 'instructions_required')
        self.assertIn('金額は切り捨てる', first['instructions'])
        self.assertIn('まだ実行していない', first['note'])
        self.assertEqual([f['path'] for f in first['files']], ['CLAUDE.md'])
        self.assertEqual(self.count(), 0)
        second = self.call()
        self.assertIn('id', second, second)
        self.wait('jobs/' + second['id'], timeout=60)
        # 次の応答（別の turn）では、文脈に残っていないので、また見せる。
        self.turn = {**self.turn, 'rules_shown': set()}
        self.assertEqual(self.call()['status'], 'instructions_required')

    def test_changed_rules_are_shown_again(self):
        self.call()
        self.rules.write_text(RULE + '- 追加\n', encoding='utf-8')
        again = self.call()
        self.assertEqual(again['status'], 'instructions_required')
        self.assertIn('- 追加', again['instructions'])

    def test_no_rules_or_no_reading_right_goes_straight(self):
        self.rules.unlink()
        self.assertIn('id', self.call())
        self.rules.write_text(RULE, encoding='utf-8')
        self.dev['allow_source_read'] = False
        self.assertNotEqual(self.call().get('status'),
                            'instructions_required')

    def test_unresolved_points_come_with_their_numbers(self):
        self.rules.write_text(
            'タブ文字を使うこと\nタブ文字は禁止\n',
            encoding='utf-8')
        first = self.call()
        held = [u for u in first['unresolved'] if u['blocking']]
        self.assertTrue(held, first)
        self.assertIn('instruction_decisions', first['note'])

    def test_long_rules_are_cut_with_the_way_to_read_on(self):
        self.rules.write_text(RULE + '長い決まり\n' * 3000, encoding='utf-8')
        first = self.call()
        self.assertLess(instruction_first.estimate(first['instructions']),
                        4800)
        self.assertIn('行目まで', first['note'])

    def test_shown_rules_fit_what_is_left_of_the_context(self):
        # ツールの説明と回答の分も引いて決める。文脈の半分と決め打ちにすると、
        # 小さいモデルで、規約を渡した次の推論が容量不足で止まった。
        plan = {'input_estimate': 9000, 'margin': 256,
                'options': {'num_predict': 2048}}
        left = instruction_first.room(16384, plan, [], [])
        self.assertLessEqual(left, 16384 - 9000 - 256 - 2048)
        self.assertGreater(left, 4000)
        old = [{'role': 'tool', 'content': '読' * 1000}]
        self.assertEqual(
            instruction_first.room(16384, plan, old, []), left + 1000)
        self.assertEqual(instruction_first.room(16384, None, [], []), 8192)
        self.rules.write_text(RULE + '長い決まり\n' * 3000, encoding='utf-8')
        for limit in (left, 700):
            with self.subTest(limit=limit):
                self.turn = {**self.turn, 'rules_shown': set(),
                             'rules_tokens': limit}
                answer = self.call()
                self.assertLessEqual(instruction_first.estimate(json.dumps(
                    answer, ensure_ascii=False)), limit)
                self.assertIn('行目まで', answer['note'])
        # 1行も入らないときも、ある場所と読み方は伝える。
        self.turn = {**self.turn, 'rules_shown': set(), 'rules_tokens': 1}
        answer = self.call()
        self.assertNotIn('長い決まり', answer['instructions'])
        self.assertEqual([f['path'] for f in answer['files']], ['CLAUDE.md'])

    def test_commit_also_waits(self):
        # 設定で止めてあるコミットは、指示書より先に断る（§117）。
        self.assertIn('許可されていません', self.call(
            'git_commit', workspace='self', paths=['sample.py'],
            message='x')['error'])
        self.dev.update(git_tools=True, allow_git_commit=True)
        answer = self.call('git_commit', workspace='self',
                           paths=['sample.py'], message='x')
        self.assertEqual(answer['status'], 'instructions_required')

    def test_outer_rules_are_not_shown_to_a_limited_user(self):
        self.dev['workspaces'] = {'self': 'inner', 'project': '.'}
        inner = self.base / 'inner'
        inner.mkdir()
        (inner / 'a.py').write_text('A = 1\n', encoding='utf-8')
        found = instruction_first.before_change(
            self.m.CONFIG, self.base, inner, ['a.py'], set())
        self.assertIn('金額', found['instructions'])
        self.assertEqual(found['workspace'], 'project')
        self.assertIsNone(instruction_first.before_change(
            self.m.CONFIG, self.base, inner, ['a.py'], set(),
            inside_only=True))

    def test_external_ai_gets_the_list_without_being_stopped(self):
        failed, answer = self.mcp('submit_supervisor_patch', **PATCH)
        self.assertFalse(failed, answer)
        rules = answer['project_instructions']
        self.assertEqual(rules['files'][0]['path'], 'CLAUDE.md')
        self.assertNotIn('金額', json.dumps(answer, ensure_ascii=False))
        # 投入の後の不具合で、投入を失敗に見せない。
        with patch.object(instruction_first, 'collect_instructions',
                          side_effect=OSError):
            result = instruction_first.with_rules(
                {'id': 'x'}, self.jobs, PATCH, False)
        self.assertEqual(result, {
            'id': 'x', 'project_instructions': {'state': 'unknown'}})
