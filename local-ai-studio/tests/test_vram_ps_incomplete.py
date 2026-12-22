# -*- coding: utf-8 -*-
"""VRAM 計測で Ollama /api/ps の報告が不完全なとき 0 と表示しない（設計ID I）。

gemma4 では /api/ps が補助部分だけの大きさを返し、GPU 外の推定が 0 になって
いた。モデルファイルより明らかに小さい報告は「不完全」として推定を出さない。
"""
import asyncio
import unittest

import httpx

from studio import vram


def measure_with(handler, urls=('http://a:1', 'http://b:2')):
    real = httpx.AsyncClient
    vram.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler))
    try:
        return asyncio.run(vram.measure(list(urls)))
    finally:
        vram.httpx.AsyncClient = real


def ollama_errors(out):
    # nvidia-smi は実物を呼ぶため、使えない環境（候補の検証など）では失敗する。
    return [e for e in out['errors'] if not e.startswith('nvidia-smi')]


GIB = 1024 ** 3


class PsReportIncompleteTest(unittest.TestCase):
    def test_gemma_like_report_is_marked_unknown_not_zero(self):
        def handler(request):
            if request.url.path == '/api/tags':
                return httpx.Response(200, json={'models': [
                    {'name': 'gemma4:12b', 'size': 7 * GIB},
                    {'name': 'qwen3.5:9b', 'size': 6 * GIB}]})
            if request.url.host == 'a':
                # 補助部分だけの報告（size = size_vram = 約1 GB）。
                return httpx.Response(200, json={'models': [
                    {'name': 'gemma4:12b', 'size': 1 * GIB, 'size_vram': 1 * GIB}]})
            return httpx.Response(200, json={'models': [
                {'name': 'qwen3.5:9b', 'size': 6 * GIB, 'size_vram': 5 * GIB}]})
        out = measure_with(handler)
        gemma, qwen = out['loaded_models']
        self.assertTrue(gemma['ps_report_incomplete'])
        self.assertIsNone(gemma['non_gpu_bytes_estimate'])
        self.assertEqual(gemma['file_size_bytes'], 7 * GIB)
        # まともな報告は従来どおり推定を出す。
        self.assertNotIn('ps_report_incomplete', qwen)
        self.assertEqual(qwen['non_gpu_bytes_estimate'], 1 * GIB)
        self.assertEqual(ollama_errors(out), [])

    def test_tags_failure_keeps_measurement(self):
        def handler(request):
            if request.url.path == '/api/tags':
                raise httpx.ConnectError('down')
            return httpx.Response(200, json={'models': [
                {'name': 'm', 'size': 10, 'size_vram': 7}]})
        out = measure_with(handler, urls=('http://a:1',))
        # 照合できないだけで、従来の推定と結果は失わない。
        self.assertEqual(out['loaded_models'][0]['non_gpu_bytes_estimate'], 3)
        self.assertNotIn('ps_report_incomplete', out['loaded_models'][0])
        self.assertEqual(ollama_errors(out), [])


if __name__ == '__main__':
    unittest.main()
