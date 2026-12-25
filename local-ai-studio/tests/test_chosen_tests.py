# -*- coding: utf-8 -*-
"""AIが選ぶテストと、終了コードだけで合格にしない判定（実行能力設計 §101、Y-02）。"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import test_evidence
from studio.ownership import Scope
from studio.test_runner import run_regressions
from tests.test_candidate_check import CandidateBase

SUITE = '''import os, unittest
class A(unittest.TestCase):
    def test_ok(self): print('Ran 99 tests in 1s')
    def test_other(self): pass
    def test_bad(self): self.assertEqual(1, 2)
    def test_parts(self):
        for i in range(3):
            with self.subTest(i=i): self.assertNotEqual(i, 1)
    @unittest.skip('道具が無い')
    def test_skip(self): pass
    def test_quits(self): os._exit(0)
class Broken(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise OSError('準備')
    def test_never(self): pass
class NotATest: pass
'''


class Folder(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(box.cleanup)
        self.dir = Path(box.name)
        self.put('tests/__init__.py', '')
        self.put('tests/test_a.py', SUITE)
        env = patch.dict(os.environ, {'LOCALAI_ENABLE_UNSANDBOXED_TESTS': '1'})
        env.start()
        self.addCleanup(env.stop)

    def put(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def run_tests(self, *names, **more):
        return asyncio.run(run_regressions(
            self.dir, {'development': {'allow_host_test_execution': True}},
            tests=list(names) or None, **more))


class ChosenTest(Folder):
    def test_a_whole_run_that_is_too_small_says_why_it_failed(self):
        # 失敗が無いのに「fail」だけ返ると、直す必要の無い修正を続けてしまう。
        self.put('tests/test_a.py', SUITE.replace(
            'self.assertEqual(1, 2)', 'pass').replace(
                'self.assertNotEqual(i, 1)', 'pass').replace(
                    'os._exit(0)', 'pass').split('class Broken')[0])
        found = self.run_tests(verification_level='full')
        self.assertEqual(found['status'], 'fail', found)
        self.assertIn('失敗したテストは無い', found['detail'])

    def test_only_the_chosen_ones_run_and_the_count_is_real(self):
        # テストが「Ran 99 tests」と出力しても、件数は変わらない。
        found = self.run_tests('tests.test_a.A.test_ok',
                               'tests/test_a.py'.replace('.py', '')
                               + '/A/test_other')
        self.assertEqual((found['status'], found['test_count']), ('pass', 2))
        self.assertEqual(found['cases']['passed'], 2)
        self.assertEqual(found['test_scope'], 'chosen')
        self.assertEqual(found['selected_tests'], [
            'tests.test_a.A.test_ok', 'tests.test_a.A.test_other'])

    def test_failures_come_back_with_names_and_reasons(self):
        found = self.run_tests('tests.test_a.A.test_bad',
                               'tests.test_a.A.test_parts',
                               'tests.test_a.Broken')
        self.assertEqual(found['status'], 'fail')
        self.assertEqual((found['cases']['failed'], found['cases']['error']),
                         (2, 1))
        text = json.dumps(found['cases'], ensure_ascii=False)
        for part in ('test_bad', '1 != 2', '(i=1)', '準備'):
            self.assertIn(part, text)

    def test_what_was_not_checked_is_not_a_pass(self):
        ok = 'tests.test_a.A.test_ok'
        skip, gone = 'tests.test_a.A.test_skip', 'tests.test_a.A.test_gone'
        with self.subTest('スキップが混ざる'):
            found = self.run_tests(ok, skip)
            self.assertEqual(found['status'], 'partial')
            self.assertEqual(found['cases']['skips'][0]['reason'],
                             '道具が無い')
        with self.subTest('見つからない名前が混ざる'):
            found = self.run_tests(ok, gone, 'tests.test_a.NotATest')
            self.assertEqual(found['status'], 'partial')
            self.assertEqual([n['name'] for n in found['cases']['not_found']],
                             [gone, 'tests.test_a.NotATest'])
        with self.subTest('全部スキップ'):
            self.assertEqual(self.run_tests(skip)['status'], 'skipped')
        with self.subTest('全部見つからない'):
            found = self.run_tests(gone)
            self.assertEqual((found['status'], found['returncode']),
                             ('not_run', 0))

    def test_leaving_in_the_middle_is_not_a_pass(self):
        # 終了コードは 0 になる。
        found = self.run_tests('tests.test_a.A.test_ok',
                               'tests.test_a.A.test_quits')
        self.assertEqual((found['status'], found['returncode']), ('error', 0))
        self.assertIn('test_quits', found['detail'])

    def test_related_tests_that_all_skip_are_not_a_pass(self):
        self.put('thing.py', 'X = 1\n')
        self.put('tests/test_thing.py', 'import unittest, thing\n'
                 '@unittest.skip("無い")\nclass T(unittest.TestCase):\n'
                 '    def test_x(self): pass\n')
        found = self.run_tests(changed_files=['thing.py'],
                               verification_level='related')
        self.assertEqual(found['status'], 'skipped')

    def test_the_candidate_is_tested_not_the_running_studio(self):
        # 名前が studio/ の部品と同じでも、候補の中のものを読む。
        self.put('engine.py', 'WHERE = "candidate"\n')
        self.put('tests/test_where.py', 'import unittest, engine\n'
                 'class T(unittest.TestCase):\n'
                 '    def test_x(self):\n'
                 '        self.assertEqual(engine.WHERE, "candidate")\n')
        self.assertEqual(self.run_tests('tests.test_where')['status'], 'pass')

    def test_only_names_of_tests_in_the_candidate_are_accepted(self):
        for bad in (['os.system'], ['tests.test_a; rm'], ['--help'], [],
                    'tests.test_a', [1], ['tests..test_a'], ['tests.gone'],
                    ['../tests/test_a'], ['tests.test_a'] * 51):
            with self.subTest(bad), self.assertRaises(ValueError):
                test_evidence.chosen_names(self.dir, bad)
        with self.assertRaisesRegex(ValueError, '似た名前: tests.test_a'):
            test_evidence.chosen_names(self.dir, ['tests.test_aa'])

    def test_a_run_that_was_stopped_keeps_what_was_done(self):
        path = self.dir / 'r.jsonl'
        path.write_text(
            '{"test": "a", "outcome": "started"}\n'
            '{"test": "a", "outcome": "passed"}\n'
            '{"test": "b", "outcome": "started"}\n{"tes', encoding='utf-8')
        found = test_evidence.read_report(path)
        self.assertEqual((found['passed'], found['unfinished'],
                          found['ended']), (1, 'b', False))
        self.assertEqual(test_evidence.settle('timeout', found, True)[0],
                         'timeout')
        self.assertIsNone(test_evidence.read_report(self.dir / 'none'))


class EntryTest(CandidateBase):
    """本物の候補を、チャットと外のAIの入口から動かす。"""

    def setUp(self):
        super().setUp()
        (self.base / 'tests').mkdir(exist_ok=True)
        (self.base / 'tests' / '__init__.py').write_text('', encoding='utf-8')
        env = patch.dict(os.environ, {'LOCALAI_ENABLE_UNSANDBOXED_TESTS': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.dev['allow_host_test_execution'] = True

    def with_test(self):
        row = self.wait('jobs/' + self.post('jobs', {
            'goal': 'x', 'mode': 'deterministic_patch', 'files': [],
            'new_files': ['tests/test_new.py'], 'verification_level': 'none',
            'patches': {'tests/test_new.py': {'content': SUITE}}})['id'])
        self.assertEqual(row['status'], 'needs_review', row)
        return row['id']

    def finish(self, read):
        end = time.time() + 30
        while time.time() < end:
            found = read()
            if found['status'] != 'running':
                return found
            time.sleep(.05)
        self.fail('テストが終わらない')

    def test_an_outside_ai_chooses_a_test_it_added(self):
        job = self.with_test()
        name = 'tests.test_new.A.test_ok'
        bad, started = self.mcp('run_candidate_tests', id=job, tests=[name])
        self.assertFalse(bad, started)
        run = started['test_run_id']
        found = self.finish(lambda: self.mcp(
            'get_candidate_test_result', id=job, test_run_id=run)[1])
        self.assertEqual(found['status'], 'pass', found)
        # 承認する人が見る記録に、何をどの差分で動かしたかが残る。
        row = self.get('jobs/' + job)
        kept = row['contract']['test_runs'][0]
        self.assertEqual((kept['tests'], kept['counts']['passed']),
                         ([name], 1))
        self.assertEqual(kept['diff_hash'], row['contract']['diff_hash'])
        self.assertTrue(kept['environment']['python'])
        # 別の候補の番号では、結果を読めない。
        self.assertTrue(self.mcp('get_candidate_test_result', id='nope',
                                 test_run_id=run)[0])

    def test_a_changed_candidate_is_not_tested(self):
        job = self.with_test()
        (self.base / '.localai-work' / job / 'candidate' / 'tests'
         / 'test_new.py').write_text(SUITE + '\n', encoding='utf-8')
        run = self.mcp('run_candidate_tests', id=job,
                       tests=['tests.test_new'])[1]['test_run_id']
        found = self.finish(lambda: self.mcp(
            'get_candidate_test_result', id=job, test_run_id=run)[1])
        self.assertEqual(found['status'], 'error')
        self.assertIn('中身が変わっています', found['result']['detail'])

    def test_the_chat_gets_the_reason_before_an_approval(self):
        job = self.with_test()
        agent = self.jobs.chat_agent
        turn = {'chat_id': 'c', 'turn_id': 't', 'user_text': '確かめて'}
        admin = Scope('user', owner_id='a', username='a', role='admin')
        found = agent.execute(admin, 'run_candidate_tests', {
            'id': job, 'tests': ['tests.test_gone']}, turn)
        self.assertIn('候補に無いテスト', found['error'])
        found = agent.execute(admin, 'run_candidate_tests', {
            'id': job, 'tests': ['tests.test_new.A.test_skip']}, turn)
        done = self.finish(lambda: agent.execute(
            admin, 'get_candidate_test_result',
            {'test_run_id': found['test_run_id']}, turn))
        self.assertEqual(done['status'], 'skipped')

    def test_nothing_runs_without_both_permissions(self):
        job = self.with_test()
        self.dev['allow_host_test_execution'] = False
        bad, found = self.mcp('run_candidate_tests', id=job,
                              tests=['tests.test_new.A.test_ok'])
        self.assertTrue(bad, found)
        self.assertEqual(self.codes(self.get('jobs/' + job), 'exec.test'),
                         ['TESTS_DISABLED'])
        self.assertEqual(self.get('jobs/' + job)['contract']['test_runs'], [])


if __name__ == '__main__':
    unittest.main()
