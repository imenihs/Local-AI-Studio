"""VRAM policy guards and benchmark probe display fields (担当AE)."""
import asyncio
import unittest

from studio import vram
from studio.vram_policy import select_verified_context

BASE = dict(model='qwen', digest='d', gpu_uuid='g', driver='1', now=100000.0, manual_cap=32768)


def record(**kw):
    r = {'probe_kind': 'full_context_validation', 'model': 'qwen', 'num_ctx': 16384,
         'measured_at': 99999.0, 'status': 'pass', 'environment_verified': True,
         'environment': {'model_digest': 'd', 'gpu_uuid': 'g', 'driver': '1'},
         'prompt_tokens': 14000, 'generation_tokens': 1000,
         'sampled_min_free_mib': 512, 'generation_tps': 20.0}
    r.update(kw)
    return r


class SelectGuards(unittest.TestCase):
    def test_valid_record_selected(self):
        self.assertEqual(select_verified_context([record()], **BASE), 16384)

    def test_bad_config_types_do_not_certify_or_crash(self):
        for kw in ({'manual_cap': '32768'}, {'manual_cap': True}, {'min_free_mib': '256'},
                   {'now': None}, {'max_age_seconds': float('inf')}):
            self.assertIsNone(select_verified_context([record()], **{**BASE, **kw}), kw)
        self.assertIsNone(select_verified_context(None, **BASE))
        self.assertIsNone(select_verified_context([record(environment='junk')], **BASE))


class LoadProbeDisplay(unittest.TestCase):
    def test_invalid_kind_and_ctx_are_explicit_errors(self):
        async def run(model, ctx):
            return {'done': True, 'eval_count': 1}
        with self.assertRaises(ValueError):
            asyncio.run(vram.load_probe('http://a:1', 'qwen', 8192, run, kind='ful'))
        with self.assertRaises(ValueError):
            asyncio.run(vram.load_probe('http://a:1', 'qwen', True, run))

    def test_short_probe_never_certifies(self):
        async def fake_measure(url, gpu_index=0):
            return {'measured_at': 0, 'gpu': None, 'loaded_models': [], 'errors': ['x']}
        async def run(model, ctx):
            return {'done': True, 'done_reason': 'stop', 'eval_count': 5,
                    'eval_duration': 1000000000, 'prompt_eval_count': 3,
                    'prompt_eval_duration': 1000000000}
        real = vram.measure
        vram.measure = fake_measure
        try:
            out = asyncio.run(vram.load_probe('http://a:1', 'qwen', 8192, run))
        finally:
            vram.measure = real
        self.assertEqual(out['status'], 'pass')
        self.assertFalse(out['gpu_measured'])
        self.assertFalse(out['certifies_context'])


if __name__ == '__main__':
    unittest.main()
