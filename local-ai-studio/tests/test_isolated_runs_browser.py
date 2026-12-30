# -*- coding: utf-8 -*-
"""/dev で、裏で動く調査コマンドの状態と出力を見て止められること（AK-01）を実ブラウザで確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

BOOT = r"""
const calls=[],asked=[];window.confirm=m=>{asked.push(m);return true};
const now=Date.now()/1000,row=(id,extra)=>({execution_id:id,status:'running',workspace:'self',candidate_id:null,command:'find '+id,exit_code:null,limit_seconds:1800,elapsed_seconds:200,note:null,created:now-200,...extra});
let mode='old',tail='one\n',rows=[row('r1'),row('d1',{status:'completed',exit_code:2,elapsed_seconds:400,command:'<b>長い</b>'+'あ'.repeat(150)}),row('g1',{status:'refused',elapsed_seconds:null,error:'実行していません: 隔離の条件が成立しません'})];
window.fetch=async(url,opts={})=>{
 const reply=(status,body)=>({ok:status<400,status,headers:{get:()=>null},json:async()=>structuredClone(body)});
 const path=String(url).split('?')[0];
 if(!/isolated-runs/.test(path)||mode==='old')return reply(404,{detail:'fixture'});
 calls.push((opts.method||'GET')+' '+String(url).split('isolated-runs')[1]);
 if(mode==='denied')return reply(403,{detail:'権限がありません'});
 if(mode==='broken')return reply(200,{runs:[{}],total:1});
 if(/cancel$/.test(path)){if(mode==='fail')return reply(500,{detail:'止められません'});rows[0]={...rows[0],status:'cancelled',elapsed_seconds:201,note:'頼まれて止めた。出力は途中まで'};return reply(200,{...rows[0],cancelled:true})}
 const id=/isolated-runs\/(\w+)$/.exec(path)?.[1];
 if(id){
  const r=rows.find(x=>x.execution_id===id),offset=+(/offset=(\d+)/.exec(url)?.[1]||0);
  if(r.status==='running')return reply(200,{...r,stdout_tail:tail,stderr_tail:''});
  if(id==='d1')return reply(200,{...r,output_available:true,stream:'stdout',offset,stdout:offset?'後半':'<i>前半</i>',next_offset:offset?null:8,stderr:offset?'':'警告',source:{not_copied:{'.db':3}}});
  return reply(200,{...r,output_available:false});
 }
 return reply(200,{runs:rows,total:rows.length?12:0});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 try{
 el('autoRefresh').checked=false;await tick();
 await loadCommandRuns();assert(el('commandRunPanel').hidden,'an old server shows nothing');
 mode='ok';await loadCommandRuns();
 const boxes=()=>[...el('commandRuns').children],[first,second,third]=boxes();
 const button=(box,name)=>[...box.querySelectorAll('button')].find(b=>b.textContent===name);
 assert(el('commandRunPanel').offsetParent&&boxes().length===3&&!el('moreCommandRuns').hidden,'rows');
 assert(first.textContent.includes('実行中')&&first.textContent.includes('self / 3分（上限 30分）'),'state '+first.textContent);
 assert(second.textContent.includes('終了コード 2')&&second.querySelector('.badge').classList.contains('needs_review')&&!second.querySelector('b'),'a failing command is not green '+second.textContent);
 assert(!button(first,'取り消し').hidden&&button(second,'取り消し').hidden,'only a running one can be stopped');
 first.open=true;await tick(200);
 assert(first.querySelector('pre').textContent==='one\n','output so far '+first.textContent);
 tail='one\ntwo\n';await loadCommandRuns();await tick(200);
 assert(first.open&&boxes()[0]===first&&first.querySelector('pre').textContent==='one\ntwo\n','grows while open');
 second.open=true;await tick(200);
 assert(second.querySelector('pre').textContent==='<i>前半</i>'&&!second.querySelector('i'),'output is not HTML');
 assert(second.textContent.includes('警告')&&second.textContent.includes('.db 3件'),'errors and files left out');
 button(second,'続きを読む').click();await tick(200);
 assert(second.querySelector('pre').textContent==='<i>前半</i>後半'&&button(second,'続きを読む').hidden,'next page is added');
 let before=calls.length;await loadCommandRuns();await tick(200);
 assert(calls.length===before+2&&second.querySelector('pre').textContent.endsWith('後半'),'an ended one is read once '+calls.slice(before));
 third.open=true;await tick(200);
 assert(third.textContent.includes('始められなかった')&&third.textContent.includes('隔離の条件が成立しません'),'reason '+third.textContent);
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 mode='fail';button(first,'取り消し').click();await tick(300);
 assert(el('commandRunNote').textContent.includes('取り消せませんでした: 止められません')&&!button(first,'取り消し').disabled,'can try again');
 mode='ok';button(first,'取り消し').click();await tick(400);
 assert(asked.length===2&&asked[1].includes('find r1'),'asks with the command');
 assert(el('commandRunNote').textContent.includes('取り消しました')&&button(first,'取り消し').hidden&&first.textContent.includes('取り消し済み'),'cancelled '+first.textContent);
 mode='broken';await loadCommandRuns();assert(el('commandRunNote').textContent.includes('前回のままです')&&boxes().length===3,'broken reply keeps the rows');
 mode='denied';await loadCommandRuns();assert(!boxes().length&&el('commandRunPanel').hidden,'nothing is left after losing access');
 mode='ok';rows=[];await loadCommandRuns();assert(el('commandRunPanel').hidden,'no empty panel');
 rows=[row('n1')];before=calls.length;el('autoRefresh').checked=true;signedIn=true;commandRunReadAt=0;await tick(1300);
 assert(calls.length>before&&boxes().length===1,'reads by itself');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class IsolatedRunsBrowserTest(unittest.TestCase):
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
