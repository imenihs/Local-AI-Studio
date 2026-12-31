# -*- coding: utf-8 -*-
"""SSHでつないだ対象を、ローカルと同じ道具で読む（チャットエージェント設計 §120）。

小さなモデルが読取に気付けることと、見せ方を変えても許可・対象の束縛・承認が
変わらないことを固定する。実SSH先へは触れない。
"""
import unittest
from unittest.mock import Mock

from tests.approval_helpers import attach
from studio import chat_ssh_tools
from studio.chat_agent import ChatAgentTools
from studio.chat_tool_loop import READ_TOOLS
from studio.ownership import Scope

ADMIN = Scope('user', owner_id='a', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='o', username='family', role='operator')
SSH = {'method': 'ssh', 'target': 'target'}
VIEW_NAMES = ('search_workspace_text', 'read_workspace_source',
              'list_workspace_files')


class FakeRemote:
    """SSH側の固定操作。渡された操作と引数を記録する。"""
    remote = {'allow_ssh': True, 'ssh_targets': {'target': {'allowed': True}}}

    def __init__(self):
        self.calls = []
        self.replies = {}

    def access(self):
        return {'ssh_enabled': True, 'ssh_targets': ['target']}

    def ssh_operation(self, target, operation, params=None, job_id=None,
                      base_sha=None, files=None):
        self.calls.append((target, operation, params))
        reply = self.replies.get(operation, {})
        if callable(reply):
            reply = reply(params)
        if 'status' in reply:
            return dict(reply)
        return {'status': 'succeeded', 'data': reply}


