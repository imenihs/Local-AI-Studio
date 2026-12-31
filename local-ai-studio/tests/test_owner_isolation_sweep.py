# -*- coding: utf-8 -*-
"""IDを受け取る全部の入口で、他人のデータが見えず変えられないこと（B-01・M-02）。

入口の一覧はアプリ自身から取る。新しい入口が増えると自動で対象になり、
何を渡せばよいか分からない入口は失敗にして、ここへの追加を求める。
他人の本物のIDと、存在しないIDで応答が同じことも確かめる。違いがあると、
そのIDがあるかどうかを他人に教えてしまう。
"""
import json
import re
import time
import unittest
import uuid

from tests import test_work_ownership as work

MARK = 'HIMITSU-MARK'
CHAT_BODY = {'model': 'normal', 'messages': [{'role': 'user', 'content': 'x'}]}
# 入口ごとの正しい本文。入力の検査で先に落ちると、分離を確かめたことにならない。
BODIES = {
    ('PATCH', '/api/chats/{id}'): {'title': 'x'},
    ('PUT', '/api/chats/{id}/ide'): {'record': True},
    ('PUT', '/api/chats/{id}/links'): {'source_ids': []},
    ('PUT', '/api/chats/{id}/summary'): {'rules': 'x'},
    ('POST', '/api/chats/{id}/summary'): {},
    ('POST', '/api/chats/{id}/attachments/{aid}/page-image'): {'page': 1},
    ('PUT', '/api/projects/{id}'): {'name': 'x', 'rules': ''},
    ('PUT', '/api/local-rules/{rule_id}'): {'body': 'x', 'kind': 'rule'},
    ('POST', '/ide/{id}/v1/chat/completions'): CHAT_BODY,
    ('POST', '/api/v1/dev/jobs/{id}/source'): {'file': 'a.py'},
    ('POST', '/api/v1/dev/jobs/{id}/retry'): {'confirm': True},
    ('POST', '/api/v1/dev/jobs/{id}/reject'): {'reason': 'x'},
    ('POST', '/api/v1/dev/approval-requests/{request_id}/decision'):
        {'decision': 'approve', 'digest': 'x'},
    ('POST', '/api/v1/dev/approval-ranges/{range_id}'): {'range': 'hour'},
    ('POST', '/api/v1/dev/works/{work_id}/budget'): {'budget_seconds': 60},
}
# 個人のデータではなく、設定や接続先を指すもの。chat・operator に開いて
# いないこと（403）だけを確かめる。
ADMIN_ONLY = ('/api/auth/users/', '/api/auth/invitations/',
              '/api/v1/admin/', '/api/v1/remote/')
# 利用者のログインではなく、対象PCに渡した専用の資格で認証する入口。
AGENT_ONLY = ('/api/v1/agent/',)
# 登録した対象の名前を受け取る入口。個人のデータのIDではなく、対象ごとの
# 許可で守る（test_family_execution で確かめる）。
NOT_PERSONAL = ('/api/v1/dev/workspaces/',)


