# -*- coding: utf-8 -*-
"""招待を作ってから登録するまでを、実際の画面で通す（§90、M-01）。

画面は Studio の写しから、登録は公開URLの中継から出す。試験用のURLは
httpのため、中継が見る Origin だけを公開URLのものへ読み替える。
"""
import shutil
import unittest
from contextlib import closing
from pathlib import Path

import mcp_gateway
from tests.live_browser import run_in_browser
from tests.test_remote_browser import browser_path
from tests.test_web_sources import AppCopyCase

HEAD = r"""
const el=id=>document.getElementById(id),wait=ms=>new Promise(r=>setTimeout(r,ms));
const until=async(f,m)=>{for(let i=0;i<150;i++){if(f())return;await wait(100)}throw Error('timeout: '+m+' / '+document.body.innerText.slice(0,600))};
const must=(v,m)=>{if(!v)throw Error(m)};
const report=run=>addEventListener('load',async()=>{let log='PASS';try{const more=await run();if(more)log+=' '+more}catch(e){log=String(e.stack||e)}
 await fetch('/__done',{method:'POST',body:log})});
"""
USERS = HEAD + r"""
window.confirm=()=>true;
report(async()=>{
 // 自分のパスワードを変えると、読み直されてログインし直しになる。
 const saved=sessionStorage.getItem('inviteToken');
 if(saved){await until(()=>el('accountName').textContent==='未ログイン'&&el('modal').open,'signed out');return saved}
 await until(()=>!el('accountUsers').hidden&&!el('accountUsers').disabled,'menu');
 el('accountUsers').click();
 const body=el('modalBody'),button=(t,box=body)=>[...box.querySelectorAll('button')].find(b=>b.textContent===t);
 await until(()=>button('招待リンクを作る'),'users dialog');
 const rows=[...body.querySelectorAll('.accountUserRow')],row=n=>rows.find(r=>r.textContent.startsWith(n+' /'));
 must(row('root').textContent.includes('消せない管理者')&&button('編集',row('root'))&&!button('削除',row('root')),'own protected row '+row('root').textContent);
 must(!row('second').textContent.includes('消せない')&&button('削除',row('second')),'other admin');
 const role=body.querySelector('.accountInvites select');must(role.value==='chat','safest role first');
 role.value='developer';button('招待リンクを作る').click();
 const link=body.querySelector('.accountInvites input');
 await until(()=>link.value&&button('取り消す'),'link');
 must(/^https:\/\/studio\.example\/local-ai-studio\/invite#[\w-]{40,}$/.test(link.value),'url');
 must(document.documentElement.scrollWidth<=innerWidth,'fits');
 const first=link.value;button('招待リンクを作る').click();await until(()=>link.value!==first,'second link');
 await until(()=>body.querySelectorAll('.accountInvites .accountUserRow').length===2,'two invites');
 // 新しいほうが上に並ぶ。取り消したリンクは画面からも消す。
 body.querySelector('.accountInvites .accountUserRow button').click();
 await until(()=>link.offsetParent===null,'cancelled link is hidden');
 // リンクを隠した後に、一覧を読み直す。
 await until(()=>body.querySelectorAll('.accountInvites .accountUserRow').length===1,'one left');
 button('編集',row('root')).click();await wait(100);
 must(body.querySelector('select').disabled&&body.querySelector('input[type=checkbox]').disabled,'role is fixed');
 body.querySelector('input[type=password]').value='root-password-2';
 sessionStorage.setItem('inviteToken',first.split('#')[1]);
 el('modalForm').requestSubmit();
 await until(()=>!body.querySelector('[role=alert]').hidden,'reload');throw Error(body.textContent);
});
"""
TAKE = HEAD + r"""
let asked='';window.confirm=t=>{asked=t;return true};
report(async()=>{
 await until(()=>!el('accountUsers').hidden&&!el('accountUsers').disabled,'menu');
 el('accountUsers').click();
 await until(()=>document.querySelector('.accountUnowned'),'section');
 const box=document.querySelector('.accountUnowned');
 must(box.textContent.includes('チャット1件とプロジェクト1件'),'count '+box.textContent);
 must(!box.textContent.includes('昔の'),'no titles');
 box.querySelector('select').value='second';
 box.querySelector('button').click();
 await until(()=>el('accountNotice').textContent.includes('second に引き継ぎました'),'done '+el('accountNotice').textContent);
 must(asked.includes('second')&&el('modal').open&&!document.querySelector('.accountUnowned'),'section is gone');
});
"""
INVITE = HEAD + r"""
report(async()=>{
 await until(()=>!el('form').hidden,'form '+el('lead').textContent);
 must(el('lead').textContent.includes('開発専用'),'role '+el('lead').textContent);
 must(document.documentElement.scrollWidth<=innerWidth,'fits');
 const fill=(n,p,q)=>{el('username').value=n;el('password').value=p;el('again').value=q;el('form').requestSubmit()};
 fill('guest','guest-password','guest-passwurd');await until(()=>!el('error').hidden,'mismatch');
 fill('second','guest-password','guest-password');await until(()=>el('error').textContent.includes('既に存在'),'taken '+el('error').textContent);
 fill('guest','guest-password','guest-password');await until(()=>!el('open').hidden,'done '+el('error').textContent);
 must(el('form').hidden&&!location.hash&&el('lead').textContent.includes('guest'),'finished');
});
"""


