# -*- coding: utf-8 -*-
"""データ所有者分離（studio/ownership.py）のテスト。

確認範囲:
- 既存DB移行（owner_id 列追加・既存ユーザへの不変 user_id 付与、冪等）
- 作成時の所有者記録、一覧分離、直接IDアクセス（他人のIDは404）
- 更新/削除、プロジェクト割当、参照リンク、添付、要約
- 文脈構築・検索へ他人のプロジェクト/チャット/添付が混入しないこと
- 生成ランと永続タスクの購読/キャンセル束縛
- admin／共有資格（APIキー・中継キー）の扱い、所有者なし既存データ
- 直接セッションと中継署名付きユーザ申告の両方
- 同名ユーザ再作成で旧データへアクセスできないこと
- 引き継ぎ（assign-owner / assign-unowned）の明示操作
"""
import asyncio
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path

from fastapi.testclient import TestClient

from studio import ownership, user_auth
from studio.chat_runs import ChatRuns
from studio.ownership import Scope, scope_from_principal
from studio.storage import initialize_chat_db
from studio.user_auth import UserStore


class ScopeUnitTest(unittest.TestCase):
    def test_scope_matrix(self):
        alice = Scope('user', owner_id='u1', username='alice', role='chat')
        admin = scope_from_principal({'kind':'user','user_id':'u9',
                                      'username':'root','role':'admin'})
        self.assertTrue(alice.can_access('u1'))
        self.assertFalse(alice.can_access('u2'))
        self.assertFalse(alice.can_access(None))
        self.assertTrue(admin.can_access('u9'))
        self.assertFalse(admin.can_access('u2'))
        self.assertFalse(admin.can_access(None))
        self.assertFalse(admin.unrestricted)
        self.assertFalse(Scope('admin', owner_id='u9').unrestricted)
        self.assertEqual(admin.new_owner_id, 'u9')
        self.assertIsNone(ownership.SHARED.new_owner_id)
        self.assertTrue(ownership.SHARED.can_access(None))
        self.assertFalse(ownership.DENIED.can_access('u1'))
        # username だけの principal（user_id 無し）は安全側に倒す。
        self.assertEqual(
            scope_from_principal(
                {'kind': 'user', 'username': 'alice', 'role': 'chat'}).kind,
            'denied')
        self.assertEqual(
            scope_from_principal({'kind': 'gateway_key', 'role': 'admin'}).kind,
            'shared')
        clause, args = alice.sql_filter('owner_id')
        self.assertEqual((clause, args), ('owner_id=?', ('u1',)))


class ChatRunBindingTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_subscribe_and_cancel_binding(self):
        runs = ChatRuns()
        release = asyncio.Event()

        async def lines():
            yield '{"type":"token","text":"hi"}\n'
            await release.wait()
            yield '{"type":"done"}\n'

        run = runs.start('chat1', 'q', lines(),
                         owner_id='alice-id', starter_id='alice-id')
        alice = Scope('user', owner_id='alice-id', role='chat')
        bob = Scope('user', owner_id='bob-id', role='chat')
        self.assertTrue(alice.can_access_run(run))
        self.assertFalse(bob.can_access_run(run))
        self.assertTrue(ownership.SHARED.can_access_run(run))
        # admin が他人のチャットで開始したランは所有者も購読できる。
        run2 = runs.start('chat1', 'q', lines(),
                          owner_id='alice-id', starter_id='root-id')
        self.assertTrue(alice.can_access_run(run2))
        self.assertFalse(bob.can_access_run(run2))
        release.set()
        await run.task
        await run2.task


