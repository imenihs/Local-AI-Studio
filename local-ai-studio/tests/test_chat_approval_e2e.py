# -*- coding: utf-8 -*-
"""ログインから承認・実行までを、実ブラウザと実際の画面・APIで通す（§72）。

画面のscriptを1つも差し替えない。部品ごとの試験は変数やAPIを模擬で
用意するため、画面側の宣言漏れなどを見逃す（12-16〜12-23にあった）。
模擬するのはモデルの応答だけで、push は一時リポジトリへ実際に行う。
"""
import unittest

from tests import test_approvals_api
from tests.live_browser import run_in_browser
from tests.test_remote_browser import browser_path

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
 card.querySelectorAll('input[type=radio]')[1].click();button.click();await until(()=>card.textContent.includes('承認済み・実行した'),'executed');
 await until(()=>q('#messages').textContent.includes('【実行通知】'),'notice');assert(await head()==='pushed','pushed');
 // 「1時間まとめて」で、次の操作はカード無しで始まる。終わったことは1回だけ知らせる。
 const notices=()=>document.querySelectorAll('.jobNotice').length,told=notices();
 await fetch('/__commit');assert(await head()==='waiting','new commit');
 await send('もう一度pushして');await sleep(500);await idle('range answer');
 await until(()=>q('#messages').textContent.includes('承認カードなしで始まりました'),'range note');
 await until(()=>notices()===told+1,'range notice');assert(await head()==='pushed','pushed again');
 await sleep(11000);assert(notices()===told+1,'told once, got '+notices());
 // 実行の記録が欄に出ることはあるが、押すボタンは出ない。
 assert(![...document.querySelectorAll('.approvalCard button')].some(b=>b.textContent==='承認して実行'&&b.offsetParent),'nothing to press');
 assert(!q('#messages').textContent.includes('succeeded'),'words in Japanese');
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
        # main への push は「まとめて」にできないので、作業用のブランチで試す。
        case.git('checkout', '-q', '-b', 'work')
        case.git('push', '-q', 'origin', 'HEAD~1:refs/heads/work')
        case.git('branch', '-q', '--set-upstream-to=origin/work')

        async def infer(h, model, messages, stream=False, **extra):
            if messages[-1]['role'] != 'tool' and extra.get('tools'):
                yield {'message': {'content': '', 'tool_calls': [{
                    'function': {'name': 'git_push',
                                 'arguments': {'confirm': True}}}]},
                    'done': False}
            else:
                yield {'message': {'content': '承認カードで決めてください。'},
                       'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        case.m.infer = infer

        def head():
            sent = case.git('ls-remote', 'origin', 'refs/heads/work').split()[0]
            return 'pushed' if sent == case.git('rev-parse', 'HEAD') else 'waiting'

        def commit():
            case.commit('three')
            return 'ok'
        log = run_in_browser(self, browser, case.m.app, '/', DRIVE,
                             {'/__head': head, '/__commit': commit})
        self.assertIn('E2E PASS', log, log)
        self.assertNotIn('ERR ', log)


if __name__ == '__main__':
    unittest.main()
