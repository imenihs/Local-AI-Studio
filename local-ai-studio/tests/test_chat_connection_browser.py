"""実ブラウザで接続選択・権限切替を確認。APIはfixture、外部通信なし。"""
import os
import functools
import http.server
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from tests.test_account_browser import BOOT, Handler
from tests.test_remote_browser import browser_path

ROOT = Path(__file__).resolve().parents[1] / 'static'
EXTRA = r"""
const originalApi=api;
api=async function(path,opts={}){
 if(path==='/api/chats/development-targets'){calls.push([path,'GET',null]);return {can_develop:true,local:['alpha'],ssh:['officekeep']}}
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
  assert(!$('developmentConnection').hidden,'admin visible');
  assert($('connectionMethod').value==='none','default none');
  assert(selectedDevelopmentConnection().target===null,'no connection');
  assert($('connectionTarget').hidden,'none no target');
  select('connectionMethod','ssh');
  assert(!$('connectionTarget').hidden,'ssh target visible');
  assert([...$('connectionTarget').options].map(x=>x.value).join(',')===',officekeep','SSH list');
  let refused=false;try{selectedDevelopmentConnection()}catch(e){refused=true}
  assert(refused,'target required');
  select('connectionTarget','officekeep');
  assert(JSON.stringify(selectedDevelopmentConnection())===JSON.stringify({method:'ssh',target:'officekeep'}),'selection');
  busy=true;updateSendButton();assert($('connectionMethod').disabled&&$('connectionTarget').disabled,'busy lock');
  busy=false;updateSendButton();
  current='chat2';updateSendButton();assert($('connectionMethod').value==='none','new chat none');
  current=null;updateSendButton();assert($('connectionTarget').value==='officekeep','per chat restore');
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
            server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=tmp))
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                args=[browser,'--headless','--disable-gpu','--no-first-run','--disable-background-networking','--disable-extensions','--user-data-dir='+str(root/'profile'),'--window-size=1280,900','--virtual-time-budget=5000','--dump-dom','http://127.0.0.1:'+str(server.server_port)+'/index.html']
                if os.name!='nt' and os.geteuid()==0:
                    args.insert(1,'--no-sandbox')
                run=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
                out=run.stdout.decode('utf-8',errors='replace')
                self.assertEqual(run.returncode,0,run.stderr.decode('utf-8',errors='replace')[-1500:])
                self.assertIn('data-connection-test="PASS"',out,out[-2500:])
            finally:
                server.shutdown();server.server_close();thread.join(timeout=5)
