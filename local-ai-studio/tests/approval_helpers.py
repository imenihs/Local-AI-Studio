# -*- coding: utf-8 -*-
"""承認窓口（§72）を使うテストの共通部品。"""
import asyncio
import sqlite3
import tempfile
from pathlib import Path

from studio.approvals import ApprovalService


def make_service(config, audit=None, grants=None, path=None):
    """一時DBの承認窓口を作る。path を渡すと再起動を再現できる。"""
    if path is None:
        path = Path(tempfile.mkdtemp(prefix='localai-approvals-')) / 'a.db'

    def db():
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('CREATE TABLE IF NOT EXISTS chats('
                     'id TEXT PRIMARY KEY, owner_id TEXT)')
        for chat in ('chat-1', 'chat-2', 'c1'):
            conn.execute('INSERT OR IGNORE INTO chats VALUES (?,?)',
                         (chat, None))
        conn.commit()
        return conn
    service = ApprovalService(db, config, audit=audit, grants=grants)
    service.test_path = path
    return service


def attach(tools, **kwargs):
    """チャットエージェントへ一時DBの承認窓口を接続する。"""
    tools.approvals = make_service(tools.config, audit=tools.audit, **kwargs)
    return tools


def session(scope):
    """そのユーザーがログインしているときの principal。"""
    return {'kind': 'user', 'user_id': scope.owner_id,
            'username': scope.username, 'role': scope.role}


def approve(service, request_id, principal, decision='approve'):
    """画面のボタンと同じ手順で決定し、実行が終わった状態を返す。"""
    digest = service._row(request_id)['digest']
    record = service.decide(request_id, decision, digest, principal)
    if record['status'] == 'approved':
        asyncio.run(service.execute(request_id))
    return service.public(service._row(request_id), principal)


def run_approved(tools, scope, name, args, turn):
    """依頼 → 承認ボタン → 実行までを通し、操作の結果を返す。"""
    shown = tools.execute(scope, name, args, turn=turn)
    if shown.get('status') != 'confirmation_required':
        raise AssertionError('承認要求にならなかった: %r' % (shown,))
    return approve(tools.approvals, shown['approval_request_id'],
                   session(scope))['result']
