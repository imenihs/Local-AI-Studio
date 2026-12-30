# -*- coding: utf-8 -*-
"""チャットエージェント段階2（docs/設計/確定設計/チャットエージェント設計.md）の回帰テスト。

候補編集・テスト実行・承認／却下フロー・権限・文脈引き継ぎ・
完了通知照会を固定する。実モデルは使わず、推論を差し替えて
tool_calls を流す。段階1分は tests/test_chat_agent.py。
"""
import json
import unittest

from tests.approval_helpers import approve, attach, run_approved
from studio.candidate_contract import CandidateContractMixin
from studio.chat_agent import (ChatAgentTools, access_level,
                               allowed_tool_names, parse_tool_call)
from studio.ownership import Scope
from tests.test_web_sources import AppCopyCase

CONFIG = {'development': {'enabled': True}}
ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='op-id', username='family', role='operator')
CHAT = Scope('user', owner_id='chat-id', username='guest', role='chat')
SHARED = Scope('shared')


class FakeEvents:
    def __init__(self):
        self.added = []

    def add(self, job_id, kind, **payload):
        self.added.append((job_id, kind, payload))

    def page(self, job_id, after=0, limit=200):
        return {'events': [{'kind': kind, 'payload': payload}
                            for jid, kind, payload in self.added
                            if jid == job_id]}


class FakeJobs(CandidateContractMixin):
    # 契約（§95）は本物を使い、ファイルと持ち主の照合だけを省く。
    def _content_blockers(self, row):
        return []

    def _owner_blockers(self, job_id):
        return []

    def __init__(self):
        self.submitted = []
        self.retried = []
        self.rejections = {}
        self.events_store = FakeEvents()
        self.base = '/nonexistent'
        self.requests = {'own-job': {'owner_id': 'op-id', 'goal': 'g',
                                     'workspace': 'self'},
                         'other-job': {'owner_id': 'someone', 'goal': 'g',
                                       'workspace': 'self'},
                         'failed-job': {'owner_id': 'op-id', 'goal': 'g',
                                        'workspace': 'self'}}
        self.statuses = {'failed-job': 'failed'}
        self.verification = {
            'status': 'partial',
            'checks': [{'file': 'a.py', 'status': 'pass'}],
            'regressions': {'status': 'pass', 'test_count': 12,
                            'test_scope': 'related',
                            'log_tail': 'Ran 12 tests OK'}} 

    def workspace_files(self, workspace):
        return {'workspace': workspace, 'files': ['a.py'], 'truncated': False}

    def read_source(self, workspace, name, start, end):
        if name == 'missing.py':
            raise ValueError('File missing or too large: ' + name)
        return {'workspace': workspace, 'file': name, 'start': start,
                'end': end, 'total_lines': end, 'text': 'body\n'}

    def list(self, limit, offset, status, q, owner_id=None):
        return [{'id': 'own-job', 'status': 'queued', 'owner_id': owner_id}]

    def raw_request(self, job_id):
        if job_id not in self.requests:
            raise KeyError(job_id)
        return self.requests[job_id]

    def get(self, job_id):
        return {'id': job_id,
                'status': self.statuses.get(job_id, 'needs_review'),
                'stage': 'review',
                'error': None, 'request': {'goal': 'g', 'files': ['a.py'],
                                           'workspace': 'self', 'mode': 'auto',
                                           'patches': {'a.py': 'secret'}},
                'result': {'files': ['a.py'], 'diff_hash': 'abc123hash',
                           'diff_chars': 42,
                           'diff_preview': '--- a/a.py\n+++ b/a.py\n',
                           'verification': self.verification},
                'next_action': 'review it',
                'promotion': None, 'category': 'awaiting_review',
                'rejection': self.rejection(job_id)}

    def candidate_source(self, job_id, name, start, end):
        return {'id': job_id, 'file': name, 'start': start, 'end': end,
                'total_lines': end, 'text': 'candidate body\n'}

    def rejection(self, job_id):
        return self.rejections.get(job_id)

    def reject(self, job_id, reason, actor='local'):
        self.rejections[job_id] = {'reason': reason, 'actor': actor}

    def retry(self, job_id, overrides=None):
        self.retried.append((job_id, overrides))
        return {'id': 'retry-job', 'status': 'queued'}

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
    promoted = []

    def promote(job_id, diff_hash):
        promoted.append((job_id, diff_hash))
        return {'promoted': True, 'changed': ['a.py'],
                'restart_required': True}

    tools = ChatAgentTools(
        jobs, lambda workspace=None: FakeGit(), FakeGrants(), FakeRemote(),
        config or CONFIG, health=lambda: {'version': 'test'},
        promote=promote,
        test_executor=lambda row, profile: {
            'status': 'pass', 'test_count': 3, 'test_scope': 'related',
            'profile': profile})
    tools.promoted = promoted
    attach(tools)
    return tools, jobs


