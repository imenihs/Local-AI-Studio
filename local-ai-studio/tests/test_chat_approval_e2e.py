# -*- coding: utf-8 -*-
"""ログインから承認・実行までを、実ブラウザと実際の画面・APIで通す（§72）。

画面のscriptを1つも差し替えない。部品ごとの試験は変数やAPIを模擬で
用意するため、画面側の宣言漏れなどを見逃す（12-16〜12-23にあった）。
模擬するのはモデルの応答だけで、push は一時リポジトリへ実際に行う。
"""
import subprocess
import tempfile
import threading
import time
import unittest

import uvicorn

from tests.test_remote_browser import browser_path
from tests import test_approvals_api

LOGIN = """fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({username:'root',password:'root-password'})}).then(()=>location.href='/')"""
DRIVE = r"""(async()=>{
const lines=[],log=t=>lines.push(t),sleep=ms=>new Promise(r=>setTimeout(r,ms)),q=s=>document.querySelector(s);
async function until(f,name){for(let i=0;i<150;i++){try{const v=f();if(v)return v}catch(e){}await sleep(100)}throw Error('timeout '+name)}
const head=async()=>(await fetch('/__head')).text(),assert=(v,m)=>{if(!v)throw Error(m)};
addEventListener('error',e=>log('ERR '+e.message));
try{
 const idle=name=>until(()=>q('#stop').disabled&&!q('#input').disabled,name);
 const send=async t=>{q('#input').value=t;q('#input').dispatchEvent(new Event('input',{bubbles:true}));await until(()=>!q('#send').disabled,'send');q('#send').click()};
 await until(()=>q('#accountName').textContent==='root','account');
 const choose=async(id,value)=>{const s=await until(()=>[...q(id).options].some(o=>o.value===value&&!o.disabled)&&!q(id).disabled&&q(id),id);s.value=value;s.dispatchEvent(new Event('change',{bubbles:true}))};
 await choose('#connectionMethod','local');await choose('#connectionTarget','project');
 await idle('ready');await send('リモートへpushして');
 const card=await until(()=>q('.approvalCard'),'card');
 const button=[...card.querySelectorAll('button')].find(b=>b.textContent==='承認して実行');
 await until(()=>!button.disabled,'enabled');assert(card.querySelector('pre').textContent.includes('two'),'content');
 await idle('first answer');await send('はい、実行して');await sleep(500);await idle('second answer');
 assert(document.querySelectorAll('.approvalCard').length===1,'one card');assert(await head()==='waiting','words must not push');
 button.click();await until(()=>card.textContent.includes('承認済み・実行した'),'executed');
 await until(()=>q('#messages').textContent.includes('【実行通知】'),'notice');assert(await head()==='pushed','pushed');
 log('E2E PASS');
}catch(e){log('E2E FAIL '+e+' / '+q('#status').textContent+' '+q('#status').title);log(document.body.innerText.slice(-800))}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class ChatApprovalEndToEndTest(unittest.TestCase):
    def test_login_request_approve_push(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        # 一時リポジトリとStudioのコピーは、API試験の準備をそのまま使う。
        case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.login('root', 'admin')

        async def infer(h, model, messages, stream=False, **extra):
            if messages[-1]['role'] != 'tool' and extra.get('tools'):
                yield {'message': {'content': '', 'tool_calls': [{
                    'function': {'name': 'git_push',
                                 'arguments': {'confirm': True}}}]},
                    'done': False}
            else:
                yield {'message': {'content': 'カードで決めてください。'},
                       'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        case.m.infer = infer
        done, result = threading.Event(), {}

        async def served(scope, receive, send):
            """実アプリの前で、操作用scriptの配布と結果の回収だけを足す。"""
            path = scope.get('path', '')
            if scope['type'] != 'http' or not (
                    path == '/' or path.startswith('/__')):
                return await case.m.app(scope, receive, send)
            if path == '/':
                async def add(message):
                    if message['type'] == 'http.response.start':
                        message['headers'] = [
                            h for h in message['headers']
                            if h[0].lower() != b'content-length']
                    elif not message.get('more_body'):
                        message = {**message, 'body': message.get(
                            'body', b'')
                            + b'<script src="/__drive.js"></script>'}
                    await send(message)
                return await case.m.app(scope, receive, add)
            body = {'/__login': '<script src="/__login.js"></script>',
                    '/__login.js': LOGIN, '/__drive.js': DRIVE}.get(path, '')
            if path == '/__head':
                same = case.remote_head() == case.git('rev-parse', 'HEAD')
                body = 'pushed' if same else 'waiting'
            if path == '/__done':
                data, more = b'', True
                while more:
                    part = await receive()
                    data += part.get('body', b'')
                    more = part.get('more_body')
                result['log'] = data.decode('utf-8', 'replace')
                done.set()
            kind = b'text/javascript' if path.endswith('.js') \
                else b'text/html'
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type',
                                     kind + b'; charset=utf-8')]})
            await send({'type': 'http.response.body',
                        'body': body.encode('utf-8')})

        server = uvicorn.Server(uvicorn.Config(
            served, host='127.0.0.1', port=0, log_level='error'))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, 'should_exit', True)
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(profile.cleanup)
        process = subprocess.Popen(
            [browser, '--headless', '--disable-gpu', '--no-first-run',
             '--disable-extensions', '--disable-background-networking',
             '--user-data-dir=' + profile.name, '--window-size=1280,900',
             '--remote-debugging-port=0',
             'http://127.0.0.1:%d/__login' % port],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            finished = done.wait(60)
        finally:
            process.terminate()
            process.wait(10)
        self.assertTrue(finished, 'ブラウザから結果が返らない')
        self.assertIn('E2E PASS', result['log'], result['log'])
        self.assertNotIn('ERR ', result['log'])


if __name__ == '__main__':
    unittest.main()
