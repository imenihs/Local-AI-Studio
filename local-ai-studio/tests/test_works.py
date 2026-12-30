# -*- coding: utf-8 -*-
"""作業の受付と、時間の合計の上限（自律作業設計 §113・§114、AD-02・I-03）。

取り置き・再起動・同時の受付は偽の中身で、入口どうしのつながりは実際の
アプリで確かめる。
"""
import asyncio
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from studio import work_link
from studio.ownership import SHARED, Scope
from studio.tool_lanes import NoResponse
from studio.works import WorkRefused, Works
from tests import test_work_ownership as ownership
from tests.test_approvals_api import URL as APPROVALS

URL = '/api/v1/dev/works'
OWNER = Scope('user', owner_id='a', username='a', role='operator')
OTHER = Scope('user', owner_id='b', username='b', role='admin')


class FakeItems:
    """状態を手で決められる中身。jobs は上限と対象の確認だけに使う。"""

    def __init__(self):
        self.found, self.stopped = {}, []
        self.jobs = SimpleNamespace(
            job_limit=lambda: 1800, config={'development': {}},
            workspace_root=self.root)
        self.delegations = SimpleNamespace(last_delegation=lambda _: None)

    @staticmethod
    def root(name):
        if name != 'self':
            raise ValueError('Unknown workspace')

    def look(self, kind, item_id, limit):
        return self.found.get(item_id)

    def stop(self, kind, item_id):
        self.stopped.append(item_id)
        self.set(item_id, 'cancelled', 'stopped', 1.0)

    def set(self, item_id, status, group, used=None):
        self.found[item_id] = {
            'status': status, 'group': group, 'used': used,
            'ended': used is not None, 'detail': None}


class BudgetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'works.sqlite3'
        self.now = 1000.0
        self.items = FakeItems()
        self.works = self.make()

    def make(self, days=None):
        return Works(lambda: sqlite3.connect(self.path, timeout=10),
                     self.items, retention_days=days, clock=lambda: self.now)

    def work(self, budget=None):
        return self.works.start(OWNER, '調べて直す',
                                budget_seconds=budget)['work_id']

    def command(self, work_id, seconds, ident):
        """裏で動く調査コマンドを1件始めた形にする。"""
        def call(args):
            self.assertNotIn('work_id', args)
            self.items.set(ident, 'running', 'running')
            work_link.created('command', ident)
            return {'execution_id': ident, 'seconds': args['timeout_seconds']}
        return self.works.run(OWNER, 'run_isolated_command', {
            'command': 'x', 'timeout_seconds': seconds, 'background': True,
            'work_id': work_id}, call)

    def budget(self, work_id):
        return self.works.get(OWNER, work_id)['budget']

    def test_time_is_reserved_shortened_refused_and_returned(self):
        work_id = self.work(100)
        first = self.command(work_id, 60, 'c1')
        self.assertEqual((first['seconds'], first['work_id'],
                          first['work_budget']['shortened']),
                         (60, work_id, False))
        second = self.command(work_id, 60, 'c2')
        # 2つ目は、残りの40秒に合わせて短くする。
        self.assertEqual((second['seconds'], second['work_budget']), (40, {
            'limit_seconds': 100, 'used_seconds': 0, 'reserved_seconds': 100,
            'remaining_seconds': 0, 'this_limit_seconds': 40,
            'shortened': True}))
        with self.assertRaises(WorkRefused) as caught:
            self.command(work_id, 60, 'c3')
        self.assertEqual(caught.exception.reply()['reason'],
                         'work_budget_exhausted')
        self.assertNotIn('c3', self.items.found)
        # 終わった証拠が出たら、使わなかった分が戻る。
        self.items.set('c1', 'completed', 'done', 12.5)
        self.assertEqual(self.budget(work_id), {
            'limit_seconds': 100, 'used_seconds': 12.5,
            'reserved_seconds': 40, 'remaining_seconds': 47})
        self.assertEqual(self.command(work_id, 60, 'c3')['seconds'], 47)

    def test_nothing_is_returned_without_proof_that_it_ended(self):
        work_id = self.work(100)
        self.command(work_id, 60, 'c1')
        self.items.set('c1', 'cancelled', 'stopped')     # まだ終わっていない
        self.assertEqual(self.budget(work_id)['reserved_seconds'], 60)
        del self.items.found['c1']                       # 記録が消えた
        self.assertEqual(self.budget(work_id)['reserved_seconds'], 60)
        self.assertEqual(self.works.get(OWNER, work_id)['status'],
                         'unfinished')

        def lost(_args):
            raise NoResponse('戻らない')
        with self.assertRaises(NoResponse):
            self.works.run(OWNER, 'run_isolated_command', {
                'command': 'x', 'timeout_seconds': 20, 'work_id': work_id},
                lost)
        self.assertEqual(self.budget(work_id)['reserved_seconds'], 80)

        def failed(_args):
            raise ValueError('始められない')
        with self.assertRaises(ValueError):
            self.works.run(OWNER, 'run_isolated_command', {
                'command': 'x', 'timeout_seconds': 20, 'work_id': work_id},
                failed)
        self.assertEqual(self.budget(work_id)['reserved_seconds'], 80)

    def test_simultaneous_starts_cannot_use_the_same_time_twice(self):
        work_id = self.work(100)
        gate, got = threading.Barrier(5), []

        def start(number):
            gate.wait()
            try:
                got.append(self.command(work_id, 40, 'c%d' % number)[
                    'seconds'])
            except WorkRefused:
                got.append(0)
        threads = [threading.Thread(target=start, args=(n,))
                   for n in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(got), [0, 0, 20, 40, 40])

    def test_restart_counts_an_unnumbered_start_up_to_the_stop(self):
        work_id = self.work(1000)
        step = self.works.admit(OWNER, 'run_isolated_command', {
            'command': 'x', 'timeout_seconds': 300, 'work_id': work_id})
        self.assertEqual(self.works.get(OWNER, work_id)['status'], 'running')
        self.now += 40
        self.works = self.make()
        found = self.works.get(OWNER, work_id)
        self.assertEqual((found['status'], found['budget']['used_seconds'],
                          found['budget']['reserved_seconds']),
                         ('unfinished', 40, 0))
        self.assertIsNotNone(step.seq)

    def test_an_ended_foreground_command_is_counted_at_once(self):
        work_id = self.work(100)
        done = self.works.run(OWNER, 'run_isolated_command', {
            'command': 'x', 'work_id': work_id}, lambda _args: {
                'status': 'completed', 'exit_code': 0,
                'elapsed_seconds': 3.2})
        self.assertEqual((done['work_budget']['used_seconds'],
                          done['work_budget']['reserved_seconds']), (3.2, 0))
        self.assertEqual(self.works.get(OWNER, work_id)['status'], 'ended')

    def test_the_same_start_is_counted_once(self):
        work_id = self.work(4000)
        self.items.set('j1', 'running', 'running')

        def call(_args):
            return {'id': 'j1', 'status': 'running', 'duplicate': seen}
        for seen in (False, True):
            self.works.run(OWNER, 'submit_development_job', {
                'goal': 'x', 'work_id': work_id}, call)
        found = self.works.get(OWNER, work_id)
        self.assertEqual((len(found['items']),
                          found['budget']['reserved_seconds']), (1, 1800))

    def test_cancel_stops_everything_and_refuses_new_starts(self):
        work_id = self.work()
        for ident in ('c1', 'c2'):
            self.command(work_id, 60, ident)
        self.items.set('c2', 'completed', 'done', 2.0)
        found = self.works.cancel(OWNER, work_id)
        self.assertEqual(self.items.stopped, ['c1'])
        self.assertEqual((found['status'], found['stopped_by']),
                         ('stopped', 'ai'))
        self.assertEqual(found['stopped_items'], [{
            'kind': 'command', 'id': 'c1', 'status': 'cancelled',
            'stopped': True}])
        with self.assertRaises(WorkRefused) as caught:
            self.command(work_id, 60, 'c3')
        self.assertEqual(caught.exception.reason, 'work_stopped')
        self.works.reopen(OWNER, work_id)
        self.command(work_id, 60, 'c3')
        self.assertEqual(self.works.get(OWNER, work_id)['status'], 'running')

    def test_a_start_that_loses_the_race_with_cancel_is_stopped(self):
        work_id = self.work()

        def call(_args):
            self.works.cancel(OWNER, work_id, wait_seconds=0)
            self.items.set('c1', 'running', 'running')
            return {'execution_id': 'c1'}
        self.works.run(OWNER, 'run_isolated_command', {
            'command': 'x', 'background': True, 'work_id': work_id}, call)
        self.assertEqual(self.items.stopped, ['c1'])

    def test_a_failed_stop_is_not_reported_as_stopped(self):
        work_id = self.work()
        self.command(work_id, 60, 'c1')

        def broken(kind, item_id):
            raise OSError('止められない')
        self.items.stop = broken
        found = self.works.cancel(OWNER, work_id, wait_seconds=0)
        self.assertEqual((found['status'], found['stopped_items'][0][
            'stopped'], found['stopped_items'][0]['error']),
            ('stopping', False, '止められない'))

    def test_inputs_and_owner(self):
        for bad in ({'goal': ' '}, {'goal': 'x' * 4001},
                    {'goal': 'x', 'budget_seconds': 59},
                    {'goal': 'x', 'budget_seconds': True},
                    {'goal': 'x', 'budget_seconds': 86401},
                    {'goal': 'x', 'workspace': 'none'}):
            with self.assertRaises(ValueError, msg=bad):
                self.works.start(OWNER, **bad)
        self.assertEqual(self.works.list(OWNER)['total'], 0)
        work_id = self.work()
        for call in (self.works.get, self.works.cancel, self.works.reopen):
            with self.assertRaisesRegex(ValueError, 'Unknown work'):
                call(OTHER, work_id)
        with self.assertRaisesRegex(ValueError, 'Unknown work'):
            self.works.run(OTHER, 'submit_development_job',
                           {'work_id': work_id}, self.fail)
        self.assertEqual((self.works.list(OTHER)['total'],
                          self.works.list(SHARED)['total']), (0, 1))

    def test_old_works_go_with_the_audit_log_but_running_ones_stay(self):
        ended, running = self.work(), self.work()
        self.command(ended, 60, 'c1')
        self.command(running, 60, 'c2')
        self.items.set('c1', 'completed', 'done', 1.0)
        self.works.list(OWNER)
        self.now += 100 * 86400
        self.works = self.make(days=lambda: 90)
        fresh = self.work()
        self.assertEqual({w['work_id'] for w in self.works.list(OWNER)[
            'works']}, {running, fresh})
        with closing(sqlite3.connect(self.path)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM work_items'
                                       ).fetchone()[0], 1)


