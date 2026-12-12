"""Two Ollama servers on one GPU: routing by model and unloading the other server first."""
import asyncio
import json
import unittest
from pathlib import Path

import httpx

from studio07 import vram
from studio07.ollama_servers import OllamaServers

CONFIG = {'ollama_servers': [{'url': 'http://a:11434'}, {'url': 'http://b:11435/', 'kv_cache_type': 'q8_0', 'models': ['qwen']}]}


class Routing(unittest.TestCase):
    def test_url_for(self):
        s = OllamaServers(CONFIG)
        self.assertEqual(s.urls(), ['http://a:11434', 'http://b:11435'])
        self.assertEqual(s.url_for('qwen'), 'http://b:11435')
        self.assertEqual(s.url_for('mellum'), 'http://a:11434')
        self.assertEqual(OllamaServers({}, 'http://only:1').url_for('qwen'), 'http://only:1')

    def test_shipped_config(self):
        config = json.loads((Path(__file__).parents[1] / 'config.json').read_text(encoding='utf-8'))
        s = OllamaServers(config)
        self.assertNotEqual(s.url_for('qwen'), s.url_for('mellum'))
        self.assertEqual(s.url_for('mellum'), s.url_for('gemma'))
        self.assertEqual(config['ollama_servers'][1]['kv_cache_type'], 'q8_0')


class MakeRoom(unittest.TestCase):
    def run_with(self, loaded, alias, down=()):
        calls = []

        def handler(request):
            host = request.url.host
            calls.append((host, request.method, request.url.path, json.loads(request.content) if request.content else None))
            if host in down:
                raise httpx.ConnectError('down')
            if request.url.path == '/api/ps':
                return httpx.Response(200, json={'models': [{'name': n} for n in loaded.get(host, [])]})
            if request.url.path == '/api/generate':
                loaded[host] = [n for n in loaded.get(host, []) if n != json.loads(request.content)['model']]
                return httpx.Response(200, json={'done': True, 'done_reason': 'unload'})
            return httpx.Response(404)

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as h:
                await OllamaServers(CONFIG).make_room(h, alias, wait_seconds=1)
        asyncio.run(go())
        return calls

    def test_unloads_only_the_other_server(self):
        loaded = {'a': ['mellum:latest'], 'b': []}
        calls = self.run_with(loaded, 'qwen')
        self.assertIn(('a', 'POST', '/api/generate', {'model': 'mellum:latest', 'keep_alive': 0}), calls)
        self.assertFalse([c for c in calls if c[0] == 'b'])  # the target server is not touched
        self.assertEqual(loaded['a'], [])
        calls = self.run_with({'a': [], 'b': ['qwen3.5:9b']}, 'gemma')
        self.assertIn(('b', 'POST', '/api/generate', {'model': 'qwen3.5:9b', 'keep_alive': 0}), calls)

    def test_down_server_is_skipped(self):
        calls = self.run_with({'b': ['qwen3.5:9b']}, 'qwen', down=('a',))
        self.assertEqual([c[2] for c in calls], ['/api/ps'])


class MeasureBoth(unittest.TestCase):
    def test_loaded_models_from_every_server(self):
        def handler(request):
            name = {'a': 'mellum', 'b': 'qwen'}[request.url.host]
            return httpx.Response(200, json={'models': [{'name': name, 'size': 10, 'size_vram': 7}]})
        real = httpx.AsyncClient
        vram.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler))
        try:
            out = asyncio.run(vram.measure(['http://a:1', 'http://b:2']))
        finally:
            vram.httpx.AsyncClient = real
        self.assertEqual([m['name'] for m in out['loaded_models']], ['mellum', 'qwen'])
        self.assertEqual(out['loaded_models'][0]['non_gpu_bytes_estimate'], 3)


if __name__ == '__main__':
    unittest.main()
