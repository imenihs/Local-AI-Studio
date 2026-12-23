# -*- coding: utf-8 -*-
"""操作・対象・Gitの実体ごとの「毎回確認」と、承認記録の保持（§85、D-02）。

設定した範囲だけが承認待ちになり、別名・ブランチの切り替え・ジョブの記録
経由・画面のAPIのどれでも、承認なしでは実行されないことを確かめる。
"""
import shutil
import time
import unittest
from contextlib import closing

from studio.approval_context import ApprovalNeeded, approved_operation
from studio.capability_registry import (authorize_alias, authorize_operation,
                                        registry_summary)
from tests import test_approvals_api, test_git_targets
from tests.approval_helpers import (approve, attach, make_service,
                                    run_approved, session)
from tests.test_chat_agent_stage3 import (ADMIN, OPERATOR, make_tools, turn,
                                          wait_execution)

SOON, PAST = '2999-01-01T00:00:00+09:00', '2000-01-01T00:00:00+09:00'


def config_of(**development):
    return {'development': {
        'git_tools': True, 'allow_git_push': True, 'allow_source_read': True,
        'workspaces': {'self': 'app', 'project': '.'}, **development}}


class DecisionTest(unittest.TestCase):
    def ask(self, config, workspace='self'):
        return authorize_alias(config, 'git_push', ['workspace:' + workspace],
                               principal_ids=['user:u1'])

    def test_operation_confirm_covers_everyone_and_only_that_operation(self):
        config = config_of(capability_operations={'git.push': 'confirm'})
        decision = self.ask(config)
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['confirmation_required'])
        self.assertIn('APPROVAL_REQUIRED', decision['reasons'][0])
        self.assertTrue(authorize_operation(config, 'git.pull')['allowed'])
        self.assertEqual(
            registry_summary(config)['switches']['confirm_operations'],
            {'git.push': None})

    def test_resource_confirm_covers_only_that_resource(self):
        config = config_of(capability_resource_operations={
            'workspace:project': {'git.push': 'confirm'}})
        self.assertTrue(self.ask(config, 'project')['confirmation_required'])
        self.assertTrue(self.ask(config)['allowed'])

    def test_deny_in_any_scope_beats_confirm_in_another(self):
        rules = {
            'capability_operations': {'git.push': 'confirm'},
            'capability_resource_operations': {
                'workspace:self': {'git.push': 'confirm'}},
            'capability_principal_operations': {
                'user:u1': {'git.push': 'confirm'}}}
        # どれも確認付きなら、承認は1回で足りる（決定は1つ）。
        self.assertEqual(
            len(self.ask(config_of(**rules))['confirmation_reasons']), 3)
        for key, value in (
                ('capability_operations', {'git.push': False}),
                ('capability_features', {'git': False}),
                ('capability_resource_operations',
                 {'workspace:self': {'git.push': False}}),
                ('capability_principal_operations',
                 {'user:u1': {'git.push': False}})):
            with self.subTest(key=key):
                decision = self.ask(config_of(**{**rules, key: value}))
                self.assertFalse(decision['allowed'])
                self.assertFalse(decision['confirmation_required'])

    def test_expiry_and_mistakes(self):
        for key, wrap in (
                ('capability_operations', lambda v: {'git.push': v}),
                ('capability_resource_operations',
                 lambda v: {'workspace:self': {'git.push': v}})):
            with self.subTest(key=key):
                def ask(value):
                    return self.ask(config_of(**{key: wrap(value)}))
                self.assertTrue(ask({'effect': 'confirm', 'until': SOON})[
                    'confirmation_required'])
                self.assertTrue(
                    ask({'effect': 'confirm', 'until': PAST})['allowed'])
                # 書き間違いは、許可にも確認にもせず止める。
                for wrong in ({'effect': 'confirm'}, 'Confirm',
                              {'effect': 'confirm', 'until': 'あした'},
                              {'effect': 'confirm', 'until': SOON, 'x': 1}):
                    decision = ask(wrong)
                    self.assertFalse(decision['allowed'], wrong)
                    self.assertFalse(decision['confirmation_required'], wrong)

    def test_status_and_features_cannot_be_confirm(self):
        config = config_of(
            capability_operations={'service.status': 'confirm'})
        self.assertTrue(authorize_alias(config, 'studio_status')['allowed'])
        config = config_of(capability_features={'git': 'confirm'})
        decision = self.ask(config)
        self.assertTrue(decision['switch_blocked'])
        self.assertFalse(decision['confirmation_required'])


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitConfirmTest(test_git_targets.RepositoryCase):
    """本物のリポジトリで、実行の直前の判定を確かめる。"""

    def make(self, path):
        return test_git_targets.make_git_tools(
            path, self.config, lambda: [], guard=self.targets.block_reasons,
            confirm_guard=self.targets.confirm_reasons)

    def test_branch_confirm_follows_the_real_branch_and_every_name(self):
        self.deny({'branch:workspace:project:main': {
            'git.commit': 'confirm'}})
        self.edit(self.repo, 'two\n')
        head = test_git_targets.git(self.repo, 'rev-parse', 'HEAD')
        for name, path in (('self', 'a.txt'), ('project', 'app/a.txt')):
            with self.assertRaises(ApprovalNeeded):
                self.tools[name].commit([path], 'x')
            # 承認を頼むための下調べはできる。
            state, _ = self.tools[name].approval_state('git_commit', [path])
            self.assertEqual(state['branch'], 'main')
        self.assertEqual(
            test_git_targets.git(self.repo, 'rev-parse', 'HEAD'), head)
        # 別の操作の承認では通らない。
        with approved_operation('git.push'), \
                self.assertRaises(ApprovalNeeded):
            self.tools['self'].commit(['a.txt'], 'x')
        with approved_operation('git.commit'):
            self.assertTrue(
                self.tools['self'].commit(['a.txt'], 'x')['committed'])
        # 別のブランチは、確認なしで進む。
        test_git_targets.git(self.repo, 'checkout', '-q', '-b', 'work')
        self.edit(self.repo, 'three\n')
        self.assertTrue(
            self.tools['self'].commit(['a.txt'], 'y')['committed'])

    def test_deny_still_wins_after_approval(self):
        self.deny({'branch:workspace:self:main': {'git.commit': False},
                   'workspace:project': {'git.commit': 'confirm'}})
        self.edit(self.repo, 'two\n')
        with approved_operation('git.commit'), \
                self.assertRaisesRegex(ValueError, '無効化されています'):
            self.tools['self'].commit(['a.txt'], 'x')

    def test_chat_commit_runs_in_the_background_after_approval(self):
        # チャットのGit操作は別のスレッドで動く。承認がそこまで届くこと。
        self.deny({'branch:workspace:self:main': {'git.commit': 'confirm'}})
        self.edit(self.repo, 'two\n')
        tools, _, _, _ = make_tools()
        self.config['development']['enabled'] = True
        tools.config = self.config
        tools.git_for = lambda workspace=None: self.tools[workspace or 'self']
        attach(tools)
        started = run_approved(tools, ADMIN, 'git_commit', {
            'workspace': 'self', 'paths': ['a.txt'], 'message': 'x'},
            turn('t1'))
        done = wait_execution(tools, started['execution_id'])
        self.assertEqual(done['status'], 'succeeded', done)
        self.assertEqual(test_git_targets.git(
            self.repo, 'log', '-1', '--format=%s'), 'x')


