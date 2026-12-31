# -*- coding: utf-8 -*-
"""チャットエージェント段階1（docs/設計/確定設計/チャットエージェント設計.md）の回帰テスト。

ツールループ・権限（admin/operator/chat）・異常時（ツール失敗・上限）を
固定する。実モデルは使わず、推論を差し替えて tool_calls を流す。
"""
import json
import re
import unittest
from unittest.mock import Mock

from tests.approval_helpers import attach, run_approved
from tests.static_text import read_static
from studio import chat_card_claim as card_claim
from studio.candidate_contract import CandidateContractMixin
from studio.chat_agent import (ChatAgentTools, access_level,
                               allowed_tool_names, chat_agent_config,
                               parse_tool_call)
from studio.jobs.store import STATUS_LABELS
from studio.ownership import Scope
from tests.test_web_sources import AppCopyCase

CONFIG = {'development': {'enabled': True}}
ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='op-id', username='family', role='operator')
CHAT = Scope('user', owner_id='chat-id', username='guest', role='chat')
SHARED = Scope('shared')


class FakeJobs(CandidateContractMixin):
    # 契約（§95）は本物を使い、ファイルと持ち主の照合だけを省く。
    def _content_blockers(self, row):
        return []

    def _owner_blockers(self, job_id):
        return []

    def __init__(self):
        self.submitted = []
        self.base = '/nonexistent'
        self.requests = {'own-job': {'owner_id': 'op-id', 'goal': 'g'},
                         'other-job': {'owner_id': 'someone', 'goal': 'g'}}

    def workspace_files(self, workspace, cursor=None, limit=500):
        return {'workspace': workspace, 'files': ['a.py'], 'total': 1,
                'truncated': False, 'next_cursor': None,
                'cursor': cursor, 'limit': limit}

    def search_workspace(self, workspace, terms, directory=None,
                         max_hits=50, cursor=None):
        return {'workspace': workspace, 'terms': terms,
                'matches': [{'path': 'a.py', 'line': 1, 'term': terms[0],
                             'excerpt': 'body'}],
                'truncated': False, 'next_cursor': None}

    def read_source(self, workspace, name, start, end):
        if name == 'missing.py':
            raise ValueError('File missing or too large: ' + name)
        return {'workspace': workspace, 'file': name, 'start': start,
                'end': end, 'total_lines': end, 'text': 'body\n'}

    def list(self, limit, offset, status, q, owner_id=None, hidden=None):
        return [{'id': 'own-job', 'status': 'queued', 'owner_id': owner_id}]

    def rejection(self, job_id):
        return None

    def raw_request(self, job_id):
        if job_id not in self.requests:
            raise KeyError(job_id)
        return self.requests[job_id]

    def get(self, job_id):
        return {'id': job_id, 'status': 'needs_review', 'stage': 'review',
                'error': None, 'request': {'goal': 'g', 'files': ['a.py'],
                                           'workspace': 'self', 'mode': 'auto',
                                           'patches': {'a.py': 'secret'}},
                'result': {'changed': ['a.py']}, 'next_action': 'review it',
                'promotion': None}

    def diff(self, job_id, offset, limit):
        return {'offset': offset, 'total_chars': 4, 'text': 'diff',
                'status': 'needs_review', 'complete': True}

    def submit(self, payload, owner_id=None, rules_for=None):
        self.submitted.append((payload, owner_id))
        return {'id': 'new-job', 'status': 'queued'}


class FakeGrants:
    def list_for(self, owner_id):
        return ['self'] if owner_id == 'op-id' else []


class FakeGit:
    def status(self):
        return {'status': '## main\n'}

    def log(self, limit, path):
        return {'log': 'abc subject'}

    def diff(self, paths, staged, commit, offset, limit):
        return {'text': 'git diff', 'total_chars': 8}


class FakeRemote:
    def status(self):
        return {'ssh_enabled': True, 'ssh_targets': ['target']}


def make_tools(config=None):
    jobs = FakeJobs()
    tools = ChatAgentTools(jobs, lambda workspace=None: FakeGit(),
                           FakeGrants(), FakeRemote(), config or CONFIG,
                           health=lambda: {'version': 'test'})
    return tools, jobs


