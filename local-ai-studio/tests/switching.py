# -*- coding: utf-8 -*-
"""許可のスイッチを、管理者のログインで切り替える（機能別認可設計 §79）。

共有キーでは変えられないので、画面と同じ手順を通す。
"""
from fastapi.testclient import TestClient

PATH = '/api/v1/admin/capabilities'


def admin_client(module):
    if module.S.user_store.get_user('switch-admin') is None:
        module.S.user_store.create_user(
            'switch-admin', 'switch-admin-password', 'admin')
    client = TestClient(module.app, client=('127.0.0.1', 50000))
    client.post('/api/auth/login', json={
        'username': 'switch-admin', 'password': 'switch-admin-password'}
        ).raise_for_status()
    return client


def switch(module, key, on=True, until=None):
    client = admin_client(module)
    saved = client.patch(PATH, json={
        'confirm': True,
        'expected_revision': client.get(PATH).json()['revision'],
        'changes': [{'action': 'set', 'scope': 'switch', 'target': key,
                     'operation_id': None, 'on': on, 'until': until}]})
    saved.raise_for_status()
    return saved.json()
