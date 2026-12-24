# -*- coding: utf-8 -*-
"""開発対象の持ち主を変える操作（マルチユーザー設計 §94、M-04）。"""
import json
import shutil
import subprocess
import uuid
import unittest
from contextlib import closing
from unittest import mock

from tests import test_family_execution as family

CHECK = '/api/v1/admin/resource-grants/transfers/check'
RUN = '/api/v1/admin/resource-grants/transfers'


class TransferTest(family.FamilyExecutionApiTest):
    """準備（割当・ジョブ・個別ログイン）だけを使う。"""

    def setUp(self):
        super().setUp()
        with closing(self.db()) as c:
            c.execute('CREATE TABLE auth_users(username TEXT, user_id TEXT,'
                      ' role TEXT, disabled INTEGER)')
            c.executemany('INSERT INTO auth_users VALUES (?,?,?,?)', [
                ('admin', 'admin-id', 'admin', 0),
                ('alice', 'alice-id', 'operator', 0),
                ('bob', 'bob-id', 'operator', 0),
                ('talker', 'talker-id', 'chat', 0),
                ('gone', 'off-id', 'operator', 1)])
            c.commit()
        self.admin = self._headers('admin-id', role='admin')

    def check(self, to='bob-id', workspace='a', **kw):
        return self.client.post(CHECK, headers=kw.get('headers', self.admin),
                                json={'workspace': workspace, 'user_id': to})

    def run_it(self, plan, to='bob-id', **kw):
        return self.client.post(RUN, headers=self.admin, json={
            'workspace': plan['workspace'], 'user_id': to,
            'digest': plan['digest'], 'confirm': True,
            'accept_unversioned': True, **kw})

    def codes(self, **kw):
        reply = self.check(**kw)
        self.assertEqual(reply.status_code, 200, reply.text)
        return [b['code'] for b in reply.json()['blockers']]

    def owned(self, uid):
        return [r['id'] for r in self.client.get(
            '/api/v1/dev/resources',
            headers=self._headers(uid)).json()['resources']]

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.project), '-c', 'user.name=t',
                        '-c', 'user.email=t@example.invalid', *args],
                       check=True, capture_output=True)

    def test_moves_the_folder_but_not_the_history(self):
        plan = self.check().json()
        self.assertEqual((plan['from'], plan['to'], plan['blockers']),
                         (['alice'], 'bob', []))
        self.assertEqual(plan['counts'], {'jobs': 1, 'candidates': 1})
        # 調べただけでは変わらない。
        self.assertEqual(self.owned('alice-id'), ['a'])
        reply = self.run_it(plan)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual((self.owned('alice-id'), self.owned('bob-id')),
                         ([], ['a', 'b']))
        job = '/api/v1/dev/jobs/' + self.alice_job
        alice, bob = self._headers(), self._headers('bob-id')
        # 前のジョブは元の人のもの。新しい持ち主には、有無も分からない。
        self.assertEqual(self.client.get(job, headers=alice).status_code, 200)
        self.assertEqual(self.client.get(job, headers=bob).status_code, 404)
        self.assertNotIn(self.alice_job, self.client.get(
            '/api/v1/dev/jobs', headers=bob).text)
        # 前の持ち主は、もうファイルを読めない。
        files = '/api/v1/dev/workspaces/a/files'
        self.assertEqual(self.client.get(files, headers=alice).status_code, 404)
        self.assertEqual(self.client.get(files, headers=bob).status_code, 200)
        # 元の人へ戻すのも、普通の割当ではなく同じ操作で行う。
        back = self.check('alice-id').json()
        self.assertEqual(back['from'], ['bob'])
        self.assertEqual(self.run_it(back, 'alice-id').status_code, 200)
        self.assertEqual(self.owned('alice-id'), ['a'])

    def test_old_candidates_cannot_be_applied_or_undone(self):
        self.run_it(self.check().json())
        for action in ('promote', 'rollback'):
            reply = self.client.post(
                f'/api/v1/dev/jobs/{self.alice_job}/{action}',
                headers=self.admin, json={'confirm': True, 'diff_hash': 'h'})
            self.assertEqual(reply.status_code, 400, reply.text)
            self.assertIn('持ち主が変わりました', reply.text)
        # ほかの人の候補まで止めない。
        reply = self.client.post(
            f'/api/v1/dev/jobs/{self.unowned_job}/promote',
            headers=self.admin, json={'confirm': True, 'diff_hash': 'h'})
        self.assertNotIn('持ち主が変わりました', reply.text)

    def test_only_a_personal_admin_login(self):
        for headers in (self._headers(), self._headers('bob-id'),
                        self._headers(kind='api_key', role='admin'),
                        self._headers(kind='gateway_key', role='admin'),
                        self._headers(kind='connected_ai', role='admin')):
            self.assertEqual(self.check(headers=headers).status_code, 403)
            self.assertEqual(self.client.post(
                RUN, headers=headers, json={}).status_code, 403)
            self.assertEqual(self.client.get(
                '/api/v1/admin/resource-grants/owners',
                headers=headers).status_code, 403)

    def test_who_can_receive(self):
        for uid in ('talker-id', 'off-id', 'nobody', None):
            self.assertEqual(self.check(uid).status_code, 409, uid)
        # もう本人が持っている。
        self.assertEqual(self.check('alice-id').status_code, 409)
        # Studio 本体と、登録していない名前は渡せない。
        for name in ('self', 'project', 'nothing', None):
            self.assertIn(self.check(workspace=name).status_code, (400, 409))

    def test_running_work_stops_it(self):
        def job(status, workspace='a', table='dev_jobs'):
            ident = uuid.uuid4().hex
            with closing(self.db()) as c:
                if table == 'dev_jobs':
                    c.execute('INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,1,1)', (
                        ident, status, status,
                        json.dumps({'workspace': workspace}), None, None))
                else:
                    c.execute('INSERT INTO dev_workflows VALUES'
                              ' (?,?,?,?,?,?,1,1)', (
                                  ident, 't', status, json.dumps(
                                      {'steps': [{'workspace': workspace}]}),
                                  '{}', None))
                c.commit()
            return ident
        for table in ('dev_jobs', 'dev_workflows'):
            for status in ('queued', 'running'):
                with self.subTest(table=table, status=status):
                    plan = self.check().json()
                    ident = job(status, table=table)
                    self.assertEqual(self.codes(), ['JOB_NOT_ENDED'])
                    # 確認した後に始まった作業でも止まる。
                    reply = self.run_it(plan)
                    self.assertEqual((reply.status_code, reply.json()['code']),
                                     (409, 'TRANSFER_BLOCKED'))
                    with closing(self.db()) as c:
                        c.execute(f'DELETE FROM {table} WHERE id=?', (ident,))
                        c.commit()
        job('running', 'b')
        self.assertEqual(self.codes(), [])
        self.assertEqual(self.owned('alice-id'), ['a'])

    def test_a_job_whose_end_is_unknown_stops_it(self):
        grants = family.WorkspaceGrants(self.db, self.base, self.config)
        rid = grants.reserve('alice-id', ['a'], 'op')[0]['reservation_id']
        grants.dispatch(rid)
        grants.begin_drain(rid)
        plan = self.check().json()
        self.assertIn('PCを再起動', plan['blockers'][0]['message'])

    @unittest.skipUnless(shutil.which('git'), 'git not installed')
    def test_uncommitted_changes_stop_it(self):
        self.git('init')
        self.assertEqual(self.codes(), ['UNCOMMITTED'])
        self.git('add', '-A')
        self.assertEqual(self.codes(), ['UNCOMMITTED'])
        self.git('commit', '-m', 'x')
        plan = self.check().json()
        self.assertEqual((plan['blockers'], plan['unversioned']), ([], False))
        # 確認した後に書き換えられても止まる。
        (self.project / 'a.py').write_text('VALUE = 9\n', encoding='utf-8')
        self.assertEqual(self.run_it(plan).json()['code'], 'TRANSFER_BLOCKED')
        self.assertEqual(self.owned('bob-id'), ['b'])

    def test_unknown_git_state_is_not_treated_as_clean(self):
        (self.project / '.git').mkdir()
        self.assertEqual(self.codes(), ['GIT_UNKNOWN'])

    def test_without_git_the_admin_must_say_so(self):
        plan = self.check().json()
        self.assertTrue(plan['unversioned'])
        reply = self.run_it(plan, accept_unversioned=False)
        self.assertEqual(reply.json()['code'], 'TRANSFER_BLOCKED')
        self.assertEqual(self.owned('alice-id'), ['a'])

    def test_a_half_done_apply_stops_it(self):
        folder = self.base / '.localai-work' / self.alice_job
        folder.mkdir(parents=True)
        (folder / 'promotion.json').write_text(json.dumps(
            {'status': 'applying', 'changed': ['a.py']}), encoding='utf-8')
        self.assertEqual(self.codes(), ['RECOVERY_REQUIRED'])

    def test_a_running_delegation_stops_it(self):
        with mock.patch('studio.delegate_service.DelegateService'
                        '.active_workspaces', return_value=['a']):
            self.assertEqual(self.codes(), ['DELEGATION_RUNNING'])

    def test_a_stale_check_and_a_missing_confirm_are_refused(self):
        plan = self.check().json()
        self.assertEqual(self.run_it(plan, confirm=False).status_code, 409)
        self.assertEqual(self.run_it({**plan, 'digest': 'x'}).json()['code'],
                         'REVISION_CONFLICT')
        self.assertEqual(self.run_it(plan).status_code, 200)
        self.assertEqual(self.run_it(plan).status_code, 409)

    def grants(self, **extra):
        self.config['development']['workspaces'].update(
            {k: str(v) for k, v in extra.items()})
        return family.WorkspaceGrants(self.db, self.base, self.config)

    def test_names_for_the_same_or_inner_folder_move_together(self):
        inner = self.project / 'inner'
        inner.mkdir()
        self.grants(a2=self.project, inner=inner).replace(
            'alice-id', ['a', 'a2', 'inner'])
        plan = self.check().json()
        self.assertEqual(plan['covers'], ['a2', 'inner'])
        self.assertEqual(self.run_it(plan).status_code, 200)
        self.assertEqual((self.owned('alice-id'), self.owned('bob-id')),
                         ([], ['a', 'b']))

    def test_the_outer_folder_goes_first(self):
        self.grants(outer=self.project).replace('alice-id', ['a', 'outer'])
        inner = self.project / 'inner'
        inner.mkdir()
        self.grants(inner=inner)
        self.assertIn('PARENT_OWNED', self.codes(workspace='inner'))

    def test_released_and_deleted_owners(self):
        """割当を外した後でも、利用者を消した後でも、行き止まりにしない。"""
        self.grants().replace('alice-id', [])
        with closing(self.db()) as c:
            c.execute("DELETE FROM auth_users WHERE user_id='alice-id'")
            c.commit()
        owners = self.client.get('/api/v1/admin/resource-grants/owners',
                                 headers=self.admin).json()['owners']
        self.assertEqual([(o['workspace'], o['granted']) for o in owners],
                         [('a', False), ('b', True)])
        plan = self.check().json()
        self.assertEqual(plan['from'], ['削除した利用者（alice-id）'])
        self.assertEqual(self.run_it(plan).status_code, 200)
        self.assertEqual(self.owned('bob-id'), ['a', 'b'])

    def test_it_is_recorded(self):
        self.run_it(self.check().json())
        self.check('talker-id')
        with closing(self.db()) as c:
            rows = [tuple(r) for r in c.execute(
                'SELECT actor_id,owner_id,operation,result_code FROM'
                " dev_grant_audit WHERE operation LIKE 'transfer%'")]
            moved = [tuple(r) for r in c.execute(
                'SELECT workspace,from_owner,to_owner,actor_id'
                ' FROM dev_workspace_transfers')]
        self.assertEqual(rows, [
            ('admin-id', 'alice-id', 'transfer_from', 'OK'),
            ('admin-id', 'bob-id', 'transfer_to', 'OK'),
            ('admin-id', 'talker-id', 'transfer', 'PERMISSION_DENIED')])
        self.assertEqual(moved, [('a', 'alice-id', 'bob-id', 'admin-id')])


# 継承した検査をもう一度走らせない。
for _name in dir(family.FamilyExecutionApiTest):
    if _name.startswith('test_') and _name not in TransferTest.__dict__:
        setattr(TransferTest, _name, None)


if __name__ == '__main__':
    unittest.main()
