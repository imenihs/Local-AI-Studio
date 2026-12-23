# -*- coding: utf-8 -*-
"""一覧と番号指定での、対象ごとの拒否（§86、D-01）。

止めた対象の中身が、一覧・検索・委任や作業の番号から出ないことを、実際の
アプリの入口で確かめる。
"""
import json
import time
import unittest
from contextlib import closing

from studio.hidden_rows import hidden_check
from tests import test_approvals_api
from tests.test_chat_agent_stage3 import ADMIN, make_tools, turn

SECRET = '社外秘の改修'


class HiddenRowsTest(unittest.TestCase):
    def setUp(self):
        self.case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.jobs = self.case.m.dev_jobs
        now = time.time()
        with closing(self.jobs.db()) as c:
            for index, (name, request) in enumerate((
                    ('a', {'workspace': 'project', 'goal': SECRET}),
                    ('b', {'goal': '見える改修'}),
                    ('c', {'workspace': 'self', 'goal': 'SSHの改修',
                           'remote': {'method': 'ssh', 'target': 'pc'}}))):
                c.execute(
                    'INSERT INTO dev_jobs(id,status,stage,created,updated,'
                    'request,error) VALUES (?,?,?,?,?,?,?)',
                    ('job-' + name, 'failed', 'x', now + index, now,
                     json.dumps(request), 'エラー ' + request['goal']))
            c.commit()

    def rule(self, value=False, target='workspace:project'):
        self.case.dev['capability_resource_operations'] = {
            target: {'task.read': value}}

    def ids(self, **params):
        r = self.case.key.get('/api/v1/dev/jobs', params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return [row['id'] for row in r.json()]

    def test_job_list_drops_only_the_denied_target(self):
        self.assertEqual(self.ids(), ['job-c', 'job-b', 'job-a'])
        for value, expected in ((False, ['job-c', 'job-b']),
                                ('confirm', ['job-c', 'job-b']),
                                (True, ['job-c', 'job-b', 'job-a'])):
            with self.subTest(value=value):
                self.rule(value)
                self.assertEqual(self.ids(), expected)
                error, body = self.case.call('list_development_jobs')
                self.assertFalse(error, body)
                self.assertEqual([row['id'] for row in body], expected)

    def test_pages_and_search_are_counted_after_dropping(self):
        # 抜けた行のぶんだけページが短くなると、存在が分かってしまう。
        self.rule(target='workspace:self')
        self.assertEqual(self.ids(limit=1), ['job-a'])
        self.assertEqual(self.ids(limit=1, offset=1), [])
        self.rule()
        self.assertEqual(self.ids(limit=1, offset=1), ['job-b'])
        self.assertEqual(self.ids(limit=1, offset=2), [])
        self.assertEqual(self.ids(q='社外秘'), [])
        self.assertEqual(self.ids(q='改修', status='failed'),
                         ['job-c', 'job-b'])

    def test_ssh_target_of_a_job_is_dropped(self):
        self.case.dev.setdefault('remote', {})['ssh_targets'] = {'pc': {}}
        self.rule(target='ssh:pc')
        self.assertEqual(self.ids(), ['job-b', 'job-a'])

    def test_broken_record_stays_visible_for_recovery(self):
        with closing(self.jobs.db()) as c:
            c.execute("UPDATE dev_jobs SET request='{' WHERE id='job-a'")
            c.commit()
        self.rule()
        self.assertEqual(self.ids(), ['job-c', 'job-b', 'job-a'])

    def test_workflow_list_drops_the_plan_that_uses_the_target(self):
        now = time.time()
        with closing(self.jobs.db()) as c:
            for index, (name, workspace) in enumerate(
                    (('w1', 'self'), ('w2', 'project'), ('w3', 'self'))):
                c.execute(
                    'INSERT INTO dev_workflows(id,title,status,error,created,'
                    'updated,request,state) VALUES (?,?,?,?,?,?,?,?)',
                    (name, name, 'blocked', 'x', now - index, now,
                     json.dumps({'steps': [
                         {'workspace': 'self'}, {'workspace': workspace}]}),
                     json.dumps({'index': 0, 'stages': []})))
            c.commit()

        def rest(**params):
            return [row['id'] for row in self.case.key.get(
                '/api/v1/dev/workflows', params=params).json()]
        self.assertEqual(rest(), ['w1', 'w2', 'w3'])
        self.rule()
        self.assertEqual(rest(), ['w1', 'w3'])
        self.assertEqual(rest(limit=1, offset=1), ['w3'])
        self.assertEqual(
            [row['id'] for row in
             self.case.call('list_development_workflows')[1]], ['w1', 'w3'])

    def test_no_rule_does_not_look_at_targets(self):
        self.assertIsNone(hidden_check(self.case.m.CONFIG))


class SessionTargetTest(unittest.TestCase):
    """委任と作業の記録は、番号で指しても記録の対象で判定する。"""

    def setUp(self):
        self.case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        runtime = self.case.top / 'runtime'
        runtime.mkdir(exist_ok=True)
        now = time.time()

        def work(name, workspace, parent=None):
            return {'work_session_id': name, 'status': 'completed',
                    'goal': SECRET, 'workspace': workspace,
                    'parent_work_session_id': parent, 'created_at': now,
                    'updated_at': now, 'delegation_ids': []}
        (runtime / 'work-sessions.json').write_text(json.dumps([
            work('w-project', 'project'), work('w-self', 'self'),
            work('w-parent', 'self'), work('w-child', 'project', 'w-parent'),
        ]), encoding='utf-8')
        (runtime / 'delegation-sessions.json').write_text(json.dumps([
            {'session_id': 'd-' + name, 'status': 'completed',
             'answer': SECRET, 'created_at': now, 'updated_at': now,
             'manifest': {'workspace': name, 'purpose': SECRET}}
            for name in ('project', 'self')]), encoding='utf-8')

    def deny(self, operation):
        self.case.dev['capability_resource_operations'] = {
            'workspace:project': {operation: False}}

    def test_every_numbered_entry_is_judged_by_the_recorded_target(self):
        for name, args, operation in (
                ('get_delegation_session', {'session_id': 'd-%s'},
                 'task.read'),
                ('get_work_session', {'work_session_id': 'w-%s'},
                 'task.read'),
                ('cancel_delegation_session', {'session_id': 'd-%s'},
                 'task.cancel'),
                ('reject_delegation_session',
                 {'session_id': 'd-%s', 'category': 'other', 'text': 'x'},
                 'task.reject'),
                ('record_delegation_outcome',
                 {'session_id': 'd-%s', 'outcome': 'adopted'},
                 'task.continue')):
            with self.subTest(name=name):
                self.deny(operation)
                for target, blocked in (('project', True), ('self', False)):
                    error, body = self.case.call(name, {
                        k: v.replace('%s', target) for k, v in args.items()})
                    text = json.dumps(body, ensure_ascii=False)
                    self.assertEqual('共通判定で停止' in text, blocked, text)
                    if blocked:
                        self.assertTrue(error)
                        self.assertNotIn(SECRET, text)

    def test_continuing_a_denied_delegation_is_stopped(self):
        # 前の委任の回答が、次の依頼の材料として渡るため。
        self.deny('model.delegate')
        error, body = self.case.call('delegate_review', {
            'prompt': '続き', 'session_id': 'd-project'})
        self.assertTrue(error)
        self.assertIn('共通判定で停止', body['error'])
        for role in ('review', 'general'):
            r = self.case.key.post('/api/v1/delegate', json={
                'role': role, 'prompt': '続き', 'session_id': 'd-project'})
            self.assertEqual(r.status_code, 403, r.text)

    def test_parent_that_includes_a_denied_child_is_stopped(self):
        self.deny('task.read')
        self.assertTrue(self.case.call(
            'get_work_session', {'work_session_id': 'w-parent'})[0])

    def test_unknown_number_keeps_the_same_answer(self):
        self.deny('task.read')
        for name, key in (('get_delegation_session', 'session_id'),
                          ('get_work_session', 'work_session_id')):
            error, body = self.case.call(name, {key: 'none'})
            self.assertTrue(error)
            self.assertIn('Unknown', body['error'])

    def test_lists_drop_only_the_denied_target(self):
        self.deny('task.read')
        for name, key, total in (
                ('list_delegation_sessions', 'sessions', 1),
                ('list_work_sessions', 'work_sessions', 2)):
            error, body = self.case.call(name)
            self.assertFalse(error, body)
            self.assertEqual({row['workspace'] for row in body[key]},
                             {'self'})
            # 件数にも含めない。
            self.assertEqual((len(body[key]), body['total']), (total, total))


class ChatListTest(unittest.TestCase):
    def test_chat_list_passes_the_same_check(self):
        tools, _, _, _ = make_tools()
        tools.config = {'development': {
            'enabled': True, 'workspaces': {'self': '', 'project': '.'},
            'capability_resource_operations': {
                'workspace:project': {'task.read': False}}}}
        seen = {}
        tools.jobs.list = lambda *a, **k: seen.update(k) or []
        tools.execute(ADMIN, 'list_development_jobs', {}, turn=turn('t1'))
        self.assertTrue(seen['hidden'](['workspace:project']))
        self.assertFalse(seen['hidden'](['workspace:self']))


if __name__ == '__main__':
    unittest.main()
