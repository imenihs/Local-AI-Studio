# -*- coding: utf-8 -*-
"""Ollama モデルの更新確認とワンクリック更新（担当F、2026-12-17）。

対象は config の ``models``（別名 -> モデル名）に定義済みのモデルだけ。
画面・API から任意のモデル名は受け付けず、別名だけを受けて config の
値へ解決する。任意コマンド実行の経路は持たず、固定経路だけを使う:

- ローカル状態: 対象サーバ（ollama_servers の振り分け先）の
  ``GET /api/tags``（digest・サイズ）と ``GET /api/ps``（読込中か）。
- 更新有無: Ollama 公式レジストリ（registry.ollama.ai 固定）の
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

# レジストリは公式固定。config や画面入力で差し替えられる経路は持たない。
REGISTRY_BASE = 'https://registry.ollama.ai'
_MANIFEST_ACCEPT = ', '.join((
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.docker.distribution.manifest.v2+json',
    'application/vnd.oci.image.index.v1+json',
    'application/vnd.docker.distribution.manifest.list.v2+json',
))
# モデル名の各要素（名前空間・モデル名・タグ）の許可形。スラッシュや
# コロンによる経路の細工（別レジストリ・別タグへのすり替え）を防ぐ。
_SEGMENT = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
_DIGEST = re.compile(r'^[0-9a-f]{64}$')


class ModelUpdateError(ValueError):
    """更新確認・更新の明示エラー（code と HTTP status 付きで UI へ出す）。"""

    def __init__(self, message, code='MODEL_UPDATE_INVALID', status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def parse_model_ref(name):
    """config のモデル名を名前空間・モデル名・タグへ分解する。

    ``qwen3.5:9b`` / ``user/model:tag`` / ``model``（タグ省略=latest）
    の形だけを受ける。ホスト名付き・digest 指定・経路細工は拒否する。
    """
    if not isinstance(name, str) or not name.strip() or name != name.strip():
        raise ModelUpdateError(f'モデル名が不正です: {name!r}',
                               code='MODEL_NAME_INVALID', status=500)
    if '@' in name or '://' in name or '\\' in name or ' ' in name:
        raise ModelUpdateError(
            f'モデル名の形式に対応していません: {name!r}'
            '（ホスト名・digest指定は使えません）',
            code='MODEL_NAME_INVALID', status=500)
    parts = name.split('/')
    if len(parts) > 2 or any(not part for part in parts):
        raise ModelUpdateError(f'モデル名が不正です: {name!r}',
                               code='MODEL_NAME_INVALID', status=500)
    last = parts[-1]
    if ':' in last:
        model, _, tag = last.partition(':')
        if ':' in tag:
            raise ModelUpdateError(f'モデル名が不正です: {name!r}',
                                   code='MODEL_NAME_INVALID', status=500)
    else:
        model, tag = last, 'latest'
    namespace = parts[0] if len(parts) == 2 else 'library'
    for label, value in (('名前空間', namespace), ('モデル名', model),
                         ('タグ', tag)):
        if not _SEGMENT.fullmatch(value):
            raise ModelUpdateError(
                f'モデル名の{label}が不正です: {name!r}',
                code='MODEL_NAME_INVALID', status=500)
    # ローカル一覧（/api/tags）の表記に合わせ、library は省略する。
    canonical = (f'{model}:{tag}' if namespace == 'library'
                 else f'{namespace}/{model}:{tag}')
    return {'namespace': namespace, 'model': model, 'tag': tag,
            'canonical': canonical}


def normalize_digest(value):
    """``sha256:<hex>`` 形式の digest を hex 部分だけに正規化する。"""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text.startswith('sha256:'):
        text = text[len('sha256:'):]
    return text if _DIGEST.fullmatch(text) else None


def _http_error(action, response):
    body = ''
    try:
        body = response.text.strip()[:300]
    except Exception:
        body = ''
    return ModelUpdateError(
        f'{action}に失敗しました（HTTP {response.status_code}'
        + (f': {body}' if body else '') + '）',
        code='MODEL_UPDATE_UPSTREAM', status=502)


def _transport_error(action, exc):
    return ModelUpdateError(
        f'{action}に失敗しました: {type(exc).__name__}: {exc}',
        code='MODEL_UPDATE_UPSTREAM', status=502)


class ModelUpdateService:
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

    def configured_models(self):
        models = self.config.get('models')
        if not isinstance(models, dict) or not models:
            raise ModelUpdateError(
                'config に models（別名 -> モデル名）が定義されていません',
                code='MODEL_CONFIG_MISSING', status=500)
        return [(alias, name) for alias, name in models.items()
                if isinstance(alias, str) and alias]

    def resolve_alias(self, alias):
        """別名を config のモデル名へ解決する。未定義の別名は拒否する。"""
        if not isinstance(alias, str) or not alias:
            raise ModelUpdateError('モデル別名を指定してください')
        for known, name in self.configured_models():
            if known == alias:
                if not isinstance(name, str) or not name:
                    raise ModelUpdateError(
                        f'config の models[{alias!r}] が不正です: {name!r}',
                        code='MODEL_CONFIG_INVALID', status=500)
                return name
        known = ', '.join(a for a, _ in self.configured_models())
        raise ModelUpdateError(
            f'config に定義されていないモデル別名です: {alias!r}'
            f'（対象は定義済みの {known} のみ）',
            code='MODEL_ALIAS_UNKNOWN', status=404)

    def _server_url(self, alias):
        url_for = getattr(self.servers, 'url_for', None)
        if url_for is None:
            raise ModelUpdateError('Ollama サーバの振り分けが未設定です',
                                   code='MODEL_CONFIG_INVALID', status=500)
        return str(url_for(alias)).rstrip('/')

    def _counts(self):
        if self.active_counts is None:
            return 0, 0
        try:
            jobs, workflows = self.active_counts()
            return int(jobs or 0), int(workflows or 0)
        except Exception:
            # 数えられないときは「実行中なし」と偽らず、更新を止める側へ倒す。
            return -1, -1

    def busy_reason(self):
        """今更新を開始できない理由。開始できる場合は None。"""
        if self._updating_alias:
            return f'モデル {self._updating_alias} を更新中です。' \
                   '完了するまでお待ちください'
        if self.gpu_lock is not None and self.gpu_lock.locked():
            return '生成またはジョブが実行中です（GPU使用中）。' \
                   '完了してから更新してください'
        jobs, workflows = self._counts()
        if jobs < 0:
            return '実行中ジョブの状態を確認できないため更新を開始しません'
        if jobs or workflows:
            return (f'開発ジョブ {jobs} 件・ワークフロー {workflows} 件が'
                    '実行中です。完了してから更新してください')
        return None

    # --- Ollama / レジストリへの固定経路アクセス ---

    async def _local_models(self, client, url):
        """対象サーバの取得済みモデル一覧を canonical 名 -> 情報で返す。"""
        try:
            response = await client.get(url + '/api/tags', timeout=15)
        except httpx.HTTPError as exc:
            raise _transport_error(
                f'Ollama（{url}）のモデル一覧取得', exc) from None
        if response.status_code != 200:
            raise _http_error(f'Ollama（{url}）のモデル一覧取得', response)
        try:
            entries = response.json().get('models')
        except ValueError:
            entries = None
        if not isinstance(entries, list):
            raise ModelUpdateError(
                f'Ollama（{url}）のモデル一覧応答が不正です',
                code='MODEL_UPDATE_UPSTREAM', status=502)
        out = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw = entry.get('name') or entry.get('model')
            if not isinstance(raw, str) or not raw:
                continue
            try:
                canonical = parse_model_ref(raw)['canonical']
            except ModelUpdateError:
                canonical = raw
            details = entry.get('details') \
                if isinstance(entry.get('details'), dict) else {}
            out[canonical] = {
                'name': raw,
                'digest': normalize_digest(entry.get('digest')),
                'size_bytes': entry.get('size')
                if type(entry.get('size')) is int else None,
                'modified_at': entry.get('modified_at')
                if isinstance(entry.get('modified_at'), str) else None,
                'parameter_size': details.get('parameter_size'),
                'quantization': details.get('quantization_level'),
            }
        return out

    async def _loaded_models(self, client, url):
        """読込中モデル名の集合。確認できない場合は None（不明）。"""
        try:
            response = await client.get(url + '/api/ps', timeout=15)
            if response.status_code != 200:
                return None
            entries = response.json().get('models')
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(entries, list):
            return None
        loaded = set()
        for entry in entries:
            if isinstance(entry, dict):
                raw = entry.get('name') or entry.get('model')
                if isinstance(raw, str) and raw:
                    try:
                        loaded.add(parse_model_ref(raw)['canonical'])
                    except ModelUpdateError:
                        loaded.add(raw)
        return loaded

    async def _registry_digest(self, client, ref):
        """公式レジストリの manifest digest を返す。"""
        url = '{}/v2/{}/{}/manifests/{}'.format(
            self.registry_base, quote(ref['namespace'], safe=''),
            quote(ref['model'], safe=''), quote(ref['tag'], safe=''))
        try:
            response = await client.get(
                url, headers={'Accept': _MANIFEST_ACCEPT}, timeout=30)
        except httpx.HTTPError as exc:
            raise _transport_error('レジストリの更新確認', exc) from None
        if response.status_code == 404:
            raise ModelUpdateError(
                'レジストリにこのモデルがありません'
                '（ローカル作成モデル、または名前・タグの誤りの可能性）: '
                + ref['canonical'],
                code='MODEL_REGISTRY_NOT_FOUND', status=404)
        if response.status_code != 200:
            raise _http_error('レジストリの更新確認', response)
        digest = normalize_digest(
            response.headers.get('docker-content-digest'))
        if digest is None and response.content:
            # ヘッダが無いレジストリでは manifest 本文の sha256 が digest。
            digest = hashlib.sha256(response.content).hexdigest()
        if digest is None:
            raise ModelUpdateError(
                'レジストリ応答から digest を取得できませんでした',
                code='MODEL_UPDATE_UPSTREAM', status=502)
        return digest

    # --- 状態表示 ---

    async def status(self, check=False):
        """定義済みモデルの一覧・現在 digest・更新有無を返す。

        check=False ではレジストリへ問い合わせず、更新有無は未確認
        （None）として返す。1モデルの失敗で一覧全体を落とさず、
        そのモデルの error / check_error に具体理由を入れる。
        """
        jobs, workflows = self._counts()
        result = {
            'models': [],
            'checked': bool(check),
            'updating': self._updating_alias,
            'gpu_busy': bool(self.gpu_lock is not None
                             and self.gpu_lock.locked()),
            'active_jobs': jobs if jobs >= 0 else None,
            'active_workflows': workflows if workflows >= 0 else None,
            'busy_reason': self.busy_reason(),
        }
        local_cache = {}
        loaded_cache = {}
        async with self._client_factory() as client:
            for alias, name in self.configured_models():
                entry = {
                    'alias': alias, 'model': name, 'server_url': None,
                    'installed': None, 'local_digest': None,
                    'size_bytes': None, 'modified_at': None,
                    'parameter_size': None, 'quantization': None,
                    'loaded': None, 'registry_digest': None,
                    'update_available': None, 'check_error': None,
                    'error': None,
                }
                result['models'].append(entry)
                try:
                    ref = parse_model_ref(name)
                    url = self._server_url(alias)
                except ModelUpdateError as exc:
                    entry['error'] = str(exc)
                    continue
                entry['server_url'] = url
                if url not in local_cache:
                    try:
                        local_cache[url] = await self._local_models(
                            client, url)
                    except ModelUpdateError as exc:
                        local_cache[url] = exc
                    loaded_cache[url] = await self._loaded_models(
                        client, url)
                local = local_cache[url]
                if isinstance(local, ModelUpdateError):
                    entry['error'] = str(local)
                else:
                    found = local.get(ref['canonical'])
                    entry['installed'] = found is not None
                    if found is not None:
                        entry.update({
                            'local_digest': found['digest'],
                            'size_bytes': found['size_bytes'],
                            'modified_at': found['modified_at'],
                            'parameter_size': found['parameter_size'],
                            'quantization': found['quantization'],
                        })
                    loaded = loaded_cache[url]
                    entry['loaded'] = (None if loaded is None
                                       else ref['canonical'] in loaded)
                if check:
                    try:
                        registry = await self._registry_digest(client, ref)
                    except ModelUpdateError as exc:
                        entry['check_error'] = str(exc)
                    else:
                        entry['registry_digest'] = registry
                        if entry['installed'] is False:
                            entry['update_available'] = True
                        elif entry['local_digest']:
                            entry['update_available'] = \
                                entry['local_digest'] != registry
                        elif entry['installed']:
                            entry['check_error'] = (
                                'ローカル digest が取得できないため'
                                '更新有無を判定できません')
        return result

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
