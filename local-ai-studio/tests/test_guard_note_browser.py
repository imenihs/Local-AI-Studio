# -*- coding: utf-8 -*-
"""/dev で、独立ガードの写しが違うことを知らせ、押すと写せるのを確かめる。"""
import unittest
import unittest.mock

from tests import test_job_deletion_browser as jobs_page

CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=60)=>new Promise(r=>setTimeout(r,ms));
 try{
 el('autoRefresh').checked=false;await tick();
 const note=el('guardNote'),button=el('guardCopy'),sent=[];let get={status:200,body:{state:'same',digest:'d'}},put={status:200,body:{state:'same',digest:'d'}};
 window.fetch=async(url,o={})=>{const r=o.method==='POST'?(sent.push([String(url),JSON.parse(o.body)]),put):get;return{ok:r.status<400,status:r.status,headers:new Headers(),json:async()=>r.body}};
 await loadGuard();assert(note.hidden,'the same copy shows nothing');
 for(const status of [403,404]){get={status,body:{detail:'x'}};await loadGuard();assert(note.hidden,'nothing for '+status)}
 get={status:200,body:{state:'missing',digest:'d'}};await loadGuard();
 assert(note.offsetParent&&button.textContent==='写しを作る','missing');
 get={status:200,body:{state:'unreadable',digest:null}};await loadGuard();
 assert(note.offsetParent&&button.hidden,'nothing to copy when it cannot be read');
 get={status:200,body:{state:'different',digest:'d'}};await loadGuard();
 assert(note.textContent.includes('今の本体と違います')&&button.textContent==='写しを更新'&&button.offsetParent,'different');
 assert(document.documentElement.scrollWidth<=innerWidth,'fits the window');
 put={status:409,body:{detail:'構文の誤り'}};button.click();await tick();
 assert(note.textContent.includes('「写しを更新」に失敗しました: 構文の誤り')&&!button.disabled,'failure: '+note.textContent);
 put={status:200,body:{state:'same',digest:'d'}};button.click();await tick();
 assert(note.hidden&&sent.length===2&&sent[1][0].endsWith('/release-guard/copy')&&sent[1][1].confirm===true&&sent[1][1].digest==='d','copied');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class GuardNoteBrowserTest(unittest.TestCase):
    def check(self, size):
        with unittest.mock.patch.object(jobs_page, 'CHECK', CHECK):
            jobs_page.DeletionBrowserTest.check(self, size)

    def test_wide(self):
        self.check('1280,900')

    def test_narrow(self):
        self.check('520,800')


if __name__ == '__main__':
    unittest.main()
