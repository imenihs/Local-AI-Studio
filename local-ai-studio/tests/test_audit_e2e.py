# -*- coding: utf-8 -*-
"""監査ログの画面を、実際のアプリと実ブラウザで通す（§83、M-03）。

ログインの失敗と成功、利用者の追加が、画面の検索から日本語で読めることを
確かめる。画面のscriptもAPIも差し替えない。
"""
import unittest

from fastapi.testclient import TestClient

from tests import test_approvals_api
from tests.live_browser import run_in_browser
from tests.test_remote_browser import browser_path

DRIVE = r"""(async()=>{
const lines=[],log=t=>lines.push(t),sleep=ms=>new Promise(r=>setTimeout(r,ms)),q=s=>document.querySelector(s);
async function until(f,name){for(let i=0;i<150;i++){try{const v=f();if(v)return v}catch(e){}await sleep(100)}throw Error('timeout '+name)}
const assert=(v,m)=>{if(!v)throw Error(m)};
const rows=()=>[...document.querySelectorAll('#audit-entries tr')].slice(1).map(r=>[...r.cells].map(c=>c.textContent));
const search=async()=>{q('#audit-result').textContent='';q('#audit-search').click();await until(()=>q('#audit-result').textContent.startsWith('全')&&!q('#audit-search').disabled,'search')};
addEventListener('error',e=>log('ERR '+e.message));addEventListener('unhandledrejection',e=>log('ERR '+e.reason));
try{
 await until(()=>rows().length,'first load');
 q('#audit-source').value='access';await search();
 const all=rows();
 assert(all.every(r=>r[1]==='ログイン・利用者'),'only access');
 assert(all[0][3]==='ログイン（login）'&&all[0][7]==='成功（succeeded）'&&all[0][4]==='root','login on top: '+all[0]);
 assert(all[0][5].includes('root / 直接 127.0.0.1'),'who and where: '+all[0][5]);
 q('#audit-event').value='refused';await search();
 assert(rows().length===1&&rows()[0][4]==='（登録の無い名前）','refused: '+rows());
 assert(!q('#audit-entries').textContent.includes('typed-secret'),'typed text is not kept');
 q('#audit-event').value='';q('#audit-q').value='利用者の追加';await search();
 assert(rows().length>=1&&rows().every(r=>r[3]==='利用者の追加（user_created）'),'japanese word');
 q('#audit-source').value='remote';await search();
 assert(!rows().length&&q('#audit-entries').textContent.includes('種類を「すべて」'),'empty state');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 log('E2E PASS');
}catch(e){log('E2E FAIL '+e+' / '+q('#audit-result').textContent);log(q('#audit').innerText.slice(0,1500))}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class AuditScreenEndToEndTest(unittest.TestCase):
    def test_login_and_user_changes_are_readable(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.login('root', 'admin')
        with TestClient(case.m.app) as c:
            self.assertEqual(c.post('/api/auth/login', json={
                'username': 'typed-secret', 'password': 'x'}).status_code, 401)
        log = run_in_browser(self, browser, case.m.app, '/remote#audit',
                             DRIVE)
        self.assertIn('E2E PASS', log, log)
        self.assertNotIn('ERR ', log)


if __name__ == '__main__':
    unittest.main()