class ChatJobConfirmTest(unittest.TestCase):
    """対象がジョブの記録にある操作は、記録の対象で承認待ちにする。"""

    def tools(self, operation, workspace='self'):
        tools, _, _, _ = make_tools()
        tools.config = config_of(
            enabled=True, capability_resource_operations={
                'workspace:' + workspace: {operation: 'confirm'}})
        self.ran = []
        row = {'id': 'j1', 'status': 'needs_review', 'request': {
            'workspace': 'self', 'owner_id': 'op-id'},
            'result': {'diff_hash': 'h', 'files': ['a.py']}}
        tools.jobs.raw_request = lambda job_id: row['request']
        tools.jobs.get = lambda job_id: row
        tools.jobs.diff = lambda *a: self.ran.append('diff') or {'text': 'd'}
        tools.jobs.retry = lambda *a: self.ran.append('retry') or {
            'id': 'j2', 'status': 'queued'}
        attach(tools)
        return tools

    def test_read_of_a_recorded_target_waits_for_approval(self):
        tools = self.tools('candidate.diff')
        for scope in (ADMIN, OPERATOR):
            with self.subTest(role=scope.role):
                self.ran.clear()
                shown = tools.execute(scope, 'get_development_diff',
                                      {'id': 'j1'}, turn=turn('t1'))
                self.assertEqual(shown['status'], 'confirmation_required')
                self.assertEqual(self.ran, [])
                done = approve(tools.approvals, shown['approval_request_id'],
                               session(scope))
                self.assertEqual(done['status'], 'executed', done)
                self.assertEqual(self.ran, ['diff'])

    def test_other_target_and_other_owner_are_unchanged(self):
        tools = self.tools('candidate.diff', workspace='project')
        self.assertEqual(tools.execute(
            ADMIN, 'get_development_diff', {'id': 'j1'},
            turn=turn('t1')), {'text': 'd'})
        # 他人のジョブは、承認要求にもせず存在を見せない。
        tools = self.tools('candidate.diff')
        tools.jobs.raw_request = lambda job_id: {
            'workspace': 'self', 'owner_id': 'someone'}
        result = tools.execute(OPERATOR, 'get_development_diff',
                               {'id': 'j1'}, turn=turn('t1'))
        self.assertEqual(result, {'error': 'Unknown job'})
        self.assertEqual(tools.approvals.list(OPERATOR), [])

    def test_operation_with_its_own_confirmation_asks_once(self):
        tools = self.tools('task.retry')
        result = run_approved(tools, ADMIN, 'retry_development_job',
                              {'id': 'j1'}, turn('t1'))
        self.assertEqual(result['retry_of'], 'j1')
        self.assertEqual(self.ran, ['retry'])
        self.assertEqual(len(tools.approvals.list(ADMIN)), 1)


