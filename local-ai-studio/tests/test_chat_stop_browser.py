# -*- coding: utf-8 -*-
"""途中で止めた回答の見え方を、実ブラウザと実際の画面・APIで通す（§118）。"""
import asyncio
import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from tests.live_browser import run_in_browser
from tests.test_remote_browser import browser_path
from tests.test_web_sources import AppCopyCase

DRIVE = r"""(async()=>{
const lines=[],log=t=>lines.push(t),sleep=ms=>new Promise(r=>setTimeout(r,ms)),q=s=>document.querySelector(s);
async function until(f,name){for(let i=0;i<150;i++){try{const v=f();if(v)return v}catch(e){}await sleep(100)}throw Error('timeout '+name)}
const assert=(v,m)=>{if(!v)throw Error(m)};
addEventListener('error',e=>log('ERR '+e.message));
try{
 const idle=name=>until(()=>q('#stop').disabled&&!q('#input').disabled,name);
 const send=async t=>{q('#input').value=t;q('#input').dispatchEvent(new Event('input',{bubbles:true}));await until(()=>!q('#send').disabled,'send');q('#send').click()};
 const text=()=>q('#messages').textContent;
 await until(()=>q('#accountName').textContent==='root','account');await idle('ready');
 await send('長い話をして');await until(()=>text().includes('むかしむかし'),'partial');
 q('#stop').click();await until(()=>text().includes('停止しました')&&!busy,'told');
 assert(q('#input').value==='','not sent twice');
 // 読み直しても、質問と途中の回答がある。
 const id=current;await showHistory();
 assert(text().includes('長い話をして')&&text().includes('むかしむかし'),'kept: '+text());
 assert(text().includes('【停止：回答は途中まで】'),'marked');
 await send('続けて');await until(()=>text().includes('続きです'),'next');await idle('next done');
 assert(text().split('長い話をして').length===2,'once');
 // 始まる前に失敗した質問は、会話に入らないので入力欄へ戻る。
 await send('失敗して');await until(()=>q('#input').value==='失敗して','back in the box');
 assert(text().includes('未保存の可能性あり'),'unsaved');
 log('E2E PASS');
}catch(e){log('E2E FAIL '+e);log(document.body.innerText.slice(-600))}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class StopInTheBrowserTest(AppCopyCase):
    def test_stop_then_go_on(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        shutil.copytree(Path(__file__).parents[1] / 'static',
                        Path(self.tmp.name) / 'static')

        async def infer(h, model, messages, stream=False, **extra):
            asked = messages[-1]['content']
            if '失敗して' in asked:
                raise RuntimeError('落ちた')
            if '長い話' in asked:
                yield {'message': {'content': 'むかしむかし'}, 'done': False}
                await asyncio.sleep(60)
            seen = 'むかしむかし' in str(messages)
            yield {'message': {'content': '続きです' if seen else '不明'},
                   'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer
        self.m.S.user_store.create_user('root', 'root-password', 'admin')
        # アプリを2つのイベントループで動かさない。画面用のサーバーに任せる。
        self.c.__exit__(None, None, None)
        self.c = MagicMock()
        log = run_in_browser(self, browser, self.m.app, '/', DRIVE, {})
        self.assertIn('E2E PASS', log, log)
        self.assertNotIn('ERR ', log)


if __name__ == '__main__':
    unittest.main()
