# -*- coding: utf-8 -*-
"""/dev のフォームで、ファイルの改名を頼めること（A-02、§105）を実ブラウザで確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

BOOT = r"""
window.confirm=()=>true;
window.fetch=async()=>({ok:false,status:404,headers:{get:()=>null},json:async()=>({detail:'fixture'})});
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 const thrown=f=>{try{f()}catch(e){return e.message}return ''};
 try{
 el('autoRefresh').checked=false;await tick();
 openForm({mode:'patch',goal:'整理',plan:'改名する',acceptance:'動く'});
 const row=el('patchRows').children[0],q=c=>row.querySelector(c),shown=c=>!!q(c).offsetParent;
 assert(shown('.patch-file')&&shown('.patch-old')&&!shown('.patch-from'),'replace is the first choice');
 q('.patch-old').value='書きかけ';
 q('.patch-kind').value='rename';q('.patch-kind').onchange();
 assert(shown('.patch-from')&&!shown('.patch-old')&&!shown('.patch-new'),'only the two names');
 assert(q('.patch-file').parentElement.textContent.includes('新しい名前'),'label');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 q('.patch-file').value='lib/new.py';
 assert(thrown(validateJobForm).includes('元の名前を入力'),'needs the old name');
 q('.patch-from').value='lib/New.py';
 assert(thrown(validateJobForm).includes('大文字と小文字のほかも'),'case only');
 q('.patch-from').value='lib/old.py';
 let r=validateJobForm();
 assert(JSON.stringify([r.files,r.new_files,r.deleted_files,r.patches])===JSON.stringify([[],['lib/new.py'],['lib/old.py'],{'lib/new.py':{from:'lib/old.py',edits:[]}}]),'plain rename '+JSON.stringify(r));
 // 中身も直す。同じ名前を欄に書いてあっても、二重にはしない。
 addPatchRow(el('patchRows'),'lib/new.py','edits','a','b');el('newFiles').value='lib/new.py';el('deletedFiles').value='lib/old.py';
 r=validateJobForm();
 assert(r.new_files.length===1&&r.deleted_files.length===1&&r.patches['lib/new.py'].edits[0].new==='b','rename and edit '+JSON.stringify(r));
 addPatchRow(el('patchRows'),'lib/new.py','rename','','','lib/other.py');
 assert(thrown(validateJobForm).includes('改名は1件だけ'),'one origin');
 // 開発計画でも同じに書け、読み込み直しても残る。
 const box=addWorkflowStep({goal:'g',mode:'patch',plan:'p',acceptance:'a',patches:{'b.py':{from:'a.py',edits:[{old:'x',new:'y'}]}}});
 box.previousElementSibling?.remove();el('workflowTitle').value='計画';
 const s=validateWorkflowRequest().steps[0];
 assert(JSON.stringify([s.new_files,s.deleted_files,s.patches])===JSON.stringify([['b.py'],['a.py'],{'b.py':{from:'a.py',edits:[{old:'x',new:'y'}]}}]),'workflow '+JSON.stringify(s));
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class RenameFormBrowserTest(unittest.TestCase):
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
