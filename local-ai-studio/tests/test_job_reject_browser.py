# -*- coding: utf-8 -*-
"""/dev の却下フォーム（§77）を実ブラウザで操作して確かめる。APIはfixture。"""
import re
import unittest
import unittest.mock

from tests import test_approvals_browser as harness

BOOT = r"""
const calls=[];let failReject=false;window.confirm=()=>true;
const job=(id,extra={})=>({id,status:'needs_review',stage:'awaiting local review',goal:'目標 '+id,category:'awaiting_review',category_label:'承認待ち（真）',disposable:false,created:1,updated:1,error:null,mode:'direct',data_corrupt:[],...extra});
const store={a:job('a'),b:job('b'),c:job('c',{category:'outdated',category_label:'古い候補（反映不可）',outdated:true})};
const detailOf=j=>({...j,request:{goal:j.goal,mode:'direct',files:['x.py']},result:{files:['x.py'],diff_hash:'h'},steps:[],promotion:null,rejection:j.rejection||null,outdated:!!j.outdated,next_action:'n'});
window.fetch=async(url,opts={})=>{
 const reply=(status,body)=>({ok:status<400,status,json:async()=>structuredClone(body)});
 const path=String(url).split('?')[0];
 if(opts.method==='POST')calls.push([path,JSON.parse(opts.body)]);
 let m=path.match(/dev\/jobs\/([^/]+)\/reject$/);
 if(m){if(failReject)return reply(400,{detail:'却下できません'});const reason=JSON.parse(opts.body).reason;Object.assign(store[m[1]],{category:'rejected',category_label:'却下済み',disposable:true,rejection:{reason}});return reply(200,{id:m[1],status:'rejected',reason})}
 m=path.match(/dev\/jobs\/([^/]+)$/);if(m)return reply(200,detailOf(store[m[1]]));
 if(/dev\/jobs$/.test(path))return reply(200,Object.values(store));
 return reply(404,{detail:'fixture'});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=60)=>new Promise(r=>setTimeout(r,ms));
 try{
 el('autoRefresh').checked=false;await tick();
 await loadJobs();assert(el('page').textContent.includes('承認待ち 2 / 古い候補 1'),'counts '+el('page').textContent);
 const open=async id=>{await selectJob(id).catch(()=>{});await tick()};
 await open('c');
 assert(el('promoteJob').disabled&&el('promoteJob').title.includes('元のファイルが変わ'),'outdated cannot be promoted');
 assert(el('extendJob').disabled&&!el('rejectJob').disabled,'outdated can only be rejected');
 await open('a');
 assert(!el('promoteJob').disabled&&!el('extendJob').disabled&&!el('rejectJob').disabled,'awaiting enabled');
 el('rejectJob').click();assert(!el('rejectForm').hidden&&document.activeElement===el('rejectReason'),'form opens with focus');
 el('rejectReason').value='途中の理由';await open('b');
 assert(el('rejectForm').hidden&&el('rejectReason').value==='','reason does not move to another job');
 await open('a');el('rejectJob').click();el('rejectReason').value='   ';
 el('rejectForm').requestSubmit();await tick();
 assert(!calls.length&&el('rejectStatus').textContent.includes('入力'),'blank reason is not sent');
 failReject=true;el('rejectReason').value='型が違う';el('rejectForm').requestSubmit();await tick();
 assert(el('rejectStatus').textContent.includes('却下できません')&&el('rejectReason').value==='型が違う','failure keeps the input');
 assert(!el('promoteJob').disabled,'still decidable after a failure');
 failReject=false;el('rejectForm').requestSubmit();el('rejectForm').requestSubmit();await tick(200);
 const sent=calls.filter(c=>c[0].endsWith('/a/reject'));
 assert(sent.length===2&&sent[1][1].reason==='型が違う','double submit sends once '+sent.length);
 assert(el('rejectForm').hidden&&el('rejectJob').disabled&&el('rejectJob').textContent==='却下済み','closed after recording');
 assert(el('promoteJob').disabled&&!el('extendJob').disabled,'rejected can be inherited, not promoted');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class RejectFormBrowserTest(unittest.TestCase):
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
