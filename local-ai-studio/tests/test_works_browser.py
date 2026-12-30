# -*- coding: utf-8 -*-
"""/dev の「作業」で、まとめて頼む・見る・止める・続きを頼めること（AD-02・I-03）を実ブラウザで確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

BOOT = r"""
const calls=[],asked=[];window.confirm=m=>{asked.push(m);return true};
const now=Date.now()/1000,row=(id,extra)=>({work_id:id,status:'ended',goal:'目的 '+id,acceptance:null,workspace:'self',source:'mcp',chat_id:null,stopped_by:null,http_request_id:null,created:now-200,updated:now,budget:{limit_seconds:null,used_seconds:30,reserved_seconds:0,remaining_seconds:null},running:0,total:1,...extra});
const item=(kind,id,group,extra)=>({kind,id,label:kind+' の内容',workspace:'self',status:group,group,detail:null,created:now-100,used_seconds:group==='running'?null:12,limit_seconds:450,...extra});
let mode='old',works=[row('w1',{status:'running',running:1,total:2,budget:{limit_seconds:3600,used_seconds:12,reserved_seconds:450,remaining_seconds:3138}}),row('w2',{goal:'<b>長い</b>'+'あ'.repeat(150),source:'chat'}),row('w3',{status:'awaiting_review'})];
const items={w1:[item('delegation','s1','done'),item('command','c1','running')],w2:[item('delegation','s2','done',{label:'<i>x</i>'})],w3:[item('job','j1','review')]};
const next={w1:{session_id:'s1',parent_job_id:null},w2:{session_id:'s2',parent_job_id:null},w3:{session_id:null,parent_job_id:'j1'}};
window.fetch=async(url,opts={})=>{
 const reply=(status,body)=>({ok:status<400,status,headers:{get:()=>null},json:async()=>structuredClone(body)});
 const path=String(url).split('?')[0],data=opts.body?JSON.parse(opts.body):null,method=opts.method||'GET';
 if(!/works|delegate$|dev\/jobs$|delegations\/s|isolated-runs\/c/.test(path)||mode==='old')return reply(404,{detail:'fixture'});
 if(method==='POST'||/works$/.test(path))calls.push([method,path.replace('/api/v1/',''),data]);
 if(/delegate$/.test(path))return mode==='failstart'?reply(400,{detail:'始められない理由'}):reply(200,{session_id:'s9',status:'running'});
 if(/dev\/jobs$/.test(path))return reply(202,{id:'j9',status:'queued'});
 if(/delegations\/s/.test(path))return reply(200,{session_id:'s1',status:'complete',answer:'<u>答え</u>'});
 if(/isolated-runs\/c/.test(path))return reply(200,{execution_id:'c1',status:'running',stdout_tail:'途中\n'});
 if(mode==='denied')return reply(403,{detail:'権限がありません'});
 if(mode==='broken')return reply(200,{works:[{}],total:1});
 const m=/works\/(\w+)(?:\/(\w+))?$/.exec(path);
 if(!m){
  if(method==='POST'){works.unshift(row('n'+works.length,{goal:data.goal,source:'screen',status:'empty',total:0}));items[works[0].work_id]=[];next[works[0].work_id]={session_id:null,parent_job_id:null};return reply(201,{...works[0],items:[],next:{}})}
  return reply(200,{works,total:works.length?12:0});
 }
 const i=works.findIndex(w=>w.work_id===m[1]);
 if(m[2]==='cancel'){
  if(mode==='fail')return reply(500,{detail:'止められません'});
  const left=mode==='slow';works[i]={...works[i],status:left?'stopping':'stopped',stopped_by:'person',running:left?1:0,updated:now+1};
  if(!left)items.w1[1]=item('command','c1','stopped');
  return reply(200,{...works[i],items:items[m[1]],next:next[m[1]],stopped_items:[{kind:'command',id:'c1',status:left?'running':'cancelled',stopped:!left}]});
 }
 if(m[2]==='reopen')works[i]={...works[i],status:'unfinished',stopped_by:null,updated:now+2};
 if(m[2]==='budget')works[i]={...works[i],updated:now+3,budget:{...works[i].budget,limit_seconds:data.budget_seconds,remaining_seconds:data.budget_seconds}};
 return reply(200,{...works[i],items:items[m[1]],next:next[m[1]]});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 const posts=()=>calls.filter(c=>c[0]==='POST'),last=()=>posts().at(-1),same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
 try{
 el('autoRefresh').checked=false;await tick();
 await loadWorks();assert(el('workPanel').hidden,'an old server shows nothing');
 mode='ok';await loadWorks();
 const boxes=()=>[...el('works').children],[first,second,third]=boxes();
 const button=(box,name)=>[...box.querySelectorAll('button')].find(b=>b.textContent===name);
 assert(el('workPanel').offsetParent&&boxes().length===3&&!el('moreWorks').hidden,'rows');
 assert(first.textContent.includes('実行中')&&first.textContent.includes('外部のAI / 2件（実行中 1件） / 使った時間 12秒 / 上限 60分'),'summary '+first.textContent);
 assert(!second.querySelector('b'),'a goal is not HTML');
 first.open=true;await tick(200);
 assert(first.textContent.includes('上限 60分 / 使った 12秒 / 実行中の分 最長 8分 / 残り 52分'),'time '+first.textContent);
 assert(first.querySelectorAll('.workItem').length===2,'items');
 button(first,'回答を見る').click();await tick(200);
 assert(first.querySelector('.workItem pre').textContent==='<u>答え</u>'&&!first.querySelector('u'),'answer is not HTML');
 button(first,'出力を見る').click();await tick(200);
 assert(first.querySelectorAll('.workItem pre')[1].textContent==='途中\n','output so far');
 assert(first.textContent.includes('前の結果を引き継ぐ')&&first.querySelector('.inline').offsetParent,'can carry the last answer');
 const [prompt,files]=first.querySelectorAll('.delegationAfter textarea'),kind=first.querySelector('select');
 button(first,'この作業で頼む').click();await tick();
 assert(!posts().length&&prompt.getAttribute('aria-invalid')==='true'&&el('workNote').textContent==='頼むことを書いてください','an empty request is stopped');
 prompt.value='続き';button(first,'この作業で頼む').click();await tick(300);
 assert(same(last(),['POST','delegate',{role:'general',prompt:'続き',workspace:'self',async_mode:true,work_id:'w1',session_id:'s1'}]),'carries on '+JSON.stringify(last()));
 assert(prompt.value===''&&el('workNote').textContent.includes('始めました'),'told');
 kind.value='job';kind.onchange();prompt.value='直す';
 assert(!first.querySelector('.inline').offsetParent,'no candidate to carry');
 let count=posts().length;button(first,'この作業で頼む').click();await tick();
 assert(posts().length===count&&files.getAttribute('aria-invalid')==='true','a change needs its files');
 files.value='a.py\n b.py ';button(first,'この作業で頼む').click();await tick(300);
 assert(same(last(),['POST','dev/jobs',{goal:'直す',files:['a.py','b.py'],workspace:'self',mode:'auto',confirm:true,work_id:'w1'}]),'a job '+JSON.stringify(last()));
 third.open=true;await tick(200);
 assert(third.textContent.includes('「ジョブを開く」で差分を確認してください'),'what to do with a candidate');
 const limit=first.querySelector('input[type=number]');assert(limit.value==='60','limit in minutes '+limit.value);
 count=posts().length;limit.value='1.5';button(first,'上限を変える').click();await tick();
 assert(posts().length===count&&el('workNote').textContent.includes('1〜1440の整数'),'a wrong limit is stopped');
 limit.value='';button(first,'上限を変える').click();await tick(300);
 assert(same(last(),['POST','dev/works/w1/budget',{budget_seconds:null}])&&first.textContent.includes('（上限なし）'),'limit removed '+first.textContent);
 mode='fail';button(first,'すべて止める').click();await tick(300);
 assert(el('workNote').textContent.includes('止められません')&&!button(first,'すべて止める').disabled,'can try again');
 mode='slow';button(first,'すべて止める').click();await tick(300);
 assert(el('workNote').textContent.includes('まだ動いているものが1件')&&first.textContent.includes('停止中')&&!button(first,'すべて止める').hidden,'not told as stopped '+el('workNote').textContent);
 mode='ok';button(first,'すべて止める').click();await tick(300);
 assert(asked.length===3&&asked[0].includes('目的 w1')&&el('workNote').textContent.includes('を止めました'),'asks and tells');
 assert(button(first,'すべて止める').hidden&&!prompt.offsetParent&&first.textContent.includes('「再開できるようにする」を押してください'),'a stopped one takes no request '+first.textContent);
 button(first,'再開できるようにする').click();await tick(300);
 assert(prompt.offsetParent&&button(first,'再開できるようにする').hidden,'open again');
 el('workNew').open=true;el('workGoal').value='新しい目的';el('workAcceptance').value='根拠を書く';el('workLimit').value='30';
 count=posts().length;el('workForm').requestSubmit();await tick(400);
 assert(same(posts().slice(count),[['POST','dev/works',{goal:'新しい目的',workspace:'self',acceptance:'根拠を書く',budget_seconds:1800}],['POST','delegate',{role:'general',prompt:'新しい目的',workspace:'self',async_mode:true,work_id:'n3',acceptance:'根拠を書く'}]]),'new work '+JSON.stringify(posts().slice(count)));
 assert(!el('workNew').open&&boxes().length===4&&boxes()[1]===first&&first.open,'listed first, the open one stays');
 mode='failstart';el('workNew').open=true;el('workGoal').value='失敗する';el('workForm').requestSubmit();await tick(500);
 const made=boxes()[0];
 assert(el('workNote').textContent.includes('中身を始められませんでした: 始められない理由')&&made.open&&made.querySelector('textarea').value==='失敗する','asks again inside the same work '+el('workNote').textContent);
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 mode='broken';await loadWorks();assert(el('workNote').textContent.includes('前回のままです')&&boxes().length===5,'broken reply keeps the rows');
 mode='denied';await loadWorks();assert(!boxes().length&&el('workPanel').hidden,'nothing is left after losing access');
 mode='ok';works=[];await loadWorks();assert(!el('workPanel').hidden&&!el('workEmpty').hidden,'can start the first one');
 works=[row('z1')];count=calls.length;el('autoRefresh').checked=true;signedIn=true;workReadAt=0;await tick(1300);
 assert(calls.length>count&&boxes().length===1,'reads by itself');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class WorksBrowserTest(unittest.TestCase):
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
