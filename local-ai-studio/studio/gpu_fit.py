# -*- coding: utf-8 -*-
"""ほかのアプリが使う分をよけて、GPU に載せる層数を決める（設計ID I-05・§116）。

Ollama は、ほかのアプリが GPU メモリをどれだけ使っていても、空きをいつも同じ量と
見なす（GTX 1080 で 7185 MiB）。はみ出した分は、計算のたびに GPU と本体メモリの間を
往復し、gemma4 の入力の処理が 1/6 まで遅くなった。載せる層を減らせば戻る。

減らすのは、減らした方が速いと実測したモデルだけ。値は config.json の
vram_management.layer_fit に置き、モデルのタグが違えば使わない（別のモデルで測った
値を当てはめない）。層数を渡すと、画像を読む部品は GPU に載らなくなる。
"""
import asyncio
import math
import shutil
import time

import httpx

from .gpu_share import ollama_vram_mib

# 実測で、はみ出さずに動いた最大の使用量は 7759 / 8192 MiB だった。
HEADROOM_MIB = 450
# 読み込んだ後に、ほかのアプリの使用量を測り直す間隔。1回の返答の中で何度も
# 呼ばれるので、毎回は測らない。
RECHECK_SECONDS = 30
# 読み直しには約8秒かかる。はみ出しがこれより少なければ、読み直さない。
RELOAD_MIB = 400
_FIELDS = ('auto_mib', 'layer_mib', 'fixed_mib', 'max_layers')


async def gpu_memory(gpu_index=0):
    """nvidia-smi の値。使えないときは例外。"""
    exe = shutil.which('nvidia-smi')
    if not exe:
        raise FileNotFoundError('nvidia-smi unavailable')
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, '-i', str(int(gpu_index)),
            '--query-gpu=name,uuid,memory.total,memory.used,memory.free,'
            'driver_version', '--format=csv,noheader,nounits',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await asyncio.wait_for(proc.communicate(), 5)
        if proc.returncode:
            raise RuntimeError('nvidia-smi failed')
        # GPU名にカンマが含まれても壊れないよう右側5項目だけを切り分ける。
        name, uuid, total, used, free, driver = [
            x.strip() for x in stdout.decode().strip().rsplit(',', 5)]
        return {'name': name, 'uuid': uuid, 'total_mib': int(total),
                'used_mib': int(used), 'free_mib': int(free),
                'driver': driver}
    finally:
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()


async def others_memory(gpu_index=0):
    """（全体, Ollama 以外が使う量）MiB。測れないときは None。

    モデルを降ろしている最中は、2つの計測の間に値が動く。前後で Ollama の
    使用量が変わらなかったときだけ使う。
    """
    for _ in range(4):
        before = await asyncio.to_thread(ollama_vram_mib)
        try:
            gpu = await gpu_memory(gpu_index)
        except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
            return None
        after = await asyncio.to_thread(ollama_vram_mib)
        if type(before) is not int or type(after) is not int:
            return None
        if abs(before - after) <= 100:
            return gpu['total_mib'], max(0, gpu['used_mib'] - after)
        await asyncio.sleep(0.3)
    return None


def fitting_layers(rule, total_mib, others_mib):
    """はみ出さずに載る層数。Ollama に任せても収まるなら None。"""
    room = total_mib - HEADROOM_MIB - others_mib
    if rule['auto_mib'] <= room:
        return None
    layers = math.floor((room - rule['fixed_mib']) / rule['layer_mib'])
    return min(rule['max_layers'], max(0, layers))


def overflow_mib(rule, total_mib, others_mib, layers):
    """今の置き方のまま使うと、はみ出す量。"""
    used = rule['auto_mib'] if layers is None \
        else rule['fixed_mib'] + layers * rule['layer_mib']
    return others_mib + used - (total_mib - HEADROOM_MIB)


class LayerFit:
    """モデルを読み込む直前に層数を決め、読み込んでいる間は同じ値を使う。

    値を変えるとモデルの読み直しになるため、ほかのアプリの使用量が大きく
    増えたときだけ変える。測れないときは、これまでどおり Ollama に任せる。
    """

    def __init__(self, config, measure=others_memory, clock=time.monotonic):
        self.config, self._measure, self._clock = config, measure, clock
        self._placed = {}   # タグ -> 今の置き方

    def rule(self, alias, tag):
        management = self.config.get('vram_management')
        rules = management.get('layer_fit') \
            if isinstance(management, dict) else None
        rule = rules.get(alias) if isinstance(rules, dict) else None
        if not isinstance(rule, dict) or rule.get('tag') != tag or any(
                type(rule.get(k)) is not int or rule[k] <= 0
                for k in _FIELDS):
            return None
        return rule

    async def choose(self, h, url, alias, tag, num_ctx):
        """この要求で送る num_gpu。None なら送らない。"""
        rule = self.rule(alias, tag)
        if rule is None:
            return None
        placed, now = self._placed.get(tag), self._clock()
        loaded = await self._loaded(h, url, tag, num_ctx)
        if loaded is None:
            # 読み込みの状態が分からない。値を変えて、余計な読み直しを起こさない。
            return placed['layers'] if placed else None
        if loaded and placed is None:
            # Studio の再起動の前に読み込まれたもの。置き方は分からないが、
            # 値を送らなければ読み直しは起きない。
            placed = self._placed[tag] = {
                'layers': None, 'others_mib': None, 'checked': None}
        if loaded and placed['checked'] is not None \
                and now - placed['checked'] < RECHECK_SECONDS:
            return placed['layers']
        index = self.config['vram_management'].get('gpu_index', 0)
        measured = await self._measure(index)
        if measured is None:
            if not loaded:
                self._placed.pop(tag, None)
                return None
            placed['checked'] = now
            return placed['layers']
        total, others = measured
        layers = fitting_layers(rule, total, others)
        if loaded:
            placed['checked'] = now
            if overflow_mib(rule, total, others,
                            placed['layers']) < RELOAD_MIB:
                return placed['layers']
        self._placed[tag] = {'layers': layers, 'others_mib': others,
                             'checked': now}
        return layers

    async def _loaded(self, h, url, tag, num_ctx):
        """同じ文脈の長さで読み込まれているか。違えば、どのみち読み直しになる。

        長さの報告が無いときは、読み込まれていると見なす。確かめられないときは None。
        """
        try:
            listed = (await h.get(url + '/api/ps', timeout=5)).json()['models']
            return any(m.get('name') == tag
                       and m.get('context_length', num_ctx) == num_ctx
                       for m in listed)
        except (httpx.HTTPError, ValueError, KeyError, TypeError,
                AttributeError):
            return None

    def status(self, loaded_tags):
        """今読み込まれていて、層を減らしているモデル（画面に出す）。"""
        management = self.config.get('vram_management')
        rules = management.get('layer_fit') \
            if isinstance(management, dict) else None
        out = []
        for alias in rules if isinstance(rules, dict) else ():
            tag = (self.config.get('models') or {}).get(alias)
            rule, placed = self.rule(alias, tag), self._placed.get(tag)
            if rule and placed and placed['layers'] is not None \
                    and tag in loaded_tags:
                out.append({'model': alias, 'layers': placed['layers'],
                            'others_mib': placed['others_mib']})
        return out