class OwnershipHttpTest(unittest.TestCase):
    """app.py コピー上で実HTTP（直接セッション＋中継申告）を確認する。"""

    def setUp(self):
        # このVMの NO_PROXY（IPv6表記）で httpx のクライアント生成が
        # 落ちる環境要因を避ける。製品コードの検証対象ではない。
        self._proxy_env = {k: os.environ.pop(k) for k in list(os.environ)
                           if k.lower() in ('http_proxy', 'https_proxy',
                                            'all_proxy', 'no_proxy')}
        self.addCleanup(os.environ.update, self._proxy_env)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        src = Path(__file__).parents[1]
        for name in ('app.py', 'config.json'):
            shutil.copy(src / name, self.base / name)
        # 移行前の既存DB: owner_id 列も user_id 列も無い状態で用意する。
        with closing(sqlite3.connect(self.base / 'chats.sqlite3')) as c:
            c.executescript(
                'CREATE TABLE chats(id TEXT PRIMARY KEY, title TEXT,'
                ' updated TEXT DEFAULT CURRENT_TIMESTAMP, project_id TEXT);'
                'CREATE TABLE messages(id INTEGER PRIMARY KEY, chat_id TEXT,'
                ' role TEXT, content TEXT);'
                'CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL,'
                " rules TEXT NOT NULL DEFAULT '');"
                'CREATE TABLE links(target TEXT, source TEXT,'
                ' PRIMARY KEY(target, source));'
                'CREATE TABLE auth_users(username TEXT PRIMARY KEY,'
                ' password_hash TEXT NOT NULL, role TEXT NOT NULL,'
                ' disabled INTEGER NOT NULL DEFAULT 0,'
                ' created REAL NOT NULL, updated REAL NOT NULL);')
            c.execute("INSERT INTO chats(id,title,project_id)"
                      " VALUES ('old-chat','旧チャット','old-project')")
            c.execute("INSERT INTO messages(chat_id,role,content)"
                      " VALUES ('old-chat','user','旧データ')")
            c.execute("INSERT INTO projects VALUES"
                      " ('old-project','旧プロジェクト','OLD_RULE')")
            for username, role in (('alice', 'chat'), ('root', 'admin')):
                c.execute('INSERT INTO auth_users VALUES (?,?,?,0,0,0)',
                          (username,
                           user_auth.hash_password(username + '-password'),
                           role))
            c.commit()
        spec = importlib.util.spec_from_file_location(
            'ownership_app_' + str(time.time_ns()), self.base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        spec.loader.exec_module(self.m)
        self.addCleanup(self.tmp.cleanup)
        self.seen = []

        async def fake_infer(h, model, messages, stream=False, **extra):
            self.seen.append((model, json.loads(json.dumps(messages))))
            content = ('{"mode":"normal"}' if 'format' in extra
                       else 'test answer')
            yield {'message': {'content': content}, 'done': True,
                   'eval_count': 2, 'eval_duration': 1000000000}

        self.m.infer = fake_infer
        self.shared = self.client()
        self.shared.headers.update(
            {'Authorization': 'Bearer ' + self.m.API_KEY})
        for username, role in (('bob', 'chat'), ('ops', 'operator')):
            r = self.shared.post('/api/auth/users', json={
                'username': username, 'password': username + '-password',
                'role': role, 'confirm': True})
            self.assertEqual(r.status_code, 201, r.text)
        self.alice = self.login('alice')
        self.bob = self.login('bob')
        self.ops = self.login('ops')
        self.root = self.login('root')

    def client(self):
        c = TestClient(self.m.app, client=('127.0.0.1', 12345))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def login(self, username):
        c = self.client()
        r = c.post('/api/auth/login', json={
            'username': username, 'password': username + '-password'})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def db(self):
        conn = sqlite3.connect(self.base / 'chats.sqlite3', timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def make_chat(self, client, project_id=None):
        r = client.post('/api/chats', json={'project_id': project_id})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['id']

    def make_project(self, client, name='P', rules=''):
        r = client.post('/api/projects', json={'name': name, 'rules': rules})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['id']

    def chat_ids(self, client):
        return {x['id'] for x in client.get('/api/chats').json()}

    def test_migration_and_unowned_legacy_data(self):
        # 移行: 既存ユーザに user_id が付き、既存データは所有者なしのまま。
        with closing(self.db()) as c:
            alice_id = c.execute(
                "SELECT user_id FROM auth_users WHERE username='alice'"
            ).fetchone()[0]
            self.assertTrue(alice_id)
            self.assertIsNone(c.execute(
                "SELECT owner_id FROM chats WHERE id='old-chat'"
            ).fetchone()[0])
        # 冪等: もう一度移行しても ID は変わらない。
        initialize_chat_db(self.db)
        UserStore(self.db)
        with closing(self.db()) as c:
            self.assertEqual(c.execute(
                "SELECT user_id FROM auth_users WHERE username='alice'"
            ).fetchone()[0], alice_id)
        self.assertEqual(self.alice.get('/api/auth/me').json()['user_id'],
                         alice_id)
        # 所有者なし既存データは管理者を含む個別ユーザには見せない。
        self.assertNotIn('old-chat', self.chat_ids(self.alice))
        self.assertNotIn('old-chat', self.chat_ids(self.ops))
        self.assertNotIn('old-chat', self.chat_ids(self.root))
        self.assertIn('old-chat', self.chat_ids(self.shared))
        self.assertEqual(self.alice.get('/api/chats/old-chat').status_code,
                         404)
        self.assertEqual(self.root.get('/api/chats/old-chat').status_code,
                         404)
        self.assertEqual(self.shared.get('/api/chats/old-chat').status_code,
                         200)
        old = next(x for x in self.shared.get('/api/chats').json()
                   if x['id'] == 'old-chat')
        self.assertIsNone(old['owner_id'])
        self.assertIsNone(old['owner_username'])
        self.assertFalse(old['owner_is_self'])
        self.assertNotIn('old-project',
                         {x['id'] for x in self.alice.get('/api/projects')
                          .json()})

    def test_list_direct_access_update_delete(self):
        alice_chat = self.make_chat(self.alice)
        bob_chat = self.make_chat(self.bob)
        # 作成時の所有者記録
        with closing(self.db()) as c:
            owner = c.execute('SELECT owner_id FROM chats WHERE id=?',
                              (alice_chat,)).fetchone()[0]
        self.assertEqual(owner,
                         self.alice.get('/api/auth/me').json()['user_id'])
        self.assertIn(alice_chat, self.chat_ids(self.alice))
        self.assertNotIn(bob_chat, self.chat_ids(self.alice))
        self.assertNotIn(alice_chat, self.chat_ids(self.bob))
        # 直接IDアクセスは存在しない場合と同じ404（存在を漏らさない）
        for path in (f'/api/chats/{alice_chat}',
                     f'/api/chats/{alice_chat}/messages',
                     f'/api/chats/{alice_chat}/attachments',
                     f'/api/chats/{alice_chat}/links',
                     f'/api/chats/{alice_chat}/summary',
                     f'/api/chats/{alice_chat}/run',
                     f'/api/chats/{alice_chat}/continue-rule'):
            self.assertEqual(self.bob.get(path).status_code, 404, path)
        self.assertEqual(self.bob.get('/api/chats/no-such').status_code, 404)
        # 更新・削除・生成・要約編集も他人のものは404
        self.assertEqual(self.bob.patch(
            f'/api/chats/{alice_chat}',
            json={'title': '乗っ取り', 'project_id': None}).status_code, 404)
        self.assertEqual(self.bob.delete(
            f'/api/chats/{alice_chat}').status_code, 404)
        self.assertEqual(self.bob.post('/api/chat', json={
            'chat_id': alice_chat, 'text': 'hi', 'mode': 'normal'}
        ).status_code, 404)
        self.assertEqual(self.bob.put(
            f'/api/chats/{alice_chat}/summary',
            json={'rules': 'x'}).status_code, 404)
        self.assertEqual(self.bob.post(
            f'/api/chats/{alice_chat}/summary').status_code, 404)
        # 本人は通常どおり使える
        r = self.alice.post('/api/chat', json={
            'chat_id': alice_chat, 'text': 'hello', 'mode': 'normal'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn('"type": "done"', r.text)
        history = self.alice.get(f'/api/chats/{alice_chat}').json()
        self.assertEqual([x['content'] for x in history],
                         ['hello', 'test answer'])
        self.assertEqual(self.alice.patch(
            f'/api/chats/{alice_chat}',
            json={'title': '自分の題', 'project_id': None}).status_code, 200)
        self.assertEqual(self.alice.put(
            f'/api/chats/{alice_chat}/summary',
            json={'rules': '自分の要約'}).status_code, 200)
        self.assertEqual(self.alice.get(
            f'/api/chats/{alice_chat}/summary').json()['content'],
            '自分の要約')
        self.assertEqual(self.bob.delete(
            f'/api/chats/{bob_chat}').status_code, 200)
        self.assertEqual(self.alice.delete(
            f'/api/chats/{alice_chat}').status_code, 200)
        self.assertEqual(self.alice.get(
            f'/api/chats/{alice_chat}').status_code, 404)

    def test_project_assignment_links_and_attachments(self):
        alice_project = self.make_project(self.alice, 'AP', 'ALICE_RULE')
        bob_project = self.make_project(self.bob, 'BP', 'BOB_RULE')
        a1 = self.make_chat(self.alice, alice_project)
        a2 = self.make_chat(self.alice, alice_project)
        b1 = self.make_chat(self.bob, bob_project)
        # プロジェクト一覧・編集・削除の分離
        self.assertNotIn(bob_project,
                         {x['id'] for x in self.alice.get('/api/projects')
                          .json()})
        self.assertEqual(self.bob.put(
            f'/api/projects/{alice_project}',
            json={'name': 'x', 'rules': ''}).status_code, 404)
        self.assertEqual(self.bob.delete(
            f'/api/projects/{alice_project}').status_code, 404)
        # 他人のプロジェクトへのチャット割当は404
        self.assertEqual(self.alice.post(
            '/api/chats', json={'project_id': bob_project}).status_code, 404)
        self.assertEqual(self.alice.patch(
            f'/api/chats/{a1}',
            json={'title': 't', 'project_id': bob_project}).status_code, 404)
        # 参照リンク: 自分の同一プロジェクト内は可、他人のチャットは404
        self.assertEqual(self.alice.put(
            f'/api/chats/{a1}/links',
            json={'source_ids': [a2]}).status_code, 200)
        self.assertEqual(self.alice.get(
            f'/api/chats/{a1}/links').json(), [a2])
        self.assertEqual(self.alice.put(
            f'/api/chats/{a1}/links',
            json={'source_ids': [b1]}).status_code, 404)
        self.assertEqual(self.bob.put(
            f'/api/chats/{a1}/links',
            json={'source_ids': []}).status_code, 404)
        # 添付: プロジェクト共有は同一所有者の兄弟チャットからだけ見える
        r = self.alice.post(
            f'/api/chats/{a1}/attachments',
            files={'file': ('note.txt', b'alice attachment body',
                            'text/plain')},
            data={'scope': 'project'})
        self.assertEqual(r.status_code, 200, r.text)
        aid = r.json()['id']
        self.assertEqual(
            [x['id'] for x in
             self.alice.get(f'/api/chats/{a2}/attachments').json()], [aid])
        self.assertEqual(self.alice.get(
            f'/api/chats/{a2}/attachments/{aid}/download').status_code, 200)
        # 他人は所有チャット経由でも、自分のチャット経由でも触れない
        self.assertEqual(self.bob.get(
            f'/api/chats/{a1}/attachments/{aid}/download').status_code, 404)
        self.assertEqual(self.bob.get(
            f'/api/chats/{b1}/attachments/{aid}/download').status_code, 404)
        self.assertEqual(self.bob.post(
            f'/api/chats/{a1}/attachments/{aid}/page-image',
            json={'page': 1}).status_code, 404)
        self.assertEqual(self.bob.post(
            f'/api/chats/{b1}/attachments/{aid}/page-image',
            json={'page': 1}).status_code, 404)
        self.assertEqual(self.bob.delete(
            f'/api/chats/{a1}/attachments/{aid}').status_code, 404)
        self.assertEqual(self.bob.post(
            f'/api/chats/{a1}/attachments',
            files={'file': ('x.txt', b'x', 'text/plain')},
            data={'scope': 'chat'}).status_code, 404)
        # 生成時の添付指定でも他人の添付は参照範囲外
        self.assertEqual(self.bob.post('/api/chat', json={
            'chat_id': b1, 'text': 'hi', 'mode': 'normal',
            'attachment_ids': [aid]}).status_code, 400)

    def test_context_does_not_mix_other_owner(self):
        # 不整合データ（他人のチャットが自分のプロジェクトに入り、リンクと
        # プロジェクト共有添付と要約が残っている状態）でも文脈へ混ぜない。
        alice_project = self.make_project(self.alice, 'AP', 'ALICE_RULE')
        a1 = self.make_chat(self.alice, alice_project)
        a2 = self.make_chat(self.alice, alice_project)
        b1 = self.make_chat(self.bob)
        with closing(self.db()) as c:
            c.execute('UPDATE chats SET project_id=? WHERE id=?',
                      (alice_project, b1))
            c.execute('INSERT INTO links VALUES (?,?)', (a1, b1))
            c.execute('INSERT INTO links VALUES (?,?)', (a1, a2))
            c.execute(
                'INSERT INTO messages(chat_id,role,content) VALUES (?,?,?)',
                (b1, 'user', 'secretword BOBSECRET'))
            c.execute(
                'INSERT INTO summaries VALUES (?,?,?,?)',
                (b1, 'secretword BOBSUMMARY', 0, 0))
            c.execute(
                'INSERT INTO summaries VALUES (?,?,?,?)',
                (a2, 'ALICESUMMARY', 0, 0))
            c.execute(
                'INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?)',
                ('bob-attach', b1, 'bob.txt', 'text', 'project', b'x',
                 'secretword BOBATTACH', 0))
            c.commit()
        # 一覧・リンク取得でも他人の分は出ない
        self.assertEqual(self.alice.get(f'/api/chats/{a1}/links').json(),
                         [a2])
        self.assertEqual(
            self.alice.get(f'/api/chats/{a1}/attachments').json(), [])
        r = self.alice.post('/api/chat', json={
            'chat_id': a1, 'text': 'secretword question', 'mode': 'normal'})
        self.assertEqual(r.status_code, 200, r.text)
        system = self.seen[-1][1][0]['content']
        self.assertIn('ALICE_RULE', system)
        self.assertIn('ALICESUMMARY', system)
        for secret in ('BOBSECRET', 'BOBSUMMARY', 'BOBATTACH'):
            self.assertNotIn(secret, system)

    def test_runs_tasks_openai_and_ide(self):
        alice_chat = self.make_chat(self.alice)
        # 生成ラン: 本人は再生でき、他人は購読もキャンセルも404
        r = self.alice.post('/api/chat', json={
            'chat_id': alice_chat, 'text': 'hello', 'mode': 'normal'})
        run_id = json.loads(r.text.splitlines()[0])['id']
        self.assertEqual(self.alice.get(
            f'/api/chat/runs/{run_id}/events').status_code, 200)
        self.assertEqual(self.bob.get(
            f'/api/chat/runs/{run_id}/events').status_code, 404)
        self.assertEqual(self.bob.delete(
            f'/api/chat/runs/{run_id}').status_code, 404)
        self.assertEqual(self.bob.get(
            f'/api/chats/{alice_chat}/run').status_code, 404)
        # OpenAI互換: 他人の chat_id は404、自分の persist は保存される
        payload = {'model': 'normal',
                   'messages': [{'role': 'user', 'content': 'api hi'}],
                   'chat_id': alice_chat, 'persist': True}
        self.assertEqual(self.bob.post(
            '/v1/chat/completions', json=payload).status_code, 404)
        r = self.alice.post('/v1/chat/completions', json=payload)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(
            r.json()['choices'][0]['message']['content'], 'test answer')
        # 永続タスク: 投入者だけが状態・一覧・キャンセルに触れる
        r = self.alice.post('/api/v1/tasks', json=payload)
        self.assertEqual(r.status_code, 202, r.text)
        task_id = r.json()['id']
        self.assertEqual(self.bob.get(
            f'/api/v1/tasks/{task_id}').status_code, 404)
        self.assertEqual(self.bob.delete(
            f'/api/v1/tasks/{task_id}').status_code, 404)
        self.assertNotIn(task_id, {x['id'] for x in
                                   self.bob.get('/api/v1/queue')
                                   .json()['tasks']})
        for _ in range(100):
            task = self.alice.get(f'/api/v1/tasks/{task_id}').json()
            if task['status'] not in ('queued', 'running'):
                break
            time.sleep(0.02)
        self.assertEqual(task['status'], 'completed')
        self.assertEqual(task['result'], 'test answer')
        self.assertEqual(self.bob.post(
            '/api/v1/tasks', json=payload).status_code, 404)
        # IDE: 第1段階fail closed（fc0ce7c）後は個別ユーザは自分の
        # チャットでもIDE経路へ到達できない（403）。共有資格（IDE接続
        # キー経由を含む）は従来どおり任意のチャットを使える。
        ops_chat = self.make_chat(self.ops)
        r = self.ops.get(f'/ide/{ops_chat}/v1/models')
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn('EXECUTION_NOT_AVAILABLE', r.text)
        self.assertEqual(self.ops.get(
            f'/ide/{alice_chat}/v1/models').status_code, 403)
        self.assertEqual(self.ops.get(
            f'/api/chats/{alice_chat}/ide').status_code, 403)
        self.assertEqual(self.ops.put(
            f'/api/chats/{ops_chat}/ide',
            json={'record': True}).status_code, 403)
        ide_body = {'model': 'qwen', 'messages': [
            {'role': 'system',
             'content': f'LocalAI-Chat: {alice_chat}'},
            {'role': 'user', 'content': 'hi'}]}
        self.assertEqual(self.ops.post(
            '/ide/auto/v1/chat/completions', json=ide_body).status_code, 403)
        r = self.shared.post('/ide/auto/v1/chat/completions', json=ide_body)
        self.assertEqual(r.status_code, 200, r.text)

    def test_admin_shared_and_gateway_relay(self):
        alice_chat = self.make_chat(self.alice)
        root_chat = self.make_chat(self.root)
        shared_chat = self.make_chat(self.shared)
        # admin 作成分は admin 所有、共有資格作成分は所有者なし
        rows = {x['id']: x for x in self.root.get('/api/chats').json()}
        self.assertEqual(rows[root_chat]['owner_username'], 'root')
        self.assertTrue(rows[root_chat]['owner_is_self'])
        self.assertNotIn(shared_chat, rows)
        self.assertNotIn(alice_chat, rows)
        shared_rows = {x['id']: x for x in self.shared.get('/api/chats').json()}
        self.assertIsNone(shared_rows[shared_chat]['owner_id'])
        self.assertEqual(shared_rows[alice_chat]['owner_username'], 'alice')
        self.assertTrue({alice_chat, root_chat, shared_chat}
                        <= self.chat_ids(self.shared))
        self.assertNotIn(shared_chat, self.chat_ids(self.alice))
        self.assertEqual(self.alice.get(
            f'/api/chats/{shared_chat}').status_code, 404)
        self.assertEqual(self.root.get(
            f'/api/chats/{alice_chat}').status_code, 404)
        # 中継署名付きユーザ申告でも同じ分離が効く
        def relayed(username=None):
            stamp = str(int(time.time()))
            headers = {'Authorization': 'Bearer ' + self.m.API_KEY,
                       user_auth.GATEWAY_TS_HEADER: stamp,
                       user_auth.GATEWAY_SIG_HEADER:
                           user_auth.sign_gateway_header(self.m.API_KEY,
                                                         stamp)}
            if username:
                headers.update({
                    user_auth.USER_HEADER: username,
                    user_auth.USER_TS_HEADER: stamp,
                    user_auth.USER_SIG_HEADER: user_auth.sign_user_header(
                        self.m.API_KEY, username, stamp)})
            c = self.client()
            c.headers.update(headers)
            return c

        relay_alice = relayed('alice')
        self.assertIn(alice_chat, self.chat_ids(relay_alice))
        self.assertNotIn(root_chat, self.chat_ids(relay_alice))
        self.assertEqual(relay_alice.get(
            f'/api/chats/{root_chat}').status_code, 404)
        relay_root = relayed('root')
        self.assertIn(root_chat, self.chat_ids(relay_root))
        self.assertNotIn(alice_chat, self.chat_ids(relay_root))
        self.assertNotIn(shared_chat, self.chat_ids(relay_root))
        self.assertEqual(relay_root.get(
            f'/api/chats/{alice_chat}').status_code, 404)
        # ユーザログインでない中継キーセッションは共有資格として全件
        relay_key = relayed()
        self.assertIn(alice_chat, self.chat_ids(relay_key))

    def test_background_run_owner_maintained_on_transfer(self):
        # 背景生成中に引き継がれたら、完了時に他人のチャットへ保存しない。
        # 生成中ランは他人が購読・キャンセルできないことも合わせて確認。
        alice_chat = self.make_chat(self.alice)
        started = threading.Event()
        release = threading.Event()

        async def blocking_infer(h, model, messages, stream=False, **extra):
            started.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            yield {'message': {'content': 'late answer'}, 'done': True,
                   'eval_count': 2, 'eval_duration': 1000000000}

        self.m.infer = blocking_infer
        alice2 = self.login('alice')
        result = {}

        def post_chat():
            result['response'] = alice2.post('/api/chat', json={
                'chat_id': alice_chat, 'text': 'hello', 'mode': 'normal'})

        thread = threading.Thread(target=post_chat)
        thread.start()
        try:
            self.assertTrue(started.wait(10))
            run = self.alice.get(f'/api/chats/{alice_chat}/run').json()['run']
            self.assertIsNotNone(run)
            self.assertEqual(self.bob.get(
                f"/api/chat/runs/{run['id']}/events").status_code, 404)
            self.assertEqual(self.bob.delete(
                f"/api/chat/runs/{run['id']}").status_code, 404)
            ownership.assign_owner(self.db, 'bob', chat_ids=[alice_chat])
        finally:
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertIn('"type": "error"', result['response'].text)
        # bob のチャットになったが、回答も質問も保存されていない。
        self.assertEqual(self.bob.get(f'/api/chats/{alice_chat}').json(), [])
        self.assertEqual(self.alice.get(
            f'/api/chats/{alice_chat}').status_code, 404)

    def test_assign_and_same_name_recreation(self):
        alice_chat = self.make_chat(self.alice)
        # 明示引き継ぎ: 所有者なし旧データを alice へ割り当てると見える
        result = ownership.assign_owner(self.db, 'alice',
                                        chat_ids=['old-chat'])
        self.assertEqual(result['chats'], 1)
        self.assertIn('old-chat', self.chat_ids(self.alice))
        # 存在しない ID が混ざれば何も変えない
        with self.assertRaises(ownership.OwnershipError):
            ownership.assign_owner(self.db, 'bob',
                                   chat_ids=['old-chat', 'no-such'])
        self.assertIn('old-chat', self.chat_ids(self.alice))
        # 所有者なし一括割り当ては他人の所有データを奪わない
        # （ローカル管理 CLI 経由でも同じ）。
        out = io.StringIO()
        with redirect_stdout(out):
            user_auth._cli(['--db', str(self.base / 'chats.sqlite3'),
                            'assign-unowned', 'bob', '--projects'])
        self.assertIn("'projects': 1", out.getvalue())
        self.assertIn('old-project',
                      {x['id'] for x in self.bob.get('/api/projects').json()})
        self.assertIn(alice_chat, self.chat_ids(self.alice))
        # 同名再作成: 旧 alice のデータへはアクセスできない
        old_user_id = self.alice.get('/api/auth/me').json()['user_id']
        r = self.shared.delete('/api/auth/users/alice')
        self.assertEqual(r.status_code, 200, r.text)
        r = self.shared.post('/api/auth/users', json={
            'username': 'alice', 'password': 'alice-password',
            'role': 'chat', 'confirm': True})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertNotEqual(r.json()['user_id'], old_user_id)
        new_alice = self.login('alice')
        self.assertNotIn(alice_chat, self.chat_ids(new_alice))
        self.assertNotIn('old-chat', self.chat_ids(new_alice))
        self.assertEqual(new_alice.get(
            f'/api/chats/{alice_chat}').status_code, 404)
        # 個別管理者には旧データを見せない。保守資格では削除済み表示。
        self.assertNotIn(alice_chat, self.chat_ids(self.root))
        rows = {x['id']: x for x in self.shared.get('/api/chats').json()}
        self.assertEqual(rows[alice_chat]['owner_id'], old_user_id)
        self.assertIsNone(rows[alice_chat]['owner_username'])


if __name__ == '__main__':
    unittest.main()
