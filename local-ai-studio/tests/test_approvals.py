# -*- coding: utf-8 -*-
"""承認窓口（機能別認可設計 §12・§72、D-02）の回帰テスト。

実行の根拠が本人の決定だけであること、承認した内容だけが1回実行される
ことを固定する。実リポジトリ・実SSH先には触れない。
"""
import asyncio
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from tests.approval_helpers import approve, make_service, session
from studio.approvals import ApprovalError
from studio.git_tools import make_git_tools
from studio.ownership import SHARED, Scope
from studio.tool_lanes import NoResponse
from tests.test_chat_agent_stage3 import (ADMIN, CONFIG, FakeAudit, OPERATOR,
                                    make_tools, turn)

OTHER_ADMIN = Scope('user', owner_id='other-id', username='other',
                    role='admin')


class NotApprovedByWordsTest(unittest.TestCase):
    def test_chat_text_and_confirm_flag_never_execute(self):
        # 修正前は最初の3文でも git push が実行された。
        for text in ('実行するかどうか検討して', 'まだ実行しなくていい',
                     '「はい」と答えたらどうなるの？', '別の件はお願い',
                     'はい、実行して', '承認する'):
            with self.subTest(text=text):
                tools, git, _, _ = make_tools()
                first = tools.execute(ADMIN, 'git_push', {},
                                      turn=turn('t1', 'pushして'))
                self.assertEqual(first['status'], 'confirmation_required')
                again = tools.execute(ADMIN, 'git_push', {'confirm': True},
                                      turn=turn('t2', text))
                self.assertEqual(again['status'], 'confirmation_required')
                self.assertEqual(again['approval_request_id'],
                                 first['approval_request_id'])
                self.assertEqual(git.calls, [])

    def test_without_approval_service_nothing_runs(self):
        tools, git, _, _ = make_tools()
        tools.approvals = None
        result = tools.execute(ADMIN, 'git_push', {}, turn=turn('t1'))
        self.assertIn('承認窓口', result['error'])
        self.assertEqual(git.calls, [])


