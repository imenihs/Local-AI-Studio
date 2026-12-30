# -*- coding: utf-8 -*-
"""ほかのアプリをよけた層数の決め方（§116、設計ID I-05）。"""
import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from studio import gpu_fit
from studio.delegation import start_inference_attempt
from studio.gpu_fit import LayerFit, fitting_layers
from tests import test_candidate_check as base

RULE = {'tag': 'g:1', 'auto_mib': 6877, 'layer_mib': 142, 'fixed_mib': 1700,
        'max_layers': 48}
CONFIG = {'models': {'gemma': 'g:1', 'qwen': 'q:1'},
          'vram_management': {'gpu_index': 0, 'layer_fit': {'gemma': RULE}}}
TOTAL = 8192


class Bench:
    """Ollama の読み込み状態、GPU の使用量、時刻を自由に動かす。"""

    def __init__(self, config=CONFIG, others=2349):
        self.others, self.loaded, self.now = others, [], 100.0
        self.measured, self.ps_fails = 0, False

        async def measure(index):
            self.measured += 1
            return None if self.others is None else (TOTAL, self.others)
        self.fit = LayerFit(config, measure, lambda: self.now)

    def ask(self, alias='gemma', tag='g:1', ctx=16384):
        def handler(request):
            if self.ps_fails:
                raise httpx.ConnectError('down')
            return httpx.Response(200, json={'models': self.loaded})

        async def go():
            async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)) as h:
                return await self.fit.choose(h, 'http://a:1', alias, tag, ctx)
        return asyncio.run(go())

    def load(self, ctx=16384):
        self.loaded = [{'name': 'g:1', 'context_length': ctx}]


class LayersTest(unittest.TestCase):
    def test_layers_follow_the_free_memory(self):
        self.assertIsNone(fitting_layers(RULE, TOTAL, 849))
        seen = [fitting_layers(RULE, TOTAL, o) for o in (1000, 2349, 4000)]
        self.assertEqual(seen, [35, 26, 14])
        for others, layers in zip((1000, 2349, 4000), seen):
            used = others + RULE['fixed_mib'] + layers * RULE['layer_mib']
            self.assertLessEqual(used, TOTAL - gpu_fit.HEADROOM_MIB)
        self.assertEqual(fitting_layers(RULE, TOTAL, 9000), 0)
        # 全部の層を載せる形は測っていないので、測った層数までにする。
        self.assertEqual(
            fitting_layers({**RULE, 'max_layers': 32}, TOTAL, 1000), 32)

    def test_only_the_measured_model_is_changed(self):
        b = Bench()
        self.assertIsNone(b.ask('qwen', 'q:1'))
        # 同じ呼び名でも、別のモデルに替わっていれば使わない。
        self.assertIsNone(b.ask('gemma', 'g:2'))
        self.assertEqual(b.measured, 0)
        self.assertEqual(b.ask(), 26)

    def test_broken_or_missing_settings_leave_it_to_ollama(self):
        for rules in (None, [], {'gemma': 3}, {'gemma': {'tag': 'g:1'}},
                      {'gemma': {**RULE, 'layer_mib': 0}},
                      {'gemma': {**RULE, 'fixed_mib': '1700'}}):
            b = Bench({'models': {}, 'vram_management': {'layer_fit': rules}})
            self.assertIsNone(b.ask(), rules)
        self.assertIsNone(Bench({'vram_management': None}).ask())
        self.assertIsNone(Bench({}).ask())


class LoadedTest(unittest.TestCase):
    def test_the_same_value_is_kept_while_loaded(self):
        b = Bench()
        self.assertEqual(b.ask(), 26)
        b.load()
        b.others = 849   # 空いても、読み直しはしない。
        self.assertEqual(b.ask(), 26)
        self.assertEqual(b.measured, 1)
        b.now += 31
        self.assertEqual(b.ask(), 26)
        self.assertEqual(b.measured, 2)
        b.loaded = []    # 降ろされたら、次は空きに合わせる。
        self.assertIsNone(b.ask())

    def test_a_large_increase_reloads_with_fewer_layers(self):
        b = Bench(others=849)
        self.assertIsNone(b.ask())
        b.load()
        b.now += 31
        b.others = 1200   # はみ出しが小さい。読み直す方が遅い。
        self.assertIsNone(b.ask())
        b.now += 31
        b.others = 2349
        self.assertEqual(b.ask(), 26)
        b.now += 31
        b.others = 2600
        self.assertEqual(b.ask(), 26)

    def test_another_context_length_is_decided_again(self):
        b = Bench()
        self.assertEqual(b.ask(), 26)
        b.load(ctx=8192)
        b.others = 849
        self.assertIsNone(b.ask(ctx=16384))

    def test_loaded_before_studio_restarted(self):
        b = Bench(others=849)
        b.load()
        self.assertIsNone(b.ask())
        b = Bench(others=2349)
        b.load()
        self.assertEqual(b.ask(), 26)

    def test_unmeasured_never_causes_a_reload(self):
        b = Bench(others=None)
        self.assertIsNone(b.ask())
        b.others = 2349
        self.assertEqual(b.ask(), 26)
        b.load()
        b.now += 31
        b.others = None
        self.assertEqual(b.ask(), 26)
        b.now += 31
        b.ps_fails = True
        self.assertEqual(b.ask(), 26)

    def test_status_shows_only_what_is_reduced_now(self):
        b = Bench()
        b.ask()
        self.assertEqual(b.fit.status(['g:1']), [{
            'model': 'gemma', 'layers': 26, 'others_mib': 2349}])
        self.assertEqual(b.fit.status([]), [])
        self.assertEqual(Bench().fit.status(['g:1']), [])