class PermissionTest(unittest.TestCase):
    def test_roles(self):
        self.assertEqual(access_level(ADMIN), 'admin')
        self.assertEqual(access_level(SHARED), 'admin')
        self.assertEqual(access_level(OPERATOR), 'operator')
        self.assertIsNone(access_level(CHAT))
        self.assertIsNone(access_level(Scope('denied')))
        self.assertIsNone(access_level(None))

    def test_chat_role_gets_no_tools(self):
        self.assertEqual(allowed_tool_names(CHAT, CONFIG), [])
        tools, _ = make_tools()
        self.assertEqual(tools.definitions(CHAT), [])
        result = tools.execute(CHAT, 'list_workspace_files', {})
        self.assertIn('error', result)

    def test_operator_has_no_git_or_remote(self):
        names = allowed_tool_names(OPERATOR, CONFIG)
        self.assertIn('read_workspace_source', names)
        self.assertIn('submit_development_job', names)
        for name in ('git_status', 'git_log', 'git_diff', 'remote_status'):
            self.assertNotIn(name, names)
        tools, _ = make_tools()
        self.assertIn('error', tools.execute(OPERATOR, 'remote_status', {}))

    def test_admin_and_shared_get_read_tools(self):
        for scope in (ADMIN, SHARED):
            names = allowed_tool_names(scope, CONFIG)
            self.assertIn('git_status', names)
            self.assertIn('remote_status', names)

    def test_disabled_config_gets_no_tools(self):
        off = {'development': {'enabled': False}}
        self.assertEqual(allowed_tool_names(ADMIN, off), [])
        off2 = {'development': {'enabled': True,
                                'chat_agent': {'enabled': False}}}
        self.assertEqual(allowed_tool_names(ADMIN, off2), [])


class ExecuteTest(unittest.TestCase):
    def test_operator_workspace_grant(self):
        tools, _ = make_tools()
        self.assertIn('files', tools.execute(
            OPERATOR, 'list_workspace_files', {'workspace': 'self'}))
        result = tools.execute(OPERATOR, 'list_workspace_files',
                               {'workspace': 'project'})
        self.assertEqual(result.get('error'), 'RESOURCE_NOT_AVAILABLE')

    def test_operator_own_job_only(self):
        tools, _ = make_tools()
        own = tools.execute(OPERATOR, 'get_development_job', {'id': 'own-job'})
        self.assertEqual(own['status'], 'needs_review')
        self.assertNotIn('patches', json.dumps(own))
        other = tools.execute(OPERATOR, 'get_development_job',
                              {'id': 'other-job'})
        self.assertEqual(other.get('error'), 'Unknown job')
        listed = tools.execute(OPERATOR, 'list_development_jobs', {})
        self.assertEqual(listed['jobs'][0]['owner_id'], 'op-id')

    def test_operator_submit_requires_confirmation(self):
        tools, jobs = make_tools()
        attach(tools)
        args = {'goal': '直す', 'files': ['a.py'], 'workspace': 'self'}
        result = tools.execute(OPERATOR, 'submit_development_job', args)
        self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(jobs.submitted, [])
        result = tools.execute(OPERATOR, 'submit_development_job',
                               {**args, 'confirm': True})
        self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(jobs.submitted, [])
        result = run_approved(tools, OPERATOR, 'submit_development_job',
                              args, None)
        self.assertEqual(result['id'], 'new-job')
        payload, owner_id = jobs.submitted[0]
        self.assertEqual(owner_id, 'op-id')
        self.assertEqual(payload['mode'], 'auto')
        self.assertNotIn('auto_promote', payload)
        self.assertNotIn('remote', payload)

    def test_admin_submit_is_candidate_only(self):
        tools, jobs = make_tools()
        result = tools.execute(ADMIN, 'submit_development_job',
                               {'goal': '直す', 'files': ['a.py']})
        self.assertEqual(result['status'], 'queued')
        payload, owner_id = jobs.submitted[0]
        self.assertIsNone(owner_id)
        # auto_promote 等は引数自体が無いため未知引数として拒否される。
        bad = tools.execute(ADMIN, 'submit_development_job',
                            {'goal': 'x', 'files': ['a.py'],
                             'auto_promote': True})
        self.assertIn('error', bad)
        self.assertEqual(len(jobs.submitted), 1)

    def test_unknown_tool_and_bad_args_are_errors_not_exceptions(self):
        tools, _ = make_tools()
        self.assertIn('error', tools.execute(ADMIN, 'ssh_operation', {}))
        self.assertIn('error', tools.execute(
            ADMIN, 'read_workspace_source', {'file': 'missing.py'}))
        self.assertIn('error', tools.execute(
            ADMIN, 'read_workspace_source', {}))

    def test_parse_tool_call(self):
        name, args = parse_tool_call(
            {'function': {'name': 'git_status', 'arguments': {'workspace': 'self'}}})
        self.assertEqual((name, args), ('git_status', {'workspace': 'self'}))
        name, args = parse_tool_call(
            {'function': {'name': 'git_status', 'arguments': '{"workspace": "self"}'}})
        self.assertEqual(args, {'workspace': 'self'})
        with self.assertRaises(ValueError):
            parse_tool_call({'function': {'arguments': {}}})


