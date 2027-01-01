# -*- coding: utf-8 -*-
"""回答の途中で言葉を足す画面を、実ブラウザと実際の画面・APIで通す（§132）。"""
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
addEventListener('unhandledrejection',e=>log('ERR '+e.reason));
const MARK='【中断：回答は途中まで】';
try{
 const type=t=>{q('#input').value=t;q('#input').dispatchEvent(new Event('input',{bubbles:true}))};
 const send=async t=>{type(t);await until(()=>!q('#send').disabled,'send '+t);q('#send').click()};
 const text=()=>q('#messages').textContent,count=t=>text().split(t).length-1;
 const order=(...all)=>{let at=-1;for(const t of all){const i=text().indexOf(t,at+1);assert(i>at,'order '+t+': '+text());at=i}};
 await until(()=>q('#accountName').textContent==='root','account');await until(()=>!busy,'ready');
 const hint=q('#input').placeholder;

 // 書いている途中に、添付と言葉を足す。
 await send('長い話をして');await until(()=>text().includes('むかしむかし'),'partial');
 assert(q('#send').textContent==='送信 ↑'&&q('#send').disabled,'empty');
 assert(q('#input').placeholder!==hint,'hint');
 assert(!q('#attach').disabled&&!q('#stop').disabled&&q('#mode').disabled,'controls');
 await attachFiles([new File(['猫の話'],'neko.txt',{type:'text/plain'})]);
 assert(q('#chips').textContent.includes('neko.txt'),'chip');
 await send('短くして');
 await until(()=>text().includes('続きです')&&!busy,'answer');
 order('長い話をして','むかしむかし',MARK,'短くして','neko.txt','続きです');
 assert(count('長い話をして')===1&&count('短くして')===1,'once');
 assert(q('#chips').textContent===''&&q('#input').value==='','cleared');
 assert(q('#input').placeholder===hint,'hint back');
 assert(text().includes('資料あり'),'attached file reached the model');
 const shown=[...q('#messages').children].map(x=>x.querySelector('[data-id]')?.dataset.id||x.dataset.id);
 assert(shown.every(Boolean),'ids '+shown);
 await showHistory();
 order('長い話をして','むかしむかし',MARK,'短くして','続きです');

 // 編集した質問の回答の途中でも足せる。元のやり取りは二重に出ない。
 const last=[...document.querySelectorAll('.msg.user')].pop();
 last.querySelector('[data-edit]').click();await until(()=>editing,'editing');
 await send('長い話を詳しく');await until(()=>count('むかしむかし')===2,'edited partial');
 await send('やっぱり短く');await until(()=>count('続きです')===1&&text().includes('やっぱり短く')&&!busy,'edited answer');
 await sleep(500);
 order('長い話をして',MARK,'長い話を詳しく',MARK,'やっぱり短く','続きです');
 assert(!text().includes('短くして'),'old one is aside: '+text());

 // ほかの画面で足された言葉。続きの回答へ自動で替わる。
 await send('長い話をもう一度');await until(()=>count('むかしむかし')===3,'third');
 fetch(appPath('/api/chat'),{method:'POST',headers:auth(),body:JSON.stringify({chat_id:current,text:'別の画面から',mode:'qwen',interrupt_run_id:runId})});
 await until(()=>text().includes('別の画面から')&&count('続きです')===2&&!busy,'other screen');
 order('長い話をもう一度',MARK,'別の画面から','続きです');
 assert(count('別の画面から')===1&&count('長い話をもう一度')===1,'other once');

 // 足した言葉が届かなかった。文と添付を戻し、元の回答の表示を続ける。
 await send('長い話を最後に');await until(()=>count('むかしむかし')===4,'fourth');
 await attachFiles([new File(['犬の話'],'inu.txt',{type:'text/plain'})]);
 const real=window.fetch;
 window.fetch=(u,o)=>o?.method==='POST'&&String(u).endsWith('/api/chat')?Promise.reject(Error('切れた')):real(u,o);
 await send('届かない言葉');
 await until(()=>q('#uploadStatus').textContent.includes('送れませんでした'),'given back');
 window.fetch=real;
 await until(()=>count('むかしむかし')===4,'watching again');
 assert(q('#chips').textContent.includes('inu.txt'),'file is back');
 assert(q('#input').value==='届かない言葉','words are back');
 assert(!text().includes('届かない言葉'),'not shown as sent');
 await until(()=>!q('#send').disabled,'again');q('#send').click();
 await until(()=>count('続きです')===3&&!busy,'sent at last');
 order('長い話を最後に',MARK,'届かない言葉','続きです');
 assert(q('#uploadStatus').textContent==='','reason gone');
 log('E2E PASS');
}catch(e){log('E2E FAIL '+e);log(document.body.innerText.slice(-900))}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class SteerInTheBrowserTest(AppCopyCase):
    def test_add_words_during_an_answer(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        shutil.copytree(Path(__file__).parents[1] / 'static',
                        Path(self.tmp.name) / 'static')

        async def infer(h, model, messages, stream=False, **extra):
            asked = messages[-1]['content']
            if extra.get('format'):
                yield {'message': {'content': '{"mode":"normal"}'}}
            elif '長い話' in asked.split('【質問】')[-1]:
                yield {'message': {'content': 'むかしむかし'}, 'done': False}
                await asyncio.sleep(60)
            else:
                yield {'message': {'content': '続きです' + (
                    '（資料あり）' if '猫の話' in asked else '')}, 'done': False}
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