class MeasureTest(unittest.TestCase):
    def run_with(self, ollama, used=5000):
        values = list(ollama)

        async def gpu(index):
            if isinstance(used, Exception):
                raise used
            return {'total_mib': TOTAL, 'used_mib': used}

        async def now(_):
            return None
        with patch.object(gpu_fit, 'ollama_vram_mib',
                          side_effect=lambda: values.pop(0)), \
                patch.object(gpu_fit, 'gpu_memory', gpu), \
                patch.object(gpu_fit.asyncio, 'sleep', now):
            return asyncio.run(gpu_fit.others_memory(0))

    def test_values_taken_while_unloading_are_not_used(self):
        # 降ろしている途中の値で、ほかのアプリの分を多く見積もらない。
        self.assertEqual(self.run_with([4000, 1000, 1000, 1000]),
                         (TOTAL, 4000))
        self.assertIsNone(self.run_with(range(0, 8000, 1000)))

    def test_unavailable_is_not_zero(self):
        self.assertIsNone(self.run_with([None, None]))
        self.assertIsNone(self.run_with([0, 0], FileNotFoundError('x')))
        self.assertIsNone(self.run_with([0, 0], RuntimeError('x')))


class WiringTest(base.CandidateBase):
    """送る値と、画面へ返す値が、本物のアプリでつながっていること。"""

    def setUp(self):
        super().setUp()
        self.S = self.m.S
        tag = self.m.CONFIG['models']['gemma']
        self.rule = {**RULE, 'tag': tag}
        self.m.CONFIG['vram_management'] = {
            'gpu_index': 0, 'layer_fit': {'gemma': self.rule}}
        self.S.LAYER_FIT._measure = AsyncMock(return_value=(TOTAL, 2349))
        self.tag = tag

    def ask(self, model):
        sent, sink = [], {}

        async def infer(h, model, messages, stream=False, **extra):
            sent.append(extra['options'])
            yield {'message': {'content': 'はい'}}
            yield {'done': True, 'done_reason': 'stop', 'message': {}}

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, json={'models': []}))) as h:
                return await self.S.complete(
                    h, model, [{'role': 'user', 'content': 'x'}],
                    phase_sink=sink)
        with patch.object(self.S, 'infer', infer):
            asyncio.run(go())
        return sent[0], sink['inference_attempts'][0]['gpu_layers']

    def test_the_value_reaches_ollama_and_the_record(self):
        options, recorded = self.ask('gemma')
        self.assertEqual((options['num_gpu'], recorded), (26, 26))
        options, recorded = self.ask('qwen')
        self.assertNotIn('num_gpu', options)
        self.assertIsNone(recorded)

    def test_the_status_api_shows_it(self):
        self.ask('gemma')
        with patch('studio.integration.measure', AsyncMock(return_value={
                'gpu': None, 'errors': [],
                'loaded_models': [{'name': self.tag}]})):
            got = self.c.get('/api/v1/vram').json()
        self.assertEqual(got['reduced_models'], [
            {'model': 'gemma', 'layers': 26, 'others_mib': 2349}])


class ShippedTest(unittest.TestCase):
    def test_shipped_values_match_the_shipped_models(self):
        config = json.loads((Path(gpu_fit.__file__).parents[1]
                             / 'config.json').read_text(encoding='utf-8'))
        rules = (config.get('vram_management') or {}).get('layer_fit')
        if rules is None:
            self.skipTest('候補の検証では、設定を最小に作り替えている')
        fit = LayerFit(config)
        for alias in rules:
            self.assertIsNotNone(fit.rule(alias, config['models'][alias]))

    def test_record_says_how_many_layers_were_used(self):
        sink = {}
        start_inference_attempt(sink, 0, {'options': {'num_gpu': 26}})
        start_inference_attempt(sink, 1, {'options': {}})
        self.assertEqual([r['gpu_layers'] for r in
                          sink['inference_attempts']], [26, None])


if __name__ == '__main__':
    unittest.main()