class DecisionTest(unittest.TestCase):
    def setUp(self):
        self.tools, self.git, _, self.audit = make_tools()
        self.service = self.tools.approvals

    def ask(self, name='git_push', args=None, turn_id='t1', scope=ADMIN):
        return self.tools.execute(scope, name, args or {},
                                  turn=turn(turn_id))['approval_request_id']

    def wait_execution(self):
        deadline = time.time() + 5
        while time.time() < deadline and any(
                r['status'] == 'running'
                for r in self.tools._executions.values()):
            time.sleep(0.01)

    def test_approved_call_runs_once(self):
        rid = self.ask()
        record = approve(self.service, rid, session(ADMIN))
        self.wait_execution()
        self.assertEqual(record['status'], 'executed')
        self.assertEqual(record['decided_by'], 'admin-id')
        self.assertIn('execution_id', record['result'])
        self.assertEqual(self.git.calls, [('push', (), {'confirm': True})])
        # 同じ承認の再利用、直接の再実行はどちらも進まない。
        with self.assertRaises(ApprovalError) as caught:
            approve(self.service, rid, session(ADMIN))
        self.assertEqual(caught.exception.status, 409)
        asyncio.run(self.service.execute(rid))
        self.assertEqual(len(self.git.calls), 1)
        events = [e['event'] for e in self.audit.entries]
        for event in ('approval_requested', 'approval_decided',
                      'approval_finished'):
            self.assertIn(event, events)

    def test_no_response_is_unknown_not_failed(self):
        # 戻らなかった処理は続いている可能性があるので、失敗と断定しない。
        rid = self.ask()

        async def stuck(_state):
            raise NoResponse('戻りませんでした')
        self.service._live[rid]['run'] = stuck
        record = approve(self.service, rid, session(ADMIN))
        self.assertEqual(record['status'], 'unknown')
        self.assertIn('戻りませんでした', record['reason'])

    def test_concurrent_execution_consumes_once(self):
        rid = self.ask()
        digest = self.service._row(rid)['digest']
        self.service.decide(rid, 'approve', digest, session(ADMIN))

        async def both():
            await asyncio.gather(self.service.execute(rid),
                                 self.service.execute(rid))
        asyncio.run(both())
        self.wait_execution()
        self.assertEqual(len(self.git.calls), 1)

    def test_denied_does_not_run_and_is_not_asked_again_in_same_turn(self):
        rid = self.ask()
        record = approve(self.service, rid, session(ADMIN), 'deny')
        self.assertEqual(record['status'], 'denied')
        again = self.tools.execute(ADMIN, 'git_push', {}, turn=turn('t1'))
        self.assertEqual(again['approval_request_id'], rid)
        self.assertEqual(again['approval_status'], 'denied')
        # 次の応答で改めて頼まれた場合は、新しい要求になる。
        self.assertNotEqual(self.ask(turn_id='t2'), rid)
        self.assertEqual(self.git.calls, [])

    def test_only_the_signed_in_requester_can_decide(self):
        rid = self.ask()
        for principal in (
                {'kind': 'api_key', 'user_id': None, 'role': 'admin'},
                {'kind': 'mcp_key', 'user_id': None, 'role': 'admin'},
                {'kind': 'gateway_key', 'user_id': None, 'role': 'admin'},
                {'kind': 'user', 'user_id': None, 'role': 'admin'}, None):
            with self.assertRaises(ApprovalError) as caught:
                approve(self.service, rid, principal)
            self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(ApprovalError) as caught:
            approve(self.service, rid, session(OTHER_ADMIN))
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(ApprovalError):
            self.service.get(rid, OTHER_ADMIN)
        self.assertEqual(self.service.list(OTHER_ADMIN), [])
        self.assertEqual(self.git.calls, [])

    def test_shared_request_is_decided_by_admin_session_only(self):
        rid = self.ask(scope=SHARED)
        with self.assertRaises(ApprovalError):
            approve(self.service, rid, session(OPERATOR))
        self.assertEqual(
            approve(self.service, rid, session(ADMIN))['status'],
            'executed')

    def test_digest_mismatch_and_expiry_are_refused(self):
        rid = self.ask()
        with self.assertRaises(ApprovalError) as caught:
            self.service.decide(rid, 'approve', 'x', session(ADMIN))
        self.assertEqual(caught.exception.code, 'APPROVAL_CONTENT_MISMATCH')
        with closing(self.service.db()) as c:
            c.execute('UPDATE approval_requests SET expires=1')
            c.commit()
        with self.assertRaises(ApprovalError) as caught:
            approve(self.service, rid, session(ADMIN))
        self.assertIn('期限切れ', str(caught.exception))
        self.assertNotEqual(self.ask(turn_id='t2'), rid)
        self.assertEqual(self.git.calls, [])

    def test_changed_args_are_a_different_request(self):
        first = self.ask('git_commit', {'paths': ['a'], 'message': 'x'})
        second = self.ask('git_commit', {'paths': ['a'], 'message': 'y'})
        self.assertNotEqual(first, second)
        approve(self.service, second, session(ADMIN))
        self.wait_execution()
        self.assertEqual(self.git.calls, [('commit', (['a'], 'y'), {})])
        self.assertEqual(self.service._row(first)['status'], 'pending')

    def test_changed_target_or_settings_invalidate(self):
        rid = self.ask()
        self.git.head = 'changed'
        record = approve(self.service, rid, session(ADMIN))
        self.assertEqual(record['status'], 'invalidated')
        rid = self.ask(turn_id='t2')
        self.tools.config['development']['new_flag'] = True
        self.addCleanup(self.tools.config['development'].pop, 'new_flag')
        record = approve(self.service, rid, session(ADMIN))
        self.assertEqual(record['status'], 'invalidated')
        self.assertEqual(self.git.calls, [])

    def test_withdrawn_request_cannot_be_approved(self):
        rid = self.ask()
        self.service.withdraw('other-chat', '別のチャット')
        row = self.service._row(rid)
        self.assertEqual(row['status'], 'pending')
        self.service.withdraw(row['chat_id'], '質問を直したため取り下げました')
        self.assertEqual(self.service._row(rid)['reason'],
                         '質問を直したため取り下げました')
        try:
            approve(self.service, rid, session(ADMIN))
        except ApprovalError:
            pass
        self.assertEqual(self.service._row(rid)['status'], 'cancelled')
        self.assertEqual(self.git.calls, [])

    def test_deleted_chat_cancels(self):
        rid = self.ask()
        with closing(self.service.db()) as c:
            c.execute("UPDATE approval_requests SET chat_id='gone'")
            c.commit()
        self.assertEqual(
            approve(self.service, rid, session(ADMIN))['status'],
            'cancelled')
        self.assertEqual(self.git.calls, [])

    def test_audit_failure_stops_before_running(self):
        rid = self.ask()
        self.audit.fail_on = 'approval_decided'
        record = approve(self.service, rid, session(ADMIN))
        self.assertEqual(record['status'], 'failed')
        self.assertIn('実行していません', record['reason'])
        self.assertEqual(self.git.calls, [])

    def test_restart_distinguishes_not_run_and_unknown(self):
        pending = self.ask()
        running = self.ask('git_fetch')
        with closing(self.service.db()) as c:
            c.execute("UPDATE approval_requests SET status='running'"
                      ' WHERE id=?', (running,))
            c.commit()
        service = make_service(CONFIG, path=self.service.test_path)
        self.assertEqual(service.get(pending, ADMIN)['status'],
                         'interrupted')
        self.assertEqual(service.get(running, ADMIN)['status'], 'unknown')
        with self.assertRaises(ApprovalError):
            approve(service, pending, session(ADMIN))

    def test_other_work_continues_while_waiting(self):
        self.ask()
        result = self.tools.execute(ADMIN, 'git_status', {},
                                    turn=turn('t1'))
        self.assertIn('status', result)
        self.assertNotIn('approval_request_id', result)

    def test_status_tool_and_context_report_the_result(self):
        rid = self.ask()
        approve(self.service, rid, session(ADMIN))
        result = self.tools.execute(
            ADMIN, 'get_approval_request', {'approval_request_id': rid},
            turn=turn('t2'))
        self.assertEqual(result['status'], 'executed')
        text = self.tools.approval_summary(
            ADMIN, [{'content': '- git_push（承認要求ID: %s）' % rid}])
        self.assertIn('承認済み・実行した', text)
        self.assertEqual(self.tools.approval_summary(
            OTHER_ADMIN, [{'content': '承認要求ID: ' + rid}]), '')