def turn(turn_id, text='承認して正式反映して', chat_id='chat-1'):
    return {'chat_id': chat_id, 'user_text': text, 'turn_id': turn_id}




class Stage2Test(unittest.TestCase):
    """候補編集・テスト・承認／却下・文脈引き継ぎ（段階2）。"""


    def test_operator_cannot_approve_but_can_edit_and_test(self):
        names = allowed_tool_names(OPERATOR, CONFIG)
        for name in ('submit_candidate_patch', 'run_candidate_tests',
                     'retry_development_job', 'reject_candidate_job',
                     'read_candidate_source'):
            self.assertIn(name, names)
        for name in ('approve_candidate_job', 'ssh_operation',
                     'git_status', 'remote_status'):
            self.assertNotIn(name, names)
        tools, _ = make_tools()
        self.assertIn('error', tools.execute(
            OPERATOR, 'approve_candidate_job',
            {'id': 'own-job', 'confirm': True}, turn=turn('t2')))
        self.assertEqual(tools.promoted, [])
        self.assertIn('approve_candidate_job',
                      allowed_tool_names(ADMIN, CONFIG))
        self.assertEqual(allowed_tool_names(CHAT, CONFIG), [])

    def test_candidate_patch_is_deterministic_candidate_only(self):
        tools, jobs = make_tools()
        args = {'goal': '直す', 'files': ['a.py'], 'workspace': 'self',
                'parent_job_id': 'own-job',
                'patches': {'a.py': {'edits': [{'old': 'x', 'new': 'y'}]}}}
        # operator は本人が承認ボタンを押したときだけ投入できる。
        result = tools.execute(OPERATOR, 'submit_candidate_patch', args,
                               turn=turn('t1', '直して'))
        self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(jobs.submitted, [])
        # confirm=true と同意の言葉では投入されない。
        for turn_id in ('t1', 't2'):
            tools.execute(OPERATOR, 'submit_candidate_patch',
                          {**args, 'confirm': True},
                          turn=turn(turn_id, 'はい、投入して'))
        self.assertEqual(jobs.submitted, [])
        result = run_approved(tools, OPERATOR, 'submit_candidate_patch',
                              args, turn('t2'))
        self.assertEqual(result['id'], 'new-job')
        payload, owner_id = jobs.submitted[0]
        self.assertEqual(owner_id, 'op-id')
        self.assertEqual(payload['mode'], 'deterministic_patch')
        self.assertEqual(payload['verification_level'], 'related')
        self.assertEqual(payload['parent_job_id'], 'own-job')
        self.assertNotIn('auto_promote', payload)
        self.assertNotIn('remote', payload)
        # 他人の親候補は継承できない。
        bad = tools.execute(OPERATOR, 'submit_candidate_patch',
                            {**args, 'parent_job_id': 'other-job'},
                            turn=turn('t3', '直して'))
        self.assertIn('error', bad)

    def test_candidate_patch_can_delete_after_approval(self):
        # A-02: 消すファイルは承認の要約に出し、承認後にそのまま渡す。
        tools, jobs = make_tools()
        args = {'goal': '整理', 'files': [], 'workspace': 'self',
                'deleted_files': ['old.py'], 'patches': {}}
        asked = tools.execute(OPERATOR, 'submit_candidate_patch', args,
                              turn=turn('t1', '消して'))
        self.assertEqual(asked['status'], 'confirmation_required')
        self.assertIn('old.py', str(asked))
        self.assertEqual(jobs.submitted, [])
        run_approved(tools, OPERATOR, 'submit_candidate_patch', args,
                     turn('t1'))
        self.assertEqual(jobs.submitted[0][0]['deleted_files'], ['old.py'])
        self.assertIn('error', tools.execute(
            ADMIN, 'submit_candidate_patch', {**args, 'deleted_files': []}))

    def test_revision_submit_carries_parent_and_profile_name_only(self):
        tools, jobs = make_tools()
        result = tools.execute(ADMIN, 'submit_development_job', {
            'goal': 'ここを直して', 'files': ['a.py'],
            'parent_job_id': 'own-job', 'test_profile': 'default'})
        self.assertEqual(result['status'], 'queued')
        payload, _ = jobs.submitted[0]
        self.assertEqual(payload['parent_job_id'], 'own-job')
        self.assertEqual(payload['test_profile'], 'default')
        # 任意コマンド相当の引数は存在せず未知引数として拒否される。
        bad = tools.execute(ADMIN, 'run_candidate_tests',
                            {'id': 'own-job', 'command': 'rm -rf /'})
        self.assertIn('error', bad)

    def test_run_tests_and_result(self):
        import time as _time
        tools, _ = make_tools()
        result = tools.execute(ADMIN, 'run_candidate_tests',
                               {'id': 'own-job'})
        self.assertEqual(result['status'], 'running')
        test_run_id = result['test_run_id']
        for _ in range(50):
            got = tools.execute(ADMIN, 'get_candidate_test_result',
                                {'test_run_id': test_run_id})
            if got['status'] != 'running':
                break
            _time.sleep(0.02)
        self.assertEqual(got['status'], 'pass')
        self.assertEqual(got['result']['test_count'], 3)
        # 未知IDは成功扱いせず明示エラー。
        self.assertIn('error', tools.execute(
            ADMIN, 'get_candidate_test_result', {'test_run_id': 'nope'}))
        # operator は他人のジョブのテストを開始できない。
        self.assertIn('error', tools.execute(
            OPERATOR, 'run_candidate_tests', {'id': 'other-job'},
            turn=turn('t1', 'テストして')))
        # 実行中ジョブにはテストを重ねない。
        tools.jobs.statuses['own-job'] = 'running'
        self.assertIn('error', tools.execute(
            ADMIN, 'run_candidate_tests', {'id': 'own-job'}))

    def test_operator_test_run_requires_confirmation(self):
        tools, _ = make_tools()
        result = tools.execute(OPERATOR, 'run_candidate_tests',
                               {'id': 'own-job'}, turn=turn('t1', 'テスト'))
        self.assertEqual(result['status'], 'confirmation_required')
        result = run_approved(tools, OPERATOR, 'run_candidate_tests',
                              {'id': 'own-job'}, turn('t2'))
        self.assertEqual(result['status'], 'running')

    def test_approve_flow_requires_approval_button(self):
        tools, _ = make_tools()
        # 確認提示: 差分・検証要約が返り、まだ反映されない。
        result = tools.execute(ADMIN, 'approve_candidate_job',
                               {'id': 'own-job'}, turn=turn('t1', '見せて'))
        self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(result['summary']['changed_files'], ['a.py'])
        self.assertEqual(result['summary']['regressions_status'], 'pass')
        self.assertEqual(tools.promoted, [])
        # 同一ターンの自己承認も、次ターンの承認の言葉も反映にならない。
        for turn_id, text in (('t1', '承認して'), ('t2', 'どうなってる？'),
                              ('t3', '承認する。正式反映して')):
            again = tools.execute(ADMIN, 'approve_candidate_job',
                                  {'id': 'own-job', 'confirm': True},
                                  turn=turn(turn_id, text))
            self.assertEqual(again['status'], 'confirmation_required')
        self.assertEqual(tools.promoted, [])
        # 承認者には差分の全文を見せる。
        self.assertIn('変更差分:', tools.approvals.get(
            result['approval_request_id'], ADMIN, content=True)['content'])
        # 承認ボタンで既存 promotion へ委譲される。
        result = run_approved(tools, ADMIN, 'approve_candidate_job',
                              {'id': 'own-job'}, turn('t4'))
        self.assertEqual(result['status'], 'promoted')
        self.assertEqual(tools.promoted, [('own-job', 'abc123hash')])
        self.assertTrue(result['restart_required'])

    def test_decision_summary_diff_stats_and_partial_notice(self):
        # 承認確認ではファイル数・追加/削除行数を要約し、プレビューが
        # 差分全体より短いときは部分集計だと明示する（タスクQ）。
        tools, _ = make_tools()
        row = {'id': 'own-job',
               'request': {'goal': 'g', 'workspace': 'self'},
               'promotion': None}
        preview = ('--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,3 @@\n'
                   '-old\n+new\n+more\n context\n')
        summary = tools._decision_summary(row, {
            'files': ['a.py'], 'diff_hash': 'h',
            'diff_chars': len(preview), 'diff_preview': preview,
            'verification': {}})
        self.assertEqual(summary['diff_stats']['file_count'], 1)
        self.assertEqual(summary['diff_stats']['added_lines'], 2)
        self.assertEqual(summary['diff_stats']['deleted_lines'], 1)
        self.assertFalse(summary['diff_stats']['partial'])
        self.assertEqual(summary['diff_summary_text'],
                         '1ファイル、追加2行 / 削除1行')
        self.assertFalse(summary['diff_preview_truncated'])
        partial = tools._decision_summary(row, {
            'files': ['a.py', 'b.py'], 'diff_hash': 'h',
            'diff_chars': len(preview) + 5000,
            'diff_preview': preview, 'verification': {}})
        self.assertTrue(partial['diff_stats']['partial'])
        self.assertIn('全体の行数ではありません',
                      partial['diff_summary_text'])
        long_preview = preview + ('+x\n' * 2000)
        truncated = tools._decision_summary(row, {
            'files': ['a.py'], 'diff_hash': 'h',
            'diff_chars': len(long_preview),
            'diff_preview': long_preview, 'verification': {}})
        self.assertTrue(truncated['diff_preview_truncated'])
        self.assertEqual(len(truncated['diff_preview']), 4000)

    def test_approve_rejects_stale_hash_failed_verification_and_no_turn(self):
        tools, jobs = make_tools()
        bad = tools.execute(ADMIN, 'approve_candidate_job',
                            {'id': 'own-job', 'diff_hash': 'stale'},
                            turn=turn('t1', '見せて'))
        self.assertIn('error', bad)
        # turn 文脈なしの confirm でも反映しない。
        tools.execute(ADMIN, 'approve_candidate_job',
                      {'id': 'own-job', 'confirm': True})
        self.assertEqual(tools.promoted, [])
        # 検証失敗候補は確認提示の段階で止まる。
        jobs.verification = {'status': 'fail', 'checks': [],
                             'regressions': {'status': 'fail'}}
        bad = tools.execute(ADMIN, 'approve_candidate_job',
                            {'id': 'own-job'}, turn=turn('t2', '見せて'))
        self.assertIn('error', bad)
        self.assertEqual(tools.promoted, [])

    def test_reject_flow_records_decision_and_blocks_approve(self):
        tools, jobs = make_tools()
        result = tools.execute(OPERATOR, 'reject_candidate_job',
                               {'id': 'own-job', 'reason': '方向が違う'},
                               turn=turn('t1', '見せて'))
        self.assertEqual(result['status'], 'confirmation_required')
        result = run_approved(tools, OPERATOR, 'reject_candidate_job',
                              {'id': 'own-job', 'reason': '方向が違う'},
                              turn('t2'))
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(jobs.rejections['own-job'],
                         {'reason': '方向が違う', 'actor': 'chat'})
        # 却下済み候補は承認できない（再候補が必要）。
        bad = tools.execute(ADMIN, 'approve_candidate_job',
                            {'id': 'own-job'}, turn=turn('t3', '見せて'))
        self.assertIn('error', bad)
        self.assertEqual(tools.promoted, [])

    def test_retry_only_goal_override(self):
        tools, jobs = make_tools()
        result = tools.execute(ADMIN, 'retry_development_job',
                               {'id': 'failed-job', 'goal': '直して再試行'})
        self.assertEqual(result['id'], 'retry-job')
        self.assertEqual(jobs.retried,
                         [('failed-job', {'goal': '直して再試行'})])
        bad = tools.execute(ADMIN, 'retry_development_job',
                            {'id': 'failed-job', 'auto_promote': True})
        self.assertIn('error', bad)

    def test_job_summary_carries_diff_and_verification(self):
        tools, _ = make_tools()
        summary = tools.execute(ADMIN, 'get_development_job',
                                {'id': 'own-job'})
        self.assertEqual(summary['changed_files'], ['a.py'])
        self.assertEqual(summary['diff_hash'], 'abc123hash')
        self.assertEqual(
            summary['verification']['regressions']['status'], 'pass')
        self.assertNotIn('secret', json.dumps(summary))

    def test_context_summary_and_job_statuses(self):
        tools, _ = make_tools()
        job_id = 'a' * 32
        tools.jobs.requests[job_id] = {'owner_id': 'op-id', 'goal': 'g',
                                       'workspace': 'self'}
        messages = [{'role': 'assistant', 'content':
                     '完了\n\n【ツール実行記録】\n- submit_development_job: '
                     f'ok（ジョブID: {job_id}、状態: queued）'}]
        text = tools.context_summary(OPERATOR, messages)
        self.assertIn('前ジョブ要約', text)
        self.assertIn(job_id, text)
        self.assertIn('needs_review', text)
        # chat ロールには文脈要約も状態照会も開かない。
        self.assertEqual(tools.context_summary(CHAT, messages), '')
        self.assertEqual(tools.job_statuses(CHAT, [job_id]),
                         {'jobs': [], 'test_runs': [], 'executions': []})
        statuses = tools.job_statuses(OPERATOR, [job_id, 'other-job'])
        self.assertEqual([j['id'] for j in statuses['jobs']], [job_id])


