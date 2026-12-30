# -*- coding: utf-8 -*-
"""GPU の分け合いの計測（設計ID I・§78）。"""
import asyncio
import os
import shutil
import time
import unittest
from unittest.mock import patch

from studio import gpu_fit, gpu_share, vram
from studio.delegation import (finish_inference_attempt,
                               start_inference_attempt,
                               take_inference_attempts)


def engine(pid, eng, kind, gpu='0x0_0x1'):
    return 'pid_%s_luid_%s_phys_0_eng_%s_engtype_%s' % (pid, gpu, eng, kind)


class SummaryTest(unittest.TestCase):
    def test_ollama_and_others_are_separated(self):
        out = gpu_share.summarize_engines([
            (engine(1, 0, '3D'), 60.0),
            (engine(2, 0, '3D'), 5.0), (engine(3, 0, '3D'), 7.0),
            (engine(2, 1, '3D'), 4.0),
            (engine(2, 5, 'VideoDecode'), 40.0),
            (engine(3, 6, 'Copy'), 0.2),
            # Ollama が使っていない別の GPU は、速度に関係しない。
            (engine(4, 0, '3D', gpu='0x0_0x9'), 99.0),
            ('_Total', 100.0)], lambda pid: pid == '1')
        self.assertEqual(out['ollama_percent'], {'3D': 60.0})
        self.assertEqual(out['others_percent'],
                         {'VideoDecode': 40.0, '3D': 12.0})

    def test_unknown_ollama_usage_is_not_zero(self):
        out = gpu_share.summarize_engines(
            [(engine(2, 0, '3D'), 30.0)], lambda pid: False)
        self.assertIsNone(out['ollama_percent'])
        self.assertEqual(out['others_percent'], {'3D': 30.0})

    def test_unavailable_is_reported_as_not_measured(self):
        with patch.object(gpu_share, '_Query', side_effect=OSError):
            share = gpu_share.GpuShare()
            time.sleep(0.05)
            self.assertIsNone(share.finish())
            self.assertIsNone(gpu_share.ollama_vram_mib())

    @unittest.skipUnless(os.name == 'nt' and shutil.which('nvidia-smi'),
                         'WindowsのGPUがある環境だけ')
    def test_real_counters_answer(self):
        share = gpu_share.GpuShare()
        for _ in range(100):
            if share._query:
                break
            time.sleep(0.05)
        time.sleep(0.2)
        out = share.finish()
        self.assertEqual(set(out), {'ollama_percent', 'others_percent'})
        self.assertIsNone(share.finish())


class RecordTest(unittest.TestCase):
    def test_attempts_keep_the_share_and_no_live_object(self):
        measured = {'ollama_percent': {'3D': 80.0}, 'others_percent': {}}
        with patch('studio.delegation.GpuShare') as made:
            made.return_value.finish.return_value = measured
            sink = {}
            start_inference_attempt(sink, 0, {})
            finish_inference_attempt(sink, 'length')
            start_inference_attempt(sink, 1, {})
            records = take_inference_attempts(sink, 'cancelled')
        self.assertEqual([r['finish'] for r in records],
                         ['length', 'cancelled'])
        for record in records:
            self.assertEqual(record['gpu_share'], measured)
            self.assertFalse([k for k in record if k.startswith('_')])


class VramBreakdownTest(unittest.TestCase):
    def measure(self, ollama_mib):
        class Proc:
            returncode = 0

            async def communicate(self):
                return b'GPU, uuid, 8192, 7500, 692, 1.0\n', b''

        async def spawn(*args, **kwargs):
            return Proc()
        with patch.object(vram, 'ollama_vram_mib', return_value=ollama_mib), \
                patch.object(gpu_fit.shutil, 'which', return_value='nvidia-smi'), \
                patch.object(asyncio, 'create_subprocess_exec', spawn):
            return asyncio.run(vram.measure([]))['gpu']

    def test_breakdown(self):
        gpu = self.measure(6200)
        self.assertEqual((gpu['ollama_used_mib'], gpu['others_used_mib']),
                         (6200, 1300))

    def test_not_measured_stays_unknown(self):
        gpu = self.measure(None)
        self.assertIsNone(gpu['others_used_mib'])


if __name__ == '__main__':
    unittest.main()
