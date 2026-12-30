# -*- coding: utf-8 -*-
"""画面のボタンとAPIからの承認要求（§88、D-02）を、実際のアプリの入口で確かめる。"""
import inspect
import re
import unittest
from pathlib import Path

import mcp_gateway
from studio import rest_approvals
from studio.resource_grants import WorkspaceGrants
from tests import test_approvals_api

URL = test_approvals_api.URL
COMMIT = '/api/v1/dev/git/commit'


class ScreenApprovalTest(unittest.TestCase):
    def setUp(self):
        self.case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.dev = self.case.dev
        self.dev['allow_git_commit'] = True
        self.admin = self.case.login('root', 'admin')
        (self.case.top / 'a.txt').write_text('next', encoding='utf-8')
        self.body = {'workspace': 'project', 'paths': ['a.txt'],
                     'message': 'x', 'confirm': True}

    def confirm(self, operation, target=None):
        self.dev.pop('capability_operations', None)
        self.dev.pop('capability_resource_operations', None)
        if target:
            self.dev['capability_resource_operations'] = {
                target: {operation: 'confirm'}}
        else:
            self.dev['capability_operations'] = {operation: 'confirm'}

    def head(self):
        return self.case.git('rev-parse', 'HEAD')

    def requests(self, client=None):
        return (client or self.admin).get(URL).json()['requests']

    def held(self, client, method, url, body=None):
        r = client.request(method, url, json=body)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.headers['X-Error-Code'], 'APPROVAL_REQUIRED')
        self.assertIn('まだ実行していません', r.json()['detail'])
        # 公開URLの中継も、同じ符号を画面へ渡す。
        self.assertIn('x-error-code', mcp_gateway.RESPONSE_HEADERS)
        return client.get(
            URL + '/' + r.headers['X-Approval-Request-Id']).json()

    def approve(self, client, record):
        r = self.case.decide(client, record)
        self.assertEqual(r.status_code, 200, r.text)
        return self.case.finished(client, record['id'])

    def test_button_waits_for_the_same_person_and_runs_once(self):
        for target in (None, 'workspace:project',
                       'branch:workspace:self:main'):
            with self.subTest(target=target):
                self.confirm('git.commit', target)
                (self.case.top / 'a.txt').write_text(
                    str(target), encoding='utf-8')
                before = self.head()
                record = self.held(self.admin, 'POST', COMMIT, self.body)
                # 押し直しても、要求は増えない。
                again = self.held(self.admin, 'POST', COMMIT, self.body)
                self.assertEqual(again['id'], record['id'])
                self.assertEqual(self.head(), before)
                self.assertEqual(record['entry'], 'screen')
                self.assertTrue(record['can_decide'])
                self.assertIn('+' + str(target), record['content'])
                done = self.approve(self.admin, record)
                self.assertEqual(done['status'], 'executed', done)
                self.assertEqual(self.case.git('rev-parse', 'HEAD~1'),
                                 before)

    def test_shared_key_can_ask_but_not_decide(self):
        self.confirm('git.commit')
        before = self.head()
        record = self.held(self.case.key, 'POST', COMMIT, self.body)
        self.assertEqual(
            self.case.decide(self.case.key, record).status_code, 403)
        self.assertEqual(self.head(), before)
        self.assertEqual(
            self.approve(self.admin, record)['status'], 'executed')

    def test_denied_target_never_becomes_a_request(self):
        # 操作は確認付きでも、対象が拒否されていれば承認要求を作らない。
        self.confirm('git.commit')
        self.dev['capability_resource_operations'] = {
            'workspace:project': {'git.commit': False}}
        r = self.admin.post(COMMIT, json=self.body)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertNotIn('X-Error-Code', r.headers)
        self.assertEqual(self.requests(), [])
        # 入力の誤りも、承認させる前に返す。
        self.dev.pop('capability_resource_operations')
        r = self.admin.post(COMMIT, json={**self.body, 'confirm': False})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.requests(), [])

    def test_changed_target_or_new_denial_is_not_executed(self):
        self.confirm('git.commit')
        before = self.head()
        record = self.held(self.admin, 'POST', COMMIT, self.body)
        (self.case.top / 'a.txt').write_text('changed', encoding='utf-8')
        self.assertEqual(
            self.approve(self.admin, record)['status'], 'invalidated')
        record = self.held(self.admin, 'POST', COMMIT, self.body)
        self.dev['capability_operations'] = {'git.commit': False}
        self.assertNotEqual(
            self.approve(self.admin, record)['status'], 'executed')
        self.assertEqual(self.head(), before)

    def test_revert_shows_the_commit_it_undoes(self):
        self.case.git('checkout', '-q', '--', 'a.txt')
        # 打ち消しは、未コミットの変更が無いときだけ動く。
        (self.case.top / '.git' / 'info' / 'exclude').write_text(
            'studio/\nruntime/\n', encoding='utf-8')
        for target in (None, 'branch:workspace:self:main'):
            with self.subTest(target=target):
                self.confirm('git.revert', target)
                record = self.held(
                    self.admin, 'POST', '/api/v1/dev/git/revert',
                    {'workspace': 'project', 'commit': self.head(),
                     'confirm': True})
                self.assertIn('打ち消すコミット', record['content'])
                self.assertIn('a.txt', record['content'])
                done = self.approve(self.admin, record)
                self.assertEqual(done['status'], 'executed', done)

    def test_job_of_a_person_stays_with_that_person(self):
        self.confirm('candidate.create')
        user = self.case.login('ops', 'operator')
        me = user.get('/api/auth/me').json()
        user_id = (me.get('user') or me)['user_id']
        m = self.case.m
        # Studio本体は個別の利用者へ割り当てられないので、別に用意する。
        own = Path(self.case.tmp.name) / 'own'
        own.mkdir()
        (own / 'app.py').write_text('A = 1\n', encoding='utf-8')
        self.dev['workspaces']['own'] = str(own)
        WorkspaceGrants(m.db, m.BASE, m.CONFIG).replace(user_id, ['own'])
        job = {'goal': '本人の依頼', 'workspace': 'own', 'files': ['app.py'], 'confirm': True,
               'client_request_id': 'one'}
        record = self.held(user, 'POST', '/api/v1/dev/jobs', job)
        # 番号だけが違う押し直しは、同じ要求とみなす。
        same = self.held(user, 'POST', '/api/v1/dev/jobs',
                         {**job, 'client_request_id': 'two'})
        self.assertEqual(same['id'], record['id'])
        # 管理者でも、他人の依頼は決められない。
        self.assertEqual(self.requests(), [])
        self.assertEqual(
            self.case.decide(self.admin, record).status_code, 404)

    def test_readings_and_unlisted_entries_still_only_stop(self):
        self.confirm('git.status')
        r = self.admin.get('/api/v1/dev/git/status')
        self.assertEqual(r.status_code, 403, r.text)
        self.assertNotIn('X-Error-Code', r.headers)
        self.assertEqual(self.requests(), [])

    def test_summary_does_not_keep_the_body(self):
        # 要約はDBに残る。パッチや指示の本文は入れない。
        kept = rest_approvals._summary({
            'goal': 'g' * 999, 'files': ['a'], 'patches': {'a': 'P'},
            'plan': 'P', 'body': 'P', 'params': {'x': 'P'}, 'id': 'j'})
        self.assertEqual(kept, {'goal': 'g' * 300, 'files': ['a'],
                                'id': 'j'})