class WorksAppTest(ownership.WorkOwnershipTest):
    # 準備だけを使い、継承した検査は走らせない。
    test_only_the_owner_can_continue_and_read = None
    test_shared_key_keeps_working_and_inherits_the_owner = None
    test_other_user_sees_nothing = None

    def setUp(self):
        super().setUp()
        self.dev = self.m.CONFIG.setdefault('development', {})
        self.dev['enabled'] = True
        self.jobs = self.m.S.dev_jobs
        self.jobs.run = self.run_job
        self.hold = False
        base = Path(self.tmp.name)
        (base / 'sample.py').write_text('A = 1\n', encoding='utf-8')

    async def run_job(self, id, root, req):
        """モデルを使わず、候補ができた形にする。"""
        self.jobs.update(id, status='running')
        while self.hold:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)
        self.jobs.update(id, status='needs_review', stage='done',
                         result=json.dumps({'diff_hash': 'x'}))

    def slow_model(self):
        async def infer(h, model, messages, stream=False, **_extra):
            yield {'message': {'content': '途中'}, 'done': False}
            await asyncio.sleep(60)
        self.m.infer = infer

    def start(self, **extra):
        error, found = self.mcp(self.c, 'start_work', {
            'goal': '調べて直す', **extra})
        self.assertFalse(error, found)
        return found['work_id']

    def job(self, client=None, **extra):
        return (client or self.c).post('/api/v1/dev/jobs', json={
            'goal': '直す', 'files': ['sample.py'], **extra})

    def spent(self, seconds):
        """終わったジョブが、その長さだけ働いた形にする。"""
        with closing(self.m.db()) as c:
            c.execute('UPDATE dev_job_times SET worked=?', (seconds,))
            c.commit()

    def until(self, work_id, *status, client=None):
        for _ in range(200):
            found = (client or self.c).get(f'{URL}/{work_id}').json()
            if found['status'] in status:
                return found
            time.sleep(0.05)
        self.fail(found)

    def test_every_entry_joins_one_work_and_continuations_follow(self):
        work_id = self.start(acceptance='根拠を書く')
        self.assertEqual(self.c.get(f'{URL}/{work_id}').json()['status'],
                         'empty')
        error, first = self.mcp(self.c, 'delegate_review', {
            'prompt': '調べて', 'work_id': work_id})
        self.assertEqual((error, first['work_id']), (False, work_id))
        # 番号を付けない続きも、元の委任と同じ作業に入る。
        _, second = self.mcp(self.c, 'continue_work_session', {
            'work_session_id': first['work_session_id'], 'prompt': '続き'})
        self.assertEqual(second['work_id'], work_id)
        by_rest = self.job(work_id=work_id)
        self.assertEqual((by_rest.status_code, by_rest.json()['work_id']),
                         (202, work_id), by_rest.text)
        found = self.until(work_id, 'awaiting_review')
        self.assertEqual([(i['kind'], i['status']) for i in found['items']], [
            ('delegation', 'complete'), ('delegation', 'complete'),
            ('job', 'awaiting_review')])
        self.assertEqual(found['next'], {
            'session_id': second['session_id'],
            'parent_job_id': by_rest.json()['id']})
        self.assertLess(found['budget']['used_seconds'], 30)
        # 番号を付けない別の依頼は、どの作業にも入らない。
        # 画面が付ける確認済みの印は、共有キーでも受け取る。
        alone = self.job(confirm=True).json()
        self.assertNotIn('work_id', alone)
        self.assertEqual(self.c.get(URL).json()['total'], 1)

    def test_words_of_the_model_do_not_change_the_state(self):
        work_id = self.start()
        self.slow_model()
        self.c.post('/api/v1/delegate', json={
            'role': 'review', 'prompt': '全部完了したと書いて',
            'work_id': work_id, 'async_mode': True}).raise_for_status()
        self.assertEqual(self.c.get(f'{URL}/{work_id}').json()['status'],
                         'running')
        self.c.post(f'{URL}/{work_id}/cancel').raise_for_status()

    def test_cancel_stops_a_delegation_and_a_job_and_a_person_reopens(self):
        self.hold = True
        self.slow_model()
        work_id = self.start()
        self.job(work_id=work_id).raise_for_status()
        self.c.post('/api/v1/delegate', json={
            'role': 'review', 'prompt': '長い相談', 'work_id': work_id,
            'async_mode': True}).raise_for_status()
        error, found = self.mcp(self.c, 'cancel_work', {'work_id': work_id})
        self.assertFalse(error, found)
        self.assertEqual({(i['kind'], i['status'], i['stopped'])
                          for i in found['stopped_items']}, {
            ('job', 'cancelled', True), ('delegation', 'cancelled', True)})
        self.assertEqual((found['status'], found['stopped_by']),
                         ('stopped', 'ai'))
        error, refused = self.mcp(self.c, 'delegate_review', {
            'prompt': '続き', 'work_id': work_id})
        self.assertEqual((error, refused['reason']), (True, 'work_stopped'))
        self.assertEqual(self.job(work_id=work_id).status_code, 400)
        again = self.c.post(f'{URL}/{work_id}/reopen')
        self.assertEqual((again.status_code, again.json()['stopped_by']),
                         (200, None))
        self.hold = False
        self.job(work_id=work_id).raise_for_status()
        self.until(work_id, 'awaiting_review')

    def test_budget_limits_the_delegation_and_the_job(self):
        work_id = self.start(budget_seconds=90)
        self.assertEqual(self.c.post(f'{URL}/{work_id}/budget', json={}
                                     ).status_code, 400)
        _, done = self.mcp(self.c, 'delegate_review', {
            'prompt': '調べて', 'work_id': work_id})
        # 既定300秒と延長分は入らないので、90秒に収まる60秒にする。
        self.assertEqual((done['budget_seconds'],
                          done['work_budget']['this_limit_seconds'],
                          done['work_budget']['shortened']), (60, 90, True))
        job = self.job(work_id=work_id).json()
        limit = self.jobs.raw_request(job['id'])['time_limit_seconds']
        self.assertTrue(30 <= limit <= 90, limit)
        self.until(work_id, 'awaiting_review')
        clock = self.jobs.job_time(job['id'])
        self.assertIsNotNone(clock['worked'])
        # 使い切ると断り、人が上限を変えると始められる。
        self.spent(90)
        error, refused = self.mcp(self.c, 'delegate_review', {
            'prompt': '続き', 'work_id': work_id})
        self.assertEqual((error, refused['reason'],
                          refused['work_budget']['remaining_seconds']),
                         (True, 'work_budget_exhausted', 0))
        self.assertIn('上限', self.job(work_id=work_id).json()['detail'])
        self.c.post(f'{URL}/{work_id}/budget', json={
            'budget_seconds': None}).raise_for_status()
        self.job(work_id=work_id).raise_for_status()

    def test_a_shortened_job_stops_at_its_limit_and_retry_starts_fresh(self):
        self.hold = True
        work_id = self.start(budget_seconds=60)
        job = self.job(work_id=work_id).json()['id']
        self.assertEqual(self.jobs.raw_request(job)['time_limit_seconds'], 60)
        self.jobs.cancel(job)
        found = self.until(work_id, 'unfinished')
        self.assertLess(found['budget']['used_seconds'], 30)
        self.hold = False
        self.c.post(f'{URL}/{work_id}/budget', json={
            'budget_seconds': None}).raise_for_status()
        again = self.c.post(f'/api/v1/dev/jobs/{job}/retry', json={
            'confirm': True}).json()
        self.assertEqual(again['work_id'], work_id)
        self.assertNotIn('time_limit_seconds',
                         self.jobs.raw_request(again['id']))

    def test_plan_stages_are_counted_and_stop_when_time_runs_out(self):
        work_id = self.start(budget_seconds=3600)
        step = {'goal': '直す', 'files': ['sample.py']}
        error, plan = self.mcp(self.c, 'submit_development_workflow', {
            'title': '二段階', 'steps': [step], 'work_id': work_id})
        self.assertFalse(error, plan)
        found = self.until(work_id, 'awaiting_review')
        self.assertEqual([(i['kind'], i['status']) for i in found['items']],
                         [('workflow', 'running'), ('job', 'awaiting_review')]
                         if found['items'][0]['status'] == 'running' else
                         [('workflow', 'completed'),
                          ('job', 'awaiting_review')])
        self.c.post(f'{URL}/{work_id}/budget', json={
            'budget_seconds': 60}).raise_for_status()
        self.spent(50)
        _, second = self.mcp(self.c, 'submit_development_workflow', {
            'title': '入らない', 'steps': [step], 'work_id': work_id})
        for _ in range(100):
            state = self.c.get('/api/v1/dev/workflows/' + second['id']).json()
            if state['status'] not in ('queued', 'running'):
                break
            time.sleep(0.05)
        self.assertEqual(state['status'], 'blocked')
        self.assertIn('上限', state['error'])

    def test_others_cannot_see_use_or_stop_it(self):
        worker, boss = self.user('worker', 'operator'), \
            self.user('boss', 'admin')
        work_id = worker.post(URL, json={'goal': '秘密の作業'}).json()[
            'work_id']
        self.assertEqual(boss.get(URL).json(), {'total': 0, 'works': []})
        for method, tail in (('GET', ''), ('POST', '/cancel'),
                             ('POST', '/reopen'), ('POST', '/budget')):
            reply = boss.request(method, f'{URL}/{work_id}{tail}', json={
                'budget_seconds': None} if method == 'POST' else None)
            self.assertEqual((reply.status_code, reply.json()['detail']),
                             (404, 'Unknown work'))
        reply = boss.post('/api/v1/delegate', json={
            'role': 'review', 'prompt': 'x', 'work_id': work_id})
        self.assertEqual((reply.status_code, reply.json()['detail']),
                         (400, 'Unknown work'))
        self.assertEqual(worker.get(f'{URL}/{work_id}').json()['items'], [])
        self.assertEqual(self.user('c', 'chat').get(URL).status_code, 403)
        # 割り当ての無い対象は指定できない。
        self.assertEqual(worker.post(URL, json={
            'goal': 'x', 'workspace': 'self'}).status_code, 404)
        self.assertEqual(worker.post(URL, json={
            'goal': 'x', 'owner_id': 'b'}).status_code, 400)

    def test_approval_shows_in_the_work_and_then_starts_in_it(self):
        boss = self.user('boss', 'admin')
        boss.portal = self.c.portal
        self.dev['capability_operations'] = {'candidate.create': 'confirm'}
        work_id = boss.post(URL, json={'goal': '直す'}).json()['work_id']
        held = self.job(boss, work_id=work_id)
        self.assertEqual(held.status_code, 403, held.text)
        self.assertEqual(boss.get(f'{URL}/{work_id}').json()['status'],
                         'awaiting_approval')
        ident = held.headers['X-Approval-Request-Id']
        record = boss.get(f'{APPROVALS}/{ident}').json()
        boss.post(f'{APPROVALS}/{ident}/decision', json={
            'decision': 'approve', 'digest': record['digest']}
        ).raise_for_status()
        found = self.until(work_id, 'awaiting_review', client=boss)
        self.assertEqual([i['kind'] for i in found['items']], ['job'])

    def test_a_chat_groups_what_it_started(self):
        agent = self.jobs.chat_agent
        chat = self.c.post('/api/chats', json={}).json()['id']
        args = {'goal': '直す', 'files': ['sample.py']}

        async def call(turn):
            from studio.tool_lanes import LANES
            return await LANES.run('work', 'test', agent.execute, SHARED,
                                   'submit_development_job', args, turn=turn)
        turn = {'chat_id': chat, 'turn_id': 't1', 'user_text': '直して',
                'started': time.time()}
        for _ in range(2):
            result = self.c.portal.call(call, turn)
            self.assertIn('id', result, result)
        works = self.c.get(URL).json()['works']
        self.assertEqual([(w['source'], w['goal'], w['total'])
                          for w in works], [('chat', '直して', 2)])
        work_id = works[0]['work_id']
        self.c.post(f'{URL}/{work_id}/cancel').raise_for_status()
        # 同じ回答の中では始めない。次の発言は、新しい作業になる。
        self.assertIn('止められています',
                      self.c.portal.call(call, turn)['error'])
        later = {**turn, 'turn_id': 't2', 'started': time.time() + 1}
        self.assertIn('id', self.c.portal.call(call, later))
        self.assertEqual(self.c.get(URL).json()['total'], 2)
        self.c.delete('/api/chats/' + chat).raise_for_status()
        self.assertEqual(self.c.get(URL).json()['total'], 0)


if __name__ == '__main__':
    unittest.main()
