# -*- coding: utf-8 -*-
"""Ollama モデルの更新確認とワンクリック更新（担当F、2026-12-17）。

対象は config の ``models``（別名 -> モデル名）に定義済みのモデルだけ。
画面・API から任意のモデル名は受け付けず、別名だけを受けて config の
値へ解決する。任意コマンド実行の経路は持たず、固定経路だけを使う:

- ローカル状態: 対象サーバ（ollama_servers の振り分け先）の
  ``GET /api/tags``（digest・サイズ）と ``GET /api/ps``（読込中か）。
- 更新有無: モデル名が示す配布元（Ollama 公式か Hugging Face に固定）の
  manifest digest と、ローカル digest の比較。レジストリに無い
  ローカル作成モデルは「確認失敗」として理由を明示し、最新とも
  更新ありとも言わない。
- 更新: 対象サーバの ``POST /api/pull``（stream）の進捗をそのまま
  画面へ流し、完了後に短い生成（``POST /api/generate``）で動作確認
  するまでを1操作とする。

競合回避: 生成・開発ジョブが実行中の間は更新を開始しない（拒否して
理由を返す）。更新中は GPU ロックを保持し、新しい生成・ジョブの
モデル呼び出しを開始させない（待たされる）。pull は数 GB の
ダウンロードになり得るため、その間チャット生成が止まることは画面の
確認文でも明示する。

失敗時の扱い: pull 失敗・動作確認失敗では具体的なエラーを返し、
旧 digest のモデルがまだ使える状態か（タグが旧 digest を指したまま
か）を再確認して明示する。digest が変わった後の動作確認失敗では
旧版はこのタグでは使えないことを隠さない。
"""
import hashlib
import json
import re
from urllib.parse import quote

import httpx

from .model_updates_status import (  # noqa: F401 互換再輸出
    REGISTRY_BASE, ModelUpdateError, ModelUpdateStatusMixin,
    _DIGEST, _MANIFEST_ACCEPT, _SEGMENT, _http_error,
    _transport_error, normalize_digest, parse_model_ref)

