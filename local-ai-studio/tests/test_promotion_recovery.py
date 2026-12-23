"""正式反映の失敗と復旧（実行能力設計 §4、設計ID A-02）。

途中で失敗した反映を成功と扱わないこと、落ちた残りを「要復旧」と示し、
画面と同じAPIから元に戻せること、別の変更は上書きしないことを確かめる。
"""
import hashlib
import json
import shutil
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import promotion
from studio.jobs.store import _job_category
from studio.promotion import (promote_candidate, promotion_status,
                              rollback_candidate)
from tests import test_promotion


def sha(data):
    return hashlib.sha256(data).hexdigest()


class RecoveryTest(test_promotion.PromotionTest):
    """反映の1ファイル目を書いた後に失敗させる。"""

    def setUp(self):
        super().setUp()
        # Windowsの短い名前（8.3形式）のままだと、門番が解決した名前と一致しない。
        self.base = self.base.resolve()
        self.folder = self.base / '.localai-work' / self.job_id
        self.guard = promotion._load_guard(self.base)
        loader = patch.object(promotion, '_load_guard',
                              return_value=self.guard)
        loader.start()
        self.addCleanup(loader.stop)

    def content(self):
        extra = self.base / 'CLAUDE.md'
        return (self.base / 'sample.py').read_bytes(), \
            extra.read_bytes() if extra.exists() else None

    def journal(self):
        return json.loads(
            (self.folder / 'promotion.json').read_text(encoding='utf-8'))

    def fail_copy(self, *names):
        """指定した場所への書き込みだけを失敗させる。"""
        real = self.guard.atomic_copy

        def copy(src, dst):
            if dst in names:
                raise OSError('disk full')
            return real(src, dst)
        return patch.object(self.guard, 'atomic_copy', copy)

    def crash(self, status='applying'):
        """1ファイル目だけ書いて、処理が落ちた状態を作る。"""
        promote_candidate(self.base, self.job_id, self.diff_hash)
        (self.base / 'CLAUDE.md').unlink()
        (self.base / 'CLAUDE.md.localai-0f.tmp').write_bytes(b'half')
        self.guard.write_journal(
            self.folder, {**self.journal(), 'status': status})

    def test_failure_is_undone_and_not_reported_as_success(self):
        with self.fail_copy(self.base / 'CLAUDE.md'), \
                self.assertRaisesRegex(RuntimeError, '元に戻しました.*disk'):
            promote_candidate(self.base, self.job_id, self.diff_hash)
        self.assertEqual(self.content(), (b'VALUE = 1\n', None))
        self.assertEqual(self.journal()['status'], 'rolled_back')
        # 原因が無くなれば、同じ候補をもう一度反映できる。
        self.assertTrue(promote_candidate(
            self.base, self.job_id, self.diff_hash)['promoted'])

    def test_failed_undo_becomes_recovery_required(self):
        real, calls = self.guard.atomic_copy, []

        def copy(src, dst):
            # バックアップと1つ目の反映だけ成功し、その後は全部失敗する。
            calls.append(dst)
            if dst.parent == self.folder / 'backup' or len(calls) <= 2:
                return real(src, dst)
            raise OSError('disk full')
        with patch.object(self.guard, 'atomic_copy', copy), \
                self.assertRaisesRegex(RuntimeError, '要復旧'):
            promote_candidate(self.base, self.job_id, self.diff_hash)
        state = promotion_status(self.base, self.job_id)
        self.assertEqual(state['status'], 'recovery_required')
        self.assertIn('disk full', state['error'])
        # 要復旧のまま、もう一度反映はできない。
        with self.assertRaisesRegex(RuntimeError, '元に戻す'):
            promote_candidate(self.base, self.job_id, self.diff_hash)
        self.assertTrue(rollback_candidate(
            self.base, self.job_id)['rolled_back'])
        self.assertEqual(self.content(), (b'VALUE = 1\n', None))
        self.assertNotIn('error', self.journal())

    def test_crash_is_shown_as_recovery_required_and_undone(self):
        for status in ('applying', 'rolling_back'):
            with self.subTest(status=status):
                self.crash(status)
                self.assertEqual(
                    promotion_status(self.base, self.job_id)['status'],
                    'recovery_required')
                rollback_candidate(self.base, self.job_id)
                self.assertEqual(self.content(), (b'VALUE = 1\n', None))
                # 置き換えの途中で残った一時ファイルも片付ける。
                self.assertEqual(list(self.base.glob('*.tmp')), [])

    def test_running_write_is_not_mistaken_for_a_crash(self):
        self.crash()
        with promotion._writing(self.job_id):
            self.assertEqual(
                promotion_status(self.base, self.job_id)['status'],
                'applying')

    def test_crash_before_the_journal_does_not_block_the_next_try(self):
        (self.folder / 'backup').mkdir()
        (self.folder / 'backup' / 'sample.py').write_bytes(b'VAL')
        promote_candidate(self.base, self.job_id, self.diff_hash)
        rollback_candidate(self.base, self.job_id)
        self.assertEqual(self.content(), (b'VALUE = 1\n', None))

    def test_written_content_is_read_back_before_success(self):
        real = self.guard.atomic_copy

        def copy(src, dst):
            real(src, dst)
            if dst == self.base / 'sample.py' and \
                    src.parent.name == 'candidate':
                dst.write_bytes(b'VALUE = 2')
        with patch.object(self.guard, 'atomic_copy', copy), \
                self.assertRaisesRegex(RuntimeError, '一致しません'):
            promote_candidate(self.base, self.job_id, self.diff_hash)
        self.assertNotEqual(
            promotion_status(self.base, self.job_id)['status'], 'promoted')

    def test_undo_never_overwrites_a_later_change(self):
        promote_candidate(self.base, self.job_id, self.diff_hash)
        (self.base / 'sample.py').write_bytes(b'VALUE = 3\n')
        with self.assertRaisesRegex(RuntimeError, '反映の後に変更された'):
            rollback_candidate(self.base, self.job_id)
        self.assertEqual(self.content(), (b'VALUE = 3\n', b'# rules\n'))
        # 何も変えていないので、反映済みの記録のまま残す。
        self.assertEqual(self.journal()['status'], 'promoted')

    def test_undo_twice_and_undo_without_promotion_are_refused(self):
        with self.assertRaisesRegex(RuntimeError, '記録がありません'):
            rollback_candidate(self.base, self.job_id)
        promote_candidate(self.base, self.job_id, self.diff_hash)
        rollback_candidate(self.base, self.job_id)
        with self.assertRaisesRegex(RuntimeError, 'すでに元に戻して'):
            rollback_candidate(self.base, self.job_id)

    def test_only_one_write_at_a_time(self):
        entered, release = threading.Event(), threading.Event()

        def hold():
            with promotion._writing('other'):
                entered.set()
                release.wait(10)
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        entered.wait(10)
        with patch.object(promotion, '_WRITE_WAIT_SECONDS', 0.05), \
                self.assertRaisesRegex(RuntimeError, '別の候補の正式反映'):
            promote_candidate(self.base, self.job_id, self.diff_hash)
        self.assertEqual(self.content(), (b'VALUE = 1\n', None))

    def test_broken_journal_is_never_treated_as_unpromoted(self):
        (self.folder / 'promotion.json').write_text('{', encoding='utf-8')
        self.assertEqual(
            promotion_status(self.base, self.job_id)['status'], 'unknown')
        for call in (lambda: promote_candidate(
                self.base, self.job_id, self.diff_hash),
                lambda: rollback_candidate(self.base, self.job_id)):
            with self.assertRaisesRegex(RuntimeError, '記録を読めません'):
                call()

    def test_categories(self):
        committed = 'auto-promoted and committed'
        for stage, status, expected in (
                ('x', 'recovery_required', 'recovery_required'),
                (committed, 'recovery_required', 'recovery_required'),
                (committed, 'promoted', 'integrated'),
                (committed, None, 'integrated'),
                (committed, 'rolled_back', 'awaiting_review'),
                ('x', 'rolled_back', 'awaiting_review')):
            self.assertEqual(_job_category('needs_review', stage, status),
                             expected, (stage, status))


