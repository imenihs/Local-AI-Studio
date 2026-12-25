# -*- coding: utf-8 -*-
"""委任の状態を見て取り消すAPI（AD-02）を、実際のアプリの入口で確かめる。"""
import asyncio
import json
import time
import unittest

from tests import test_work_ownership as work
from tests.test_approvals_api import URL as APPROVALS

URL = '/api/v1/dev/delegations'


class DelegateApiTest(work.WorkOwnershipTest):
    # 準備だけを使い、継承した検査は走らせない。
    test_only_the_owner_can_continue_and_read = None
    test_shared_key_keeps_working_and_inherits_the_owner = None
    test_other_user_sees_nothing = None

    def setUp(self):
        super().setUp()
        self.dev = self.m.CONFIG.setdefault('development', {})
        self.boss = self.user('boss', 'admin')

    def running(self, client):
        """途中まで回答して止まる委任を始め、途中の回答が残るまで待つ。"""
        # 背景で続く生成には、要求をまたいで動くループが要る。準備で起動した
        # アプリのループを使う（同じアプリを二重に起動しない）。
        client.portal = self.c.portal

        async def infer(h, model, messages, stream=False, **_extra):
            yield {'message': {'content': '途中までの回答'}, 'done': False}
            await asyncio.sleep(60)
        self.m.infer = infer
        started = self.delegate(client, '長い相談', async_mode=True,
                                budget_seconds=60)
        self.assertEqual(started.status_code, 200, started.text)
        sid = started.json()['session_id']
        for _ in range(60):
            found = client.get(f'{URL}/{sid}').json()
            if found.get('partial_answer'):
                return sid
            time.sleep(0.2)
        self.fail(found)

    def test_owner_reads_the_list_and_the_answer(self):
        sid = self.delegate(self.boss, '相談の内容', purpose='調べもの',
                            acceptance='根拠を書く').json()['session_id']
        plain = self.delegate(self.boss, '目的を書かない相談').json()[
            'session_id']
        found = self.boss.get(URL).json()
        self.assertEqual([(r['session_id'], r['title']) for r in
                          found['sessions']],
                         [(plain, '目的を書かない相談'), (sid, '調べもの')])
        self.assertEqual(found['total'], 2)
        self.assertEqual(len(self.boss.get(URL + '?limit=1').json()[
            'sessions']), 1)
        self.assertEqual(self.boss.get(URL + '?limit=0').status_code, 400)
        detail = self.boss.get(f'{URL}/{sid}').json()
        self.assertEqual((detail['status'], detail['answer'], detail['goal'],
                          detail['acceptance']),
                         ('complete', '回答1', '調べもの', '根拠を書く'))
        self.assertEqual((detail['files'], detail['unconfirmed']), ([], []))

    def test_only_the_owner_and_shared_key_see_it(self):
        sid = self.delegate(self.user('worker', 'operator'), '秘密').json()[
            'session_id']
        # 管理者のログインにも、存在することを知らせない（§76）。
        self.assertEqual(self.boss.get(URL).json(),
                         {'total': 0, 'sessions': []})
        for method, path in (('GET', f'{URL}/{sid}'),
                             ('POST', f'{URL}/{sid}/cancel')):
            reply = self.boss.request(method, path)
            self.assertEqual(reply.status_code, 404, reply.text)
        self.assertEqual(self.user('c', 'chat').get(URL).status_code, 403)
        self.assertEqual(self.c.get(f'{URL}/{sid}').json()['answer'], '回答1')

    def test_cancel_stops_the_work_and_keeps_the_partial_answer(self):
        sid = self.running(self.boss)
        row = self.boss.get(URL).json()['sessions'][0]
        self.assertEqual((row['status'], row['cancel_requested']),
                         ('running', False))
        reply = self.boss.post(f'{URL}/{sid}/cancel')
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertTrue(reply.json()['cancelled'], reply.text)
        found = self.boss.get(f'{URL}/{sid}').json()
        self.assertEqual((found['status'], found['failure_code'],
                          found['partial_answer']),
                         ('cancelled', 'cancelled_by_caller',
                          '途中までの回答'))
        # 押し直しても、終わった記録は変わらない。
        again = self.boss.post(f'{URL}/{sid}/cancel').json()
        self.assertEqual((again['cancelled'], again['status']),
                         (False, 'cancelled'))

    def test_confirm_setting_waits_for_approval_then_cancels_once(self):
        sid = self.running(self.boss)
        self.dev['capability_operations'] = {'task.cancel': 'confirm'}
        held = self.boss.post(f'{URL}/{sid}/cancel')
        self.assertEqual((held.status_code, held.headers['X-Error-Code']),
                         (403, 'APPROVAL_REQUIRED'), held.text)
        self.assertEqual(self.boss.get(f'{URL}/{sid}').json()['status'],
                         'running')
        ident = held.headers['X-Approval-Request-Id']
        record = self.boss.get(f'{APPROVALS}/{ident}').json()
        self.boss.post(f'{APPROVALS}/{ident}/decision', json={
            'decision': 'approve', 'digest': record['digest']}
        ).raise_for_status()
        for _ in range(60):
            if self.boss.get(f'{URL}/{sid}').json()['status'] != 'running':
                break
            time.sleep(0.2)
        self.assertEqual(self.boss.get(f'{URL}/{sid}').json()['status'],
                         'cancelled')

    def ended(self, client, sid):
        for _ in range(100):
            found = client.get(f'{URL}/{sid}').json()
            if found['status'] != 'running':
                return found
            time.sleep(0.1)
        self.fail(found)

    def test_owner_asks_for_more_without_waiting_for_the_answer(self):
        # 続きは元のループの上で動き、画面を離れても進む（§102）。
        self.boss.portal = self.c.portal
        sid = self.delegate(self.boss, '相談', purpose='調べもの').json()[
            'session_id']
        reply = self.boss.post(f'{URL}/{sid}/continue',
                               json={'prompt': '残りも調べて'})
        self.assertEqual(reply.status_code, 200, reply.text)
        new = reply.json()['session_id']
        self.assertNotEqual(new, sid)
        found = self.ended(self.boss, new)
        self.assertEqual((found['status'], found['goal']),
                         ('complete', '調べもの'))
        # 元の記録は変えない。
        self.assertEqual(self.boss.get(f'{URL}/{sid}').json()['answer'],
                         '回答1')
        self.assertEqual(self.boss.post(f'{URL}/{sid}/continue', json={
            'prompt': ' '}).status_code, 400)

    def test_outcome_is_recorded_and_does_not_change_the_state(self):
        sid = self.delegate(self.boss, '相談').json()['session_id']
        reply = self.boss.post(f'{URL}/{sid}/outcome', json={
            'outcome': 'partial', 'reason': '根拠が無い'})
        self.assertEqual(reply.status_code, 200, reply.text)
        found = self.boss.get(f'{URL}/{sid}').json()
        self.assertEqual((found['status'], found['outcomes'][0]['outcome'],
                          found['outcomes'][0]['reason']),
                         ('complete', 'partial', '根拠が無い'))
        self.assertEqual(self.boss.post(f'{URL}/{sid}/outcome', json={
            'outcome': 'great'}).status_code, 400)

    def test_running_and_other_peoples_work_are_refused(self):
        sid = self.running(self.boss)
        other = self.user('worker', 'operator')
        for action, body in (('continue', {'prompt': '続き'}),
                             ('outcome', {'outcome': 'adopted'})):
            path = f'{URL}/{sid}/{action}'
            self.assertEqual(self.boss.post(path, json=body).status_code, 409)
            self.assertEqual(other.post(path, json=body).status_code, 404)
        self.boss.post(f'{URL}/{sid}/cancel').raise_for_status()

    def test_switched_off_operations_are_refused(self):
        sid = self.delegate(self.boss, '相談').json()['session_id']
        self.dev['capability_operations'] = {'task.read': False}
        for path in (URL, f'{URL}/{sid}'):
            self.assertEqual(self.boss.get(path).status_code, 403)
        self.dev['capability_operations'] = {'task.cancel': False}
        self.assertEqual(self.boss.post(f'{URL}/{sid}/cancel').status_code,
                         403)
        self.assertEqual(self.boss.get(URL).status_code, 200)

    def test_same_result_as_the_mcp_entry(self):
        sid = self.delegate(self.c, '共有の相談').json()['session_id']
        error, found = self.mcp(self.c, 'get_delegation_session',
                                {'session_id': sid})
        self.assertFalse(error, json.dumps(found))
        shown = self.c.get(f'{URL}/{sid}').json()
        for key in ('status', 'answer', 'role', 'model', 'work_session_id'):
            self.assertEqual(shown[key], found[key], key)


if __name__ == '__main__':
    unittest.main()