class ChatSshToolsTest(unittest.TestCase):
    def setUp(self):
        self.remote = FakeRemote()
        jobs = Mock()
        jobs.workspace_root.return_value = 'nonexistent'
        grants = Mock()
        grants.list_for.return_value = []
        self.agent = ChatAgentTools(
            jobs, Mock(), grants, self.remote, {'development': {'enabled': True}})
        self.turn = {'chat_id': 'c', 'turn_id': 't', 'user_text': '調べて',
                     'development_connection': SSH}

    def call(self, name, args, scope=ADMIN, turn=None):
        return self.agent.execute(scope, name, args, turn=turn or self.turn)

    def lines(self, count):
        self.remote.replies['read_files'] = {'files': [{
            'path': 'a.php', 'exists': True,
            'content': ''.join('行%d\n' % n for n in range(1, count + 1))}]}

    def test_same_reading_tools_as_local_are_offered(self):
        shown = {d['function']['name']: d['function'] for d in
                 self.agent.connection_definitions(ADMIN, SSH)}
        for name in VIEW_NAMES:
            self.assertIn(name, shown)
            # 対象は接続で決まる。欄があると、別の欄にまで対象の名前を書く。
            self.assertNotIn('workspace',
                             shown[name]['parameters']['properties'])
            self.assertIn(name, READ_TOOLS)
        operations = shown['ssh_operation']['parameters']['properties'][
            'operation']['enum']
        self.assertIn('create_worktree', operations)
        for hidden in ('read_files', 'search_text', 'list_files'):
            self.assertNotIn(hidden, operations)

    def test_definitions_are_not_shared_between_calls(self):
        first = self.agent.connection_definitions(ADMIN, SSH)
        first[0]['function']['parameters']['properties'].clear()
        second = self.agent.connection_definitions(ADMIN, SSH)
        self.assertTrue(second[0]['function']['parameters']['properties'])

    def test_search_goes_through_the_fixed_operation(self):
        self.remote.replies['search_text'] = {'matches': [
            {'path': 'a.php', 'line': 3, 'text': 'x', 'byte_offset': 9}]}
        result = self.call('search_workspace_text', {
            'terms': ['x'], 'workspace': 'target', 'directory': 'target'})
        self.assertNotIn('error', result)
        self.assertEqual(self.remote.calls,
                         [('target', 'search_text',
                           {'terms': ['x'], 'max_hits': 40})])
        self.assertEqual(result['matches'][0]['line'], 3)
        self.assertNotIn('byte_offset', result['matches'][0])

    def test_nothing_found_says_how_to_search_again(self):
        self.remote.replies['search_text'] = {'matches': []}
        result = self.call('search_workspace_text', {'terms': ['実績 案件']})
        self.assertIn('分ける', result['note'])

    def test_search_continues_after_the_hits_that_were_shown(self):
        # 1回で渡しきれない分は、渡した件数の次から続けられる。
        hits = [{'path': 'app/A.php', 'line': n, 'excerpt': '長' * 190,
                 'byte_offset': n} for n in range(40)]
        self.remote.replies['search_text'] = {
            'matches': hits, 'offset': 40, 'total_matches': 90,
            'truncated': True, 'next_cursor': '80'}
        result = self.call('search_workspace_text',
                           {'terms': ['x'], 'cursor': '40'})
        shown = len(result['matches'])
        self.assertLess(shown, 40)
        self.assertEqual(result['next_cursor'], str(40 + shown))
        self.assertEqual(result['total_matches'], 90)

    def test_an_older_script_on_the_target_keeps_its_cursor(self):
        hits = [{'path': 'a.py', 'line': n, 'excerpt': '長' * 190,
                 'byte_offset': n * 9} for n in range(50)]
        self.remote.replies['search_text'] = {
            'matches': hits, 'truncated': True, 'next_cursor': 'a.py:441'}
        result = self.call('search_workspace_text', {'terms': ['x']})
        last = result['matches'][-1]['line']
        self.assertEqual(result['next_cursor'], 'a.py:%d' % (last * 9))

    def test_range_is_cut_by_lines(self):
        self.lines(500)
        result = self.call('read_workspace_source',
                           {'file': 'a.php', 'start': 10, 'end': 12})
        self.assertEqual(
            (result['start'], result['end'], result['total_lines'],
             result['next_start']), (1, 120, 500, 121))
        self.assertIn('10│行10\n', result['text'])
        # 狭く頼まれたら、前後を足す。広く頼まれたら、そのまま（§120）。
        wide = self.call('read_workspace_source',
                         {'file': 'a.php', 'start': 200, 'end': 350})
        self.assertEqual((wide['start'], wide['end']), (200, 350))
        whole = self.call('read_workspace_source', {'file': 'a.php'})
        self.assertEqual(whole['end'], chat_ssh_tools.READ_LINES)
        last = self.call('read_workspace_source',
                         {'file': 'a.php', 'start': 499, 'end': 900})
        self.assertEqual((last['start'], last['next_start']), (381, None))
        self.assertIn('500行まで', self.call(
            'read_workspace_source', {'file': 'a.php', 'start': 501})['error'])

    def test_big_file_is_read_page_by_page(self):
        self.remote.replies['read_files'] = {
            'status': 'refused', 'error_message': 'file exceeds the limit'}
        pages = {0: ('一\n二\n', 10), 10: ('三\n四\n', 20), 20: ('五\n', None)}
        self.remote.replies['read_file_page'] = lambda p: dict(zip(
            ('content', 'next_offset'), pages[p['offset_bytes']]))
        result = self.call('read_workspace_source',
                           {'file': 'big.md', 'start': 2, 'end': 3})
        self.assertIn('二', result['text'])
        self.assertIn('三', result['text'])
        # 必要な行までで止める。全部で何行かは、読んでいないので言わない。
        self.assertEqual(len(self.remote.calls), 3)
        self.assertIsNone(result['total_lines'])
        self.assertEqual(result['next_start'], 4)

    def test_a_big_file_changed_while_reading_is_not_mixed(self):
        self.remote.replies['read_files'] = {
            'status': 'refused', 'error_message': 'file exceeds the limit'}
        self.remote.replies['read_file_page'] = lambda p: {
            'content': '一\n', 'next_offset': p['offset_bytes'] + 4,
            'sha256': 'v%d' % p['offset_bytes']}
        result = self.call('read_workspace_source',
                           {'file': 'big.md', 'start': 2, 'end': 3})
        self.assertIn('書き換えられました', result['error'])

    def test_mistakes_come_back_with_the_way_out(self):
        self.remote.replies['read_files'] = {'files': [{'exists': False}]}
        self.assertIn('ファイルがありません', self.call(
            'read_workspace_source', {'file': 'none.php'})['error'])
        self.remote.replies['search_text'] = {
            'status': 'refused', 'error_message': 'Directory does not exist'}
        self.assertIn('directory を書かずに', self.call(
            'search_workspace_text',
            {'terms': ['x'], 'directory': 'no'})['error'])
        self.remote.replies['search_text'] = {
            'status': 'refused', 'error_message': 'Invalid cursor'}
        self.assertIn('next_cursor', self.call(
            'search_workspace_text', {'terms': ['x'], 'cursor': 'z'})['error'])
        self.assertIn('terms', self.call(
            'search_workspace_text', {'query': 'x'})['error'])

    def test_failure_is_not_reported_as_empty(self):
        self.remote.replies['search_text'] = {
            'status': 'failed', 'error_message': 'connection lost'}
        self.assertIn('connection lost', self.call(
            'search_workspace_text', {'terms': ['x']})['error'])

    def test_permission_is_unchanged(self):
        for scope, turn in (
                (OPERATOR, self.turn),
                (ADMIN, {**self.turn, 'development_connection':
                         {'method': 'none', 'target': None}})):
            result = self.call('search_workspace_text', {'terms': ['x']},
                               scope, turn)
            self.assertIn('error', result)
        self.assertIn('error', self.call(
            'read_workspace_source', {'file': 'a', 'workspace': 'other'}))
        self.remote.remote = {'allow_ssh': False, 'ssh_targets': {}}
        self.assertIn('error', self.call('list_workspace_files', {}))
        self.assertEqual(self.remote.calls, [])

    def test_waiting_for_approval_is_returned_as_it_is(self):
        waiting = {'status': 'confirmation_required',
                   'approval_request_id': 'r1'}
        for name, args in (('search_workspace_text', {'terms': ['x']}),
                           ('read_workspace_source', {'file': 'a'}),
                           ('list_workspace_files', {})):
            self.assertEqual(chat_ssh_tools.execute(
                name, args, 'target', lambda *_: dict(waiting)), waiting)

    def test_fields_written_outside_params_are_taken_in(self):
        self.assertEqual(
            chat_ssh_tools.flatten({'operation': 'run_checks',
                                    'profile': 'unit'}, ('profile',)),
            {'operation': 'run_checks', 'params': {'profile': 'unit'}})
        same = {'operation': 'probe'}
        self.assertEqual(chat_ssh_tools.flatten(same, ('profile',)), same)

    def test_writes_still_need_approval(self):
        attach(self.agent)
        result = self.call('ssh_operation', {
            'operation': 'create_worktree', 'job_id': 'job-1',
            'base_sha': 'a' * 40})
        self.assertTrue(result.get('approval_request_id'), result)
        self.assertEqual(self.remote.calls, [])

    def test_guidance_names_the_tools(self):
        text = chat_ssh_tools.guidance('target')
        for name in VIEW_NAMES:
            self.assertIn(name, text)


if __name__ == '__main__':
    unittest.main()
