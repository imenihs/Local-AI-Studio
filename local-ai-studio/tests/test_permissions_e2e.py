# -*- coding: utf-8 -*-
"""操作の許可の画面を、実際のアプリと実ブラウザで通す（§79、N-02）。

全部の機能を止めても、同じ画面から元に戻せることを確かめる。設定の保存や
画面の表示が拒否で塞がれると、利用者が設定ファイルを直すしかなくなるため。
"""
import json
import unittest

from tests import test_approvals_api
from tests.live_browser import run_in_browser
from tests.test_remote_browser import browser_path

DRIVE = r"""(async()=>{
if(sessionStorage.done)return;
const lines=[],log=t=>lines.push(t),sleep=ms=>new Promise(r=>setTimeout(r,ms)),q=s=>document.querySelector(s);
async function until(f,name){for(let i=0;i<150;i++){try{const v=f();if(v)return v}catch(e){}await sleep(100)}throw Error('timeout '+name)}
const assert=(v,m)=>{if(!v)throw Error(m)},stage=sessionStorage.stage||'stop';
const pick=(id,v)=>{const e=q(id);e.value=v;e.dispatchEvent(new Event('change',{bubbles:true}));assert(e.value===v,'pick '+id+' '+v)};
const ready=()=>until(()=>!q('#permission-body').hidden&&!q('#permission-reload').disabled,'ready');
const status=async p=>(await fetch(p)).status,save=async()=>{const b=await until(()=>!q('#permission-save').disabled&&q('#permission-save'),'save');b.click();
 await until(()=>q('#permission-result').textContent.startsWith('保存しました'),'saved');await ready()};
let asked=0;window.confirm=()=>{asked++;return true};
addEventListener('error',e=>log('ERR '+e.message));addEventListener('unhandledrejection',e=>log('ERR '+e.reason));
try{
 await ready();
 if(stage==='stop'){
  assert(await status('/api/chats')===200,'chats open');
  // 期限が過ぎた設定は加わらず、理由が出る。
  pick('#permission-scope','operation');pick('#permission-operation','git.push');
  q('#permission-until').value='2020-01-01T00:00';q('#permission-add').click();
  await until(()=>q('#permission-result').textContent.includes('期限が過ぎています'),'past');assert(q('#permission-dirty').hidden,'nothing added');
  q('#permission-until').value='';
  assert(![...q('#permission-operation').options].some(o=>o.value==='service.status'),'status cannot be chosen');
  // 機能のまとめでは「毎回確認」を選べない。選んでいたら「止める」に戻る。
  pick('#permission-effect','confirm');pick('#permission-scope','feature');
  assert(q('#permission-effect [value=confirm]').disabled&&q('#permission-effect').value==='deny','no confirm for features');
  // 対象の種類に合わない操作は選べない。
  pick('#permission-scope','resource');pick('#permission-target','workspace:self');
  assert(![...q('#permission-operation').options].some(o=>o.value==='data.chat_read'),'only targeted operations');
  // 入口ごとの「毎回確認」。
  pick('#permission-scope','principal');pick('#permission-target','service:mcp_key');pick('#permission-effect','confirm');pick('#permission-operation','git.push');
  assert(!q('#permission-confirm-note').hidden,'confirm note');q('#permission-add').click();
  await until(()=>q('#permission-changes').textContent.includes('毎回確認'),'confirm change');
  // 操作ごとの「毎回確認」（§85）。承認を待てない操作は選べない。
  pick('#permission-scope','operation');pick('#permission-effect','confirm');
  assert(![...q('#permission-operation').options].some(o=>o.value==='data.chat_read'),'only approvable operations');
  pick('#permission-operation','model.delegate');q('#permission-add').click();
  await until(()=>q('#permission-changes').children.length===2,'operation confirm');pick('#permission-effect','deny');
  // Gitのブランチ（§80）。リポジトリを選び、名前を書いて止める。
  pick('#permission-scope','branch');assert(q('#permission-target').options.length===1,'one repository');
  assert(q('#permission-target').textContent==='作業フォルダー「project」「self」','both names');
  assert([...q('#permission-names').options].some(o=>o.value==='main'),'branch list');
  assert(!q('#permission-name-field').hidden&&q('#permission-add').disabled,'name required');
  assert(q('#permission-git-note').textContent.includes('送り先のブランチ'),'branch note');
  assert(![...q('#permission-operation').options].some(o=>o.value==='git.log'),'only branch operations');
  pick('#permission-operation','git.push');q('#permission-name').value='main';q('#permission-name').dispatchEvent(new Event('input',{bubbles:true}));
  q('#permission-add').click();await until(()=>q('#permission-changes').textContent.includes('ブランチ「main」'),'branch change');
  pick('#permission-scope','resource');pick('#permission-target','workspace:self');pick('#permission-operation','git.push');
  assert(q('#permission-name-field').hidden,'name hidden');assert(q('#permission-git-note').textContent.includes('同じリポジトリ'),'shared repository note');
  pick('#permission-scope','feature');
  const all=[...q('#permission-target').options].map(o=>o.value);assert(all.length>8,'features');
  for(const [i,f] of all.entries()){pick('#permission-target',f);q('#permission-add').click();
   await until(()=>q('#permission-changes').children.length===i+4&&!q('#permission-add').disabled,'add '+f)}
  await save();assert(await status('/api/chats')===403,'chats stopped');
  assert(q('#permission-rules').querySelectorAll('tbody tr').length===all.length+3,'rules');
  assert(q('#permission-operations').textContent.includes('機能「Git」の全部を止めています'),'reason');
  assert(asked===0,'no dialog');sessionStorage.stage='restore';location.reload();return;
 }
 // 読み込み直した後も、同じ画面から全部を外せる。
 const buttons=()=>[...document.querySelectorAll('[data-permission-rule]')];
 const total=buttons().length;assert(total>10,'kept after reload');
 for(let i=0;i<total;i++){buttons()[i].click();await until(()=>q('#permission-changes').children.length===i+1&&!buttons()[i].disabled,'remove '+i)}
 assert(q('#permission-changes').textContent.includes('できることが増えます'),'loosen note');
 // 1つ戻しても、残りの変更は消えない。
 buttons()[0].click();await until(()=>q('#permission-changes').children.length===total-1&&!buttons()[0].disabled,'undo one');
 buttons()[0].click();await until(()=>q('#permission-changes').children.length===total&&!buttons()[0].disabled,'redo one');
 await save();assert(await status('/api/chats')===200,'chats restored');assert(!buttons().length,'no rules');
 assert(q('#permission-dirty').hidden,'clean');log('E2E PASS');
}catch(e){log('E2E FAIL '+stage+' '+e+' / '+q('#permission-result').textContent);log(q('#permissions').innerText.slice(0,1500))}
sessionStorage.done=1;await fetch('/__done',{method:'POST',body:lines.join('\n')});
})()"""


class PermissionScreenEndToEndTest(unittest.TestCase):
    def test_stop_everything_and_restore_from_the_same_screen(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.login('root', 'admin')
        # ファイルの設定が正本なので、試験用の変更もファイルへ書く。
        local = case.top / 'studio' / 'config.local.json'
        local.write_text(json.dumps({'development': case.dev}),
                         encoding='utf-8')
        log = run_in_browser(self, browser, case.m.app,
                             '/remote#permissions', DRIVE)
        self.assertIn('E2E PASS', log, log)
        self.assertNotIn('ERR ', log)
        saved = json.loads(local.read_text(encoding='utf-8'))
        self.assertEqual([k for k in saved['development']
                          if k.startswith('capability_')], [])


if __name__ == '__main__':
    unittest.main()