class ChatLoopStage2Test(AppCopyCase):
    """Web UI チャット経路で承認2ターンと文脈引き継ぎが回ることを固定する。"""

    def setUp(self):
        super().setUp()
        dev = self.m.CONFIG.setdefault('development', {})
        dev.update({'enabled': True, 'allow_source_read': True,
                    'workspaces': {'self': str(self.m.BASE)}})
        self.calls = []

    def install_infer(self, script):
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

    def chat_in(self, cid, text):
        r = self.c.post('/api/chat', json={
            'chat_id': cid, 'text': text, 'mode': 'qwen',
            'reasoning_effort': 'none'})
        r.raise_for_status()
        return [json.loads(x) for x in r.text.splitlines() if x.strip()]

    def test_approve_in_chat_two_turns_and_context_summary(self):
        agent = self.m.dev_jobs.chat_agent
        job_id = 'b' * 32
        row = {'id': job_id, 'status': 'needs_review', 'stage': 'review',
               'error': None,
               'request': {'goal': '直す', 'files': ['app.py'],
                           'workspace': 'self', 'mode': 'auto'},
               'result': {'files': ['app.py'], 'diff_hash': 'hash-1',
                          'diff_chars': 10, 'diff_preview': '+x\n',
                          'verification': {
                              'status': 'partial', 'checks': [],
                              'regressions': {'status': 'pass',
                                              'test_count': 5}}},
               'next_action': 'review', 'promotion': None,
               'category': 'awaiting_review'}
        original_get = self.m.dev_jobs.get
        original_promote = agent.promote
        promoted = []
        self.m.dev_jobs.get = lambda jid: row
        # 候補のファイルもジョブの行も無いので、その照合だけを省く（§95）。
        for name in ('_content_blockers', '_owner_blockers'):
            setattr(self.m.dev_jobs, name, lambda _: [])
            self.addCleanup(delattr, self.m.dev_jobs, name)
        agent.promote = lambda jid, diff_hash: (
            promoted.append((jid, diff_hash))
            or {'promoted': True, 'changed': ['app.py'],
                'restart_required': True})
        self.addCleanup(setattr, self.m.dev_jobs, 'get', original_get)
        self.addCleanup(setattr, agent, 'promote', original_promote)

        seen = []
        original_diff = self.m.dev_jobs.diff
        self.m.dev_jobs.diff = lambda *a: {'text': '+x', 'next_offset': None}
        self.addCleanup(setattr, self.m.dev_jobs, 'diff', original_diff)

        def script(n, messages):
            # 1ターン目: 承認要求だけ。2ターン目: 言葉で承認しても
            # 反映されない。前ジョブ要約が system に入ることも確認する。
            # ジョブIDは、サーバーが書く記録から次のターンへ渡る（§117）。
            if n == 1:
                return [self.tool_frame('get_development_job',
                                        {'id': job_id}),
                        self.tool_frame('approve_candidate_job',
                                        {'id': job_id}),
                        {'done': True, 'done_reason': 'stop'}]
            if n == 2:
                return self.text_frames('差分要約です。承認しますか？')
            if n == 3:
                system = '\n'.join(m.get('content', '') for m in messages
                                   if m.get('role') == 'system')
                assert '前ジョブ要約' in system and job_id in system, system
                return [self.tool_frame('approve_candidate_job',
                                        {'id': job_id, 'confirm': True,
                                         'diff_hash': 'hash-1'}),
                        {'done': True, 'done_reason': 'stop'}]
            system = '\n'.join(m.get('content', '') for m in messages
                               if m.get('role') == 'system')
            seen.append('承認要求の現在状態' in system
                        and '承認済み・実行した' in system)
            return self.text_frames('確認しました。')
        self.install_infer(script)
        cid = self.c.post('/api/chats', json={}).json()['id']
        events = self.chat_in(cid, '候補を見せて')
        tool_events = [e for e in events if e['type'] == 'tool']
        self.assertEqual(tool_events[-1]['phase'], 'confirmation_required')
        self.assertEqual(promoted, [])
        rid = tool_events[-1]['approval_request_id']
        events = self.chat_in(cid, '承認する。正式反映して')
        tool_events = [e for e in events if e['type'] == 'tool']
        self.assertEqual(tool_events[-1]['phase'], 'confirmation_required')
        self.assertEqual(tool_events[-1]['approval_request_id'], rid)
        self.assertEqual(promoted, [])
        # 共有キーでは内容は読めるが、決定はできない。
        url = '/api/v1/dev/approval-requests'
        listed = self.c.get(url, params={'chat_id': cid}).json()['requests']
        self.assertEqual([r['id'] for r in listed], [rid])
        self.assertFalse(listed[0]['can_decide'])
        refused = self.c.post(url + '/' + rid + '/decision', json={
            'decision': 'approve', 'digest': listed[0]['digest']})
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(promoted, [])
        # ログインした管理者の承認で反映される。
        approve(agent.approvals, rid, {
            'kind': 'user', 'user_id': 'admin-id', 'role': 'admin'})
        self.assertEqual(promoted, [(job_id, 'hash-1')])
        # 結果は次の応答の文脈へ入り、記録にも要求IDが残る。
        self.chat_in(cid, 'どうなった？')
        self.assertTrue(seen[-1])
        msgs = self.c.get(f'/api/chats/{cid}/messages').json()['messages']
        self.assertTrue(any('承認要求ID: ' + rid in m['content']
                            for m in msgs))
        # 完了通知ポーリング用エンドポイントが状態を返す。
        r = self.c.get('/api/v1/dev/chat-agent/jobs',
                       params={'ids': job_id})
        r.raise_for_status()
        self.assertEqual(r.json()['jobs'][0]['id'], job_id)
        self.assertEqual(
            r.json()['jobs'][0]['verification']['regressions']['status'],
            'pass')


if __name__ == '__main__':
    unittest.main()
