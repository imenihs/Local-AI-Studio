# -*- coding: utf-8 -*-
"""「毎回確認」にしたコミットを、/dev のボタンから承認まで実ブラウザで通す（§88）。"""
import json
import unittest

from tests import test_approvals_api
from tests.live_browser import run_in_browser
from tests.test_remote_browser import browser_path

DRIVE = r"""(async()=>{
const lines=[],log=t=>lines.push(t),sleep=ms=>new Promise(r=>setTimeout(r,ms)),q=s=>document.querySelector(s);
async function until(f,name){for(let i=0;i<150;i++){try{const v=f();if(v)return v}catch(e){}await sleep(100)}throw Error('timeout '+name)}
const assert=(v,m)=>{if(!v)throw Error(m)},head=async()=>(await fetch('/__head')).text();
window.confirm=()=>true;
addEventListener('error',e=>log('ERR '+e.message));addEventListener('unhandledrejection',e=>log('ERR '+e.reason));
try{
 const before=await head();
 q('#gitRefresh').click();await until(()=>q('#gitStatus').textContent.includes('ブランチ: main'),'git');
 q('#gitPaths').value='a.txt';q('#gitMessage').value='画面から';q('#gitCommit').click();
 const card=await until(()=>q('#approvals .approvalCard'),'card');
 const note=q('#gitNote').textContent;
 assert(note.includes('まだ実行していません')&&!note.includes('失敗')&&!note.includes('再実行'),'note '+note);
 assert(await head()===before,'not executed yet');
 assert(card.textContent.includes('コミット（git commit）')&&card.textContent.includes('画面のボタン・API'),'card '+card.textContent);
 const approve=card.querySelector('.approvalApprove');await until(()=>!approve.disabled,'enabled');
 assert(card.querySelector('pre').textContent.includes('+next'),'shows the change');
 approve.click();await until(()=>card.textContent.includes('実行した'),'executed');
 assert(await head()!==before,'executed');log('E2E PASS');
}catch(e){log('E2E FAIL '+e+' / '+q('#gitNote').textContent+' / '+q('#globalError').textContent)}
await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class ScreenApprovalEndToEndTest(unittest.TestCase):
    def test_commit_button_to_approval(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.login('root', 'admin')
        case.dev.update(allow_git_commit=True, capability_operations={
            'git.commit': 'confirm'})
        (case.top / 'a.txt').write_text('next', encoding='utf-8')
        (case.top / 'studio' / 'config.local.json').write_text(
            json.dumps({'development': case.dev}), encoding='utf-8')
        log = run_in_browser(
            self, browser, case.m.app, '/dev', DRIVE,
            replies={'/__head': lambda: case.git('rev-parse', 'HEAD')})
        self.assertIn('E2E PASS', log, log)
        self.assertNotIn('ERR ', log)
        self.assertEqual(case.git('log', '-1', '--format=%s'), '画面から')


if __name__ == '__main__':
    unittest.main()
