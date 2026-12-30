# -*- coding: utf-8 -*-
"""まとめての許可（§93、D-02）。

承認カードで選んだ間だけ、同じ操作・同じ対象・同じチャット（接続）の要求が
通ること。少しでも違えば、いつもの承認待ちに戻ること。
"""
import asyncio
import json
import time
import unittest
from contextlib import closing

from studio import user_auth
from studio.approval_ranges import range_target, span_end
from studio.approvals import ApprovalError, ApprovalService
from studio.mcp_person import (CONNECTION_HEADER, McpCaller, sign_connection,
                               signed_connection)
from tests import test_approvals_api, test_chat_agent, test_local_rules
from tests.approval_helpers import make_service, session

URL = test_approvals_api.URL
RANGES = '/api/v1/dev/approval-ranges'


class RangeEntryTest(unittest.TestCase):
    """MCPの依頼から、実際の git の操作まで。"""

    def setUp(self):
        self.case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.dev = self.case.dev
        self.dev['allow_git_commit'] = True
        self.case.git('checkout', '-q', '-b', 'feat/work')
        self.case.git('push', '-q', '-u', 'origin', 'feat/work')
        self.dev['capability_operations'] = {
            'git.commit': 'confirm', 'git.push': 'confirm'}
        self.admin = self.case.login('root', 'admin')
        self.service = None

    def commit(self, text, **changes):
        (self.case.top / 'a.txt').write_text(text, encoding='utf-8')
        error, body = self.case.call('git_commit', {
            'workspace': 'project', 'paths': ['a.txt'], 'message': text,
            **changes})
        return error, body

    def head(self):
        return self.case.git('log', '-1', '--format=%s')

    def pending(self):
        return self.admin.get(URL, params={'open_only': True}
                              ).json()['requests']

    def decide(self, record, client=None, **extra):
        return (client or self.admin).post(
            URL + '/' + record['id'] + '/decision', json={
                'decision': 'approve', 'digest': record['digest'], **extra})

    def allow(self, span='hour', text='first'):
        """1回目を承認し、まとめての許可を作る。"""
        self.commit(text)
        record = self.pending()[0]
        reply = self.decide(record, range=span)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertNotIn('range_error', reply.json())
        self.assertEqual(self.case.finished(
            self.admin, record['id'])['status'], 'executed')
        return self.ranges()[0]

    def ranges(self, client=None):
        reply = (client or self.admin).get(RANGES)
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()['ranges']

    def assertAsks(self, text='asks', **changes):
        """承認待ちになり、実行されないこと。"""
        before = self.head()
        error, body = self.commit(text, **changes)
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'confirmation_required', body)
        self.assertEqual(self.head(), before)

    def database(self, sql, *values):
        with closing(self.case.m.S.db()) as c:
            c.execute(sql, values)
            c.commit()

    def test_same_operation_runs_and_is_listed(self):
        granted = self.allow()
        self.assertEqual((granted['uses'], granted['active']), (0, True))
        self.assertEqual(granted['target']['branch'], 'feat/work')
        self.assertEqual(granted['target']['workspace'], 'project')
        self.assertTrue(3500 < granted['remaining_seconds'] <= 3600)
        error, body = self.commit('second')
        self.assertFalse(error, body)
        self.assertTrue(body['approved_by_range'])
        self.assertEqual(self.head(), 'second')
        self.assertEqual(self.pending(), [])
        # 中身を見ずに通した分を、後から1件ずつ見られる。
        detail = self.admin.get(RANGES + '/' + granted['id']).json()
        self.assertEqual(detail['uses'], 1)
        self.assertEqual(detail['requests'][0]['summary']['args']['message'],
                         'second')
        self.assertEqual(detail['requests'][0]['status'], 'executed')
        audit = (self.case.top / 'runtime').glob('remote-audit*.jsonl')
        text = '\n'.join(p.read_text(encoding='utf-8') for p in audit)
        for event in ('approval_range_granted', 'approval_range_used'):
            self.assertIn(event, text)

    def test_once_is_the_default(self):
        self.commit('first')
        record = self.pending()[0]
        self.assertIn('range', self.admin.get(URL + '/' + record['id']).json())
        self.decide(record)
        self.case.finished(self.admin, record['id'])
        self.assertEqual(self.ranges(), [])
        self.assertAsks('second')

    def test_other_branch_or_operation_asks_again(self):
        self.allow()
        self.case.git('checkout', '-q', '-b', 'feat/other')
        self.assertAsks()
        self.case.git('checkout', '-q', '-f', 'feat/work')
        error, body = self.case.call('git_push', {'workspace': 'project'})
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'confirmation_required')

    def test_push_is_bundled_only_for_work_branches(self):
        def ask():
            error, body = self.case.call('git_push', {'workspace': 'project'})
            self.assertFalse(error, body)
            return self.admin.get(
                URL + '/' + body['approval_request_id']).json()
        self.case.commit('x')
        self.assertIn('range', ask())
        # リモートの既定ブランチなら、名前が main でなくても保護する。
        self.case.git('symbolic-ref', 'refs/remotes/origin/HEAD',
                      'refs/remotes/origin/feat/work')
        self.case.commit('y')
        self.assertNotIn('range', ask())
        self.case.git('checkout', '-q', 'main')
        record = ask()
        self.assertNotIn('range', record)
        reply = self.decide(record, range='hour')
        self.assertEqual(reply.status_code, 400, reply.text)
        self.assertEqual(self.pending()[0]['status'], 'pending')

    def test_stop_and_change(self):
        granted = self.allow('today')
        url = RANGES + '/' + granted['id']
        self.assertAlmostEqual(granted['expires'],
                               span_end('today', time.time()), delta=2)
        operator = self.case.login('ops', 'operator')
        self.assertEqual(self.ranges(operator), [])
        for client, status in ((self.case.key, 403), (operator, 404)):
            self.assertEqual(client.delete(url).status_code, status)
            self.assertEqual(client.post(
                url, json={'range': 'today'}).status_code, status)
        self.assertEqual(operator.get(url).status_code, 404)
        for bad in ({}, {'range': None}, {'range': 'forever'}):
            self.assertEqual(
                self.admin.post(url, json=bad).status_code, 400, bad)
        changed = self.admin.post(url, json={'range': 'hour'}).json()
        self.assertTrue(3500 < changed['remaining_seconds'] <= 3600)
        self.assertFalse(self.admin.delete(url).json()['active'])
        self.assertEqual(self.admin.delete(url).status_code, 409)
        self.assertAsks()

    def test_permissions_changed_ends_it_for_good(self):
        granted = self.allow()
        self.dev['allow_source_read'] = False
        self.assertAsks()
        self.dev['allow_source_read'] = True
        self.assertFalse(self.ranges()[0]['active'])
        self.assertEqual(self.ranges()[0]['id'], granted['id'])

    def test_denial_wins(self):
        self.allow()
        self.dev['capability_resource_operations'] = {
            'workspace:project': {'git.commit': False}}
        before = self.head()
        error, body = self.commit('second')
        self.assertTrue(error, body)
        self.assertEqual(self.head(), before)

    def test_ends_when_the_person_who_decided_loses_the_role(self):
        self.allow()
        self.case.login('other', 'admin')
        self.database("UPDATE auth_users SET role='chat'"
                      " WHERE username='root'")
        self.assertAsks_without_admin()

    def assertAsks_without_admin(self):
        error, body = self.commit('later')
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'confirmation_required')

    def test_expired_and_unreadable_records_do_not_pass(self):
        granted = self.allow()
        for index, (column, value) in enumerate((
                ('expires', time.time() - 1), ('expires', 'いつまでも'),
                ('expires', time.time() + 90 * 86400),
                ('set_at', time.time() + 60), ('target', '{'))):
            self.database(f'UPDATE approval_ranges SET {column}=? WHERE id=?',
                          value, granted['id'])
            with self.subTest(column=column, value=value):
                self.assertAsks('asks %d' % index)
            self.database(
                'UPDATE approval_ranges SET expires=?,set_at=?,target=?'
                ' WHERE id=?', granted['expires'], granted['created'],
                json.dumps({'fixed': granted['target']}), granted['id'])

    def test_restart_keeps_the_same_deadline(self):
        granted = self.allow()
        store = self.case.m.S
        again = ApprovalService(store.db, store.CONFIG,
                                roles=lambda user_id: 'admin')
        row = again.ranges.row(granted['id'])
        self.assertEqual(row['expires'], granted['expires'])
        self.assertTrue(again.ranges.usable(row))


