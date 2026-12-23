# -*- coding: utf-8 -*-
"""Ollamaモデルの照会・状態判定と共通定義（R-02機能分割）。

更新の実行（pull・動作確認）は model_updates.ModelUpdateService が持ち、
ここはモデル名の分解、ローカル／レジストリ照会、更新有無と
実行可否の状態判定をmixinとして提供する。
"""
import hashlib
import json
import re
from urllib.parse import quote

import httpx

# 問い合わせ先は、この表にある配布元だけに固定する。config や画面入力で
# 差し替えられる経路は持たない。Ollama は「配布元/名前空間/モデル:タグ」の
# 名前で Hugging Face のモデルも取得でき、同じ形式の manifest を返す。
REGISTRY_BASE = 'https://registry.ollama.ai'
# hf.co は huggingface.co へ転送（307）するだけ。転送を追うと、表に無い先へも
# 通信できてしまうため、最初から転送先に問い合わせる。
_HUGGING_FACE = 'https://huggingface.co'
_REGISTRY_HOSTS = {'hf.co': _HUGGING_FACE, 'huggingface.co': _HUGGING_FACE}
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

    ``qwen3.5:9b`` / ``user/model:tag`` / ``model``（タグ省略=latest）と、
    ``hf.co/user/model:tag`` のように対応済みの配布元が付いた形を受ける。
    それ以外のホスト名・digest 指定・経路細工は拒否する。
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
    host = None
    if len(parts) == 3 and '.' in parts[0]:
        host = parts.pop(0).lower()
        if host not in _REGISTRY_HOSTS:
            raise ModelUpdateError(
                f'配布元 {host} の更新確認には対応していません'
                f'（対応: Ollama 公式、{"、".join(_REGISTRY_HOSTS)}）。'
                '取得済みのモデルはそのまま使えます',
                code='MODEL_SOURCE_UNSUPPORTED', status=400)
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
    if host:
        canonical = f'{host}/{namespace}/{model}:{tag}'
    return {'host': host, 'namespace': namespace, 'model': model,
            'tag': tag, 'canonical': canonical}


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


class ModelUpdateStatusMixin:
    """ModelUpdateServiceへ組み込む照会・状態判定系メソッド群。"""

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
        """配布元の manifest digest を返す。"""
        url = '{}/v2/{}/{}/manifests/{}'.format(
            _REGISTRY_HOSTS.get(ref['host'], self.registry_base),
            quote(ref['namespace'], safe=''),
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
            # ヘッダが無い配布元（Hugging Face など）では、manifest 本文の
            # sha256 が digest。Ollama のローカル digest と同じ値になる。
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
