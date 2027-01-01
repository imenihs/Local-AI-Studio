# -*- coding: utf-8 -*-
"""入力欄の↑・送った質問のコピーと編集・切り替えを、実ブラウザと実際のAPIで通す（§119）。"""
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
addEventListener('error',e=>log('ERR '+e.message));addEventListener('unhandledrejection',e=>log('ERR '+e.reason));
let copied='';Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>{copied=t}}});
try{
 const box=q('#input'),idle=name=>until(()=>!busy&&!loadingHistory&&q('#stop').disabled,name);
 const type=t=>{box.value=t;box.dispatchEvent(new Event('input',{bubbles:true}))};
 const send=async t=>{if(t!==undefined)type(t);await until(()=>!q('#send').disabled,'send');q('#send').click();await until(()=>busy,'began');await idle('answer')};
 const key=async(k,want)=>{box.dispatchEvent(new KeyboardEvent('keydown',{key:k,bubbles:true,cancelable:true}));await until(()=>box.value===want,k+' -> '+want+' / '+box.value)};
 const text=()=>q('#messages').textContent,users=()=>[...document.querySelectorAll('.msg.user')];
 const tool=(el,name)=>[...el.querySelectorAll('.sentTools button')].find(b=>b.textContent===name);
 await until(()=>q('#accountName').textContent==='root','account');await idle('ready');
 // 並び: ボタンの高さがそろい、空の欄は1行の高さ。枠の無い欄に線が出ない。
 const bar=['#attach','#scope','#stop','#send'].map(s=>q(s).getBoundingClientRect());
 assert(bar.every(r=>r.height===bar[0].height&&r.top===bar[0].top),'one row: '+bar.map(r=>r.top+'/'+r.height));
 assert(box.getBoundingClientRect().height<40,'one line: '+box.getBoundingClientRect().height);
 assert(getComputedStyle(box).borderLeftWidth==='0px','no line');
 log('composer height '+Math.round(q('.composer').getBoundingClientRect().height));
 type('1\n2\n3\n4');assert(box.getBoundingClientRect().height>90,'grows');type('');
 // 別のチャットで送った文も、新しいチャットの↑で出る。
 await send('りんごは？');await create();await idle('new chat');
 await key('ArrowUp','りんごは？');await key('ArrowDown','');
 await send('みかんは？');await send('ぶどうは？');
 await key('ArrowUp','ぶどうは？');await key('ArrowUp','みかんは？');await key('ArrowUp','りんごは？');await key('ArrowUp','りんごは？');
 await key('ArrowDown','みかんは？');await key('ArrowDown','ぶどうは？');await key('ArrowDown','');
 type('打ちかけ');await key('ArrowUp','打ちかけ');
 // コピー
 tool(users()[0],'コピー').click();await until(()=>copied==='みかんは？','copied '+copied);
 // 編集: やめると、打ちかけの文が戻る。
 tool(users()[0],'編集').click();await until(()=>box.value==='みかんは？'&&!q('#editBar').hidden,'editing');
 q('#cancelEdit').click();assert(box.value==='打ちかけ'&&q('#editBar').hidden,'draft is back');
 // 失敗した編集は、元のやり取りを壊さず、編集の続きに戻る。
 tool(users()[0],'編集').click();await until(()=>box.value==='みかんは？','again');
 await send('失敗して');await until(()=>box.value==='失敗して'&&!q('#editBar').hidden,'still editing');
 assert(text().includes('ぶどうは？')&&text().includes('落ちた'),'nothing lost: '+text());
 // 送ると、後ろのやり取りが替わる。AIには、直す前の話が渡らない。
 await send('ももは？');await until(()=>users()[0].textContent.includes('2 / 2'),'version mark');
 assert(users().length===1&&!text().includes('ぶどうは？')&&text().includes('ももは？'),'replaced: '+text());
 assert(text().includes('［質問1件: ももは？］'),'clean context: '+text());
 assert(box.value==='打ちかけ','draft after send');
 tool(users()[0],'‹').click();await until(()=>text().includes('ぶどうは？')&&!text().includes('ももは？'),'back');
 await idle('back');assert(users()[0].textContent.includes('1 / 2'),'first of two');
 tool(users()[0],'›').click();await until(()=>text().includes('ももは？'),'forward');await idle('forward');
 // 続きを送っても、並びは崩れない。
 await send('続きは？');assert(text().includes('［質問2件: ももは？/続きは？］'),'goes on: '+text());
 // 編集の途中でチャットを替えても、打った文は消えない。
 const chat=current;type('');tool(users()[1],'編集').click();await until(()=>box.value==='続きは？','edit 2');type('直しかけ');
 await create();await load(chat);assert(box.value==='直しかけ','kept as a draft: '+box.value);
 log('E2E PASS');
}catch(e){log('E2E FAIL '+e);log(document.body.innerText.slice(-600))}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class ComposeInTheBrowserTest(AppCopyCase):
    def test_recall_copy_edit_and_switch(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        shutil.copytree(Path(__file__).parents[1] / 'static',
                        Path(self.tmp.name) / 'static')

        async def infer(h, model, messages, stream=False, **extra):
            # 資料は質問の前に付く（§130）。ここでは、質問だけを見る。
            asked = [m['content'].split('【質問】\n')[-1]
                     for m in messages if m['role'] == 'user']
            if '失敗して' in asked[-1]:
                raise RuntimeError('落ちた')
            await asyncio.sleep(0.3)
            yield {'message': {'content': f"［質問{len(asked)}件: "
                                          + '/'.join(asked) + '］'},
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
        print(log)


if __name__ == '__main__':
    unittest.main()
