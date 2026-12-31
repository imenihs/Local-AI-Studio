# -*- coding: utf-8 -*-
"""チャットの上の帯と「⋯」、入力欄の下の並びを、実ブラウザと実際のAPIで通す（設計ID N）。"""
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
try{
 const menu=q('#chatMenu'),open=()=>{q('#chatMenu>summary').click();assert(menu.open,'opened')},shown=el=>el.getClientRects().length>0;
 await until(()=>q('#accountName').textContent==='root','account');
 // チャットを開くまでは、使えない理由を中に出す。
 await until(()=>q('#chatMenuNote').textContent==='チャットを開くと使えます','note');
 assert(q('#editChat').disabled&&!q('#ide').disabled,'only VS Code works without a chat');
 // Ollamaにつながらないときだけ出し、つながれば消える。
 let online=false;const real=api;api=async(p,o)=>p==='/api/status'?{online,installed:[],version:null}:real(p,o);
 await until(()=>!statusChecking,'first check');await check();assert(q('#status').textContent==='Ollama 未接続','trouble is shown: '+q('#status').textContent);online=true;
 const texts=new Set(),watch=new MutationObserver(()=>texts.add(q('#status').textContent));watch.observe(q('#status'),{childList:true});
 await check();assert(q('#status').textContent===''&&q('#status').title==='','quiet when connected');
 texts.clear();await check();await sleep(50);assert(![...texts].some(t=>t),'no flicker: '+[...texts]);
 // 期限は、残り30分から出す。
 const left=q('#sessionExpiry');assert(left.hidden,'expiry is quiet');
 updateSessionExpiry({session_expires_in_seconds:1801});assert(left.hidden,'31 minutes');
 updateSessionExpiry({session_expires_in_seconds:1500});assert(!left.hidden&&left.textContent.includes('再ログインで延長'),'25 minutes: '+left.textContent);
 updateSessionExpiry({session_expires_in_seconds:7200});assert(left.hidden&&!left.textContent,'extended');
 // 題名と「⋯」。押す・外を押す・Escで閉じる。
 await create();await until(()=>q('#chatTitle').textContent,'title');const name=q('#chatTitle').textContent;
 assert(name===allChats.find(x=>x.id===current).title&&q('#chatMenuNote').textContent==='','title: '+name);
 open();assert(shown(q('#exportChat'))&&q('#exportChat').getBoundingClientRect().right<=innerWidth,'items on screen');
 q('#messages').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));assert(!menu.open,'closed from outside');
 open();q('#editChat').focus();q('#editChat').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
 assert(!menu.open&&document.activeElement===q('#chatMenu>summary'),'escape');
 open();q('#editChat').click();await until(()=>q('#modal').open,'modal');assert(!menu.open,'closed by the item');
 q('#modalBody input').value='新しい題名';q('#modalForm').requestSubmit();await until(()=>!q('#modal').open,'saved');
 await until(()=>q('#chatTitle').textContent==='新しい題名','renamed: '+q('#chatTitle').textContent);
 await until(()=>document.activeElement===q('#chatMenu>summary'),'focus is back: '+document.activeElement.id);
 // 検索で一覧から外れても、題名は消えない。
 const all=allChats;allChats=[];drawChatList();assert(q('#chatTitle').textContent==='新しい題名','kept while searching');allChats=all;drawChatList();
 // 入力欄の下は1段に収まる。
 await until(()=>!q('#developmentConnection').hidden,'connection');
 const row=[...document.querySelectorAll('.composerBar button,.composerBar select')].filter(shown).map(e=>[e.id,Math.round(e.getBoundingClientRect().top)]);
 assert(row.length===7&&new Set(row.map(r=>r[1])).size===1,'one row: '+JSON.stringify(row));
 log('E2E PASS');
}catch(e){log('E2E FAIL '+e);log(document.body.innerText.slice(-600))}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class ChatHeaderInTheBrowserTest(AppCopyCase):
    def test_menu_title_and_quiet_states(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        shutil.copytree(Path(__file__).parents[1] / 'static',
                        Path(self.tmp.name) / 'static')
        self.m.S.user_store.create_user('root', 'root-password', 'admin')
        # アプリを2つのイベントループで動かさない。画面用のサーバーに任せる。
        self.c.__exit__(None, None, None)
        self.c = MagicMock()
        log = run_in_browser(self, browser, self.m.app, '/', DRIVE, {})
        self.assertIn('E2E PASS', log, log)
        self.assertNotIn('ERR ', log)


if __name__ == '__main__':
    unittest.main()