class ChatLoopTest(AppCopyCase):
    """Web UI チャット経路でツールループが回ることを固定する。"""

    def setUp(self):
        super().setUp()
        dev = self.m.CONFIG.setdefault('development', {})
        dev.update({'enabled': True, 'allow_source_read': True,
                    'workspaces': {'self': str(self.m.BASE)}})
        self.calls = []

    def install_infer(self, script):
        """script: 呼び出し回ごとのフレーム列を返す関数。"""
        async def infer(h, model, messages, stream=False, **extra):
            self.calls.append((messages, extra))
            for frame in script(len(self.calls), messages):
                yield frame
        self.m.infer = infer

    @staticmethod
    def tool_frame(name, args):
        return {'message': {'content': '', 'tool_calls': [
            {'function': {'name': name, 'arguments': args}}]},
            'done': False}

    @staticmethod
    def text_frames(text):
        return [{'message': {'content': text}, 'done': False},
                {'done': True, 'done_reason': 'stop'}]

    def chat(self, text='調べて', effort='none'):
        cid = self.c.post('/api/chats', json={}).json()['id']
        r = self.c.post('/api/chat', json={
            'chat_id': cid, 'text': text, 'mode': 'qwen',
            'reasoning_effort': effort})
        r.raise_for_status()
        events = [json.loads(x) for x in r.text.splitlines() if x.strip()]
        return cid, events

    def test_ssh_repeated_read_is_dispatched_again(self):
        with self.assertRaisesRegex(ValueError,'directory'):
            self.m.dev_jobs.chat_agent._ssh_operation(ADMIN,'admin',{'target':'fixture-ssh','operation':'list_files','params':{'paths':['docs']}})
        remote = self.m.dev_jobs.chat_agent.remote
        remote.remote.update(allow_ssh=True, ssh_targets={'fixture-ssh': {'allowed': True}})
        remote.ssh_operation = Mock(side_effect=[
            {'status':'succeeded','data':{'files':[{'path':'CLAUDE.md','content':'RULE'}]}},
            {'status':'succeeded','data':{'files':['a.php']}},
            {'status':'succeeded','data':{'files':['a.php','b.php']}}])
        def script(n, messages):
            self.assertIn('tools', self.calls[-1][1])
            if n <= 2:
                return [self.tool_frame('ssh_operation',{'operation':'list_files','target':'fixture-ssh'}),
                        {'done':True,'done_reason':'stop'}]
            return self.text_frames('b.php が増えました')
        self.install_infer(script)
        cid = self.c.post('/api/chats',json={}).json()['id']
        req = {'chat_id':cid,'mode':'qwen','text':'ソースの一覧を調べて',
               'development_connection':{'method':'ssh','target':'fixture-ssh'}}
        response = self.c.post('/api/chat',json=req).raise_for_status()
        self.assertEqual(json.loads(response.text.splitlines()[-1])['type'],'done',response.text[-500:])
        self.assertEqual(remote.ssh_operation.call_count,3)
        self.assertEqual(len(self.calls),3)
        self.assertIn('b.php', self.calls[-1][0][-1]['content'])

    def test_ssh_research_question_uses_model_tool_loop(self):
        # T-12: 調査質問を正規表現で分類せず、モデルがツールで取得する。
        remote = self.m.dev_jobs.chat_agent.remote
        remote.remote.update(allow_ssh=True, ssh_targets={'fixture-ssh': {'allowed': True}})
        path = 'views/sample.php'
        results = [{'files': [{'path':'CLAUDE.md', 'content':'ROOT_RULE'}]},
                   {'files':[path], 'literal_search':True, 'scanned':510},
                   {'files':[{'path':path, 'exists':True, 'content':'@if ($write)\n<a>申請を登録</a>'}]}]
        remote.ssh_operation = Mock(side_effect=[{'status':'succeeded','data':v} for v in results])
        def script(n, messages):
            if n == 1:
                self.assertIn('tools', self.calls[-1][1])
                return [self.tool_frame('ssh_operation',{'operation':'list_files','target':'fixture-ssh','params':{'contains':['申請を登録']}}),
                        {'done':True,'done_reason':'stop'}]
            if n == 2:
                return [self.tool_frame('ssh_operation',{'operation':'read_files','target':'fixture-ssh','params':{'paths':[path]}}),
                        {'done':True,'done_reason':'stop'}]
            return self.text_frames(path+' 1行目の $write が表示条件です')
        self.install_infer(script)
        cid = self.c.post('/api/chats',json={}).json()['id']
        req = {'chat_id':cid,'mode':'qwen','text':'申請登録ボタンの表示条件を調べて',
               'development_connection':{'method':'ssh','target':'fixture-ssh'}}
        response = self.c.post('/api/chat',json=req).raise_for_status()
        self.assertEqual(json.loads(response.text.splitlines()[-1])['type'],'done',response.text[-500:])
        calls = remote.ssh_operation.call_args_list
        self.assertEqual([c.args[1] for c in calls],['read_instructions','list_files','read_files'])

    def test_ssh_root_instruction_is_read_before_inference(self):
        agent = self.m.dev_jobs.chat_agent
        agent.remote.remote.update(allow_ssh=True, ssh_targets={'fixture-ssh': {'allowed': True}})
        body = 'rule\n' * 1900 + 'END_OF_RULES'
        agent.remote.ssh_operation = Mock(return_value={
            'status': 'succeeded',
            'data': {'files': [{'path': 'CLAUDE.md', 'content': body, 'truncated': False}]},
        })

        def script(n, messages):
            system = next(m['content'] for m in messages if m['role'] == 'system')
            self.assertIn('【CLAUDE.md】\n' + body, system)
            return self.text_frames('指示書を確認しました。')

        self.install_infer(script)
        cid = self.c.post('/api/chats', json={}).json()['id']
        request = {'chat_id': cid, 'text': 'CLAUDE.mdをまずよみ込んで', 'mode': 'auto',
                   'development_connection': {'method': 'ssh', 'target': 'fixture-ssh'}}
        response = self.c.post('/api/chat', json=request).raise_for_status()
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([x['phase'] for x in events if x['type'] == 'tool'], ['start', 'ok'])
        self.assertEqual(events[-1]['type'], 'done', events[-1])
        for event in events:
            if event['type'] == 'tool':
                self.assertNotIn('END_OF_RULES', event.get('detail', ''))
        # 「読んで」と頼まれただけでも、ほかの質問と同じ道具を渡す（T-12）。
        self.assertIn('tools', self.calls[-1][1])
        agent.remote.ssh_operation.assert_called_once_with(
            'fixture-ssh', 'read_instructions', params=None, job_id=None, base_sha=None, files=None)

    def test_selected_ssh_reads_rules_before_auto_plan_and_refreshes_each_turn(self):
        remote = self.m.dev_jobs.chat_agent.remote
        remote.remote.update(allow_ssh=True, ssh_targets={
            'fixture-a': {'allowed': True}, 'fixture-b': {'allowed': True},
        })
        read_targets = []

        def read(target, operation, **kwargs):
            self.assertEqual(operation, 'read_instructions')
            read_targets.append(target)
            return {'status': 'succeeded', 'data': {'files': [
                {'path': 'AGENTS.md', 'content': f'RULE-{target}-{len(read_targets)}'},
                {'path': 'CLAUDE.md', 'content': 'SECOND_PROJECT_FILE'},
            ]}}

        remote.ssh_operation = Mock(side_effect=read)
        cases = ('fixture-a', 'fixture-a', 'fixture-b')

        def script(n, messages):
            turn_index = (n - 1) // 2
            self.assertEqual(read_targets, list(cases[:turn_index + 1]))
            system = next(m['content'] for m in messages if m['role'] == 'system')
            self.assertIn(f'RULE-{cases[turn_index]}-{turn_index + 1}', system)
            self.assertIn('SECOND_PROJECT_FILE', system)
            self.assertEqual(system.count('RULE-fixture-'), 1)
            return self.text_frames('{"mode":"normal"}' if n % 2 else '調査結果です。')

        self.install_infer(script)
        cid = self.c.post('/api/chats', json={}).json()['id']
        for target in cases:
            response = self.c.post('/api/chat', json={
                'chat_id': cid, 'text': '既存の構成を調査して', 'mode': 'auto',
                'development_connection': {'method': 'ssh', 'target': target},
            }).raise_for_status()
            events = [json.loads(line) for line in response.text.splitlines()]
            stages = [x['type'] for x in events if x['type'] in ('stage', 'tool')]
            self.assertEqual(stages[:2], ['tool', 'tool'])
            self.assertEqual(events[-1]['type'], 'done', events[-1])
        self.assertEqual(len(self.calls), 6)

    def ask_ssh(self, reply, script):
        """指示書の読取が reply になる対象で、1回質問する。"""
        remote = self.m.dev_jobs.chat_agent.remote
        remote.remote.update(allow_ssh=True, ssh_targets={'fixture-a': {'allowed': True}})
        remote.ssh_operation = Mock(return_value=reply)
        self.install_infer(script)
        cid = self.c.post('/api/chats', json={}).json()['id']
        response = self.c.post('/api/chat', json={
            'chat_id': cid, 'text': '構成を調べて', 'mode': 'qwen',
            'development_connection': {'method': 'ssh', 'target': 'fixture-a'},
        }).raise_for_status()
        return remote, [json.loads(line) for line in response.text.splitlines()]

    def test_an_unreachable_ssh_target_is_an_error(self):
        _, events = self.ask_ssh(
            {'status': 'failed', 'error_message': 'SSH unavailable'},
            lambda n, messages: self.fail('つながらないのに推論した'))
        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('SSH unavailable', events[-1]['text'])

    def test_a_project_without_rules_can_be_asked_about(self):
        _, events = self.ask_ssh(
            {'status': 'succeeded', 'data': {'files': []}},
            lambda n, messages: self.text_frames('調べました。'))
        self.assertEqual(events[-1]['type'], 'done', events[-1])
        self.assertIn('ルートに指示書は無い', self.calls[0][0][0]['content'])
        self.assertFalse([e for e in events if e['type'] == 'warning'
                          and '変更は' in e['text']])

    def test_unclear_rules_hold_changes_but_not_reading(self):
        # 自律作業設計 §4: 止めるのは変更だけ。調査は続ける。
        for files, reason in (
                ([{'path': 'CLAUDE.md', 'content': 'partial', 'truncated': True}],
                 '後ろを読めていません'),
                ([{'path': 'CLAUDE.md', 'content': '日本語コメントは必須'},
                  {'path': 'AGENTS.md', 'content': '日本語コメントは不要'}], '矛盾')):
            def script(n, messages):
                if n == 1:
                    return [self.tool_frame('ssh_operation', {
                        'operation': 'create_worktree', 'target': 'fixture-a'}),
                        {'done': True, 'done_reason': 'stop'}]
                self.assertIn(reason, messages[-1]['content'])
                if n == 2:
                    return [self.tool_frame('ssh_operation', {
                        'operation': 'repo_state', 'target': 'fixture-a'}),
                        {'done': True, 'done_reason': 'stop'}]
                return self.text_frames('調べました。')
            with self.subTest(reason=reason):
                self.calls.clear()

                def checked(n, messages, script=script):
                    return script(n, messages) if n < 3 else self.text_frames('調べました。')
                remote, events = self.ask_ssh(
                    {'status': 'succeeded', 'data': {'files': files}}, checked)
                self.assertEqual(events[-1]['type'], 'done', events[-1])
                self.assertTrue([e for e in events if e['type'] == 'warning'
                                 and reason in e['text']])
                # 変更は対象PCまで届かず、読取は届く。
                self.assertEqual([c.args[1] for c in remote.ssh_operation.call_args_list],
                                 ['read_instructions', 'repo_state'])

    def test_tool_result_returns_to_model_and_is_recorded(self):
        def script(n, messages):
            if n == 1:
                return [self.tool_frame('list_workspace_files',
                                        {'workspace': 'self'}),
                        {'done': True, 'done_reason': 'stop'}]
            tool_msgs = [m for m in messages if m.get('role') == 'tool']
            assert tool_msgs and 'app.py' in tool_msgs[0]['content']
            return self.text_frames('app.py があります。')
        self.install_infer(script)
        cid, events = self.chat()
        kinds = [e['type'] for e in events]
        self.assertIn('tool', kinds)
        tool_events = [e for e in events if e['type'] == 'tool']
        self.assertEqual([e['phase'] for e in tool_events], ['start', 'ok'])
        self.assertEqual(events[-1]['type'], 'done')
        # ツール定義がモデルへ渡っている。
        self.assertIn('tools', self.calls[0][1])
        names = {t['function']['name'] for t in self.calls[0][1]['tools']}
        self.assertIn('list_workspace_files', names)
        self.assertIn('submit_development_job', names)
        # 実行記録が保存済み回答に残り、次ターンの文脈になる。
        msgs = self.c.get(f'/api/chats/{cid}/messages').json()['messages']
        self.assertIn('【ツール実行記録】', msgs[-1]['content'])
        self.assertIn('list_workspace_files: ok', msgs[-1]['content'])

    def test_tool_error_recovers(self):
        def script(n, messages):
            if n == 1:
                return [self.tool_frame('read_workspace_source',
                                        {'file': 'no-such-file.py'}),
                        {'done': True, 'done_reason': 'stop'}]
            return self.text_frames('そのファイルはありませんでした。')
        self.install_infer(script)
        cid, events = self.chat()
        tool_events = [e for e in events if e['type'] == 'tool']
        self.assertEqual(tool_events[-1]['phase'], 'error')
        self.assertEqual(events[-1]['type'], 'done')

    def test_submit_job_shows_id_in_chat(self):
        agent = self.m.dev_jobs.chat_agent
        original = agent.execute
        agent.execute = lambda scope, name, args: (
            {'id': 'job-123', 'status': 'queued', 'workspace': 'self'}
            if name == 'submit_development_job' else original(scope, name, args))
        self.addCleanup(setattr, agent, 'execute', original)

        def script(n, messages):
            if n == 1:
                return [self.tool_frame('submit_development_job',
                                        {'goal': '直す', 'files': ['app.py']}),
                        {'done': True, 'done_reason': 'stop'}]
            return self.text_frames('ジョブ job-123 を投入しました。')
        self.install_infer(script)
        cid, events = self.chat('直して')
        tool_events = [e for e in events if e['type'] == 'tool']
        self.assertEqual(tool_events[-1].get('job_id'), 'job-123')
        self.assertEqual(tool_events[-1].get('job_status'), 'queued')
        msgs = self.c.get(f'/api/chats/{cid}/messages').json()['messages']
        # 英語の名前は、画面が状態を追うために読む。人には後ろの言葉で伝える。
        self.assertIn('ジョブID: job-123、状態: queued（待機中）',
                      msgs[-1]['content'])

    def card_case(self, answers):
        """answers は往復ごとの返事。文字列は文だけ、辞書はツールの呼び出し。"""
        agent = self.m.dev_jobs.chat_agent
        original = agent.execute
        agent.execute = lambda scope, name, args, *rest: (
            {'status': 'confirmation_required', 'approval_request_id': 'a' * 32}
            if name == 'git_push' else original(scope, name, args, *rest))
        self.addCleanup(setattr, agent, 'execute', original)
        seen = []

        def script(n, messages):
            seen.append(messages[-1])
            answer = answers[len(seen) - 1]
            if isinstance(answer, str):
                return self.text_frames(answer)
            return [self.tool_frame(*answer['call']),
                    {'done': True, 'done_reason': 'stop'}]
        self.install_infer(script)
        cid, events = self.chat('push して')
        shown = ''.join(e['text'] for e in events if e['type'] == 'token')
        saved = self.c.get(f'/api/chats/{cid}/messages').json()['messages']
        self.assertEqual(saved[-1]['content'], shown)
        return shown, seen, events

    def test_a_card_that_never_appeared_is_corrected_once(self):
        false = 'git_push を呼びました。承認カードが表示されました。'
        shown, seen, events = self.card_case([
            false, {'call': ('git_push', {})}, 'カードで決めてください。'])
        self.assertEqual(seen[1]['content'], card_claim.RETRY)
        self.assertIn(card_claim.REDONE + '\n\nカードで', shown)
        self.assertIn('git_push: confirmation_required', shown)
        self.assertIn(card_claim.WARNING, [
            e.get('text') for e in events if e['type'] == 'warning'])

    def test_a_repeated_false_card_is_told_to_the_reader(self):
        false = '承認カードが表示されました。'
        shown, seen, _ = self.card_case([false, false + '二度目'])
        self.assertEqual(len(seen), 2)
        self.assertNotIn('二度目', shown)
        self.assertTrue(shown.endswith(card_claim.MISSING), shown)
        # 読取だけして、もう一度誤って書いたとき。
        shown, seen, _ = self.card_case([
            false, {'call': ('list_workspace_files', {})}, false])
        self.assertEqual(len(seen), 3)
        self.assertIn(card_claim.MISSING, shown)
        self.assertNotIn(card_claim.REDONE, shown)

    def test_a_record_written_by_the_model_is_never_shown(self):
        forged = ('コミットしました。\n\n【ツール実行記録】\n- git_push: ok'
                  '（承認要求ID: ' + 'b' * 32 + '）')
        shown, seen, _ = self.card_case([
            forged, {'call': ('git_push', {})}, '頼みました。\n\n' + forged])
        self.assertEqual(seen[1]['content'], card_claim.RETRY)
        self.assertEqual(shown.count('【ツール実行記録】'), 1)
        self.assertNotIn('b' * 32, shown)
        self.assertIn('a' * 32, shown)

    def test_a_real_or_unmentioned_card_is_left_alone(self):
        for answers in (['1件あります。'],
                        [{'call': ('git_push', {})},
                         '承認カードが表示されました。']):
            shown, seen, _ = self.card_case(answers)
            self.assertEqual(len(seen), len(answers))
            self.assertNotIn(card_claim.MISSING, shown)
        # 前から待っているカードの話は、誤りではない。
        self.assertFalse(card_claim.false_claim(
            '承認カードを押してください。', [], lambda: True))

    def test_a_card_that_was_not_needed_is_told(self):
        agent = self.m.dev_jobs.chat_agent
        original = agent.execute
        agent.execute = lambda *args: {
            'status': 'running', 'approval_request_id': 'a' * 32,
            'approved_by_range': True}
        self.addCleanup(setattr, agent, 'execute', original)
        for words, expected in (('承認カードで決めてください。', True),
                                ('承認カードは表示されず、始まりました。', False)):
            self.install_infer(lambda n, messages: (
                self.text_frames(words) if messages[-1]['role'] == 'tool' else
                [self.tool_frame('git_push', {}),
                 {'done': True, 'done_reason': 'stop'}]))
            _, events = self.chat('push して')
            shown = ''.join(e['text'] for e in events if e['type'] == 'token')
            self.assertEqual(card_claim.BY_RANGE in shown, expected, shown)

    def test_a_denied_card_is_not_a_claim(self):
        for text, claimed in (
                ('画面に承認カードが表示されているはずです。', True),
                ('承認カードが出ました。', True),
                ('承認カードを押してください。', True),
                ('承認カードは表示されず、始まりました。', False),
                ('承認カードはまだ出ていません。', False),
                ('承認カードは表示されません。カードを待ちます。', False)):
            self.assertEqual(card_claim.claims_card(text), claimed, text)

    def test_text_before_and_after_a_tool_is_separated(self):
        def script(n, messages):
            if n == 1:
                return [{'message': {'content': '一覧を見ます。'}},
                        self.tool_frame('list_workspace_files', {}),
                        {'done': True, 'done_reason': 'stop'}]
            return self.text_frames('1件ありました。')
        self.install_infer(script)
        cid, events = self.chat('ファイルは？')
        shown = ''.join(e['text'] for e in events if e['type'] == 'token')
        self.assertTrue(shown.startswith('一覧を見ます。\n\n1件ありました。'),
                        shown)
        saved = self.c.get(f'/api/chats/{cid}/messages').json()['messages']
        self.assertEqual(saved[-1]['content'], shown)

    def test_job_status_words_match_the_screen(self):
        source = read_static('dev.html')
        words = dict(re.findall(r"(\w+):'([^']+)'", re.search(
            r'stepStatusLabels=\{(.*?)\}', source).group(1)))
        for name, label in STATUS_LABELS.items():
            self.assertEqual(words[name], label)

    def test_config_defaults_use_budget_not_fixed_counts(self):
        cfg = chat_agent_config(CONFIG)
        self.assertIsNone(cfg['max_tool_calls'])
        self.assertIsNone(cfg['max_rounds'])
        self.assertEqual(cfg['tool_budget_seconds'], 300)
        explicit = chat_agent_config({'development': {
            'enabled': True,
            'chat_agent': {'max_tool_calls': 2, 'max_rounds': 4}}})
        self.assertEqual(explicit['max_tool_calls'], 2)
        self.assertEqual(explicit['max_rounds'], 4)

    def test_operator_search_and_list_cursor(self):
        tools, _ = make_tools()
        listed = tools.execute(OPERATOR, 'list_workspace_files',
                               {'workspace': 'self', 'cursor': 'a.py',
                                'limit': 10})
        self.assertEqual(listed['cursor'], 'a.py')
        self.assertEqual(listed['limit'], 10)
        found = tools.execute(OPERATOR, 'search_workspace_text',
                              {'workspace': 'self', 'terms': ['body']})
        self.assertEqual(found['matches'][0]['path'], 'a.py')
        denied = tools.execute(CHAT, 'search_workspace_text',
                               {'workspace': 'self', 'terms': ['body']})
        self.assertIn('error', denied)

    def test_tool_loop_exceeds_old_fixed_count(self):
        # 既定では8回・4往復で打ち切らず、進展する調査を続けられる。
        def script(n, messages):
            if n <= 10:
                return [self.tool_frame('list_development_jobs',
                                        {'limit': n}),
                        {'done': True, 'done_reason': 'stop'}]
            return self.text_frames('調査が終わりました。')
        self.install_infer(script)
        cid, events = self.chat()
        self.assertEqual(events[-1]['type'], 'done')
        tool_events = [e for e in events
                       if e['type'] == 'tool' and e['phase'] == 'ok']
        self.assertEqual(len(tool_events), 10)

    def test_repeated_read_runs_again_and_keeps_tools(self):
        # §74: 同じ読取でも毎回実行し、ツールを外さない。
        def script(n, messages):
            self.assertIn('tools', self.calls[-1][1])
            if n <= 3:
                return [self.tool_frame('get_development_health', {}),
                        {'done': True, 'done_reason': 'stop'}]
            return self.text_frames('取得済みの結果で回答します。')
        self.install_infer(script)
        cid, events = self.chat()
        self.assertEqual(events[-1]['type'], 'done')
        phases = [e['phase'] for e in events if e['type'] == 'tool']
        self.assertEqual(phases, ['start', 'ok'] * 3)

    def test_tool_loop_is_bounded(self):
        self.m.CONFIG['development']['chat_agent'] = {
            'max_tool_calls': 2, 'max_rounds': 4}

        def script(n, messages):
            if 'tools' in self.calls[-1][1]:
                return [self.tool_frame('list_development_jobs',
                                        {'limit': n}),
                        {'done': True, 'done_reason': 'stop'}]
            return self.text_frames('上限に達したためここまでで回答します。')
        self.install_infer(script)
        cid, events = self.chat()
        self.assertEqual(events[-1]['type'], 'done')
        tool_events = [e for e in events
                       if e['type'] == 'tool' and e['phase'] == 'ok']
        self.assertEqual(len(tool_events), 2)


if __name__ == '__main__':
    unittest.main()