class EntryShapeTest(unittest.TestCase):
    """状態を変えるREST入口が、承認要求にも対応した形で作られているか。"""

    def test_changing_entries_use_the_approvable_form(self):
        text = '\n'.join((Path(inspect.getfile(rest_approvals)).parent
                          / name).read_text(encoding='utf-8') for name in (
                              'integration.py', 'remote_github_api.py'))
        blocks = re.split(r'\n    @app\.', text)[1:]
        missing = []
        for block in blocks:
            verb, url = re.match(r"(\w+)\('([^']+)'", block).groups()
            if verb not in ('post', 'delete', 'put', 'patch') \
                    or '_require_' not in block:
                continue
            if '@_screen(' not in block:
                missing.append(verb + ' ' + url)
        # 新しい入口を足したら、承認要求を作れる形にするか、ここへ足す。
        self.assertEqual(sorted(missing), [
            # 閲覧・検証・計測・委任
            'post /api/v1/delegate', 'post /api/v1/dev/git/diff',
            'post /api/v1/dev/jobs/{id}/source',
            'post /api/v1/dev/read-source',
            # 管理者の設定
            'post /api/v1/remote/agents',
            'post /api/v1/remote/agents/{agent_id}/rename',
            'post /api/v1/remote/agents/{agent_id}/revoke',
            # 状態の確認と、送る内容の下書き
            'post /api/v1/remote/github/exit-status',
            'post /api/v1/remote/github/verify',
            'post /api/v1/remote/isolated-exec/check',
            'post /api/v1/remote/ssh/plan', 'post /api/v1/verify',
            'post /api/v1/vram/benchmark', 'put /api/v1/remote/settings'])


if __name__ == '__main__':
    unittest.main()