class EntryTest(unittest.TestCase):
    """実際のアプリの入口（MCP・画面のAPI）から通す。"""

    def setUp(self):
        self.case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def test_push_to_a_branch_waits_and_then_runs_once(self):
        case = self.case
        # 別名で書いた設定でも、実際の送り先のブランチに効く。
        case.dev['capability_resource_operations'] = {
            'branch:workspace:self:main': {'git.push': 'confirm'}}
        before = case.remote_head()
        error, body = case.call('git_push', {'confirm': True})
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'confirmation_required')
        self.assertEqual(case.remote_head(), before)
        admin = case.login('root', 'admin')
        record = admin.get(test_approvals_api.URL).json()['requests'][0]
        self.assertEqual(case.decide(admin, record).status_code, 200)
        done = case.finished(admin, record['id'])
        self.assertEqual(done['status'], 'executed', done)
        self.assertEqual(case.remote_head(), case.git('rev-parse', 'HEAD'))

    def test_screen_api_stops_with_the_route(self):
        case = self.case
        case.dev['allow_git_commit'] = True
        (case.top / 'a.txt').write_text('next', encoding='utf-8')
        head = case.git('rev-parse', 'HEAD')
        body = {'workspace': 'project', 'paths': ['a.txt'], 'message': 'x',
                'confirm': True}
        for rules in (
                {'capability_operations': {'git.commit': 'confirm'}},
                {'capability_resource_operations': {
                    'workspace:project': {'git.commit': 'confirm'}}},
                {'capability_resource_operations': {
                    'branch:workspace:self:main': {
                        'git.commit': 'confirm'}}}):
            with self.subTest(rules=rules):
                for key in ('capability_operations',
                            'capability_resource_operations'):
                    case.dev.pop(key, None)
                case.dev.update(rules)
                r = case.key.post('/api/v1/dev/git/commit', json=body)
                self.assertEqual(r.status_code, 403, r.text)
                # 承認要求を作って止まる（§88）。実行はしない。
                self.assertIn('まだ実行していません', r.json()['detail'])
                self.assertEqual(case.git('rev-parse', 'HEAD'), head)
        # ジョブの記録の対象と、データの入口でも同じ理由で止まる。
        case.dev['capability_operations'] = {'model.diagnostics': 'confirm'}
        r = case.key.get('/v1/models')
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn('チャットかMCPから', r.text)


class RetentionTest(unittest.TestCase):
    def rows(self, service):
        with closing(service.db()) as c:
            return {r['id']: r['status'] for r in c.execute(
                'SELECT id,status FROM approval_requests')}

    def fill(self, service):
        old, now = time.time() - 40 * 86400, time.time()
        with closing(service.db()) as c:
            for name, status, created, finished in (
                    ('old', 'executed', old, old),
                    ('old-open', 'running', old, None),
                    ('old-unfinished', 'expired', old, None),
                    ('late', 'executed', old, now),
                    ('new', 'denied', now, now)):
                c.execute(
                    'INSERT INTO approval_requests(id,entry,tool,resources,'
                    'digest,summary,state,revision,created,expires,status,'
                    "finished) VALUES (?,'mcp','git_push','[]',?,'{}','{}',"
                    "'r',?,?,?,?)",
                    (name, name, created, created, status, finished))
            c.commit()

    def test_only_finished_records_past_the_period_are_removed(self):
        service = make_service({})
        self.fill(service)
        service._prune()
        self.assertEqual(len(self.rows(service)), 5)  # 日数なしでは消さない

        def broken():
            raise ValueError('読めない')
        service.retention_days = broken
        service._prune()
        self.assertEqual(len(self.rows(service)), 5)
        service.retention_days = lambda: 30
        service._prune()
        self.assertEqual(set(self.rows(service)),
                         {'old-open', 'late', 'new'})

    def test_new_request_cleans_up(self):
        tools, _, _, _ = make_tools()
        service = tools.approvals
        self.fill(service)
        service.retention_days = lambda: 30
        shown = tools.execute(ADMIN, 'git_push', {}, turn=turn('t1'))
        self.assertEqual(set(self.rows(service)), {
            'old-open', 'late', 'new', shown['approval_request_id']})


if __name__ == '__main__':
    unittest.main()
