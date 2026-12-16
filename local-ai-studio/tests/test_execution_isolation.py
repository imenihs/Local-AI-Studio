# -*- coding: utf-8 -*-
"""実行隔離検証（第2段階(4)）: 孫プロセス包含と予約通し。

Windows実機ではJob Object所属・孫包含・全終了照会を実assertする。
POSIXではプロセスグループで同じ契約を検証する。terminate_onlyへ
倒れた環境では証拠が不完全であることをassertし、合格扱いにしない。
実行入口の解禁判定そのものは設計書§6.3/§6で行い、本試験の合格を
OSアカウント・ACL・ネットワーク隔離の成立とは扱わない。
"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agent.process_tree import spawn_with_tree_guard
from studio.resource_grants import ResourceGrantError, WorkspaceGrants


def _wait_for(path, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if Path(path).exists():
            return True
        time.sleep(0.05)
    return False


class ExecutionIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio-project' / 'app'
        self.base.mkdir(parents=True)
        self.ws = root / 'alice'
        self.ws.mkdir()
        self.database = root / 'grants.sqlite3'
        config = {'development': {'workspaces': {
            'self': str(self.base), 'project': str(self.base.parent),
            'a': str(self.ws)}}}
        self.grants = WorkspaceGrants(
            lambda: sqlite3.connect(self.database), self.base, config)
        self.grants.replace_with_revision('alice-id', ['a'], 0)

    def test_reservation_through_flow_with_evidence(self):
        # 予約→実行→終了証拠→解放→解除の通し。
        rid = self.grants.reserve('alice-id', ['a'], 'op-through')[0][
            'reservation_id']
        self.assertEqual(self.grants.dispatch(rid)['state'], 'running')
        proc, guard = spawn_with_tree_guard(
            [sys.executable, '-c', 'pass'], {})
        try:
            proc.wait(timeout=30)
            evidence = guard.evidence(proc)
            self.assertTrue(evidence['result_collected'])
            if guard.mode == 'terminate_only':
                # 包含が成立しない環境では解放できてはならない。
                self.assertFalse(evidence['complete'])
                with self.assertRaises(ResourceGrantError):
                    self.grants.release(rid, evidence=evidence)
                self.skipTest('tree guard fell back to terminate_only: '
                              + str(guard.warning))
            self.assertTrue(evidence['complete'], evidence)
            self.assertEqual(evidence['active_processes'], 0)
            self.assertEqual(self.grants.begin_drain(rid)['state'],
                             'draining')
            self.assertEqual(
                self.grants.release(rid, evidence=evidence)['state'],
                'released')
        finally:
            guard.close()
        out = self.grants.replace_with_revision('alice-id', [], 1)
        self.assertEqual(out['revision'], 2)

    def test_grandchild_containment_blocks_release_until_tree_dead(self):
        # 親が終了しても孫が残れば証拠は不完全で解放拒否。
        # guard停止で孫まで止まり、全終了照会が揃って初めて解放できる。
        ready = Path(self.tmp.name) / 'grandchild-ready'
        heartbeat = Path(self.tmp.name) / 'grandchild-heartbeat'
        grandchild = (
            "import time\n"
            "path = %r\n"
            "open(%r, 'w').write('ready')\n"
            "while True:\n"
            "    with open(path, 'a') as f:\n"
            "        f.write('x')\n"
            "    time.sleep(0.1)\n" % (str(heartbeat), str(ready)))
        parent = (
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', %r])\n" % grandchild)
        rid = self.grants.reserve('alice-id', ['a'], 'op-grandchild')[0][
            'reservation_id']
        self.assertEqual(self.grants.dispatch(rid)['state'], 'running')
        proc, guard = spawn_with_tree_guard(
            [sys.executable, '-c', parent], {})
        try:
            self.assertTrue(_wait_for(ready), 'grandchild did not start')
            proc.wait(timeout=30)  # 親だけ終了し、孫は残る。
            if guard.mode == 'terminate_only':
                evidence = guard.evidence(proc)
                self.assertFalse(evidence['complete'])
                with self.assertRaises(ResourceGrantError):
                    self.grants.release(rid, evidence=evidence)
                self.skipTest('tree guard fell back to terminate_only: '
                              + str(guard.warning))
            self.assertIn(guard.mode, ('job_object', 'process_group'))
            evidence = guard.evidence(proc)
            self.assertTrue(evidence['result_collected'])
            self.assertFalse(evidence['complete'], evidence)
            self.assertGreaterEqual(evidence['active_processes'], 1)
            self.assertTrue(guard.tree_alive(proc))
            with self.assertRaises(ResourceGrantError):
                self.grants.release(rid, evidence=evidence)
            # 予約が残る間は解除もできない。
            with self.assertRaises(ResourceGrantError) as cm:
                self.grants.replace_with_revision('alice-id', [], 1)
            self.assertEqual(cm.exception.code, 'RESOURCE_BUSY')
            # ツリー停止で孫まで止める。
            guard.stop(proc, grace_seconds=3)
            deadline = time.monotonic() + 15
            evidence = guard.evidence(proc)
            while not evidence['complete'] and time.monotonic() < deadline:
                time.sleep(0.1)
                evidence = guard.evidence(proc)
            self.assertTrue(evidence['complete'], evidence)
            self.assertEqual(evidence['active_processes'], 0)
            self.assertFalse(guard.tree_alive(proc))
            # 孫のheartbeatが止まっていることでも死亡を確認する。
            size = heartbeat.stat().st_size
            time.sleep(0.6)
            self.assertEqual(heartbeat.stat().st_size, size)
            self.assertEqual(self.grants.begin_drain(rid)['state'],
                             'draining')
            self.assertEqual(
                self.grants.release(rid, evidence=evidence)['state'],
                'released')
        finally:
            guard.stop(proc, grace_seconds=2)
            guard.close()


if __name__ == '__main__':
    unittest.main()
