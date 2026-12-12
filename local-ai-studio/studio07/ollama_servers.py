"""Several Ollama servers sharing one GPU, each with its own KV cache type.

Ollama sets the KV cache type per server (OLLAMA_KV_CACHE_TYPE), not per model. Measured on
the GTX 1080 (2026-12-12, ~15k-token inputs): Qwen generates ~45% faster with q8_0, while
Mellum (-35%) and Gemma (-57%) are slower, with no accuracy difference found for Qwen. So
config.json "ollama_servers" lists servers; the first is the default, the others name the
model aliases they serve. tools/start-ollama.ps1 starts them from the same list.

Only one model fits in the 8 GB VRAM, so before a model is used, models loaded on the
other servers are unloaded; otherwise the new model would spill to the CPU.
"""
import asyncio

import httpx

DEFAULT_URL = 'http://127.0.0.1:11434'


class OllamaServers:
    def __init__(self, config, default_url=DEFAULT_URL):
        self.config = config
        self.default_url = default_url

    def servers(self):
        listed = self.config.get('ollama_servers') or []
        return listed if listed else [{'url': self.default_url}]

    def urls(self):
        return [s['url'].rstrip('/') for s in self.servers()]

    def url_for(self, alias):
        for server in self.servers()[1:]:
            if alias in server.get('models', []):
                return server['url'].rstrip('/')
        return self.urls()[0]

    async def make_room(self, h, alias, wait_seconds=15.0):
        """Unload every model held by the other servers. A server that is down holds nothing."""
        target = self.url_for(alias)
        for url in self.urls():
            if url == target:
                continue
            try:
                loaded = (await h.get(url + '/api/ps', timeout=5)).json().get('models', [])
            except (httpx.HTTPError, ValueError):
                continue
            for model in loaded:
                await h.post(url + '/api/generate', json={'model': model['name'], 'keep_alive': 0}, timeout=60)
            deadline = asyncio.get_running_loop().time() + wait_seconds
            while loaded and asyncio.get_running_loop().time() < deadline:
                loaded = (await h.get(url + '/api/ps', timeout=5)).json().get('models', [])
                if loaded:
                    await asyncio.sleep(0.25)
