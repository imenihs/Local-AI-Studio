# -*- coding: utf-8 -*-
"""モデル更新確認・ワンクリック更新の管理API（担当F、2026-12-17）。

実体は studio/model_updates.py。ここは入口だけを担う:

- ゲートはバックアップ／監査ログ管理APIと同じ: admin ロールの
  ユーザセッション（直接ログイン・中継経由の署名付き申告を含む）、
  または許可ネットワークからの直接アクセスだけ。中継キー
  セッションと operator/chat は通さない。経路分類
  （user_auth の settings）でも admin 以外へは開かない。
- 対象は config 定義済みの別名だけ。モデル名そのものは受け付けず、
  未知のキー・確認なし（confirm=true 必須）は明示エラーにする。
- 更新は NDJSON ストリームで進捗・動作確認結果・失敗理由を返す。
  開始できない場合（生成・ジョブ実行中、更新中）はストリームを
  始める前に 409 で拒否し、理由を返す。
"""
import json

from .capability_registry import require_operation_switch
from .model_updates import ModelUpdateError, ModelUpdateService
from .remote_settings import SettingsError, require_allowed_client
from .user_auth import is_admin_session


# 管理者セッションまたは許可ネットワークからのアクセスのみを許可する。
def require_model_admin(request, config):
    """admin セッション／許可ネットワーク直接だけを通す（backup と同型）。"""
    from fastapi import HTTPException

    principal = getattr(request.state, 'principal', None) or {}
    if is_admin_session(principal):
        return
    if principal.get('kind') in ('gateway_user', 'gateway_key'):
        raise HTTPException(
            403, 'モデル更新は、許可ネットワークからの直接アクセス、'
                 'またはadminロールでログインした場合のみ許可されます')
    development = (config or {}).get('development')
    remote = development.get('remote') \
        if isinstance(development, dict) else None
    allowed = remote.get('config_allowed_networks') \
        if isinstance(remote, dict) else None
    try:
        require_allowed_client(
            request.client.host if request.client else None,
            request.headers, allowed)
    except SettingsError as exc:
        raise HTTPException(403, str(exc))


def parse_status_params(params):
    """状態取得クエリを検証する。check は 0/1（true/false）だけ。"""
    unknown = sorted(set(params) - {'check'})
    if unknown:
        raise ModelUpdateError(
            f'未知の指定です: {", ".join(unknown)}（使えるのは check のみ）')
    raw = params.get('check')
    if raw is None or raw in ('', '0', 'false'):
        return False
    if raw in ('1', 'true'):
        return True
    raise ModelUpdateError('check は 0 または 1 で指定してください')


# 更新要求本文の検証と対象モデルの抽出を行う。
def parse_update_body(body):
    """更新要求本文を検証し、別名を返す。モデル名の直接指定は受けない。"""
    if not isinstance(body, dict):
        raise ModelUpdateError('更新要求はオブジェクトで指定してください')
    unknown = sorted(set(body) - {'alias', 'confirm'})
    if unknown:
        raise ModelUpdateError(
            f'未知の指定です: {", ".join(unknown)}'
            '（対象は config 定義済みの alias のみで、'
            'モデル名は直接指定できません）')
    if body.get('confirm') is not True:
        raise ModelUpdateError(
            'モデル更新には確認（confirm=true）が必要です',
            code='MODEL_UPDATE_CONFIRM_REQUIRED')
    alias = body.get('alias')
    if not isinstance(alias, str) or not alias:
        raise ModelUpdateError('モデル別名（alias）を指定してください')
    return alias


def install_model_updates(app, config, servers, gpu_lock=None,
                          active_counts=None, client_factory=None):
    """モデル更新APIを登録し、サービスを返す。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse, StreamingResponse

    service = ModelUpdateService(
        config, servers, gpu_lock=gpu_lock, active_counts=active_counts,
        client_factory=client_factory)

    def error_response(exc):
        return JSONResponse({'error': str(exc), 'code': exc.code},
                            exc.status)

    @app.get('/api/v1/admin/models/status')
    async def models_status(request: Request):
        require_model_admin(request, config)
        try:
            check = parse_status_params(dict(request.query_params))
            return await service.status(check=check)
        except ModelUpdateError as exc:
            return error_response(exc)

    @app.post('/api/v1/admin/models/update')
    async def models_update(request: Request):
        require_model_admin(request, config)
        # §59共通判定: 状態表示は診断入口として対象外、更新だけ止める。
        require_operation_switch(config, 'model.update')
        try:
            body = await request.json()
        except ValueError:
            return error_response(ModelUpdateError(
                '更新要求の本文が JSON ではありません'))
        try:
            alias = parse_update_body(body)
            service.reserve(alias)
        except ModelUpdateError as exc:
            return error_response(exc)

        async def stream():
            async for event in service.run_update(alias):
                yield json.dumps(event, ensure_ascii=False) + '\n'

        return StreamingResponse(
            stream(), media_type='application/x-ndjson',
            headers={'Cache-Control': 'no-store',
                     'X-Accel-Buffering': 'no'})

    return service
