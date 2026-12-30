# -*- coding: utf-8 -*-
"""/dev でファイルを消す候補（A-02）と、指示書の判断（G-03）を実ブラウザで確かめる。"""
import re
import unittest
import unittest.mock

from tests import test_approvals_browser as harness

BOOT = r"""
const calls=[],asked=[];window.confirm=m=>{asked.push(m);return true};
const row={id:'a',status:'needs_review',stage:'awaiting local review',goal:'整理',category:'awaiting_review',category_label:'承認待ち（真）',disposable:false,created:1,updated:1,error:null,mode:'patch',data_corrupt:[]};
const full={...row,request:{goal:'整理',mode:'patch',files:['c.py'],new_files:['c.py'],deleted_files:['a.py'],instruction_decisions:[{id:'aaaaaaaaaaaa',decision:'下の階層に従う'}]},result:{files:['a.py','c.py'],deleted_files:['a.py'],diff_hash:'h',source_revision:'0123456789abcdef',project_instruction_decisions:[{id:'aaaaaaaaaaaa',detail:'タブの矛盾',decision:'下の階層に従う'}],project_instruction_unresolved:[{id:'aaaaaaaaaaaa',detail:'タブの矛盾'},{id:'bbbbbbbbbbbb',detail:'内容の違う指示書'}]},steps:[],promotion:null,rejection:null,outdated:false,next_action:'n'};
window.fetch=async(url,opts={})=>{
 const reply=(status,body)=>({ok:status<400,status,json:async()=>structuredClone(body)});
 const path=String(url).split('?')[0];
 if(opts.method==='POST')calls.push([path,JSON.parse(opts.body)]);
 if(/\/diff$/.test(path))return reply(200,{offset:0,total_chars:9,next_offset:null,text:'--- a/a.py',complete:true,status:'needs_review'});
 if(/\/promote$/.test(path))return reply(400,{detail:'ここでは反映しない'});
 if(/dev\/jobs\/a$/.test(path))return reply(200,full);
 if(/dev\/jobs$/.test(path))return opts.method==='POST'?reply(202,{id:'a',status:'queued'}):reply(200,[row]);
 return reply(404,{detail:'fixture'});
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 const posts=()=>calls.filter(c=>/dev\/jobs$/.test(c[0]));
 try{
 el('autoRefresh').checked=false;await tick();
 openForm();el('goal').value='整理';el('mode').value='auto';el('mode').dispatchEvent(new Event('change'));
 assert(!el('deletedFiles').offsetParent,'hidden outside patch mode');
 el('mode').value='patch';el('mode').dispatchEvent(new Event('change'));
 assert(el('deletedFiles').offsetParent,'shown in patch mode');
 el('plan').value='p';el('acceptance').value='a';
 el('files').value='A.py';el('deletedFiles').value='a.py';el('jobForm').requestSubmit();await tick();
 assert(!posts().length&&el('deletedFiles').getAttribute('aria-invalid')==='true','same name twice is stopped');
 el('files').value='';el('instructionDecisions').value='下の階層に従う';el('jobForm').requestSubmit();await tick();
 assert(!posts().length&&el('instructionDecisions').getAttribute('aria-invalid')==='true','a decision needs its number');
 el('instructionDecisions').value='[aaaaaaaaaaaa] ： 下の階層に従う';el('jobForm').requestSubmit();await tick(200);
 assert(JSON.stringify(posts()[0]?.[1].instruction_decisions)==='[{"id":"aaaaaaaaaaaa","decision":"下の階層に従う"}]','decision is sent '+el('formStatus').textContent);
 assert(posts()[0][1].confirm===true,'pressing the button is the confirmation');
 assert(posts().length===1&&posts()[0][1].deleted_files.join()==='a.py'&&!posts()[0][1].files.length,'sends only the deletion '+el('formStatus').textContent);
 await selectJob('a').catch(()=>{});await tick();
 assert(el('jobMeta').textContent.includes('基準コミット: 01234567'),'base commit');
 assert(el('jobNotice').textContent.includes('指示書の判断: タブの矛盾 → 下の階層に従う')&&el('jobNotice').textContent.split('タブの矛盾').length===2&&el('jobNotice').textContent.includes('指示書の注意: 内容の違う指示書'),'approver sees the decision '+el('jobNotice').textContent);
 el('promoteJob').click();await tick(200);el('promoteJob').click();await tick(200);
 assert(asked.some(m=>m.includes('消すファイル: a.py')),'confirmation names the deletion '+asked);
 openForm(full.request,'a');assert(el('deletedFiles').value==='a.py'&&el('instructionDecisions').value==='aaaaaaaaaaaa: 下の階層に従う','kept when retrying');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class DeletionBrowserTest(unittest.TestCase):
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