class RangeTargetTest(unittest.TestCase):
    """何をまとめられて、何が変わってよいか。"""

    class Jobs:
        requests = {
            'j': {'workspace': 'self', 'goal': 'g', 'mode': 'auto'},
            'k': {'workspace': 'other', 'goal': 'g', 'mode': 'auto'},
            'd': {'workspace': 'self', 'mode': 'patch',
                  'deleted_files': ['a.py']}}

        def raw_request(self, job_id):
            return self.requests[job_id]

    def target(self, tool, **args):
        return range_target(tool, args, {}, [], None, self.Jobs(), None)

    def test_never_bundled(self):
        for tool, args in (
                ('approve_candidate_job', {'id': 'j'}),
                ('rollback_candidate_job', {'id': 'j'}),
                ('github_merge_pull_request', {'source': 's'}),
                ('submit_candidate_patch', {'deleted_files': ['a.py']}),
                ('submit_development_job', {'auto_promote': True}),
                ('retry_development_job', {'id': 'd'}),
                ('retry_development_job', {
                    'id': 'j', 'overrides': {'auto_promote': True}}),
                ('ssh_operation', {'target': 't',
                                   'operation': 'remove_worktree'}),
                ('git_commit', {'paths': ['a']}),   # ブランチが無い
                ('unknown_tool', {})):
            with self.subTest(tool=tool, args=args):
                self.assertIsNone(self.target(tool, **args))

    def test_only_the_contents_may_differ(self):
        same = self.target('submit_development_job', goal='a', files=['x'])
        self.assertEqual(same, self.target(
            'submit_development_job', goal='b', files=['y'],
            workspace='self'))
        for changes in ({'workspace': 'other'}, {'mode': 'direct'},
                        {'allow_existing_test_edits': True},
                        {'remote': {'target': 't'}}, {'new_option': 1}):
            self.assertNotEqual(same, self.target(
                'submit_development_job', goal='a', **changes), changes)
        self.assertNotEqual(self.target('run_candidate_tests', id='j'),
                            self.target('run_candidate_tests', id='k'))
        self.assertNotEqual(
            self.target('ssh_operation', target='t', operation='run_checks'),
            self.target('ssh_operation', target='u', operation='run_checks'))

    def test_today_ends_at_midnight(self):
        noon = time.mktime((2026, 12, 31, 12, 0, 0, 0, 0, -1))
        self.assertEqual(time.localtime(span_end('today', noon))[:5],
                         (2027, 1, 1, 0, 0))
        with self.assertRaises(ValueError):
            span_end('week', noon)


