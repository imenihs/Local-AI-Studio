"""実ブラウザで候補HTMLとアカウント操作を確認。APIはfixture、実環境には送信しない。"""
import functools
import http.server
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

from tests.test_remote_browser import browser_path

ROOT = Path(__file__).resolve().parents[1] / 'static'
BOOT = r"""
const $=id=>document.getElementById(id);
let busy=false,uploading=false,remoteWeb=false,signedIn=false,key='',keySlot='fixture';
let projectId='',projects=[],allChats=[],current=null,attached=[],historyRequest=0,loadingHistory=false,older=null,newer=null;
const drafts=new Map(),appPath=x=>x,bearer=()=>({});
let fixture={kind:'user',username:'alice',role:'admin',categories:['admin','settings','dev','remote','chat'],session_expires_at:1893456000};
let calls=[];
window.confirm=()=>true;
async function api(path,opts={}){
 calls.push([path,opts.method||'GET',opts.body?JSON.parse(opts.body):null]);
 if(path==='/api/auth/me')return structuredClone(fixture);
 if(path==='/api/auth/users'&&!opts.method)return {users:[{username:'alice',role:'admin',disabled:false},{username:'bob',role:'chat',disabled:false}],roles:['admin','operator','chat']};
 if(path==='/api/auth/password'||path.startsWith('/api/auth/users'))return {ok:true};
 throw Error('unexpected API '+path);
}
window.fetch=async()=>{throw Error('actual network forbidden')};
"""
CHECK = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)};
 const tick=()=>new Promise(r=>setTimeout(r,30));
 try{
 await refreshRemoteLink();
 assert($('accountName').textContent==='alice','name');
 assert($('accountKind').textContent.includes('管理者'),'role');
 assert($('accountPermissions').textContent.includes('チャット'),'categories');
 assert($('accountPermissions').getBoundingClientRect().height>0,'collapsed permission visibility');
 assert(!$('accountUsers').hidden,'admin menu');
 $('accountMenu').querySelector('summary').click();
 assert($('accountMenu').open,'open menu');
 $('accountSettings').click();await tick();
 assert($('modal').open,'settings dialog');
 assert($('modalBody').textContent.includes('セッション期限'),'session expiry');
 const pw=$('modalBody').querySelectorAll('input[type=password]');
 assert(pw.length===3,'password fields');
 pw[0].value='oldpassword';pw[1].value='newpassword';pw[2].value='wrongpass';
 $('modalForm').requestSubmit();await tick();
 assert(!calls.some(c=>c[0]==='/api/auth/password'),'mismatch denied');
 pw[2].value='newpassword';$('modalForm').requestSubmit();await tick();
 assert(calls.some(c=>c[0]==='/api/auth/password'&&c[1]==='POST'),'password call');
 assert(!$('modal').open,'saved closes');
 $('accountUsers').click();await tick();
 assert($('modalBody').textContent.includes('bob'),'list');
 [...$('modalBody').querySelectorAll('button')].find(b=>b.textContent.includes('ユーザー登録')).click();
 const name=$('modalBody').querySelector('input:not([type=password])'),pass=$('modalBody').querySelector('input[type=password]');
 name.value='charlie';pass.value='testpassword';
 $('modalForm').requestSubmit();await tick();
 assert(calls.some(c=>c[0]==='/api/auth/users'&&c[1]==='POST'&&c[2].confirm===true),'confirmed create');
 fixture={kind:'gateway_user',username:'alice',role:'admin',categories:['chat','admin','settings','dev','remote']};
 await refreshRemoteLink();$('accountUsers').click();await tick();
 assert($('modalBody').textContent.includes('直接接続専用'),'remote restriction');
 $('modal').close();
 fixture={kind:'user',username:'bob',role:'chat',categories:['chat']};
 await refreshRemoteLink();
 assert($('accountUsers').hidden&&$('accountSystem').hidden,'non-admin');
 assert($('accountName').textContent==='bob','switch name');
 fixture={kind:'gateway_key',username:null,role:'admin',categories:['admin','settings','chat']};
 await refreshRemoteLink();
 assert($('accountName').textContent==='共有キー接続'&&$('accountUsers').hidden,'shared not individual');
 assert($('accountLogout').hidden===false,'logout entry');
 document.body.dataset.accountTest='PASS';
 }catch(e){document.body.dataset.accountTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""
class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*args):
        pass

class AccountBrowserTest(unittest.TestCase):
    def test_account_browser(self):
        browser=browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        import os
        import re
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'assets').mkdir()
            shutil.copyfile(ROOT/'index.css',root/'assets'/'index.css')
            shutil.copyfile(ROOT/'index-ui.js',root/'assets'/'index-ui.js')
            html=(ROOT/'index.html').read_text(encoding='utf-8')
            html=re.sub(r'<script\b[^>]*>[\s\S]*?</script>','',html)
            html=html.replace('</body>','<script>'+BOOT+'</script><script src="assets/index-ui.js"></script><script>'+CHECK+'</script></body>')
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
                self.assertIn('data-account-test="PASS"',out,out[-3000:])
            finally:
                server.shutdown();server.server_close();thread.join(timeout=5)
