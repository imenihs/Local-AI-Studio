# -*- coding: utf-8 -*-
"""/dev で、AIへの委任の状態を見て取り消せること（AD-02）を実ブラウザで確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

BOOT = r"""
const calls=[],asked=[];window.confirm=m=>{asked.push(m);return true};
const now=Date.now()/1000,row=(id,extra)=>({session_id:id,status:'running',phase:'generating',role:'review',model:'gemma',workspace:'self',title:'依頼 '+id,created_at:now-200,updated_at:now,elapsed_seconds:null,cancel_requested:false,stale:false,partial_answer_chars:3,...extra});
let mode='old',rows=[row('r1'),row('d1',{status:'budget_exceeded',elapsed_seconds:360,title:'<b>長い</b>'+'あ'.repeat(150)})];
window.fetch=async(url,opts={})=>{
 const headers={get:n=>mode==='held'&&n==='X-Error-Code'&&opts.method==='POST'?'APPROVAL_REQUIRED':null};
 const reply=(status,body)=>({ok:status<400,status,headers,json:async()=>structuredClone(body)});
 const path=String(url).split('?')[0];
 if(!/delegations/.test(path)||mode==='old')return reply(404,{detail:'fixture'});
 calls.push((opts.method||'GET')+' '+String(url).split('delegations')[1]);
 if(mode==='denied')return reply(403,{detail:'権限がありません'});
 if(mode==='broken')return reply(200,{sessions:[{}],total:1});
 if(mode==='held'&&opts.method==='POST')return reply(403,{detail:'承認待ちを作りました（番号 12345678）'});
 if(/cancel$/.test(path)){rows[0]={...rows[0],status:'cancelled',elapsed_seconds:201};return reply(200,{session_id:'r1',status:'cancelled',cancelled:true})}
 const id=/delegations\/(\w+)$/.exec(path)?.[1];
 if(id){const r=rows.find(x=>x.session_id===id);return reply(200,{...r,goal:'目的 '+id,acceptance:null,answer:'',partial_answer:'<i>途中</i>',error:null,failure_code:id==='d1'?'deadline_exceeded':r.status==='cancelled'?'cancelled_by_caller':null,unconfirmed:id==='d1'?['a.py: 未確認申告']:[],files:[{path:'a.py',range:null,supplied:true,truncated:true}]})}
 return reply(200,{sessions:rows,total:12});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 try{
 el('autoRefresh').checked=false;await tick();
 await loadDelegations();assert(el('delegationPanel').hidden,'an old server without the API shows nothing');
 mode='ok';await loadDelegations();
 const boxes=()=>[...el('delegations').children],first=boxes()[0],second=boxes()[1];
 assert(el('delegationPanel').offsetParent&&boxes().length===2,'two rows');
 assert(first.textContent.includes('実行中')&&first.textContent.includes('レビュー / gemma / self / 回答を作成中 / 3分'),'state '+first.textContent);
 assert(second.textContent.includes('時間切れ')&&second.textContent.includes('6分')&&!second.querySelector('b'),'ended row '+second.textContent);
 const button=box=>box.querySelector('button');
 assert(!button(first).hidden&&button(second).hidden,'only a running one can be cancelled');
 assert(!el('moreDelegations').hidden,'more rows exist');
 second.open=true;await tick(200);
 assert(second.textContent.includes('決めた時間内に終わりませんでした。 途中までの回答を残しています。'),'reason '+second.textContent);
 assert(second.textContent.includes('a.py（一部だけ）')&&second.textContent.includes('a.py: 未確認申告'),'files');
 assert(second.querySelector('pre').textContent==='<i>途中</i>'&&!second.querySelector('i'),'answer is not HTML');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 // 読み直しても、開いた欄は閉じず、変わらない内容は取り直さない。
 let before=calls.length;await loadDelegations();await tick();
 assert(second.open&&boxes()[1]===second&&calls.length===before+1,'kept open '+calls.slice(before));
 rows[0].stale=true;await loadDelegations();assert(first.textContent.includes('実行中（更新なし）'),'stale');rows[0].stale=false;
 mode='held';first.open=true;await tick();button(first).click();await tick(300);
 assert(el('delegationNote').textContent==='承認待ちを作りました（番号 12345678）','held '+el('delegationNote').textContent);
 assert(!button(first).disabled,'can try again');
 mode='ok';button(first).click();await tick(300);
 assert(asked.length===2&&asked[1].includes('依頼 r1'),'asks with the name');
 assert(el('delegationNote').textContent.includes('取り消しました')&&button(first).hidden&&first.textContent.includes('取り消し済み'),'cancelled '+first.textContent);
 mode='broken';await loadDelegations();assert(el('delegationNote').textContent.includes('前回のままです')&&boxes().length===2,'broken reply keeps the rows');
 mode='denied';await loadDelegations();assert(!boxes().length&&el('delegationNote').textContent.includes('権限がありません'),'nothing is left after losing access');
 mode='ok';rows=[];await loadDelegations();assert(el('delegationNote').hidden&&el('delegationEmpty').offsetParent,'recovers');
 rows=[row('n1')];before=calls.length;el('autoRefresh').checked=true;signedIn=true;delegationReadAt=0;await tick(1300);
 assert(calls.length>before&&boxes().length===1,'reads by itself');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class DelegationsBrowserTest(unittest.TestCase):
    def check(self, size):
        with unittest.mock.patch.object(jobs_page, 'CHECK', CHECK), \
                unittest.mock.patch.object(jobs_page, 'BOOT', BOOT):
            jobs_page.DeletionBrowserTest.check(self, size)

    def test_wide(self):
        self.check('1280,900')

    def test_narrow(self):
        self.check('520,800')


if __name__ == '__main__':
    unittest.main()
