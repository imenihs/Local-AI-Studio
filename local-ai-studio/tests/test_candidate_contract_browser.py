# -*- coding: utf-8 -*-
"""/dev が、サーバーの決めた「できない理由」に従うこと（§95）。APIはfixture。"""
import unittest
import unittest.mock

from tests import test_job_rollback_browser as rollback

BOOT = rollback.BOOT.replace(
    'const store={a:job(\'a\')', r'''const ops=(over={})=>({version:1,operations:['candidate.create','task.reject','release.apply','release.rollback'].map(operation=>({operation,possible:!over[operation],blockers:over[operation]?[{code:'X',message:over[operation]}]:[]}))});
const contracts={a:ops({'release.apply':'指示書が変わりました: CLAUDE.md'}),b:ops({'candidate.create':'正式反映済みです。続きは','release.apply':'正式反映済みです','release.rollback':'反映の後に変更されたファイルがあります: x.py'}),c:{operations:'broken',checks:'broken'}};
contracts.a.checks=[{at:1766500000,status:'completed',exit_code:0,command:'python3 -m py_compile <b>x</b>.py'},{at:null,status:'time_limit',exit_code:null,command:'sleep 99'},null];
contracts.a.test_runs=[{at:1766500000,status:'partial',tests:['tests.test_<i>x</i>'],counts:{passed:3,failed:0,error:0,skipped:2},detail:'スキップ 2件'},{at:null,status:'pass',tests:null,test_profile:'php',counts:null},null];contracts.b.test_runs=null;
const store={a:job('a')''').replace(
    "outdated:false,next_action:'n'})", "outdated:false,next_action:'n',contract:contracts[j.id]})")
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id),assert=(v,m)=>{if(!v)throw Error(m)},tick=(ms=80)=>new Promise(r=>setTimeout(r,ms));
 try{
 el('autoRefresh').checked=false;await tick();await loadJobs();
 const open=async id=>{await selectJob(id).catch(()=>{});await tick()};
 await open('a');
 assert(el('promoteJob').disabled&&el('promoteJob').title.includes('CLAUDE.md'),'apply is stopped with the reason');
 assert(!el('extendJob').disabled&&!el('rejectJob').disabled,'other operations stay');
 // AIが選んだ確認は、終わり方をそのまま出す（§96）。
 const checks=el('candidateChecks').textContent.split('\n');
 assert(checks.length===2&&checks[0].includes('終了コード 0')&&checks[0].includes('<b>x</b>.py')&&checks[1].includes('時間切れ'),'checks are listed: '+checks);
 // 候補ができた後のテスト。一部しか確かめていないことを、合格と書かない（§101）。
 const runs=el('candidateTests').textContent.split('\n');
 assert(runs.length===2&&runs[0].includes('一部だけ確認')&&runs[0].includes('スキップ 2')&&runs[0].includes('<i>x</i>')&&runs[1].includes('固定プロファイル php'),'test runs are listed: '+runs);
 await open('b');
 assert(el('candidateTests').textContent.includes('記録を読めませんでした'),'unreadable record is not empty');
 assert(el('extendJob').disabled&&el('extendJob').title.includes('続きは'),'applied candidate is not extended');
 assert(!el('rollbackJob').hidden&&el('rollbackJob').disabled&&el('rollbackJob').title.includes('x.py'),'undo is stopped with the reason');
 // 契約が無い・読めない応答では、これまでの判定で動く。
 await open('c');assert(!el('rollbackJob').disabled&&el('promoteJob').disabled,'broken contract falls back');
 contracts.a=undefined;await open('b');await open('a');
 assert(!el('promoteJob').disabled&&!el('extendJob').disabled,'an older server still works');
 assert(el('candidateTests').textContent==='記録なし','no test runs from an older server');
 assert(el('candidateChecks').textContent==='記録なし','no checks from an older server');
 document.body.dataset.approvalTest='PASS';
 }catch(e){document.body.dataset.approvalTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class ContractBrowserTest(unittest.TestCase):
    def check(self, size):
        self.assertIn('contracts', BOOT)
        with unittest.mock.patch.object(rollback, 'BOOT', BOOT), \
                unittest.mock.patch.object(rollback, 'CHECK', CHECK):
            rollback.RollbackBrowserTest.check(self, size)

    def test_wide(self):
        self.check('1280,900')

    def test_narrow(self):
        self.check('520,800')


if __name__ == '__main__':
    unittest.main()
