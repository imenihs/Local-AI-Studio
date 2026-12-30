# -*- coding: utf-8 -*-
"""左の一覧の幅の変更を、実ブラウザで確認する（設計ID N）。"""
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
# 前回の保存値を先に置く。読み込みのときに使われることも確かめる。
BEFORE = r"""
const $=id=>document.getElementById(id);
if(location.search)localStorage.setItem('localai_sidebar_width',location.search.slice(1));
"""
RUN = r"""
(async()=>{
 const assert=(v,m)=>{if(!v)throw Error(m)};
 const side=$('sidebar'),handle=$('sidebarResize'),width=()=>Math.round(side.getBoundingClientRect().width);
 const kept=()=>localStorage.getItem('localai_sidebar_width');
 const key=k=>handle.dispatchEvent(new KeyboardEvent('keydown',{key:k,bubbles:true,cancelable:true}));
 const point=(type,x,more)=>handle.dispatchEvent(new PointerEvent(type,{clientX:x,clientY:300,button:0,pointerId:1,bubbles:true,cancelable:true,...more}));
 handle.setPointerCapture=()=>{};
 try{
  const row=document.createElement('div');row.className='chatitem';
  row.innerHTML='<button>とても長いチャットの題名がここに入るので一行には収まらない題名</button><button>✎</button><button>×</button>';
  $('list').append(row);
  if(innerWidth<=700){
   assert(getComputedStyle(handle).display==='none','no handle on a narrow screen');
   side.classList.add('open');assert(width()===260,'overlay keeps its width: '+width());
  }else{
   const half=Math.floor(innerWidth/2);
   const fits=()=>{const list=$('list'),last=row.lastElementChild.getBoundingClientRect(),box=list.getBoundingClientRect();
    return list.scrollWidth<=list.clientWidth&&last.right<=box.right+1};
   if(location.search==='?9999')assert(width()===half,'a kept width is cut to this screen: '+width());
   else if(location.search==='?abc')assert(width()===245,'a broken value is ignored: '+width());
   else assert(width()===245,'default: '+width());
   assert(fits(),'buttons of a row stay visible');
   key('Home');assert(width()===200&&fits(),'minimum: '+width());
   key('ArrowRight');assert(width()===220&&kept()==='220','arrow: '+width());
   key('ArrowLeft');key('ArrowLeft');assert(width()===200,'not below the minimum: '+width());
   point('pointermove',500);assert(width()===200,'nothing moves without a press');
   point('pointerdown',200,{button:2});point('pointermove',500);assert(width()===200,'only the main button');
   point('pointerdown',202);point('pointermove',402);assert(width()===400,'drag keeps the grip: '+width());
   assert(kept()==='200','saved once, at the end');
   handle.dispatchEvent(new PointerEvent('lostpointercapture',{pointerId:1}));
   assert(kept()==='400','saved: '+kept());
   point('pointermove',300);assert(width()===400,'released');
   assert(!document.body.classList.contains('resizingSidebar'),'cursor is back');
   point('pointerdown',400);point('pointermove',99999);handle.dispatchEvent(new PointerEvent('lostpointercapture',{pointerId:1}));
   assert(width()===half&&handle.getAttribute('aria-valuenow')===String(half),'maximum: '+width());
   assert(document.documentElement.scrollWidth<=innerWidth,'page does not scroll sideways');
   handle.dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));
   assert(width()===245&&kept()==='245','back to the default: '+width());
  }
  document.body.dataset.sideTest='PASS';
 }catch(e){document.body.dataset.sideTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)))}
})();
"""


class SidebarWidthBrowserTest(unittest.TestCase):
    def test_width(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'assets').mkdir()
            for path in [*ROOT.glob('index*.css'), ROOT / 'index-sidebar.js']:
                shutil.copyfile(path, root / 'assets' / path.name)
            html = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', (
                ROOT / 'index.html').read_text(encoding='utf-8'))
            html = html.replace('</body>', (
                '<script>%s</script><script src="assets/index-sidebar.js">'
                '</script><script>%s</script></body>') % (BEFORE, RUN))
            (root / 'index.html').write_text(html, encoding='utf-8')
            server = PageServer(('127.0.0.1', 0),
                                functools.partial(Handler, directory=tmp))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for index, (width, query) in enumerate((
                        (1280, ''), (1280, '?9999'), (1280, '?abc'),
                        (540, '?400'))):
                    with self.subTest(width=width, query=query):
                        args = [browser, '--headless', '--disable-gpu',
                                '--no-first-run', '--disable-extensions',
                                '--disable-background-networking',
                                '--user-data-dir=%s' % (
                                    root / ('profile%d' % index)),
                                '--window-size=%d,900' % width,
                                '--virtual-time-budget=4000', '--dump-dom',
                                'http://127.0.0.1:%d/index.html%s'
                                % (server.server_address[1], query)]
                        if os.name != 'nt' and os.geteuid() == 0:
                            args.insert(1, '--no-sandbox')
                        run = subprocess.run(args, capture_output=True,
                                             timeout=45)
                        out = run.stdout.decode('utf-8', errors='replace')
                        self.assertIn('data-side-test="PASS"', out, out[-900:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
