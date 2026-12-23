# -*- coding: utf-8 -*-
"""/dev で、壊れた・読めない記録ファイルのことが分かるのを実ブラウザで確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=100)=>new Promise(r=>setTimeout(r,ms));
 try{
 el('autoRefresh').checked=false;await tick();
 const note=el('recordNote'),ok={file:'work-sessions.json',corrupt_quarantined:[],start_error:null};
 renderRecordNote(undefined);assert(note.hidden,'an old server without the field shows nothing');
 renderRecordNote({work_sessions:ok});assert(note.hidden,'healthy records show nothing');
 renderRecordNote({work_sessions:ok,delegation_sessions:{file:'delegation-sessions.json',corrupt_quarantined:['delegation-sessions.corrupt-1-<b>x</b>.json'],start_error:null}});
 assert(note.offsetParent,'the note is visible');
 assert(note.textContent.includes('委任の記録が壊れていたため、1件を退避しました: runtime/delegation-sessions.corrupt-1-<b>x</b>.json'),'names the file '+note.textContent);
 assert(!note.querySelector('b'),'the name is not read as HTML');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 renderRecordNote({work_sessions:{...ok,start_error:'PermissionError: Permission denied'}});
 assert(note.textContent.includes('作業の記録（runtime/work-sessions.json）を起動時に読めませんでした'),'tells what to close');
 renderRecordNote({work_sessions:ok});assert(note.hidden,'goes away once it is handled');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class RecordNoteBrowserTest(unittest.TestCase):
    def check(self, size):
        with unittest.mock.patch.object(jobs_page, 'CHECK', CHECK):
            jobs_page.DeletionBrowserTest.check(self, size)

    def test_wide(self):
        self.check('1280,900')

    def test_narrow(self):
        self.check('520,800')


if __name__ == '__main__':
    unittest.main()
