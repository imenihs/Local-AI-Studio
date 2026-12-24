# -*- coding: utf-8 -*-
"""作成中の候補の差分の見せ方（§98）を実ブラウザで確かめる。APIはfixture。

途中の差分を見ただけで、完成した差分を見たことにしない。
"""
import re
import unittest
import unittest.mock

from tests import test_approvals_browser as harness

BOOT = r"""
const calls=[];window.confirm=m=>{calls.push(['confirm',m]);return false};
let state='running',body='';
const detailOf=()=>({id:'a',status:state,stage:'s',goal:'目標',category:state==='running'?'running':'awaiting_review',category_label:'',disposable:false,created:1,updated:1,error:null,mode:'direct',data_corrupt:[],request:{goal:'目標',mode:'direct',files:['x.py']},result:state==='running'?null:{files:['x.py'],diff_hash:'h'},steps:[],promotion:null,rejection:null,outdated:false,next_action:'n'});
window.fetch=async url=>{
 const reply=(status,b)=>({ok:status<400,status,json:async()=>structuredClone(b)});
 const path=String(url).split('?')[0];
 if(/dev\/jobs\/a\/diff$/.test(path)){calls.push(['diff']);return reply(200,{offset:0,total_chars:body.length,next_offset:null,text:body,complete:state==='needs_review',status:state})}
 if(/dev\/jobs\/a$/.test(path))return reply(200,detailOf());
 if(/dev\/jobs$/.test(path))return reply(200,[detailOf()]);
 return reply(404,{detail:'fixture'});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=80)=>new Promise(r=>setTimeout(r,ms));
 const count=k=>calls.filter(c=>c[0]===k).length;
 try{
 el('autoRefresh').checked=false;await tick();await loadJobs();
 await selectJob('a').catch(()=>{});await tick();
 el('loadDiff').click();await tick(150);
 assert(el('diffNote').textContent.includes('候補を作っている途中です'),'empty: '+el('diffNote').textContent);
 assert(el('saveDiff').disabled,'nothing to save');
 body='--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+途中\n';
 el('loadDiff').click();await tick(150);
 assert(el('diffNote').textContent.includes('作成中の途中経過'),'partial: '+el('diffNote').textContent);
 // 同じジョブを選んだまま完成する。
 state='needs_review';body=body.replace('途中','完成');
 renderDetail(detailOf());await tick();
 assert(!el('promoteJob').disabled,'finished job can be promoted');
 const before=count('diff');el('promoteJob').click();await tick(200);
 assert(count('diff')===before+1&&count('confirm')===0,'final diff is fetched before asking');
 assert(el('diffText').textContent.includes('完成'),'final diff is shown');
 assert(el('diffNote').textContent.includes('完了候補'),'final: '+el('diffNote').textContent);
 el('promoteJob').click();await tick(200);
 assert(count('confirm')===1&&count('diff')===before+1,'then it asks');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class DiffProgressBrowserTest(unittest.TestCase):
    def test_partial_diff_does_not_count_as_reviewed(self):
        page = (harness.ROOT / 'dev.html').read_text(encoding='utf-8')
        scripts = ''.join(re.findall(
            r'<script src="static/(?!approvals)[^"]+"></script>', page))
        with unittest.mock.patch.object(harness, 'BOOT', BOOT), \
                unittest.mock.patch.object(
                    harness, 'CHECK', '</script>' + scripts
                    + '<script>' + CHECK):
            harness.ApprovalBrowserTest.check(self, 'dev.html', '1280,900')


if __name__ == '__main__':
    unittest.main()
