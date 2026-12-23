# -*- coding: utf-8 -*-
"""管理・開発・チャットを別々の権限として使えること（M-01）。

設計の表（マルチユーザー設計 §1）の4人を実アプリへログインさせる。
D（開発だけの人）は、チャットを使えず、開発の中の推論は使える。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from functools import partial
from pathlib import Path

from fastapi.testclient import TestClient

from studio import user_auth
from tests import test_work_ownership as work
from tests.test_account_browser import BOOT, Handler
from tests.test_remote_browser import PageServer, browser_path

STATIC = Path(__file__).resolve().parents[1] / 'static'
CHAT = [('GET', '/api/chats'), ('GET', '/api/projects'), ('GET', '/api/status'),
        ('POST', '/api/chats'), ('POST', '/v1/chat/completions')]
DEV = [('GET', '/api/v1/dev/jobs'), ('GET', '/api/v1/dev/resources'),
       ('GET', '/api/v1/dev/approval-requests')]
MANAGE = [('GET', '/api/v1/admin/capabilities'), ('GET', '/api/auth/users'),
          ('PUT', '/api/settings/rules')]
CHAT_BODY = {'model': 'normal', 'messages': [{'role': 'user', 'content': 'x'}],
             'rules': 'x'}
# 人: ロール, チャット, 開発, 管理
MATRIX = {'a': ('admin', True, True, True), 'b': ('operator', True, True, False),
          'c': ('chat', True, False, False),
          'd': ('developer', False, True, False)}


class RoleMatrixTest(work.WorkOwnershipTest):
    # 準備だけを使い、継承した検査は走らせない。
    test_only_the_owner_can_continue_and_read = None
    test_shared_key_keeps_working_and_inherits_the_owner = None
    test_other_user_sees_nothing = None

    def login(self, name, role):
        self.m.S.user_store.create_user(name, 'password-' + name, role)
        client = TestClient(self.m.app, client=('127.0.0.1', 50000))
        client.post('/api/auth/login', json={
            'username': name, 'password': 'password-' + name}
        ).raise_for_status()
        return client

    def test_each_person_reaches_only_their_features(self):
        for name, (role, chat, dev, manage) in MATRIX.items():
            client = self.login(name, role)
            for routes, allowed in ((CHAT, chat), (DEV, dev),
                                    (MANAGE, manage)):
                for method, path in routes:
                    with self.subTest(role=role, path=f'{method} {path}'):
                        extra = ({} if method == 'GET' else
                                 {'json': {} if path == '/api/chats'
                                  else CHAT_BODY})
                        reply = client.request(method, path, **extra)
                        self.assertEqual(reply.status_code,
                                         200 if allowed else 403,
                                         reply.text[:200])

    def test_developer_can_use_inference_inside_development(self):
        client = self.login('d', 'developer')
        reply = self.delegate(client, '確認して')
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()['status'], 'complete')

    def test_every_role_can_see_and_change_its_own_account(self):
        for role in user_auth.ROLES:
            with self.subTest(role=role):
                client = self.login('self-' + role, role)
                me = client.get('/api/auth/me').json()
                self.assertEqual(me['categories'], sorted(
                    user_auth.ROLE_CATEGORIES[role]))
                self.assertEqual(client.post('/api/auth/password', json={
                    'current_password': 'password-self-' + role,
                    'new_password': 'changed-password'}).status_code, 200)
        self.assertFalse(user_auth.role_allows('unknown', '/api/auth/me'))

    def test_developer_can_be_given_a_workspace(self):
        root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(root.cleanup)
        self.m.CONFIG.setdefault('development', {})['workspaces'] = {
            'shared': root.name}
        admin, dora = self.login('boss', 'admin'), self.login('d', 'developer')
        self.login('c', 'chat')
        base = '/api/v1/admin/resource-grants'

        def issue(name):
            user_id = self.m.S.user_store.get_principal_user(name)['user_id']
            return user_id, admin.post(base + '/confirmations', json={
                'user_id': user_id, 'workspace': 'shared'})
        # 開発を使えない人には割り当てられない。
        self.assertEqual(issue('c')[1].status_code, 403)
        user_id, issued = issue('d')
        self.assertEqual(issued.status_code, 200, issued.text)
        admin.post(base + '/confirmations/%s/confirm' % issued.json()[
            'confirmation_id'], json={'confirm': True}).raise_for_status()
        revision = next(u['revision'] for u in admin.get(base).json()['users']
                        if u['user_id'] == user_id)
        admin.put(base + '/' + user_id, json={
            'local_workspace_ids': ['shared'], 'expected_revision': revision,
            'confirm': True}).raise_for_status()
        self.assertEqual([r['id'] for r in dora.get(
            '/api/v1/dev/resources').json()['resources']], ['shared'])


CHECK = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)};
 try{
 fixture={kind:'user',username:'dora',role:'developer',categories:['dev','remote']};
 let opened=0;$('devJobs').onclick=()=>{opened++};
 await init();
 assert($('accountKind').textContent.includes('開発専用'),'role label');
 assert(!$('accountSystem').hidden&&$('accountUsers').hidden,'menu');
 assert($('messages').textContent.includes('チャットを使えません'),'notice');
 assert(document.querySelector('.composer').getBoundingClientRect().height===0,'composer');
 assert($('new').disabled&&$('chatSearch').disabled,'chat buttons');
 assert($('developmentConnection').hidden,'connection');
 assert(calls.every(c=>c[0]==='/api/auth/me'),'chat API called '+JSON.stringify(calls));
 [...$('messages').querySelectorAll('button')].find(b=>b.textContent.includes('開発ジョブ')).click();
 assert(opened===1,'open dev');
 // 他PC設定の入口は、他PC操作の権限がある人のログインだけに出す。
 const entry=me=>{renderAccount(me);return !$('accountSystem').hidden};
 for(const [role,categories] of Object.entries(ROLES))
  assert(entry({kind:'user',username:'u',role,categories})===(role!=='chat'),'remote entry '+role);
 assert(!entry({kind:'api_key',username:null,role:'admin',categories:ROLES.admin}),'shared key entry');
 document.body.dataset.roleTest='PASS';
 }catch(e){document.body.dataset.roleTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class DeveloperScreenTest(unittest.TestCase):
    """チャット画面を開発専用の人が開いたとき。応答は模擬。"""

    def test_screen_guides_to_development(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            (root / 'assets').mkdir()
            for name in ('index.css', 'index-ui.js'):
                shutil.copyfile(STATIC / name, root / 'assets' / name)
            html = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '',
                          (STATIC / 'index.html').read_text(encoding='utf-8'))
            (root / 'index.html').write_text(html.replace(
                '</body>', '<script>' + BOOT + '</script>'
                '<script src="assets/index-ui.js"></script>'
                '<script>const ROLES=' + json.dumps(
                    {role: sorted(names) for role, names in
                     user_auth.ROLE_CATEGORIES.items()}) + ';'
                + CHECK + '</script></body>'), encoding='utf-8')
            server = PageServer(('127.0.0.1', 0),
                                partial(Handler, directory=tmp))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                args = [browser, '--headless', '--disable-gpu',
                        '--no-first-run', '--disable-background-networking',
                        '--disable-extensions',
                        '--user-data-dir=' + str(root / 'profile'),
                        '--window-size=1280,900',
                        '--virtual-time-budget=5000', '--dump-dom',
                        'http://127.0.0.1:%d/index.html' % server.server_port]
                if os.name != 'nt' and os.geteuid() == 0:
                    args.insert(1, '--no-sandbox')
                run = subprocess.run(args, capture_output=True, timeout=45)
                out = run.stdout.decode('utf-8', errors='replace')
                self.assertIn('data-role-test="PASS"', out, out[-2500:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
