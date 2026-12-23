# -*- coding: utf-8 -*-
"""/dev の「反映を元に戻す」（A-02）を実ブラウザで操作して確かめる。APIはfixture。"""
import re
import unittest
import unittest.mock

from tests import test_approvals_browser as harness

BOOT = r"""
const calls=[];let answer='ok',agree=true;window.confirm=m=>{calls.push(['confirm',m]);return agree};
const job=(id,extra={})=>({id,status:'needs_review',stage:'awaiting local review',goal:'目標 '+id,category:'awaiting_review',category_label:'承認待ち（真）',disposable:false,created:1,updated:1,error:null,mode:'direct',data_corrupt:[],...extra});
const store={a:job('a'),b:job('b',{category:'integrated',category_label:'統合済み',promotion:{status:'promoted',changed:['x.py','y.py']}}),c:job('c',{category:'recovery_required',category_label:'要復旧（反映が途中）',promotion:{status:'recovery_required',changed:['z.py']}})};
const detailOf=j=>({...j,request:{goal:j.goal,mode:'direct',files:['x.py']},result:{files:['x.py'],diff_hash:'h'},steps:[],promotion:j.promotion||null,rejection:null,outdated:false,next_action:'n'});
window.fetch=async(url,opts={})=>{
 const reply=(status,body)=>({ok:status<400,status,json:async()=>structuredClone(body)});
 const path=String(url).split('?')[0];
 let m=path.match(/dev\/jobs\/([^/]+)\/rollback$/);
 if(m){calls.push(['rollback',m[1],JSON.parse(opts.body)]);if(answer==='refuse')return reply(400,{detail:'反映の後に変更されたファイルがあるため、元に戻せません: x.py'});if(answer==='odd')return reply(200,{});Object.assign(store[m[1]],{category:'awaiting_review',category_label:'承認待ち（真）',promotion:{status:'rolled_back',changed:store[m[1]].promotion.changed}});return reply(200,{rolled_back:true,detail:'元のファイルに戻しました'})}
 m=path.match(/dev\/jobs\/([^/]+)$/);if(m)return reply(200,detailOf(store[m[1]]));
 if(/dev\/jobs$/.test(path))return reply(200,Object.values(store));
 return reply(404,{detail:'fixture'});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=80)=>new Promise(r=>setTimeout(r,ms));
 const sent=()=>calls.filter(c=>c[0]==='rollback').length;
 try{
 el('autoRefresh').checked=false;await tick();await loadJobs();
 const open=async id=>{await selectJob(id).catch(()=>{});await tick()};
 await open('a');assert(el('rollbackJob').hidden,'nothing to undo before promotion');
 await open('c');
 assert(!el('rollbackJob').hidden&&!el('rollbackJob').disabled,'recovery offers undo');
 assert(el('page').textContent.includes('要復旧 1'),'counted');
 assert(el('promoteJob').disabled&&el('rejectJob').disabled&&el('extendJob').disabled&&el('promoteJob').title.includes('反映を元に戻す'),'undo comes first');
 await open('b');assert(!el('rollbackJob').hidden&&el('promoteJob').disabled,'promoted can be undone');
 agree=false;el('rollbackJob').click();await tick();
 assert(sent()===0&&calls.at(-1)[1].includes('x.py, y.py'),'cancel sends nothing and names the files');
 agree=true;answer='refuse';el('rollbackJob').click();await tick(150);
 assert(sent()===1&&el('promoteStatus').textContent.includes('元に戻していません')&&el('promoteStatus').textContent.includes('x.py')&&el('promoteStatus').className.includes('error'),'refusal is shown');
 assert(!el('rollbackJob').disabled&&!el('rollbackJob').hidden,'can retry after a refusal');
 answer='odd';el('rollbackJob').click();await tick(150);
 assert(el('promoteStatus').textContent.includes('確認できませんでした'),'unreadable answer is not success');
 answer='ok';el('rollbackJob').click();el('rollbackJob').click();await tick(250);
 assert(sent()===3,'double click sends once '+sent());
 assert(el('rollbackJob').hidden&&!el('promoteJob').disabled,'after undo it can be promoted again');
 assert(el('promoteStatus').textContent.includes('元のファイルに戻しました'),'result stays visible: '+el('promoteStatus').textContent);
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class RollbackBrowserTest(unittest.TestCase):
    def check(self, size):
        # 承認カードの試験と同じ起動方法を使い、差し込むスクリプトだけ替える。
        page = (harness.ROOT / 'dev.html').read_text(encoding='utf-8')
        scripts = ''.join(re.findall(
            r'<script src="static/(?!approvals)[^"]+"></script>', page))
        with unittest.mock.patch.object(harness, 'BOOT', BOOT), \
                unittest.mock.patch.object(
                    harness, 'CHECK', '</script>' + scripts
                    + '<script>' + CHECK):
            harness.ApprovalBrowserTest.check(self, 'dev.html', size)

    def test_wide(self):
        self.check('1280,900')

    def test_narrow(self):
        self.check('520,800')


if __name__ == '__main__':
    unittest.main()
