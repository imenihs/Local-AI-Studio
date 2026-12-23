# -*- coding: utf-8 -*-
"""/dev の開発計画で、消すファイルと指示書の判断を送れることを実ブラウザで確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 const posts=()=>calls.filter(c=>/dev\/workflows$/.test(c[0]));
 const plan={id:'w1',title:'計画',status:'completed',completed_steps:1,total_steps:1,steps:[{goal:'整理',mode:'patch',deleted_files:['a.py']}],state:{stages:[]}};
 const old=window.fetch;window.fetch=async(url,opts={})=>{
  const path=String(url).split('?')[0];
  if(!/dev\/workflows/.test(path))return old(url,opts);
  if(opts.method==='POST'){calls.push([path,JSON.parse(opts.body)]);return {ok:true,status:202,json:async()=>({id:'w1',status:'queued'})}}
  return {ok:true,status:200,json:async()=>structuredClone(/w1$/.test(path)?plan:[plan])};
 };
 try{
 el('autoRefresh').checked=false;await tick();
 el('workflowPanel').hidden=false;el('workflowForm').closest('details').open=true;
 const box=el('workflowSteps').querySelector('.workflow-step'),f=c=>box.querySelector(c);
 assert(f('.wf-deleted-files').offsetParent,'the field is visible');
 el('workflowTitle').value='計画';f('.wf-goal').value='整理';f('.wf-workspace').value='self';
 f('.wf-plan').value='p';f('.wf-acceptance').value='a';f('.wf-deleted-files').value='a.py';
 const send=async()=>{el('workflowForm').requestSubmit();await tick(200)};
 f('.wf-mode').value='direct';await send();assert(!posts().length,'direct cannot delete');
 f('.wf-mode').value='patch';f('.wf-fallback-mode').value='direct';await send();assert(!posts().length,'fallback cannot be direct');
 f('.wf-fallback-mode').value='';el('workflowDecisions').value='下の階層に従う';await send();
 assert(!posts().length&&el('workflowDecisions').getAttribute('aria-invalid')==='true','a decision needs its number');
 el('workflowDecisions').value='aaaaaaaaaaaa: 下の階層に従う';await send();
 const sent=posts()[0]?.[1];
 assert(posts().length===1&&sent.steps[0].deleted_files.join()==='a.py'&&JSON.stringify(sent.steps[0].patches)==='{}','sends the deletion '+JSON.stringify(sent));
 assert(JSON.stringify(sent.instruction_decisions)==='[{"id":"aaaaaaaaaaaa","decision":"下の階層に従う"}]','sends the decision');
 assert(el('workflowStages').textContent.includes('消すファイル: a.py'),'the table names the deletion');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class WorkflowDeletionBrowserTest(unittest.TestCase):
    def check(self, size):
        with unittest.mock.patch.object(jobs_page, 'CHECK', CHECK):
            jobs_page.DeletionBrowserTest.check(self, size)

    def test_wide(self):
        self.check('1280,900')

    def test_narrow(self):
        self.check('520,800')


if __name__ == '__main__':
    unittest.main()
