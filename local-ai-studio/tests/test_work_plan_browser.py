# -*- coding: utf-8 -*-
"""作業計画の表示を実ブラウザで確認する（§107、B-01）。APIは模擬。"""
import functools
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from tests.test_account_browser import Handler
from tests.test_remote_browser import PageServer, browser_path

ROOT = Path(__file__).resolve().parents[1] / 'static'
CHECK = r"""
const $=id=>document.getElementById(id),calls=[];
let current='c1',answer={plan:null},fail=false,asked='',agree=true,told='';
window.confirm=t=>{asked=t;return agree};window.alert=t=>{told=t};
async function api(path,opts={}){calls.push((opts.method||'GET')+' '+path);await 0;if(fail)throw Error('通信できません');return answer}
"""
RUN = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)};
 const box=$('workPlan'),text=()=>box.innerText.replace(/\s+/g,' ');
 const plan=(rev,...steps)=>({revision:rev,reason:'',steps:steps.map(([title,state,result])=>({title,state,result:result||''}))});
 try{
  assert(box.hidden,'hidden at first');
  showPlan(plan(1,['入口を探す','doing'],['<img src=x onerror=alert(1)>','todo']));
  assert(!box.hidden&&box.querySelector('details').open,'open while steps are left');
  assert(text().includes('残り2件')&&text().includes('AIの申告'),'summary: '+text());
  assert(!box.querySelector('img'),'text is not html');
  box.querySelector('details').open=false;
  showPlan(plan(2,['入口を探す','done','入口は3つ'],['数える','doing']));
  assert(!box.querySelector('details').open,'keeps what the person chose');
  box.querySelector('details').open=true;
  assert(text().includes('入口は3つ')&&text().includes('済み1件'),'result: '+text());
  assert(document.documentElement.scrollWidth<=innerWidth,'fits the width');
  agree=false;await clearPlan(box.querySelector('button'));
  assert(calls.length===0&&!box.hidden,'nothing without consent');
  agree=true;fail=true;await clearPlan(box.querySelector('button'));
  assert(told.includes('計画を消せませんでした')&&!box.hidden,'says why: '+told);
  assert(!box.querySelector('button').disabled,'can press again');
  fail=false;await clearPlan(box.querySelector('button'));
  assert(calls.at(-1)==='DELETE /api/chats/c1/plan'&&box.hidden,'cleared');
  answer={plan:plan(3,['別のチャットの計画','todo'])};
  const slow=loadPlan('c1');current='c2';await slow;
  assert(box.hidden,'another chat does not get it');
  await loadPlan('c2');assert(text().includes('別のチャットの計画'),'loaded');
  fail=true;told='';await loadPlan('c2');assert(box.hidden&&!told,'a failed read does not interrupt');
  document.body.dataset.planTest='PASS';
 }catch(e){document.body.dataset.planTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class WorkPlanBrowserTest(unittest.TestCase):
    def test_plan_panel(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'assets').mkdir()
            for path in [*ROOT.glob('index*.css'), ROOT / 'index-plan.js']:
                shutil.copyfile(path, root / 'assets' / path.name)
            html = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', (
                ROOT / 'index.html').read_text(encoding='utf-8'))
            html = html.replace('</body>', (
                '<script>%s</script><script src="assets/index-plan.js">'
                '</script><script>%s</script></body>') % (CHECK, RUN))
            (root / 'index.html').write_text(html, encoding='utf-8')
            server = PageServer(('127.0.0.1', 0),
                                functools.partial(Handler, directory=tmp))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width in (1280, 540):
                    with self.subTest(width=width):
                        args = [browser, '--headless', '--disable-gpu',
                                '--no-first-run', '--disable-extensions',
                                '--disable-background-networking',
                                '--user-data-dir=' + str(root / 'profile'),
                                '--window-size=%d,900' % width,
                                '--virtual-time-budget=4000', '--dump-dom',
                                'http://127.0.0.1:%d/index.html'
                                % server.server_address[1]]
                        if os.name != 'nt' and os.geteuid() == 0:
                            args.insert(1, '--no-sandbox')
                        run = subprocess.run(args, capture_output=True,
                                             timeout=45)
                        out = run.stdout.decode('utf-8', errors='replace')
                        self.assertIn('data-plan-test="PASS"', out, out[-1500:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
