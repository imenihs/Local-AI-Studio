# KVキャッシュ型が異なる複数のOllamaサーバを、モデル別名で振り分けるための対応表と空き確保。
# VRAMには1モデルしか載らない前提で、別サーバのモデルを降ろしてから対象を載せる。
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


# 設定が無ければ既定URLの単一サーバとして振る舞い、単体構成でも同じ経路を通す。
class OllamaServers:
    def __init__(self, config, default_url=DEFAULT_URL):
        self.config = config
        self.default_url = default_url

    def servers(self):
        listed = self.config.get('ollama_servers') or []
        return listed if listed else [{'url': self.default_url}]

    def urls(self):
        return [s['url'].rstrip('/') for s in self.servers()]

    # 2台目以降に明示された別名だけをそちらへ向け、それ以外は先頭の既定サーバへ向ける。
    def url_for(self, alias):
        for server in self.servers()[1:]:
            models = server.get('models', [])
            # 文字列設定だと部分一致（'qwe' in 'qwen'）で誤振り分けするため型を限定する。
            if isinstance(models, (list, tuple, set)) and alias in models:
                return server['url'].rstrip('/')
        return self.urls()[0]

    async def loaded_context(self, h, alias, tag):
        """今載っているモデルの文脈の大きさ。載っていない・分からないときは None。"""
        try:
            listed = (await h.get(self.url_for(alias) + '/api/ps',
                                  timeout=5)).json()['models']
            sizes = [m.get('context_length') for m in listed
                     if m.get('name') == tag]
        except (httpx.HTTPError, ValueError, KeyError, TypeError,
                AttributeError):
            return None
        return sizes[0] if sizes and type(sizes[0]) is int else None

    # 対象以外のサーバに載っているモデルを全てアンロードし、実際に空くまで短時間待つ。
    # 応答しないサーバは何も保持していないとみなして先へ進む（全体を止めない）。
    async def make_room(self, h, alias, wait_seconds=15.0):
        """Unload every model held by the other servers. A server that is down holds nothing.

        アンロード要求や解放確認の失敗で推論全体を落とさない代わりに、
        残留モデルと要求エラーを戻り値で明示する（無言でVRAM溢れさせない）。
        呼び出し側が戻り値を無視しても従来どおり推論は続行できる。
        """
        if type(wait_seconds) not in (int, float):
            wait_seconds = 15.0
        target = self.url_for(alias)
        remaining, request_errors = [], []
        for url in dict.fromkeys(self.urls()):
            if url == target:
                continue
            try:
                loaded = (await h.get(url + '/api/ps', timeout=5)).json().get('models', [])
            except (httpx.HTTPError, ValueError):
                continue
            if not isinstance(loaded, list):
                continue
            names = [m['name'] for m in loaded
                     if isinstance(m, dict) and isinstance(m.get('name'), str) and m['name']]
            for name in names:
                try:
                    await h.post(url + '/api/generate', json={'model': name, 'keep_alive': 0}, timeout=60)
                except (httpx.HTTPError, ValueError):
                    request_errors.append(name)
            # アンロードは非同期に進むため、解放完了をポーリングで確認してから次工程へ渡す。
            # 確認自体が失敗したら残留扱いにし、不明を空きと誤認しない。
            deadline = asyncio.get_running_loop().time() + max(0.0, float(wait_seconds))
            while names and asyncio.get_running_loop().time() < deadline:
                try:
                    loaded = (await h.get(url + '/api/ps', timeout=5)).json().get('models', [])
                except (httpx.HTTPError, ValueError):
                    break
                if not isinstance(loaded, list):
                    break
                names = [m['name'] for m in loaded
                         if isinstance(m, dict) and isinstance(m.get('name'), str) and m['name']]
                if names:
                    await asyncio.sleep(0.25)
            remaining += names
        return {'remaining': remaining, 'unload_request_errors': request_errors}