class ChatRangeTest(unittest.TestCase):
    """チャットからの依頼。"""

    def setUp(self):
        self.tools, self.jobs = test_chat_agent.make_tools()
        self.who = test_chat_agent.OPERATOR
        self.roles = {self.who.owner_id: 'operator'}
        self.service = make_service(self.tools.config)
        self.service.ranges.roles = self.roles.get
        self.tools.approvals = self.service

    def ask(self, goal, chat='chat-1'):
        return self.tools.execute(self.who, 'submit_development_job', {
            'goal': goal, 'files': ['a.py']}, turn={
                'chat_id': chat, 'turn_id': goal, 'user_text': ''})

    def allow(self):
        shown = self.ask('one')
        row = self.service._row(shown['approval_request_id'])
        self.service.decide(row['id'], 'approve', row['digest'],
                            session(self.who), 'hour')
        asyncio.run(self.service.execute(row['id']))

    def test_same_chat_goes_on_and_other_chat_asks(self):
        self.allow()
        result = self.ask('two')
        self.assertTrue(result['by_range'])
        # 実行は、結果を待つ側（engine）が進める。
        self.assertEqual(len(self.jobs.submitted), 1)
        settled = asyncio.run(self.tools.settle(self.who, result, 30))
        self.assertEqual(settled['id'], 'new-job')
        self.assertIn('without an approval card', settled['approval_note'])
        self.assertEqual([p['goal'] for p, _ in self.jobs.submitted],
                         ['one', 'two'])
        self.assertEqual(self.ask('three', 'chat-2')['status'],
                         'confirmation_required')
        # ほかの結果は、そのまま通す。
        self.assertEqual(asyncio.run(
            self.tools.settle(self.who, {'id': 'x'}, 30)), {'id': 'x'})

    def test_stopping_reaches_what_has_not_started(self):
        self.allow()
        result = self.ask('two')
        granted = self.service.list_ranges(self.who, session(self.who))[0]
        self.service.change_range(granted['id'], 'stop', session(self.who))
        settled = asyncio.run(self.tools.settle(self.who, result, 30))
        self.assertIn('まとめての許可が終わった', settled['error'])
        self.assertEqual(len(self.jobs.submitted), 1)

    def test_not_started_requests_do_not_wait_forever(self):
        self.allow()
        ident = self.ask('two')['approval_request_id']
        with closing(self.service.db()) as c:
            c.execute('UPDATE approval_requests SET expires=1 WHERE id=?',
                      (ident,))
            c.commit()
        self.assertEqual(self.service.get(ident, self.who)['status'],
                         'expired')

    def test_only_a_signed_in_person_chooses(self):
        row = self.service._row(self.ask('one')['approval_request_id'])
        shared = {'kind': 'connected_ai', 'user_id': self.who.owner_id,
                  'role': 'operator'}
        with self.assertRaises(ApprovalError):
            self.service.decide(row['id'], 'approve', row['digest'], shared,
                                'hour')
        with self.assertRaises(ApprovalError):
            self.service.decide(row['id'], 'deny', row['digest'],
                                session(self.who), 'hour')
        self.assertEqual(self.service._row(row['id'])['status'], 'pending')

    def test_audit_failure_does_not_open_the_range(self):
        class Audit:
            def record(self, event, *a, **k):
                if 'range' in event:
                    raise OSError('disk full')
        self.service.audit = Audit()
        shown = self.ask('one')
        row = self.service._row(shown['approval_request_id'])
        record = self.service.decide(row['id'], 'approve', row['digest'],
                                     session(self.who), 'hour')
        self.assertEqual(record['status'], 'approved')
        self.assertIn('今回だけ', record['range_error'])
        asyncio.run(self.service.execute(row['id']))
        self.assertEqual(self.ask('two')['approval_status'], 'pending')


