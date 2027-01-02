# -*- coding: utf-8 -*-
"""「操作の許可」で許可を切り替え、本当に使えるようになるまでを画面で通す（§79、N-02）。

画面もAPIも本物の写しを使い、管理者でログインして操作する。
"""
import json
import shutil
import unittest
from pathlib import Path

from tests.live_browser import run_in_browser
from tests.test_invite_browser import HEAD
from tests.test_remote_browser import browser_path
from tests.test_web_sources import AppCopyCase

DRIVE = HEAD + r"""
window.confirm=()=>{throw Error('no dialog expected')};
report(async()=>{
 // 概要: 許可したのに使えないものと、変える場所だけを出す。
 await until(()=>!el('permission-problems').hidden,'problems shown');
 const rows=[...el('permission-problem-list').querySelectorAll('tr')].slice(1);
 must(rows.length===1&&rows[0].textContent.includes('リモートへ送る（push）')&&rows[0].textContent.includes('Gitの状態・履歴・差分を見る'),'reason '+rows.map(r=>r.textContent));
 must(!el('status').textContent.includes('allow_')&&!el('status').textContent.includes('exec.'),'no internal names');
 rows[0].querySelector('a').click();
 await until(()=>el('switch-git_tools'),'switches');
 const text=()=>el('permission-changes').textContent,row=k=>el('switch-'+k).closest('.switch');
 const idle=()=>until(()=>!el('switch-git_tools').disabled,'idle');
 must(!el('switch-git_tools').checked&&el('switch-allow_git_push').checked,'saved values');
 must(row('allow_git_push').textContent.includes('まだ使えません'),'blocked reason');
 must(row('allow_isolated_exec').contains(el('isolated-check')),'isolation check is beside its switch');
 // 押すと、保存の前に変化を出す。足りなかった許可も、その場で解ける。
 el('switch-git_tools').focus();el('switch-git_tools').click();
 must(el('switch-allow_mcp_restart').disabled,'one change at a time');
 await until(()=>text().includes('禁止 → 許可')&&text().includes('できることが増えます'),'preview '+text());await idle();
 must(!row('allow_git_push').textContent.includes('まだ使えません'),'unblocked in preview');
 must(document.activeElement===el('switch-git_tools'),'focus comes back');
 // 元へ戻せば、未保存ではなくなる。
 el('switch-git_tools').click();await until(()=>el('permission-dirty').hidden,'reverted');await idle();
 // 期限つきの許可。
 el('switch-allow_web_search').click();await until(()=>text().includes('インターネットを検索'),'search on');await idle();
 row('allow_web_search').querySelector('.switch-limit button').click();
 // 過ぎた期限は断られる。その前に選んだ許可は、見え方も保存する分も残る。
 const past=el('switch-until-allow_web_search');past.value='2001-01-02T03:04';past.dispatchEvent(new Event('change'));
 await until(()=>el('permission-result').textContent.includes('期限が過ぎています'),'past refused');await idle();
 must(el('switch-allow_web_search').checked&&text().includes('インターネットを検索')&&permissionPending.size===1,'kept after refusal');
 const limit=el('switch-until-allow_web_search');limit.value='2099-01-02T03:04';limit.dispatchEvent(new Event('change'));
 await until(()=>text().includes('許可（2099-01-02 03:04 まで）'),'limit '+text());await idle();
 el('switch-git_tools').click();await until(()=>text().includes('Gitの状態'),'both');await idle();
 must(document.documentElement.scrollWidth<=innerWidth,'fits');
 window.beforeSave=document.documentElement.outerHTML;
 el('permission-save').click();
 await until(()=>el('permission-result').textContent.includes('保存しました'),'saved '+el('permission-result').textContent);
 await until(()=>el('permission-problems').hidden,'overview is updated');await idle();
 must(el('switch-git_tools').checked&&el('switch-allow_web_search').checked&&el('permission-dirty').hidden,'after save');
 return btoa(unescape(encodeURIComponent(window.beforeSave)));
});
"""


class PermissionBrowserTest(AppCopyCase):
    def test_allow_from_the_screen(self):
        if not browser_path():
            self.skipTest('Chromium/Edge not installed')
        base = Path(self.tmp.name)
        shutil.copytree(Path(__file__).parents[1] / 'static', base / 'static')
        # 許可したのに、もう1つの許可が足りない状態から始める。
        local = base / 'config.local.json'
        local.write_text(json.dumps({'development': {
            'allow_git_push': True}}), encoding='utf-8')
        self.m.S.CONFIG['development']['allow_git_push'] = True
        self.m.S.user_store.create_user('root', 'root-password', 'admin')

        async def app(scope, receive, send):
            if scope['type'] != 'http':
                # 起動と終了の処理は、AppCopyCase が済ませている。
                raise RuntimeError('lifespan is handled by the test case')
            await self.m.app(scope, receive, send)
        log = run_in_browser(self, browser_path(), app, '/remote', DRIVE)
        self.assertEqual(log.split()[0], 'PASS', log[:1500])
        self.page = log.split()[1]
        saved = json.loads(local.read_text(encoding='utf-8'))['development']
        self.assertIs(saved['git_tools'], True)
        self.assertIs(saved['remote']['allow_web_search'], True)
        self.assertEqual(list(saved['permission_until']),
                         ['allow_web_search'])


if __name__ == '__main__':
    unittest.main()
