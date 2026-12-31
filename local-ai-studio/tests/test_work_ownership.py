# -*- coding: utf-8 -*-
"""委任・作業セッションの所有者束縛（§76、設計ID B）。

個別ユーザが届く入口は POST /api/v1/delegate の session_id。実アプリに2人
ログインさせて確かめる。
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from studio.capability_principals import (current_owner_scope,
                                          reset_current_principal,
                                          set_current_principal,
                                          use_principal_ids)
from studio.delegate_service import DelegateService
from tests.test_web_sources import AppCopyCase


class WorkOwnershipTest(AppCopyCase):
    def setUp(self):
        # 委任の記録はアプリの1つ上へ置かれるので、試験専用の場所に閉じる。
        root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(root.cleanup)
        with patch.object(tempfile, 'tempdir', root.name):
            super().setUp()
        self.prompts = []

        async def infer(h, model, messages, stream=False, **_extra):
            self.prompts.append(messages[-1]['content'])
            yield {'message': {'content': '回答%d' % len(self.prompts)},
                   'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer

    def user(self, name, role):
        self.m.S.user_store.create_user(name, 'password-%s-1' % name, role)
        client = TestClient(self.m.app)
        client.post('/api/auth/login', json={
            'username': name, 'password': 'password-%s-1' % name}
        ).raise_for_status()
        return client

    def delegate(self, client, prompt, **extra):
        return client.post('/api/v1/delegate', json={
            'role': 'review', 'prompt': prompt, **extra})

    def mcp(self, client, name, args=None):
        r = client.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': args or {}}})
        r.raise_for_status()
        result = r.json()['result']
        return result['isError'], json.loads(result['content'][0]['text'])

    def test_only_the_owner_can_continue_and_read(self):
        first, other = self.user('worker', 'operator'), \
            self.user('manager', 'admin')
        done = self.delegate(first, '秘密の相談').raise_for_status().json()
        sid = done['session_id']

        # 他人は続きを頼めず、前回の回答がモデルへ渡ることもない。
        denied = self.delegate(other, '続き', session_id=sid)
        self.assertEqual(denied.status_code, 400)
        self.assertIn('Unknown delegation session', denied.json()['detail'])
        self.assertEqual(len(self.prompts), 1)
        # 本人は続けられる。
        again = self.delegate(first, '続き', session_id=sid)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertIn('回答1', self.prompts[-1])

    def test_shared_key_keeps_working_and_inherits_the_owner(self):
        owner = self.user('worker', 'operator')
        sid = self.delegate(owner, '相談').raise_for_status().json()[
            'session_id']
        # 共有資格は従来どおり全件に触れ、続きは本人の記録になる。
        error, found = self.mcp(self.c, 'get_delegation_session',
                                {'session_id': sid})
        self.assertFalse(error, found)
        child = self.delegate(self.c, '続き', session_id=sid
                              ).raise_for_status().json()
        self.assertEqual(self.delegate(
            owner, 'さらに続き', session_id=child['session_id']).status_code,
            200)
        # 共有資格が始めた記録と移行前の記録は、個別ユーザには見えない。
        shared = self.delegate(self.c, '共有の相談').raise_for_status().json()
        self.assertEqual(self.delegate(
            owner, '続き', session_id=shared['session_id']).status_code, 400)
        # 管理者のログインは見て使える。本人の持ち物になった記録は見えない（§123）。
        admin = self.user('manager', 'admin')
        listed = [s['session_id'] for s in admin.get(
            '/api/v1/dev/delegations').raise_for_status().json()['sessions']]
        self.assertIn(shared['session_id'], listed)
        self.assertNotIn(sid, listed)
        self.assertNotIn(shared['session_id'], str(owner.get(
            '/api/v1/dev/delegations').json()))

    def test_only_an_admin_login_reaches_ownerless_records(self):
        person = {'user_id': 'u1', 'role': 'admin'}
        for kind, role, seen in (
                ('user', 'admin', True), ('gateway_user', 'admin', True),
                ('user', 'operator', False), ('connected_ai', 'admin', False)):
            with self.subTest(kind=kind, role=role):
                token = set_current_principal(
                    {**person, 'kind': kind, 'role': role})
                try:
                    scope = current_owner_scope()
                    # 承認後の実行は、要求した主体の範囲だけで動く。
                    with use_principal_ids(['user:u1']):
                        self.assertFalse(
                            current_owner_scope().can_access(None))
                finally:
                    reset_current_principal(token)
                self.assertEqual(scope.can_access(None), seen)
                self.assertFalse(scope.can_access('u2'))

class ServiceOwnershipTest(unittest.TestCase):
    """参照・取消・却下はMCPだけにあり、個別ユーザには閉じている。

    個別の資格（M-04）で開いたときにも守られるよう、入口の内側で固定する。
    """

    def setUp(self):
        root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(root.cleanup)

        async def ask(_role, _prompt, **_kwargs):
            return '本人の回答'
        base = Path(root.name) / 'studio'
        base.mkdir()
        self.service = DelegateService(
            {'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}}, base,
            ask=ask, jobs=None)
        with use_principal_ids(['user:a']):
            self.done = asyncio.run(self.service.specialist(
                'review', '相談', fetch_urls=False))

    def test_other_user_sees_nothing(self):
        s = self.service
        sid, wid = self.done['session_id'], self.done['work_session_id']
        calls = (lambda: s.get_delegation_session(sid),
                 lambda: s.get_work_session(wid),
                 lambda: asyncio.run(s.continue_work_session(wid, '続き')),
                 lambda: asyncio.run(s.cancel_delegation_session(sid)),
                 lambda: s.record_delegation_outcome(sid, 'adopted'),
                 lambda: s.reject_delegation_session(sid, 'x', 'y'))
        with use_principal_ids(['user:b']):
            for i, call in enumerate(calls):
                with self.subTest(i), self.assertRaisesRegex(
                        ValueError, 'Unknown'):
                    call()
            listed = s.list_delegation_sessions()
            self.assertEqual((listed['sessions'], listed['total']), ([], 0))
            self.assertEqual(s.list_work_sessions(),
                             {'work_sessions': [], 'total': 0})
        for who in (['user:a'], ['service:mcp_key'], []):
            with use_principal_ids(who):
                self.assertEqual(s.get_delegation_session(sid)['answer'],
                                 '本人の回答')
                self.assertEqual(s.list_work_sessions()['total'], 1)


if __name__ == '__main__':
    unittest.main()
