"""実ブラウザで接続選択・権限切替を確認。APIはfixture、外部通信なし。"""
import os
import functools
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from tests.test_account_browser import BOOT, Handler
from tests.test_remote_browser import PageServer, browser_path

ROOT = Path(__file__).resolve().parents[1] / 'static'
EXTRA = r"""
const originalApi=api;
api=async function(path,opts={}){
 if(path==='/api/chats/development-targets'){calls.push([path,'GET',null]);return {can_develop:true,local:['alpha'],ssh:['ssh-project-a','ssh-project-b'],
  agent:[{value:'agent-1/shop',label:'居間のPC / shop',usable:true},{value:'agent-2',label:'止めたPC',usable:false}]}}
 return originalApi(path,opts);
};
function updateSendButton(){syncDevelopmentConnection(busy?'生成中':null)}
"""
CHECK = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)};
 const tick=()=>new Promise(r=>setTimeout(r,40));
 const select=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new Event('change'))};
 try{
  await refreshRemoteLink();await tick();
  const area=$('developmentConnection'), bar=document.querySelector('.composerBar'), note=()=>$('connectionNotice').textContent;
  assert(area.parentElement===bar && !area.hidden,'admin selector under the input');
  assert(note()==='','nothing to do, nothing said: '+note());
  assert(!$('accountHeader') && $('sidebar').contains($('accountArea')),'account only in sidebar');
  const item=document.createElement('div'), button=document.createElement('button');
  item.className='chatitem';button.textContent='1件のチャット';item.append(button);$('list').append(item);
  if(matchMedia('(max-width: 700px)').matches)$('sidebar').classList.add('open');
  const height=item.getBoundingClientRect().height;
  assert(height>0 && height<70 && $('list').clientHeight>height,'single chat row stays compact');
  assert($('accountArea').getBoundingClientRect().top>item.getBoundingClientRect().bottom,'account below chat row');
  $('sidebar').classList.remove('open');
  assert($('connectionMethod').value==='none','default none');
  assert(selectedDevelopmentConnection().target===null,'no connection');
  assert($('connectionTarget').hidden,'none no target');
  select('connectionMethod','ssh');
  assert(!$('connectionTarget').hidden,'ssh target visible');
  assert([...$('connectionTarget').options].map(x=>x.value).join(',')===',ssh-project-a,ssh-project-b','SSH list');
  let refused=false;try{selectedDevelopmentConnection()}catch(e){refused=true}
  assert(refused,'target required');
  assert(note().includes('選択するまで送信できません'),'what to do is said: '+note());
  select('connectionTarget','ssh-project-a');
  assert(selectedDevelopmentConnection().target==='ssh-project-a','first SSH selection');
  assert(note()===''&&$('connectionTarget').title.includes('選択した対象だけ'),'the rest is a hint: '+note()+'/'+$('connectionTarget').title);
  select('connectionTarget','ssh-project-b');
  assert(JSON.stringify(selectedDevelopmentConnection())===JSON.stringify({method:'ssh',target:'ssh-project-b'}),'second SSH selection');
  for(const el of bar.querySelectorAll('button,select'))assert(el.getBoundingClientRect().right<=bar.getBoundingClientRect().right+1,'fits: '+el.id);
  busy=true;updateSendButton();assert($('connectionMethod').disabled&&$('connectionTarget').disabled,'busy lock');
  busy=false;updateSendButton();
  current='chat2';updateSendButton();assert($('connectionMethod').value==='none','new chat none');
  current=null;updateSendButton();assert($('connectionTarget').value==='ssh-project-b','per chat restore');
  select('connectionMethod','agent');
  const pcs=[...$('connectionTarget').options];
  assert(pcs.map(x=>x.textContent).join('|')==='対象プロジェクトを選択|居間のPC / shop|止めたPC（つながっていません）','agent list: '+pcs.map(x=>x.textContent).join('|'));
  assert(pcs[2].disabled&&!pcs[1].disabled,'only a connected PC can be chosen');
  select('connectionTarget','agent-1/shop');
  assert(JSON.stringify(selectedDevelopmentConnection())===JSON.stringify({method:'agent',target:'agent-1/shop'}),'agent selection');
  select('connectionMethod','local');
  assert([...$('connectionTarget').options].map(x=>x.value).join(',')===',alpha','local list only');
  select('connectionMethod','none');assert(selectedDevelopmentConnection().method==='none','explicit none');
  fixture={kind:'user',username:'reader',role:'chat',categories:['chat']};
  const count=calls.filter(x=>x[0]==='/api/chats/development-targets').length;
  await refreshRemoteLink();await tick();
  assert($('developmentConnection').hidden,'reader hidden');
  assert(calls.filter(x=>x[0]==='/api/chats/development-targets').length===count,'reader does not fetch');
  assert(selectedDevelopmentConnection().method==='none','reader none');
  document.body.dataset.connectionTest='PASS';
 }catch(e){document.body.dataset.connectionTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""

class ChatConnectionBrowserTest(unittest.TestCase):
    def test_chat_connection_browser(self):
        browser=browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'assets').mkdir()
            for name in ('index.css','index-ui.js'):
                shutil.copyfile(ROOT/name,root/'assets'/name)
            html=(ROOT/'index.html').read_text(encoding='utf-8')
            html=re.sub(r'<script\b[^>]*>[\s\S]*?</script>','',html)
            html=html.replace('</body>','<script>'+BOOT+EXTRA+'</script><script src="assets/index-ui.js"></script><script>'+CHECK+'</script></body>')
            (root/'index.html').write_text(html,encoding='utf-8')
            server=PageServer(('127.0.0.1',0),functools.partial(Handler,directory=tmp))
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                args=[browser,'--headless','--disable-gpu','--no-first-run','--disable-background-networking','--disable-extensions','--user-data-dir='+str(root/'profile'),'--window-size=1280,900','--virtual-time-budget=5000','--dump-dom','http://127.0.0.1:'+str(server.server_port)+'/index.html']
                if os.name!='nt' and os.geteuid()==0:
                    args.insert(1,'--no-sandbox')
                for width in (1280, 540):
                    with self.subTest(width=width):
                        viewport_args = [f'--window-size={width},900' if
                                         arg.startswith('--window-size=') else arg for arg in args]
                        run = subprocess.run(viewport_args, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE, timeout=45)
                        out = run.stdout.decode('utf-8', errors='replace')
                        self.assertEqual(run.returncode, 0, run.stderr.decode('utf-8', errors='replace')[-1500:])
                        self.assertIn('data-connection-test="PASS"', out, out[-2500:])
            finally:
                server.shutdown();server.server_close();thread.join(timeout=5)
