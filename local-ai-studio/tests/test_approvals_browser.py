# -*- coding: utf-8 -*-
"""承認カード（§72）を実ブラウザで操作して確かめる。APIはfixture。"""
import functools
import html as html_lib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from tests.test_remote_browser import PageServer, QuietHandler, browser_path

ROOT = Path(__file__).resolve().parents[1] / 'static'
BOOT = r"""
const appPath=x=>x;
let chat='chat-1',calls=[],executed=[],contentGate=null,failNext=null;
const record=(id,chatId,extra={})=>({id,entry:'chat',chat_id:chatId,tool:'git_push',digest:'d-'+id,status:'pending',status_label:'承認待ち',
 expires_in_seconds:300,can_decide:true,reason:null,result:null,target_state:{branch:'main',remote_url:'https://example.invalid/r.git'},
 summary:{impact:'<img src=x onerror="window.hacked=1">'},...extra});
let store=[record('r1','chat-1'),record('r2','chat-2'),record('old','chat-1',{status:'executed',status_label:'承認済み・実行した'})];
window.fetch=async(url,opts={})=>{
 calls.push([url,opts.method||'GET',opts.body?JSON.parse(opts.body):null,opts.headers||{}]);
 const reply=(status,body)=>({ok:status<400,status,json:async()=>structuredClone(body)});
 const m=url.match(/approval-requests(?:\/([^/?]+))?(\/decision)?(?:\?(.*))?$/);
 if(!m)throw Error('unexpected '+url);
 if(m[2]){
  if(failNext){const f=failNext;failNext=null;if(f==='network')throw TypeError('down');return reply(f.status,{detail:f.detail})}
  const r=store.find(x=>x.id===m[1]),b=JSON.parse(opts.body);
  if(b.digest!==r.digest)return reply(409,{detail:'不一致'});
  if(b.decision==='deny')Object.assign(r,{status:'denied',status_label:'拒否した（未実行）',reason:'本人が拒否しました'});
  else Object.assign(r,{status:'running',status_label:'実行中'});
  return reply(200,r);
 }
 if(m[1]){if(contentGate)await contentGate;return reply(200,{...store.find(x=>x.id===m[1]),content:'branch: main\n<b>two</b>'})}
 const wanted=new URLSearchParams(m[3]).get('chat_id');
 return reply(200,{requests:store.filter(r=>!wanted||r.chat_id===wanted)});
};
"""
CHECK = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=40)=>new Promise(r=>setTimeout(r,ms)),host=document.getElementById('approvals');
 const cards=()=>[...host.querySelectorAll('.approvalCard')],button=(c,t)=>[...c.querySelectorAll('button')].find(b=>b.textContent===t);
 try{
 let open;contentGate=new Promise(r=>open=r);
 Approvals.mount(host,{chatId:()=>chat,keyHeaders:()=>({Authorization:'Bearer k'}),onExecuted:r=>executed.push(r.id)});await tick();
 assert(cards().length===1&&!host.hidden,'only the open request of this chat');
 let card=cards()[0],approve=button(card,'承認して実行'),deny=button(card,'拒否');
 assert(approve.disabled&&deny.disabled,'locked until the content is shown');
 open();contentGate=null;await tick();
 assert(!approve.disabled&&!deny.disabled,'unlocked');
 assert(card.querySelector('pre').textContent.includes('<b>two</b>')&&!card.querySelector('pre b'),'content is text');
 assert(card.textContent.includes('<img')&&!card.querySelector('img')&&!window.hacked,'summary is text');
 assert(card.textContent.includes('example.invalid/r.git')&&/あと[45]分/.test(card.textContent),'destination and deadline');
 const box=approve.getBoundingClientRect();assert(box.height>=44&&box.width>0,'button is visible and large enough');
 assert(host.getBoundingClientRect().bottom<=innerHeight&&document.documentElement.scrollWidth<=innerWidth,'fits the window');
 failNext='network';approve.click();await tick();
 assert(card.textContent.includes('決定できませんでした')&&!approve.disabled,'network failure is shown and can be retried');
 failNext={status:401};approve.click();await tick();
 assert(card.textContent.includes('ログインが必要'),'login guidance');
 approve.click();approve.click();await tick();
 const sent=calls.filter(c=>c[1]==='POST');
 assert(sent.length===3&&sent[2][2].decision==='approve'&&sent[2][2].digest==='d-r1','double click sends once');
 assert(sent.every(c=>!('Authorization' in c[3])),'decision never carries the shared key');
 assert(card.textContent.includes('実行中')&&approve.hidden,'running');
 Object.assign(store[0],{status:'executed',status_label:'承認済み・実行した',result:{pushed:true}});Approvals.refresh();await tick();
 assert(card.textContent.includes('承認済み・実行した')&&card.textContent.includes('"pushed": true'),'result');
 assert(executed.join()==='r1','reported once');
 button(card,'閉じる').click();assert(host.hidden,'closed');
 chat='chat-2';Approvals.reset();Approvals.refresh();await tick();
 assert(cards().length===1,'other chat');card=cards()[0];button(card,'拒否').click();await tick();
 assert(card.textContent.includes('拒否した（未実行）')&&executed.length===1,'denied is not executed');
 chat='chat-1';Approvals.reset();store.push(record('r3','chat-1',{can_decide:false}));Approvals.refresh();await tick();
 card=cards()[0];assert(button(card,'承認して実行').disabled&&card.textContent.includes('だけが決められます'),'who can decide');
 chat=null;Approvals.refresh();await tick();assert(!cards().length&&host.hidden,'new chat has no cards');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


# まとめての許可（§93）。カードの選択と、有効な許可の一覧。
RANGE_BOOT = BOOT.replace(
    "let store=[record('r1','chat-1')", "let ranges=[],rangeCalls=[],detail=[];\n"
    "let store=[record('r1','chat-1',{range:{target:{workspace:'self',"
    "branch:'feat/<b>x</b>'},shared:false}}),record('plain','chat-1')").replace(
    " const m=url.match(", """
 const g=url.match(/approval-ranges(?:\\/([^/?]+))?(?:\\?(.*))?$/);
 if(g){
  const method=opts.method||'GET',r=ranges.find(x=>x.id===g[1]);
  if(method!=='GET')rangeCalls.push([method,g[1],opts.body?JSON.parse(opts.body):null,opts.headers||{}]);
  if(method==='DELETE'){Object.assign(r,{active:false,can_change:false,reason:'やめました'});return reply(200,r)}
  if(method==='POST'){Object.assign(r,{remaining_seconds:3600});return reply(200,r)}
  return reply(200,g[1]?{...r,requests:detail}:{ranges});
 }
 const m=url.match(""")
RANGE_CHECK = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=40)=>new Promise(r=>setTimeout(r,ms)),host=document.getElementById('approvals');
 const button=(c,t)=>[...c.querySelectorAll('button')].find(b=>b.textContent===t);
 try{
 Approvals.mount(host,{chatId:()=>chat,rangesAfter:document.getElementById('approvalPanel')||undefined});await tick();
 const [plain,card]=host.querySelectorAll('.approvalCard'),box=document.querySelector('.approvalRanges');
 assert(!plain.querySelector('fieldset'),'no choice for what cannot be bundled');
 const radios=[...card.querySelectorAll('input[type=radio]')];
 assert(radios.length===3&&radios[0].checked&&radios[0].value==='','once is chosen first');
 assert(card.textContent.includes('中身を見ずに実行されます')&&card.textContent.includes('feat/<b>x</b>')&&!card.querySelector('b'),'the limits are shown before choosing');
 assert(card.textContent.includes('1回だけ実行します'),'once');
 radios[1].click();assert(card.textContent.includes('選んだ間は同じ操作を続けて実行します'),'explains the choice');
 const size=radios[1].closest('label').getBoundingClientRect();assert(size.height>=44,'large enough');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 assert(box.hidden,'no list yet');
 ranges=[{id:'g1',entry:'chat',tool:'git_push',target:{branch:'feat/x'},active:true,can_change:true,uses:2,remaining_seconds:5400,shared:false}];
 detail=[{id:'u1',tool:'git_push',created:1,status_label:'承認済み・実行した',summary:{message:'<i>a</i>'},target_state:{},result:{ok:1}}];
 button(card,'承認して実行').click();await tick();
 assert(calls.find(c=>c[1]==='POST'&&c[2]?.decision)[2].range==='hour','the choice is sent');
 button(plain,'承認して実行').click();await tick();
 assert(!('range' in calls.filter(c=>c[1]==='POST'&&c[2]?.decision)[1][2]),'once sends nothing');
 assert(!box.hidden&&box.textContent.includes('あと1時間30分・2回使用')&&box.textContent.includes('1件'),'list with the time left: '+box.textContent);
 box.open=true;const used=box.querySelector('.approvalRangeRow details');used.open=true;await tick();
 assert(used.textContent.includes('<i>a</i>')&&!used.querySelector('i'),'what ran is text');
 button(box,'今から1時間にする').click();await tick();assert(box.textContent.includes('あと1時間0分'),'changed');
 Approvals.refresh();await tick();assert(used.open&&used.isConnected,'refresh keeps what is open');
 button(box,'やめる').click();await tick();
 assert(rangeCalls.map(c=>c[0]).join()==='POST,DELETE'&&rangeCalls[0][2].range==='hour','calls');
 assert(rangeCalls.every(c=>!('Authorization' in c[3])),'never carries the shared key');
 assert(box.textContent.includes('やめました')&&box.querySelector('.approvalActions').hidden,'stopped');
 chat='chat-2';ranges=[];Approvals.reset();assert(box.hidden&&!box.querySelector('.approvalRangeRow'),'other chat');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


# 終わった承認の記録（§103）。開発画面だけに出す。
HISTORY_CHECK = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=40)=>new Promise(r=>setTimeout(r,ms)),host=document.getElementById('approvals');
 try{
 Object.assign(store[2],{created:1766500000,decided_at:1766500060,finished:1766500061,result:{pushed:'<b>x</b>'},reason:null});
 store.unshift(record('no','chat-9',{entry:'mcp',tool:'git_commit',status:'expired',status_label:'期限切れ（未実行）',created:1766500100,reason:'<i>時間</i>'}));
 Approvals.mount(host,{always:true,history:true,rangesAfter:document.getElementById('approvalPanel')||undefined});await tick();
 const box=document.querySelector('.approvalHistory'),items=()=>[...box.querySelectorAll('details')];
 assert(!box.hidden&&items().length===2,'ended ones of every chat: '+box.textContent);
 assert(!box.textContent.includes('承認待ち'),'open ones stay in the cards');
 assert(items()[0].querySelector('summary').textContent.includes('コミット（git commit） / 期限切れ（未実行）'),'what and how it ended');
 assert(items()[0].textContent.includes('外部のAI（MCP）')&&items()[0].textContent.includes('<i>時間</i>')&&!box.querySelector('i'),'reason is text');
 assert(items()[1].textContent.includes('決めた: ')&&items()[1].textContent.includes('"pushed": "<b>x</b>"')&&!box.querySelector('b'),'result is text');
 box.open=true;items()[1].open=true;const kept=items()[1];Approvals.refresh();await tick();
 assert(kept.isConnected&&kept.open,'refresh keeps what is open');
 store.unshift(record('n2','chat-1',{status:'denied',status_label:'拒否した（未実行）',created:1766500200}));Approvals.refresh();await tick();
 assert(items().length===3&&items()[2].open&&!items()[0].open,'a new one does not close it');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 store=[];Approvals.refresh();await tick();assert(box.hidden,'nothing to show');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class ApprovalBrowserTest(unittest.TestCase):
    def test_ended_approvals_are_listed_on_the_development_page(self):
        for size in ('1280,900', '520,800'):
            with self.subTest(size):
                self.check('dev.html', size, script=HISTORY_CHECK)

    def check(self, page, size, boot=None, script=None):
        # ほかの画面のテストが BOOT・CHECK を差し替えるので、呼ぶ時に読む。
        # 既定の引数にすると差し替えが効かず、別の確認で合格してしまう。
        boot = BOOT if boot is None else boot
        script = CHECK if script is None else script
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT, root / 'static')
            shutil.copytree(ROOT, root / 'assets')
            text = (ROOT / page).read_text(encoding='utf-8')
            text = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', text)
            # 開発画面の枠は mount 側が開くので、ここでは最初から見せる。
            text = text.replace('id="approvalPanel" class="panel" hidden',
                                'id="approvalPanel" class="panel"')
            text = text.replace('</body>', (
                '<script>%s</script><script src="static/approvals.js">'
                '</script><script>%s</script></body>') % (boot, script))
            (root / 'index.html').write_text(text, encoding='utf-8')
            server = PageServer(
                ('127.0.0.1', 0),
                functools.partial(QuietHandler, directory=tmp))
            thread = threading.Thread(target=server.serve_forever,
                                      daemon=True)
            thread.start()
            try:
                args = [browser, '--headless', '--disable-gpu',
                        '--no-first-run', '--disable-background-networking',
                        '--disable-extensions',
                        '--user-data-dir=' + str(root / 'profile'),
                        '--window-size=' + size,
                        '--virtual-time-budget=6000', '--dump-dom',
                        'http://127.0.0.1:%d/index.html'
                        % server.server_port]
                if os.name != 'nt' and os.geteuid() == 0:
                    args.insert(1, '--no-sandbox')
                run = subprocess.run(args, capture_output=True, timeout=45)
                out = html_lib.unescape(run.stdout.decode('utf-8', 'replace'))
                self.assertEqual(run.returncode, 0, run.stderr[-1500:])
                self.assertIn('data-approval-test="PASS"', out, out[-1500:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_chat_page(self):
        self.check('index.html', '1280,900')

    def test_chat_page_narrow(self):
        self.check('index.html', '520,800')

    def test_dev_page(self):
        self.check('dev.html', '1280,900')

    def test_ranges(self):
        for page, size in (('index.html', '520,800'),
                           ('dev.html', '1280,900')):
            with self.subTest(page=page):
                self.check(page, size, RANGE_BOOT, RANGE_CHECK)


if __name__ == '__main__':
    unittest.main()