class InviteBrowserTest(AppCopyCase):
    def setUp(self):
        super().setUp()
        if not browser_path():
            self.skipTest('Chromium/Edge not installed')
        shutil.copytree(Path(__file__).parents[1] / 'static',
                        Path(self.tmp.name) / 'static')
        self.m.S.CONFIG['remote'] = {
            'public_url': 'https://studio.example/local-ai-studio/'}
        self.store = self.m.S.user_store
        for name in ('root', 'second'):
            self.store.create_user(name, name + '-password', 'admin')

    def relay(self):
        """画面は Studio、/invite/* は中継へ渡すアプリ。"""
        gateway = mcp_gateway.create_gateway(
            b'mcp-remote', 'studio-mcp', '127.0.0.1', b'web-ui-key',
            'studio-main', user_store=self.store)

        async def app(scope, receive, send):
            if scope['type'] != 'http':
                # 起動と終了の処理は、AppCopyCase が済ませている。
                raise RuntimeError('lifespan is handled by the test case')
            if scope['path'].startswith('/invite/'):
                path = mcp_gateway.PREFIX + scope['path']
                headers = [(k, b'https://studio.example' if k == b'origin'
                            else v) for k, v in scope['headers']]
                return await gateway({**scope, 'path': path,
                                      'raw_path': path.encode(),
                                      'headers': headers}, receive, send)
            return await self.m.app(scope, receive, send)
        return app

    def test_ownerless_data_is_taken_over_from_the_screen(self):
        with closing(self.m.S.db()) as c:
            c.execute("INSERT INTO chats(id,title,owner_id)"
                      " VALUES ('old','昔の話',NULL)")
            c.execute("INSERT INTO projects(id,name,owner_id)"
                      " VALUES ('p','昔の束',NULL)")
            c.commit()
        self.assertEqual(run_in_browser(
            self, browser_path(), self.relay(), '/', TAKE), 'PASS')
        with closing(self.m.S.db()) as c:
            owner = c.execute('SELECT user_id FROM auth_users WHERE'
                              " username='second'").fetchone()[0]
            self.assertEqual([r[0] for r in c.execute(
                'SELECT owner_id FROM chats UNION ALL'
                ' SELECT owner_id FROM projects')], [owner, owner])

    def test_invite_from_the_screen_and_register(self):
        browser = browser_path()
        log = run_in_browser(self, browser, self.relay(), '/', USERS)
        self.assertRegex(log, r'^PASS [\w-]{40,}$')
        self.assertIsNotNone(
            self.store.verify_credentials('root', 'root-password-2'))
        self.assertEqual([i['role'] for i in self.store.list_invitations()],
                         ['developer'])
        self.assertEqual(run_in_browser(
            self, browser, self.relay(), '/invite#' + log.split()[1],
            INVITE), 'PASS')
        self.assertEqual(self.store.verify_credentials(
            'guest', 'guest-password')['role'], 'developer')
        self.assertEqual(self.store.list_invitations(), [])


if __name__ == '__main__':
    unittest.main()