class OwnerIsolationSweepTest(work.WorkOwnershipTest):
    """WorkOwnershipTest の準備（写しのアプリと2人のログイン）だけを使う。"""

    # 継承した検査をもう一度走らせない。
    test_only_the_owner_can_continue_and_read = None
    test_shared_key_keeps_working_and_inherits_the_owner = None
    test_other_user_sees_nothing = None

    def setUp(self):
        super().setUp()
        self.owner = self.user('worker', 'operator')
        self.owner_id = self.m.S.user_store.get_principal_user(
            'worker')['user_id']
        ok = lambda r: (r.raise_for_status(), r.json())[1]
        c = self.owner
        self.project = ok(c.post('/api/projects', json={
            'name': MARK, 'rules': MARK}))['id']
        self.chat = ok(c.post('/api/chats', json={
            'project_id': self.project}))['id']
        ok(c.patch('/api/chats/' + self.chat, json={'title': MARK,
                                                    'project_id': self.project}))
        ok(c.put(f'/api/chats/{self.chat}/summary', json={'rules': MARK}))
        self.attachment = ok(c.post(
            f'/api/chats/{self.chat}/attachments', data={'scope': 'project'},
            files={'file': ('note.txt', MARK.encode(), 'text/plain')}))['id']
        run = c.post('/api/chat', json={'chat_id': self.chat, 'text': MARK,
                                        'mode': 'normal'})
        self.run_id = json.loads(run.text.splitlines()[0])['id']
        first = ok(c.get(f'/api/chats/{self.chat}/messages'))['messages'][0]
        c.post('/api/chat', json={'chat_id': self.chat, 'text': MARK,
                                  'mode': 'normal',
                                  'edit_message_id': first['id']})
        self.version = ok(c.get(f'/api/chats/{self.chat}/messages'))[
            'messages'][0]['versions']['previous']
        self.task = ok(c.post('/api/v1/tasks', json={
            **CHAT_BODY, 'chat_id': self.chat}))['id']
        self.session = ok(self.delegate(c, MARK))['session_id']
        self.connection = self.m.S.user_store.create_connection(
            'worker', 'ChatGPT')
        saved = self.m.S.local_rules.save(self.owner_id, {
            'chat_id': self.chat, 'turn_id': 't', 'user_text': MARK}, {
            'body': MARK, 'kind': 'rule', 'applies_to': 'all', 'quote': MARK})
        self.rule, self.rule_change = saved['id'], saved['change_id']
        self.range = self.m.S.dev_jobs.approvals.ranges.create({
            'id': 'r', 'owner_id': self.owner_id, 'entry': 'chat',
            'chat_id': self.chat, 'tool': 'git_commit',
            'operation_id': 'git.commit', 'resources': '[]',
            'revision': 'x'}, {
                'source': 'chat:' + self.chat, 'key': 'k',
                'target': {'fixed': {'workspace': MARK}}}, 'hour', {
                    'user_id': self.owner_id, 'role': 'operator'})['id']
        self.job = 'job-' + uuid.uuid4().hex
        with self.m.db() as conn:
            conn.execute(
                'INSERT INTO dev_jobs(id,status,stage,request,result,created,'
                'updated) VALUES(?,?,?,?,?,?,?)',
                (self.job, 'needs_review', 'done', json.dumps(
                    {'goal': MARK, 'files': ['a.py'], 'workspace': 'self',
                     'owner_id': self.owner_id}),
                 json.dumps({'diff': MARK}), time.time(), time.time()))
            self.execution = 'run-' + uuid.uuid4().hex
            conn.execute(
                'INSERT INTO isolated_runs(id,owner_id,workspace,command,'
                'status,created) VALUES(?,?,?,?,?,?)',
                (self.execution, self.owner_id, 'self', MARK, 'completed',
                 time.time()))
        conn.close()
        self.work = ok(c.post('/api/v1/dev/works', json={'goal': MARK}))[
            'work_id']

    def value(self, path, name):
        """入口の引数名から、本人のデータのIDを選ぶ。"""
        if name == 'id':
            for part, ident in (('/chats/', self.chat), ('/ide/', self.chat),
                                ('/projects/', self.project),
                                ('/tasks/', self.task), ('/jobs/', self.job),
                                ('/workflows/', self.job)):
                if part in path:
                    return ident
        found = {'aid': self.attachment, 'run_id': self.run_id,
                 'request_id': self.job, 'job_id': self.job,
                 'session_id': self.session,
                 'execution_id': self.execution, 'work_id': self.work,
                 'connection_id': self.connection, 'rule_id': self.rule,
                 'version': self.version,
                 'change_id': self.rule_change, 'range_id': self.range}.get(name)
        if found is None and not path.startswith(ADMIN_ONLY + AGENT_ONLY):
            self.fail(f'{path} の {name} に渡すIDを value() に足すこと')
        return found or 'someone-elses-id'

    def routes(self):
        for route in self.m.app.routes:
            path = getattr(route, 'path', '')
            names = re.findall(r'\{(\w+)(?::\w+)?\}', path)
            if names and not path.startswith(AGENT_ONLY + NOT_PERSONAL):
                for method in sorted((route.methods or set()) - {'HEAD'}):
                    yield method, path, names

    def call(self, client, method, path, values):
        url = re.sub(r'\{(\w+)(?::\w+)?\}', lambda m: values[m[1]], path)
        extra = {}
        if (method, path) == ('POST', '/api/chats/{id}/attachments'):
            extra = {'files': {'file': ('x.txt', b'x', 'text/plain')},
                     'data': {'scope': 'chat'}}
        elif method in ('POST', 'PUT', 'PATCH'):
            extra = {'json': BODIES.get((method, path), {})}
        reply = client.request(method, url, **extra)
        text = reply.text
        for value in values.values():
            text = text.replace(value, '<ID>')
        return reply.status_code, text

    def owned(self):
        """本人から見たデータ全部。他人の操作の前後で変わらないこと。"""
        c, base = self.owner, '/api/chats/' + self.chat
        urls = ['/api/projects', '/api/chats', base, base + '/messages',
                base + '/summary', base + '/links', base + '/attachments',
                f'{base}/attachments/{self.attachment}/download',
                '/api/v1/tasks/' + self.task, '/api/v1/dev/jobs',
                '/api/v1/dev/jobs/' + self.job, '/api/v1/dev/delegations',
                '/api/v1/dev/delegations/' + self.session,
                '/api/v1/dev/isolated-runs',
                '/api/v1/dev/isolated-runs/' + self.execution,
                '/api/v1/dev/works', '/api/v1/dev/works/' + self.work,
                '/api/auth/connections', '/api/local-rules']
        found = {}
        for url in urls:
            reply = c.get(url)
            self.assertEqual(reply.status_code, 200, url + reply.text[:200])
            found[url] = reply.text
        self.assertIn(MARK, ''.join(found.values()))
        return found

    def sweep(self, client, dev_is_shared=False):
        before, seen = self.owned(), 0
        for method, path, names in self.routes():
            if dev_is_shared and path.startswith(
                    ADMIN_ONLY + ('/api/v1/dev/', '/ide/')):
                continue
            with self.subTest(f'{method} {path}'):
                mine = {n: self.value(path, n) for n in names}
                missing = {n: uuid.uuid4().hex for n in names}
                status, text = self.call(client, method, path, mine)
                self.assertIn(status, (403, 404), text[:300])
                self.assertNotIn(MARK, text)
                self.assertEqual((status, text), self.call(
                    client, method, path, missing),
                    '存在しないIDと応答が違う')
                seen += 1
        self.assertEqual(self.owned(), before, '他人の操作で変わった')
        return seen

    def lists(self, client, dev_is_shared=False):
        """IDを渡さない読取口（一覧・状態など）に、他人の内容が出ないこと。"""
        own = {self.project, self.chat, self.attachment, self.run_id,
               self.task, self.session, self.job, self.rule,
               self.rule_change, self.range, self.execution,
               self.work, MARK}
        seen = 0
        for route in self.m.app.routes:
            path = getattr(route, 'path', '')
            if '{' in path or 'GET' not in (getattr(route, 'methods', None)
                                            or ()):
                continue
            if dev_is_shared and path.startswith('/api/v1/dev/'):
                continue
            with self.subTest('GET ' + path):
                try:
                    text = client.get(path).text
                except RuntimeError as e:
                    # 画面のファイルを返すだけの入口。写しには画面が無い。
                    self.assertRegex(str(e), r'static.*does not exist')
                    continue
                self.assertEqual([x for x in own if x in text], [])
                seen += 1
        return seen

    def test_lists_do_not_show_other_users_data(self):
        # 検査が空振りしていないこと。本人の一覧には出る。
        self.assertIn(self.chat, self.owner.get('/api/chats').text)
        self.assertIn(self.job, self.owner.get('/api/v1/dev/jobs').text)
        for role in ('operator', 'developer', 'chat', 'admin'):
            with self.subTest(role=role):
                self.assertGreater(self.lists(
                    self.user('l-' + role, role), role == 'admin'), 20)

    def test_operator_and_chat_users_reach_nothing(self):
        for role in ('operator', 'developer', 'chat'):
            with self.subTest(role=role):
                self.assertGreater(self.sweep(self.user('u-' + role, role)), 40)

    def test_admin_login_does_not_open_private_data(self):
        # 開発系は admin に全部見せる決まり。チャット系は admin でも見えない。
        self.assertGreater(
            self.sweep(self.user('boss', 'admin'), dev_is_shared=True), 20)


if __name__ == '__main__':
    unittest.main()
