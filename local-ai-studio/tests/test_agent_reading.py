# -*- coding: utf-8 -*-
"""エージェントでつないだPCを、チャットから読む（実行能力設計 §131、J-07）。

対象PC側は本物のエージェントを動かす。通信だけを、同じプロセスの中でつなぐ。
"""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from agent.client_agent import AgentState, ClientAgent
from studio import agent_reading, chat_ssh_tools
from studio.chat_agent import ChatAgentTools
from studio.ownership import Scope
from studio.remote_service import RemoteService

ADMIN = Scope('user', owner_id='a', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='o', username='family', role='operator')


class AgentReadingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / 'project'
        (self.project / 'src').mkdir(parents=True)
        self.write('AGENTS.md', '関数名は英語で書く。\n')
        self.write('src/tax.py', 'FOOD_RATE = 0.08\n\ndef rate_for(kind):\n'
                                 '    return FOOD_RATE\n')
        self.config = {'development': {'enabled': True, 'remote': {
            'agent': {'enabled': True,
                      'db_path': str(self.base / 'agent.sqlite3')}}}}
        self.remote = RemoteService(self.base / 'app', self.config)
        self.server = self.remote.agent_server()
        self.addCleanup(self.server.close)
        self.pc = self.server.register_agent('居間のPC')
        self.target = self.pc['agent_id'] + '/shop'
        jobs, grants = Mock(), Mock()
        jobs.workspace_root.return_value = 'nonexistent'
        grants.list_for.return_value = []
        self.tools = ChatAgentTools(jobs, Mock(), grants, self.remote,
                                    self.config)
        self.turn = {'chat_id': 'c', 'turn_id': 't', 'user_text': '調べて',
                     'development_connection': {
                         'method': 'agent', 'target': self.target}}

    def write(self, name, text):
        (self.project / name).write_text(text, encoding='utf-8')

    def transport(self, method, path, payload):
        who = self.pc['agent_id']
        job = path.split('/')[-2]
        if path.endswith('/poll'):
            return {'job': self.server.next_job(who, wait_seconds=.2)}
        if path.endswith('/running'):
            return self.server.mark_running(who, job, payload['lease_id'])
        if path.endswith('/result'):
            return self.server.report_result(who, job, payload['result'],
                                             lease_id=payload['lease_id'])
        return {'cancel_requested': False}

    def connect(self):
        """対象PCのエージェントを動かす。"""
        agent = ClientAgent({
            'server_url': 'https://example.invalid',
            'agent_id': self.pc['agent_id'], 'token': self.pc['token'],
            'workspaces': {'shop': str(self.project)},
            'worktree_root': str(self.base / 'worktrees'),
            'state_dir': str(self.base / 'state'),
            'poll_interval_seconds': .01}, transport=self.transport)
        thread = threading.Thread(target=agent.run_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(agent.stop)
        deadline = time.monotonic() + 5
        while not self.server.list_agents()[0]['online'] \
                and time.monotonic() < deadline:
            time.sleep(.01)
        return agent

    def call(self, name, args, scope=ADMIN):
        return self.tools.execute(scope, name, args, turn=self.turn)

    def rows(self):
        return self.server._db.execute(
            'SELECT operation,args_json,result_json FROM agent_jobs').fetchall()

    def test_reads_with_the_same_tools_as_ssh(self):
        self.connect()
        names = [d['function']['name'] for d in
                 self.tools.connection_definitions(
                     ADMIN, self.turn['development_connection'])]
        self.assertEqual(names, [*chat_ssh_tools.VIEWS, 'get_approval_request'])
        found = self.call('search_workspace_text', {'terms': ['FOOD_RATE']})
        self.assertEqual([(m['path'], m['line']) for m in found['matches']],
                         [('src/tax.py', 1), ('src/tax.py', 4)])
        part = self.call('read_workspace_source',
                         {'file': 'src/tax.py', 'start': 1, 'end': 4})
        self.assertIn('FOOD_RATE = 0.08', part['text'])
        self.assertEqual(part['total_lines'], 4)
        self.assertIn('src/tax.py',
                      self.call('list_workspace_files', {})['files'])
        rules = self.call('agent_read', {
            'target': self.target, 'operation': 'read_instructions'})
        self.assertEqual(rules['data']['files'][0]['path'], 'AGENTS.md')

    def test_big_file_and_mistakes_lead_to_the_next_step(self):
        self.write('big.txt', ''.join(f'{n}行目の文です。\n'
                                      for n in range(1, 12001)))
        self.connect()
        part = self.call('read_workspace_source',
                         {'file': 'big.txt', 'start': 3000, 'end': 3002})
        self.assertIn('3000行目', part['text'])
        self.assertIn('list_workspace_files', self.call(
            'read_workspace_source', {'file': 'none.py'})['error'])
        self.assertIn('directory を書かずに', self.call(
            'search_workspace_text',
            {'terms': ['x'], 'directory': 'none'})['error'])

    def test_what_was_read_is_not_kept(self):
        agent = self.connect()
        self.call('read_workspace_source', {'file': 'src/tax.py'})
        self.call('search_workspace_text', {'terms': ['FOOD_RATE']})
        self.assertEqual(len(self.rows()), 2)
        for row in self.rows():
            self.assertNotIn('FOOD_RATE', ''.join(map(str, tuple(row))))
        self.assertEqual(self.remote.agent_jobs(), [])
        deadline = time.monotonic() + 5
        while agent.state._data['operations'] and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertNotIn('FOOD_RATE', (
            self.base / 'state' / 'agent_state.json').read_text('utf-8'))
        audit = ''.join(p.read_text('utf-8') for p in (
            self.base / 'runtime').glob('remote-audit*'))
        self.assertIn('search_text', audit)
        self.assertNotIn('FOOD_RATE', audit)

    def test_other_operations_keep_their_record_on_the_target(self):
        state = AgentState(self.base / 'other')
        for name in ('apply_files', 'read_files'):
            state.record_started(name, 'j', name)
            state.record_result(name, {'ok': True})
            state.mark_acked(name)
        self.assertEqual(list(state._data['operations']), ['apply_files'])

    def test_two_chats_do_not_lose_each_others_result(self):
        self.connect()
        found = []
        threads = [threading.Thread(target=lambda: found.append(self.call(
            'read_workspace_source', {'file': 'src/tax.py'})))
            for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(all('FOOD_RATE' in f.get('text', '') for f in found),
                        found)

    def test_says_why_it_cannot_read(self):
        error = self.call('list_workspace_files', {})['error']
        self.assertIn('「居間のPC」がつながっていません', error)
        self.assertEqual(self.rows(), [])
        # 電源を切った直後。まだつながって見えるが、返事は無い。
        self.server.next_job(self.pc['agent_id'])
        waiting, agent_reading.WAIT_SECONDS = agent_reading.WAIT_SECONDS, .1
        self.addCleanup(setattr, agent_reading, 'WAIT_SECONDS', waiting)
        self.assertIn('返事がありません',
                      self.call('list_workspace_files', {})['error'])
        # 頼んだまま残さない。次につながっても動かない。
        self.assertIsNone(self.server.next_job(self.pc['agent_id']))
        self.remote.agent_submit(self.pc['agent_id'], 'run_checks', {})
        job = self.server.next_job(self.pc['agent_id'])
        self.server.mark_running(self.pc['agent_id'], job['job_id'],
                                 job['lease_id'])
        self.assertIn('別の操作を動かしている',
                      self.call('list_workspace_files', {})['error'])

    def test_targets_show_the_folder_and_whether_it_answers(self):
        self.assertEqual(self.tools.agent_options(ADMIN), [
            {'value': self.pc['agent_id'], 'label': '居間のPC',
             'usable': False}])
        self.connect()
        expected = [{'value': self.target, 'label': '居間のPC / shop',
                     'usable': True}]
        self.assertEqual(self.tools.agent_options(ADMIN), expected)
        self.assertEqual(self.tools.agent_options(OPERATOR), [])
        self.server.revoke_agent(self.pc['agent_id'])
        self.assertEqual(self.tools.agent_options(ADMIN), [])

    def test_permission_and_target_are_checked_every_time(self):
        self.connect()
        self.assertIn('error', self.call(
            'list_workspace_files', {}, OPERATOR))
        self.assertIn('error', self.call('agent_read', {
            'target': 'agent-other/shop', 'operation': 'list_files'}))
        for operation in ('run_checks', 'apply_files', 'create_worktree'):
            self.assertIn('読む操作だけ', self.call('agent_read', {
                'target': self.target, 'operation': operation})['error'])
        for name in ('ssh_operation', 'git_status', 'run_isolated_command'):
            self.assertIn('error', self.call(name, {}))
        self.config['development']['capability_resource_operations'] = {
            'agent:' + self.pc['agent_id']: {'exec.inspect': False}}
        self.assertIn('error', self.call('list_workspace_files', {}))
        del self.config['development']['capability_resource_operations']
        self.config['development']['remote']['agent']['enabled'] = False
        self.assertIn('error', self.call('list_workspace_files', {}))
        # 接続を選んでいないチャットのモデルには、入口を見せない。
        self.assertNotIn('agent_read', json.dumps(
            self.tools.definitions(ADMIN)))

    def test_guidance_does_not_promise_changes(self):
        text = chat_ssh_tools.guidance('居間のPC / shop', 'agent')
        self.assertIn('居間のPC / shop', text)
        self.assertIn('変更やコマンドの実行はできない', text)
        self.assertNotIn('ssh', text.lower())
        self.assertNotIn('%', text)


if __name__ == '__main__':
    unittest.main()
