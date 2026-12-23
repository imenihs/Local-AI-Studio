# -*- coding: utf-8 -*-
"""PR #2 Codex指摘 1/4/23/25: release_guard と自動適用コミット失敗時の復元。"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import release_guard
from studio.promotion import auto_promote_candidate, promotion_status

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which('git')


def sha(data):
    return hashlib.sha256(data).hexdigest()


class GuardFixture(unittest.TestCase):
    """base(アプリ) と候補ジョブを最小構成で作る。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root_tmp = Path(self.tmp.name)
        self.base = self.root_tmp / 'local-ai-studio'
        self.base.mkdir()
        self.job_id = 'a' * 32
        self.folder = self.base / '.localai-work' / self.job_id
        self.candidate = self.folder / 'candidate'
        self.candidate.mkdir(parents=True)

    def write_job(self, root, files):
        """files: {name: (old_bytes|None, new_bytes)}。候補と manifest を書く。"""
        manifest_files = {}
        candidate_hashes = {}
        for name, (old, new) in files.items():
            if old is not None:
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(old)
            cand = self.candidate / name
            cand.parent.mkdir(parents=True, exist_ok=True)
            cand.write_bytes(new)
            manifest_files[name] = sha(old) if old is not None else None
            candidate_hashes[name] = sha(new)
        (self.folder / 'manifest.json').write_text(json.dumps(
            {'root': str(root), 'files': manifest_files}), encoding='utf-8')
        diff = 'diff\n'
        (self.folder / 'changes.diff').write_text(diff, encoding='utf-8')
        result = {'verification': {'status': 'partial'},
                  'diff_hash': sha(diff.encode()),
                  'candidate_hashes': candidate_hashes}
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute('CREATE TABLE IF NOT EXISTS dev_jobs'
                     '(id TEXT PRIMARY KEY,status TEXT,result TEXT)')
        conn.execute('INSERT OR REPLACE INTO dev_jobs VALUES (?,?,?)',
                     (self.job_id, 'needs_review', json.dumps(result)))
        conn.commit(); conn.close()
        return sha(diff.encode())

    def write_promoted_journal(self, root, files):
        """反映済み状態 (現行=new、backup=old) の journal を用意する。"""
        self.write_job(root, files)
        backup = self.folder / 'backup'
        backup.mkdir()
        for name, (old, new) in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(new)
            if old is not None:
                dest = backup / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(old)
        journal = {
            'root': str(root), 'changed': list(files),
            'original_hashes': {n: sha(o) if o is not None else None
                                for n, (o, _n) in files.items()},
            'candidate_hashes': {n: sha(nw) for n, (_o, nw) in files.items()},
            'status': 'promoted'}
        (self.folder / 'promotion.json').write_text(
            json.dumps(journal), encoding='utf-8')


class ExternalRollbackTest(GuardFixture):
    def test_external_workspace_rollback_without_stopped_check(self):
        # 指摘1: 外部ワークスペースでは journal/backup 初期化が
        # 条件分岐に含まれ UnboundLocalError になっていた。
        external = self.root_tmp / 'external'
        external.mkdir()
        self.write_promoted_journal(
            external, {'sample.py': (b'VALUE = 1\n', b'VALUE = 2\n'),
                       'added.py': (None, b'NEW = 1\n')})
        with patch.object(release_guard, 'stopped',
                          side_effect=AssertionError('stopped called')), \
                patch('builtins.print'):
            release_guard.rollback(self.base, self.job_id)
        self.assertEqual((external / 'sample.py').read_bytes(), b'VALUE = 1\n')
        self.assertFalse((external / 'added.py').exists())


class AppSubdirStoppedTest(GuardFixture):
    def test_promote_and_rollback_into_app_subdir_require_stopped(self):
        # 指摘4: base/studio や base/static をワークスペースにした場合も
        # アプリ配下なので停止確認が必要。
        for sub in ('studio', 'static'):
            with self.subTest(sub=sub):
                root = self.base / sub
                root.mkdir(exist_ok=True)
                files = {'sample.py': (b'VALUE = 1\n', b'VALUE = 2\n')}
                self.write_job(root, files)
                with patch.object(
                        release_guard, 'stopped',
                        side_effect=RuntimeError('still running')) as stopped:
                    with self.assertRaisesRegex(RuntimeError, 'still running'):
                        release_guard.promote(self.base, self.job_id)
                stopped.assert_called_once()
                self.assertEqual((root / 'sample.py').read_bytes(),
                                 b'VALUE = 1\n')
                # rollback 側も同じ判定であること。
                shutil.rmtree(self.folder / 'backup', ignore_errors=True)
                self.write_promoted_journal(root, files)
                with patch.object(
                        release_guard, 'stopped',
                        side_effect=RuntimeError('still running')) as stopped:
                    with self.assertRaisesRegex(RuntimeError, 'still running'):
                        release_guard.rollback(self.base, self.job_id)
                stopped.assert_called_once()
                self.assertEqual((root / 'sample.py').read_bytes(),
                                 b'VALUE = 2\n')
                shutil.rmtree(self.folder / 'backup', ignore_errors=True)