class ModelUpdateService(ModelUpdateStatusMixin):
    """config 定義モデルの状態確認・更新を直列化して行う。"""

    def __init__(self, config, servers, gpu_lock=None, active_counts=None,
                 client_factory=None, registry_base=REGISTRY_BASE):
        self.config = config if isinstance(config, dict) else {}
        self.servers = servers
        self.gpu_lock = gpu_lock
        # 実行中開発ジョブ／ワークフロー数を返す callable（無ければ0）。
        self.active_counts = active_counts
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(
                timeout=httpx.Timeout(30, connect=10),
                follow_redirects=False, trust_env=False))
        self.registry_base = registry_base.rstrip('/')
        self._updating_alias = None

    # --- config 解決（対象は定義済み別名だけ） ---


    # --- 更新（pull + 動作確認） ---

    def reserve(self, alias):
        """更新開始を予約する。対象外・実行中は開始前に拒否する。"""
        name = self.resolve_alias(alias)
        parse_model_ref(name)
        reason = self.busy_reason()
        if reason:
            raise ModelUpdateError(reason, code='MODEL_IN_USE', status=409)
        self._updating_alias = alias
        return name

    async def _old_usable(self, client, url, ref, old_digest, was_installed):
        """旧 digest のモデルがまだ使えるか。再確認できなければ None。"""
        if not was_installed:
            return False
        try:
            local = await self._local_models(client, url)
        except ModelUpdateError:
            return None
        found = local.get(ref['canonical'])
        if found is None:
            return False
        if old_digest is None:
            return found['digest'] is not None
        return found['digest'] == old_digest

    @staticmethod
    def _old_usable_text(old_usable, was_installed):
        if was_installed is None:
            return '旧モデルが使える状態か確認できませんでした' \
                   '（モデル一覧を再読み込みして確認してください）'
        if not was_installed:
            return '更新前は未取得のため、使える旧モデルはありません'
        if old_usable is True:
            return '旧モデルはそのまま使える状態です'
        if old_usable is False:
            return '旧 digest のモデルはこのタグでは使えません'
        return '旧モデルが使える状態か確認できませんでした' \
               '（モデル一覧を再読み込みして確認してください）'

    async def _pull(self, client, url, name):
        """pull の進捗イベントを順に返す。失敗は ModelUpdateError。"""
        layers = {}
        last_emitted = None
        succeeded = False
        try:
            async with client.stream(
                    'POST', url + '/api/pull',
                    json={'model': name, 'stream': True},
                    timeout=httpx.Timeout(connect=15, read=600,
                                          write=30, pool=15)) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _http_error(f'モデル {name} の取得（pull）',
                                      response)
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        frame = json.loads(line)
                    except ValueError:
                        raise ModelUpdateError(
                            f'pull 応答が不正です: {line[:200]!r}',
                            code='MODEL_UPDATE_UPSTREAM',
                            status=502) from None
                    if not isinstance(frame, dict):
                        continue
                    if frame.get('error'):
                        raise ModelUpdateError(
                            f'モデル {name} の取得（pull）に失敗しました: '
                            f"{frame['error']}",
                            code='MODEL_PULL_FAILED', status=502)
                    status = str(frame.get('status') or '')
                    if status == 'success':
                        succeeded = True
                    digest = frame.get('digest')
                    total = frame.get('total')
                    completed = frame.get('completed')
                    if isinstance(digest, str) and type(total) is int \
                            and total > 0:
                        layer = layers.setdefault(
                            digest, {'total': total, 'completed': 0})
                        layer['total'] = total
                        if type(completed) is int:
                            layer['completed'] = min(completed, total)
                    total_all = sum(v['total'] for v in layers.values())
                    done_all = sum(v['completed']
                                   for v in layers.values())
                    percent = (round(done_all * 100.0 / total_all, 1)
                               if total_all else None)
                    event = {
                        'type': 'progress', 'status': status,
                        'digest': digest if isinstance(digest, str)
                        else None,
                        'total_bytes': total_all or None,
                        'completed_bytes': done_all if total_all else None,
                        'percent': percent,
                    }
                    # 進捗フレームは高頻度のため、状態か % が変わった
                    # ときだけ画面へ流す（最終 success は必ず流す）。
                    key = (status, percent)
                    if key != last_emitted or status == 'success':
                        last_emitted = key
                        yield event
        except httpx.HTTPError as exc:
            raise _transport_error(
                f'モデル {name} の取得（pull）', exc) from None
        if not succeeded:
            raise ModelUpdateError(
                f'モデル {name} の取得（pull）が完了（success）なしに'
                '終了しました',
                code='MODEL_PULL_FAILED', status=502)

    async def _verify(self, client, url, alias, name):
        """短い生成で動作確認する。結果 dict を返し、例外は投げない。"""
        make_room = getattr(self.servers, 'make_room', None)
        if make_room is not None:
            try:
                await make_room(client, alias)
            except Exception:
                pass  # 空き確保の失敗は生成結果側で表面化させる
        payload = {
            'model': name,
            'prompt': '「OK」とだけ答えてください。',
            'stream': False,
            'keep_alive': '5m',
            'options': {'num_predict': 32, 'temperature': 0},
        }
        if alias in self.config.get('thinking_models', ['qwen', 'gemma']):
            payload['think'] = False
        try:
            response = await client.post(
                url + '/api/generate', json=payload,
                timeout=httpx.Timeout(connect=15, read=600,
                                      write=30, pool=15))
        except httpx.HTTPError as exc:
            return {'ok': False, 'response': None,
                    'error': f'動作確認の生成に失敗しました: '
                             f'{type(exc).__name__}: {exc}'}
        if response.status_code != 200:
            return {'ok': False, 'response': None,
                    'error': str(_http_error('動作確認の生成', response))}
        try:
            data = response.json()
        except ValueError:
            return {'ok': False, 'response': None,
                    'error': '動作確認の生成応答が不正です（JSONでない）'}
        if data.get('error'):
            return {'ok': False, 'response': None,
                    'error': f"動作確認の生成に失敗しました: {data['error']}"}
        text = data.get('response')
        if not isinstance(text, str) or not text.strip():
            return {'ok': False, 'response': None,
                    'error': '動作確認の生成が空応答でした'
                             f"（done_reason={data.get('done_reason')!r}）"}
        return {'ok': True, 'response': text.strip()[:200], 'error': None}

    async def run_update(self, alias):
        """予約済み更新を実行し、進捗・結果イベントを順に返す。"""
        name = self.resolve_alias(alias)
        ref = parse_model_ref(name)
        url = self._server_url(alias)
        gpu_acquired = False
        old_digest = None
        was_installed = None
        try:
            if self.gpu_lock is not None:
                if self.gpu_lock.locked():
                    raise ModelUpdateError(
                        '生成またはジョブが実行中のため更新を開始しません'
                        '（対象モデル使用中の競合回避）',
                        code='MODEL_IN_USE', status=409)
                await self.gpu_lock.acquire()
                gpu_acquired = True
            jobs, workflows = self._counts()
            if jobs or workflows:
                raise ModelUpdateError(
                    f'開発ジョブ {jobs} 件・ワークフロー {workflows} 件が'
                    '実行中のため更新を開始しません',
                    code='MODEL_IN_USE', status=409)
            yield {'type': 'started', 'alias': alias, 'model': name,
                   'server_url': url}
            async with self._client_factory() as client:
                local = await self._local_models(client, url)
                found = local.get(ref['canonical'])
                was_installed = found is not None
                old_digest = found['digest'] if found else None
                yield {'type': 'progress',
                       'status': '更新前の状態を確認しました'
                       if was_installed else '未取得のため新規取得します',
                       'old_digest': old_digest, 'percent': None}
                try:
                    async for event in self._pull(client, url, name):
                        yield event
                except ModelUpdateError as exc:
                    old_usable = await self._old_usable(
                        client, url, ref, old_digest, was_installed)
                    yield {
                        'type': 'error', 'ok': False, 'alias': alias,
                        'model': name, 'code': exc.code,
                        'error': str(exc), 'old_digest': old_digest,
                        'old_usable': old_usable,
                        'message': self._old_usable_text(
                            old_usable, was_installed),
                    }
                    return
                local = await self._local_models(client, url)
                found = local.get(ref['canonical'])
                new_digest = found['digest'] if found else None
                yield {'type': 'verifying', 'alias': alias, 'model': name,
                       'old_digest': old_digest, 'new_digest': new_digest,
                       'status': '取得完了。短い生成で動作確認中…'}
                verify = await self._verify(client, url, alias, name)
                old_usable = bool(was_installed and found is not None
                                  and old_digest is not None
                                  and new_digest == old_digest)
                if verify['ok']:
                    message = (
                        '更新が完了し、動作確認も成功しました'
                        if old_digest != new_digest else
                        '既に最新で、動作確認も成功しました')
                else:
                    message = (
                        '取得（pull）は完了しましたが動作確認に失敗しました。'
                        + self._old_usable_text(old_usable, was_installed))
                yield {
                    'type': 'done', 'ok': verify['ok'], 'alias': alias,
                    'model': name, 'old_digest': old_digest,
                    'new_digest': new_digest,
                    'updated': old_digest != new_digest,
                    'verify': verify, 'old_usable': old_usable,
                    'error': verify['error'], 'message': message,
                }
        except ModelUpdateError as exc:
            yield {
                'type': 'error', 'ok': False, 'alias': alias, 'model': name,
                'code': exc.code, 'error': str(exc),
                'old_digest': old_digest, 'old_usable': None,
                'message': '更新は開始されていません'
                if exc.code == 'MODEL_IN_USE' else
                self._old_usable_text(None, was_installed),
            }
        finally:
            if gpu_acquired:
                self.gpu_lock.release()
            if self._updating_alias == alias:
                self._updating_alias = None
