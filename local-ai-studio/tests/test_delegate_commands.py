# -*- coding: utf-8 -*-
"""委任先のモデルが選んだ調査コマンド（実行能力設計 §3.6・§104、T-15）。"""
import asyncio
import json
import time
import unittest
from unittest.mock import patch

from studio import mcp_person
from studio.delegate_commands import parse_command_request
from tests.test_delegate_workspace import DelegateWorkspaceTest as _Base


def ask_for(*commands, note='', **more):
    return note + json.dumps({'command_requests': [
        {'command': c, 'reason': '確かめる', **more} for c in commands]},
        ensure_ascii=False)


class CommandTest(_Base):
    def setUp(self):
        super().setUp()
        self.answers = []
        self.runs = []
        self.reply = {'stdout': '3\n', 'stderr': '', 'exit_code': 0,
                      'status': 'completed', 'elapsed_seconds': 0.2,
                      'stdout_lines': 1, 'cleanup': 'terminated',
                      'source': {'files': 2, 'sha256': 'a' * 64,
                                 'complete': True, 'not_copied': {}}}
        self.service = self.find_service()
        self.dev = self.service.config['development']
        self.dev['remote'] = {'allow_isolated_exec': True}

        async def ask(role, prompt, model=None, thinking=None,
                      partial_sink=None):
            self.seen.append((role, prompt, model, thinking))
            return self.answers.pop(0) if self.answers else '終わりました。'
        self.service.ask = ask

        def run(workspace, command, paths=None, timeout_seconds=None):
            self.runs.append((workspace, command, paths, timeout_seconds))
            if isinstance(self.reply, Exception):
                raise self.reply
            return dict(self.reply)
        self.service.jobs.isolated.run = run

    def find_service(self):
        for route in self.client.app.routes:
            for cell in getattr(route.endpoint, '__closure__', None) or () \
                    if hasattr(route, 'endpoint') else ():
                found = getattr(cell.cell_contents, '__self__', None)
                if type(found).__name__ == 'DelegateService':
                    return found
        self.fail('DelegateService が見つからない')

    def delegate(self, **extra):
        result, error = self.call('delegate_review', {
            'prompt': '数えて', 'workspace': 'project', 'thinking': False,
            **extra})
        self.assertFalse(error, result)
        return result

    def test_the_result_reaches_the_model_and_the_record(self):
        self.answers = [ask_for('ls | wc -l', note='数えます。'),
                        '3件です [根拠: コマンドの結果1]']
        result = self.delegate()
        self.assertIn('command_requests', self.seen[0][1])
        self.assertEqual(self.runs, [('project', 'ls | wc -l', None, None)])
        self.assertIn('コマンドの結果1（終了コード 0）', self.seen[1][1])
        self.assertIn('$ ls | wc -l\n3', self.seen[1][1])
        self.assertEqual((result['status'], result['corrections']),
                         ('complete', 0), result)
        self.assertEqual(result['commands'][0]['status'], 'completed')
        self.assertEqual(result['commands'][0]['source']['files'], 2)
        shown = self.client.get(
            '/api/v1/dev/delegations/' + result['session_id']).json()
        self.assertEqual(shown['commands'], [{
            'name': 'コマンドの結果1', 'command': 'ls | wc -l',
            'status': 'completed', 'exit_code': 0, 'detail': None}])
        self.assertIsNone(shown['prompt'])

    def test_a_later_turn_shows_what_it_asked(self):
        self.answers = ['3件です [根拠: コマンドの結果1]'] * 4
        first = self.delegate(purpose='ファイルを数える')
        shown = self.client.get(
            '/api/v1/dev/delegations/' + first['session_id']).json()
        self.assertEqual((shown['goal'], shown['prompt']),
                         ('ファイルを数える', '数えて'))

    def test_the_same_mistake_twice_ends_the_corrections(self):
        # 委任と調査の設計 §21: 同じ理由で直らなければ、時間を使い続けない。
        self.answers = ['3件です [根拠: コマンドの結果1]'] * 4
        result = self.delegate()
        self.assertEqual((result['status'], result['corrections']),
                         ('format_error', 1), result)
        self.assertEqual(len(self.seen), 2)
        self.assertIn('3件です', result['answer'])

    def test_a_reader_without_the_permission_never_gets_it(self):
        # 設定が無効、承認が要る、本人に開いていない接続の3つ。
        original = mcp_person.McpCaller.__init__

        def limited(caller, *args):
            original(caller, *args)
            caller.member = True
        for name in ('disabled', 'approval', 'member'):
            with self.subTest(name=name):
                self.seen.clear()
                self.runs.clear()
                self.dev['remote'] = {
                    'allow_isolated_exec': name != 'disabled'}
                self.dev['capability_operations'] = {
                    'exec.inspect': 'confirm'} if name == 'approval' else {}
                self.answers = [ask_for('ls'), '読んだ範囲で答えます。']
                with patch.object(mcp_person.McpCaller, 'check',
                                  lambda *_: None), \
                        patch.object(mcp_person.McpCaller, '__init__',
                                     limited if name == 'member'
                                     else original):
                    result = self.delegate()
                self.assertNotIn('【調査コマンド】', self.seen[0][1])
                # 勝手に頼んできても動かさず、動かしていないと伝える。
                self.assertEqual(self.runs, [])
                self.assertIn('実行していない', self.seen[1][1])
                self.assertEqual(result['commands'][0]['status'], 'not_run')

    def test_permission_is_checked_again_at_every_run(self):
        def run(*_args):
            self.runs.append(1)
            self.dev['remote']['allow_isolated_exec'] = False
            return dict(self.reply)
        self.service.jobs.isolated.run = run
        self.answers = [ask_for('ls'), ask_for('ls -l'), '答え']
        result = self.delegate()
        self.assertEqual(self.runs, [1])
        self.assertEqual([c['status'] for c in result['commands']],
                         ['completed', 'not_run'])

    def test_refusals_and_unfinished_runs_are_not_a_success(self):
        for reply, word, status in (
                (ValueError('実行していません: WSLを起動できません'),
                 '実行していない', 'not_run'),
                ({**self.reply, 'status': 'time_limit', 'exit_code': None},
                 '時間の上限で止めた', 'time_limit'),
                ({**self.reply, 'status': 'unknown', 'exit_code': None},
                 '結果は分からない', 'unknown')):
            with self.subTest(status=status):
                self.seen.clear()
                self.reply = reply
                self.answers = [ask_for('ls'), '答え']
                result = self.delegate()
                self.assertIn(word, self.seen[1][1])
                self.assertEqual(result['commands'][0]['status'], status)

    def test_same_command_and_extra_commands_do_not_run(self):
        self.answers = [ask_for('ls', 'pwd'), ask_for('ls'), '答え']
        result = self.delegate()
        self.assertEqual(len(self.runs), 1)
        self.assertIn('残りの1件は動かしていない', self.seen[1][1])
        self.assertIn('同じ命令の結果を渡してある（コマンドの結果1）',
                      self.seen[2][1])
        self.assertEqual(result['status'], 'complete')

    def test_rounds_are_shared_with_reading_and_stop(self):
        self.answers = [ask_for('echo %d' % n) for n in range(9)]
        result = self.delegate()
        self.assertEqual(len(self.runs), 5)
        self.assertEqual((result['status'], result['failure_code']),
                         ('partial', 'fetch_exhausted'))

    def test_command_and_reading_in_one_answer(self):
        (self.project / 'src' / 'a.py').write_text('A = 1\n', encoding='utf-8')
        self.answers = [json.dumps({
            'command_requests': [{'command': 'ls'}],
            'fetch_requests': [{'path': 'src/a.py', 'start': 1, 'end': 9}]}),
            '答え']
        result = self.delegate()
        self.assertIn('コマンドの結果1', self.seen[1][1])
        self.assertIn('A = 1', self.seen[1][1])
        self.assertEqual(result['fetch_rounds'], 1)

    def test_long_output_is_cut_to_the_context(self):
        self.reply['stdout'] = '長い行\n' * 8000
        self.answers = [ask_for('cat x'), '答え']
        result = self.delegate()
        self.assertIn('文脈の予算のため途中まで', self.seen[1][1])
        self.assertEqual(result['status'], 'complete')

    def test_asking_for_the_same_lines_again_ends_the_delegation(self):
        # 分割のときに、同じ依頼文での生成を時間切れまで繰り返す形に
        # なっていた。進まないことを、すぐに結果として返す。
        (self.project / 'src' / 'a.py').write_text('A = 1\n', encoding='utf-8')
        again = json.dumps({'fetch_requests': [
            {'path': 'src/a.py', 'start': 1, 'end': 1}]})
        self.answers = [again] * 6
        result = self.delegate()
        self.assertEqual((result['status'], result['failure_code']),
                         ('partial', 'fetch_no_progress'))
        self.assertEqual(len(self.seen), 2)

    def test_cancel_during_a_command_is_recorded(self):
        def run(*_args):
            self.runs.append(1)
            time.sleep(1)
            return dict(self.reply)
        self.service.jobs.isolated.run = run
        self.answers = [ask_for('sleep 1', note='途中のメモ')]
        with self.client:
            async def scenario():
                got = await self.service.specialist(
                    'review', '数えて', workspace='project', thinking=False,
                    async_mode=True, may_run=True)
                while not self.runs:
                    await asyncio.sleep(0.01)
                found = self.service.delegation_detail(got['session_id'])
                self.assertEqual(found['phase'], 'running_command')
                return await self.service.cancel_delegation_session(
                    got['session_id'])
            done = self.client.portal.call(scenario)
        self.assertTrue(done['cancelled'], done)
        found = self.service.delegation_detail(done['session_id'])
        self.assertIn('途中のメモ', found['partial_answer'])


class ParseTest(unittest.TestCase):
    def test_only_real_requests_are_picked(self):
        self.assertIsNone(parse_command_request(None))
        self.assertIsNone(parse_command_request('command_requests は使わない'))
        self.assertIsNone(parse_command_request(
            '{"command_requests": [{"command": ""}, 3]}'))
        found, others = parse_command_request(
            '説明 {x} {"command_requests": [{"command": "a {b}"}, '
            '{"command": "c"}]}')
        self.assertEqual((found['command'], others), ('a {b}', 1))


# 土台のテストは、元のファイルで動かす。
for _name in dir(_Base):
    if _name.startswith('test_') and _name in _Base.__dict__:
        setattr(CommandTest, _name, None)
del _Base

if __name__ == '__main__':
    unittest.main()