class LivePromotionRollbackTest(GuardFixture):
    def test_failed_live_promotion_rolls_back_without_stopped_check(self):
        # 指摘23: Web UI live-promotion (require_stopped=False) の途中失敗で
        # 自動ロールバックが stopped() を呼び、稼働中ゆえ失敗していた。
        files = {'sample.py': (b'VALUE = 1\n', b'VALUE = 2\n'),
                 'extra.py': (None, b'EXTRA = 1\n')}
        self.write_job(self.base, files)
        with patch('builtins.print'):
            release_guard.approve(self.base, self.job_id, confirmed=True)
        real_copy = release_guard.atomic_copy

        def flaky_copy(src, dst):
            if Path(src).parent.name == 'candidate' and Path(dst).name == 'extra.py':
                raise OSError('copy failed')
            return real_copy(src, dst)

        with patch.object(release_guard, 'stopped',
                          side_effect=RuntimeError('still running')), \
                patch.object(release_guard, 'atomic_copy', flaky_copy), \
                patch('builtins.print'):
            # A-02: 元へ戻せたことも、エラーで伝える。
            with self.assertRaisesRegex(RuntimeError,
                                        '元に戻しました.*copy failed'):
                release_guard.promote(self.base, self.job_id,
                                      require_stopped=False)
        # 先に反映された sample.py は戻り、extra.py は残らない。
        self.assertEqual((self.base / 'sample.py').read_bytes(), b'VALUE = 1\n')
        self.assertFalse((self.base / 'extra.py').exists())


def git(cwd, *args, check=True):
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't',
           'GIT_AUTHOR_EMAIL': 't@example.com',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com'}
    result = subprocess.run([GIT, '-C', str(cwd), *args],
                            capture_output=True, text=True, env=env)
    if check and result.returncode:
        raise AssertionError(f'git {args} failed: {result.stderr}')
    return result