class RollbackApiTest(unittest.TestCase):
    def client(self, host='127.0.0.1'):
        case = test_promotion.PromoteApiTest('test_promote_gate_and_success')
        self.addCleanup(case.doCleanups)
        client, base, job_id, diff_hash = case._client(host)
        self.url = f'/api/v1/dev/jobs/{job_id}/'
        return client, base, {'confirm': True, 'diff_hash': diff_hash}

    def test_rollback_from_the_api(self):
        client, base, body = self.client()
        r = client.post(self.url + 'rollback', json=body)
        self.assertGreaterEqual(r.status_code, 400)
        client.post(self.url + 'promote', json=body).raise_for_status()
        # 確認なしでは何も変えない。
        self.assertEqual(
            client.post(self.url + 'rollback', json={}).status_code, 400)
        self.assertEqual((base / 'sample.py').read_text(), 'VALUE = 2\n')
        r = client.post(self.url + 'rollback', json=body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['rolled_back'])
        self.assertEqual((base / 'sample.py').read_text(), 'VALUE = 1\n')
        events = client.get(self.url + 'events').text
        self.assertIn('promotion_rolled_back', events)

    def test_rollback_has_the_same_gate_as_promotion(self):
        client, _base, body = self.client('203.0.113.1')
        self.assertEqual(
            client.post(self.url + 'rollback', json=body).status_code, 403)
        client, _base, body = self.client()
        self.assertEqual(client.post(
            self.url + 'rollback', json=body,
            headers={'x-forwarded-for': '192.0.2.9'}).status_code, 403)

    def test_crashed_promotion_is_visible_and_cannot_be_rejected(self):
        client, base, body = self.client()
        client.post(self.url + 'promote', json=body).raise_for_status()
        journal = next((base / '.localai-work').glob('*/promotion.json'))
        data = json.loads(journal.read_text(encoding='utf-8'))
        journal.write_text(json.dumps({**data, 'status': 'applying'}),
                           encoding='utf-8')
        job = client.get(self.url.rstrip('/')).json()
        self.assertEqual(job['category'], 'recovery_required')
        self.assertIn('反映を元に戻す', job['next_action'])
        r = client.post(self.url + 'reject', json={'reason': 'x'})
        self.assertEqual(r.status_code, 400, r.text)
        client.post(self.url + 'rollback', json=body).raise_for_status()
        self.assertEqual((base / 'sample.py').read_text(), 'VALUE = 1\n')


if __name__ == '__main__':
    unittest.main()