class GitStateTest(unittest.TestCase):
    """実gitの一時リポジトリで、束縛する状態と表示内容を確かめる。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='localai-approval-git-'))
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'test')
        (self.root / 'a.txt').write_text('one\n', encoding='utf-8')
        self.git('add', 'a.txt')
        self.git('commit', '-q', '-m', 'first')
        self.tools = make_git_tools(self.root, {'development': {
            'git_tools': True}}, lambda: [], workspace='x')

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.root), *args], check=True,
                       capture_output=True)

    def test_commit_state_follows_file_content(self):
        (self.root / 'a.txt').write_text('two\n', encoding='utf-8')
        (self.root / 'new.txt').write_text('brand new\n', encoding='utf-8')
        paths = ['a.txt', 'new.txt']
        state, preview = self.tools.approval_state('git_commit', paths)
        self.assertIn('+two', preview)
        self.assertIn('brand new', preview)
        self.assertEqual(
            self.tools.approval_state('git_commit', paths)[0], state)
        (self.root / 'new.txt').write_text('swapped\n', encoding='utf-8')
        self.assertNotEqual(
            self.tools.approval_state('git_commit', paths)[0], state)

    def test_push_state_shows_destination_without_credentials(self):
        self.git('remote', 'add', 'origin',
                 'https://user:pass@example.invalid/r.git')
        self.git('config', 'branch.main.remote', 'origin')
        self.git('config', 'branch.main.merge', 'refs/heads/main')
        state, _ = self.tools.approval_state('git_push')
        self.assertEqual(state['branch'], 'main')
        self.assertIn('example.invalid/r.git', state['remote_url'])
        self.assertNotIn('pass', state['remote_url'])


if __name__ == '__main__':
    unittest.main()
