# -*- coding: utf-8 -*-
"""単発承認の既存等価部分（§69、D-02）の回帰テスト。

チャット確認保留の300秒期限、引数全体digestへの束縛、一回消費、
同意語不一致時の保留維持を固定する。実モデルは使わない。
"""
import threading
import time
import unittest

from studio.chat_agent_confirmation import ConfirmationMixin
from studio.ownership import Scope

OPERATOR = Scope('user', owner_id='op-id', username='family',
                 role='operator')


def turn(turn_id, text):
    return {'turn_id': turn_id, 'chat_id': 'chat-1', 'user_text': text}


class Harness(ConfirmationMixin):
    """保留状態だけを持つ確認判定の試験用ハーネス。"""

    def __init__(self):
        self._pending = {}
        self._pending_lock = threading.Lock()


class ConfirmationExpiryTest(unittest.TestCase):
    def test_pending_expires_after_ttl_and_represent_recovers(self):
        tools = Harness()
        key = tools._confirmation_key('submit_candidate_patch',
                                      {'goal': 'g', 'patches': {'a.py': 'x'}})
        result = tools._confirmation_required(
            OPERATOR, turn('t1', 'やって'), key, {'goal': 'g'}, '提示')
        self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(result['expires_in_seconds'], 300)
        # 期限切れ後は同意があっても実行できず、再提示を要求する。
        for record in tools._pending.values():
            record['created'] = time.time() - 301
        with self.assertRaisesRegex(ValueError, '期限'):
            tools._require_confirmation(
                OPERATOR, turn('t2', 'はい、実行して'), key,
                tools._AGREE_WORDS)
        self.assertEqual(tools._pending, {})
        # 再提示すれば期限内confirmが一回だけ通る。
        tools._confirmation_required(
            OPERATOR, turn('t3', 'やって'), key, {'goal': 'g'}, '提示')
        tools._require_confirmation(
            OPERATOR, turn('t4', 'はい、実行して'), key,
            tools._AGREE_WORDS)
        with self.assertRaisesRegex(ValueError, '提示記録がありません'):
            tools._require_confirmation(
                OPERATOR, turn('t5', 'はい、実行して'), key,
                tools._AGREE_WORDS)

    def test_digest_binds_whole_args_except_confirm(self):
        base = {'goal': 'g', 'files': ['a.py'],
                'patches': {'a.py': {'edits': [{'old': '1', 'new': '2'}]}}}
        key = Harness._confirmation_key('submit_candidate_patch', base)
        same = Harness._confirmation_key(
            'submit_candidate_patch', {**base, 'confirm': True})
        changed = Harness._confirmation_key(
            'submit_candidate_patch',
            {**base, 'patches': {'a.py': {'edits': [{'old': '1',
                                                     'new': '3'}]}}})
        self.assertEqual(key, same)
        self.assertNotEqual(key, changed)
        # 承認は候補IDだけでなく提示時点の差分にも束縛される。
        approve_a = Harness._confirmation_key(
            'approve_candidate_job', {'id': 'j1', 'diff_hash': 'h1'})
        approve_b = Harness._confirmation_key(
            'approve_candidate_job', {'id': 'j1', 'diff_hash': 'h2'})
        self.assertNotEqual(approve_a, approve_b)

    def test_disagreement_keeps_pending_within_ttl(self):
        tools = Harness()
        key = tools._confirmation_key('retry_development_job',
                                      {'id': 'j1', 'goal': '直して'})
        tools._confirmation_required(
            OPERATOR, turn('t1', '再試行'), key, {'id': 'j1'}, '提示')
        with self.assertRaisesRegex(ValueError, '同意'):
            tools._require_confirmation(
                OPERATOR, turn('t2', 'どうなってる？'), key,
                tools._AGREE_WORDS)
        # 同意語不一致では保留を消費せず、期限内の同意で通る。
        tools._require_confirmation(
            OPERATOR, turn('t3', 'はい、お願い'), key,
            tools._AGREE_WORDS)
        self.assertEqual(tools._pending, {})

    def test_parallel_presentations_coexist_by_digest(self):
        tools = Harness()
        key_a = tools._confirmation_key('submit_development_job',
                                       {'goal': 'a'})
        key_b = tools._confirmation_key('submit_development_job',
                                       {'goal': 'b'})
        tools._confirmation_required(
            OPERATOR, turn('t1', 'a'), key_a, {'goal': 'a'}, '提示')
        tools._confirmation_required(
            OPERATOR, turn('t1', 'b'), key_b, {'goal': 'b'}, '提示')
        self.assertEqual(len(tools._pending), 2)
        tools._require_confirmation(
            OPERATOR, turn('t2', 'はい、実行して'), key_a,
            tools._AGREE_WORDS)
        self.assertEqual(len(tools._pending), 1)


if __name__ == '__main__':
    unittest.main()