@unittest.skipUnless(GIT, 'git not available')
class AutoPromoteIndexRestoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.base = self.repo / 'local-ai-studio'
        self.base.mkdir()
        shutil.copy2(ROOT / 'release_guard.py', self.base / 'release_guard.py')
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        # §50: 自動適用は作業ブランチ上でのみ成立する。
        git(self.repo, 'checkout', '-q', '-b', 'feat/work')
        self.job_id = 'c' * 32

    def write_job(self, files):
        folder = self.base / '.localai-work' / self.job_id
        candidate = folder / 'candidate'
        candidate.mkdir(parents=True)
        manifest_files, candidate_hashes = {}, {}
        for name, (old, new) in files.items():
            cand = candidate / name
            cand.parent.mkdir(parents=True, exist_ok=True)
            cand.write_bytes(new)
            manifest_files[name] = sha(old) if old is not None else None
            candidate_hashes[name] = sha(new)
        (folder / 'manifest.json').write_text(json.dumps(
            {'root': str(self.base), 'files': manifest_files}),
            encoding='utf-8')
        diff = 'diff\n'
        (folder / 'changes.diff').write_text(diff, encoding='utf-8')
        result = {'verification': {'status': 'partial'},
                  'diff_hash': sha(diff.encode()),
                  'candidate_hashes': candidate_hashes}
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute('CREATE TABLE dev_jobs'
                     '(id TEXT PRIMARY KEY,status TEXT,result TEXT)')
        conn.execute('INSERT INTO dev_jobs VALUES (?,?,?)',
                     (self.job_id, 'needs_review', json.dumps(result)))
        conn.commit(); conn.close()
        return sha(diff.encode())

    def test_commit_failure_restores_index_and_worktree(self):
        # 指摘25: git add -A でステージされた候補内容が、コミット失敗後も
        # index に残っていた。対象パスの index 状態を保存・復元する。
        (self.base / 'sample.py').write_bytes(b'VALUE = 1\n')
        (self.base / 'deleted.py').write_bytes(b'DEL = 1\n')
        (self.base / 'unrelated.py').write_bytes(b'U = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'initial')
        # sample.py: index には別内容をステージし、作業ツリーは旧内容に戻す。
        (self.base / 'sample.py').write_bytes(b'VALUE = "staged"\n')
        git(self.repo, 'add', '--', 'local-ai-studio/sample.py')
        (self.base / 'sample.py').write_bytes(b'VALUE = 1\n')
        # deleted.py: 削除をステージ済み (index にエントリなし、作業ツリーあり)。
        git(self.repo, 'rm', '-q', '--cached', '--', 'local-ai-studio/deleted.py')
        # intent.py: intent-to-add 状態。
        (self.base / 'intent.py').write_bytes(b'INTENT = 1\n')
        git(self.repo, 'add', '-N', '--', 'local-ai-studio/intent.py')
        # unrelated.py: 対象外のステージ済み変更は触らない。
        (self.base / 'unrelated.py').write_bytes(b'U = 2\n')
        git(self.repo, 'add', '--', 'local-ai-studio/unrelated.py')
        diff_hash = self.write_job({
            'sample.py': (b'VALUE = 1\n', b'VALUE = 2\n'),
            'deleted.py': (b'DEL = 1\n', b'DEL = 2\n'),
            'intent.py': (b'INTENT = 1\n', b'INTENT = 2\n'),
            'newfile.py': (None, b'NEW = 1\n')})
        # コミットを確実に失敗させる。フックは実行環境で無効化される
        # 場合があるため、HEAD の ref ロックで失敗させる
        # (git add は成功し、commit の ref 更新で失敗する)。
        branch = git(self.repo, 'branch', '--show-current').stdout.strip()
        lock = self.repo / '.git' / 'refs' / 'heads' / (branch + '.lock')
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text('', encoding='utf-8')
        with patch('builtins.print'):
            with self.assertRaisesRegex(RuntimeError, 'コミットに失敗'):
                auto_promote_candidate(self.base, self.job_id, diff_hash,
                                       goal='x', verification_level='related')
        # 作業ツリーは反映前に戻る。
        self.assertEqual((self.base / 'sample.py').read_bytes(), b'VALUE = 1\n')
        self.assertEqual((self.base / 'deleted.py').read_bytes(), b'DEL = 1\n')
        self.assertEqual((self.base / 'intent.py').read_bytes(), b'INTENT = 1\n')
        self.assertFalse((self.base / 'newfile.py').exists())
        self.assertEqual(promotion_status(self.base, self.job_id)['status'],
                         'rolled_back')
        # index: sample は事前ステージ内容、deleted はエントリなし、
        # newfile はエントリなし、intent は intent-to-add のまま。
        staged = git(self.repo, 'show', ':local-ai-studio/sample.py').stdout
        self.assertEqual(staged, 'VALUE = "staged"\n')
        cached = git(self.repo, 'diff', '--cached', '--name-status').stdout
        self.assertIn('M\tlocal-ai-studio/sample.py', cached)
        self.assertIn('M\tlocal-ai-studio/unrelated.py', cached)
        # deleted.py は削除ステージ済み状態に戻る (indexにエントリなし)。
        self.assertIn('D\tlocal-ai-studio/deleted.py', cached)
        self.assertNotIn('intent.py', cached)
        self.assertNotIn('newfile.py', cached)
        ls_files = git(self.repo, 'ls-files', '-s').stdout
        self.assertNotIn('deleted.py', ls_files)
        self.assertNotIn('newfile.py', ls_files)
        status = git(self.repo, 'status', '--porcelain').stdout
        self.assertIn(' A local-ai-studio/intent.py', status)
        self.assertNotIn('newfile.py', status)

    def test_no_changed_files_does_not_stage_unrelated(self):
        # changed が空だと git add -A -- が全変更をステージしてしまう。
        (self.base / 'sample.py').write_bytes(b'VALUE = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'initial')
        (self.base / 'sample.py').write_bytes(b'VALUE = 1\n')
        (self.repo / 'unrelated.txt').write_bytes(b'dirty\n')
        diff_hash = self.write_job(
            {'sample.py': (b'VALUE = 1\n', b'VALUE = 1\n')})
        with patch('builtins.print'):
            result = auto_promote_candidate(
                self.base, self.job_id, diff_hash,
                goal='x', verification_level='related')
        self.assertTrue(result['auto_promoted'])
        self.assertFalse(result['committed'])
        cached = git(self.repo, 'diff', '--cached', '--name-only').stdout
        self.assertEqual(cached, '')
        status = git(self.repo, 'status', '--porcelain').stdout
        self.assertIn('?? unrelated.txt', status)


if __name__ == '__main__':
    unittest.main()