class EngineRangeTest(test_local_rules.Case):
    """チャットの生成の中で、結果まで受け取れること。"""

    def test_model_gets_the_result_without_a_card(self):
        boss = self.user('boss', 'admin')
        # 承認後の実行は背景で続くので、ループを保ったままにする。
        boss.portal = self.c.portal
        dev = self.m.CONFIG.setdefault('development', {})
        dev.update(enabled=True, capability_operations={
            'candidate.create': 'confirm'})
        jobs = self.m.S.dev_jobs
        goals = []
        jobs.submit = lambda p, **k: goals.append(p['goal']) or {
            'id': 'job-' + p['goal'], 'status': 'queued'}
        chat = self.chat('A', client=boss)

        def ask(goal):
            self.say(chat, goal, ('submit_development_job', {
                'goal': goal, 'files': ['app.py']}), client=boss)
            return self.results[-1]
        shown = ask('one')
        self.assertEqual(shown.get('status'), 'confirmation_required', shown)
        url = URL + '/' + shown['approval_request_id']
        boss.post(url + '/decision', json={
            'decision': 'approve', 'range': 'hour',
            'digest': boss.get(url).json()['digest']}).raise_for_status()
        for _ in range(100):
            if goals:
                break
            time.sleep(0.05)
        self.assertEqual(ask('two')['id'], 'job-two')
        self.assertEqual(goals, ['one', 'two'])


class ConnectionSourceTest(unittest.TestCase):
    """「同じ接続」の見分け。"""

    def test_connection_needs_the_relay_signature(self):
        stamp = str(int(time.time()))
        value = 'c1.' + sign_connection('key', 'c1', 'mina', stamp)
        self.assertEqual(signed_connection('key', value, 'mina', stamp), 'c1')
        for bad in ('', 'c1', 'c2' + value[2:], value + 'x'):
            self.assertIsNone(signed_connection('key', bad, 'mina', stamp))
        self.assertIsNone(signed_connection('key', value, 'root', stamp))
        self.assertIsNone(signed_connection('other', value, 'mina', stamp))

    def test_each_connection_is_separate(self):
        def source(**more):
            return McpCaller({'kind': user_auth.CONNECTED_KIND,
                              'user_id': 'u', 'role': 'admin',
                              'username': 'x', **more}, None, None).source
        self.assertNotEqual(source(connection_id='a'),
                            source(connection_id='b'))
        # 番号の分からない接続では、まとめて許可できない。
        self.assertIsNone(source(connection_id=None))
        self.assertEqual(McpCaller({'kind': 'mcp_key'}, None, None).source,
                         'mcp_key')
        self.assertIsNone(McpCaller(None, None, None).source)
        self.assertTrue(CONNECTION_HEADER.startswith('x-localai-'))


if __name__ == '__main__':
    unittest.main()
