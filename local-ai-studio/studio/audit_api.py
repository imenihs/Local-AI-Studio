# -*- coding: utf-8 -*-
"""監査ログ検索の管理API（担当AN、2026-12-17）。

AuditLog.search（担当AMで内部口のみ）を admin 向けに露出する入口だけを
担う。検索対象は SSH 固定操作の監査ログ（runtime/remote-audit*.jsonl）で、
SSH 方式が無効でも過去分を検索できるよう、executor 経由ではなく
同じ基準パスから読み直す。検索は読み取り専用で、ログへは書かない。

ゲートはバックアップ管理API（担当Y）と同じ: admin ロールのユーザ
セッション（直接ログイン・中継経由の署名付き申告を含む）、または
許可ネットワークからの直接アクセスだけ。中継キーセッションと
operator/chat の中継申告は、送信元が localhost に見えても通さない。
監査には対象・ジョブID・拒否理由が含まれるため、operator/chat へは
経路分類（user_auth の settings）でも開かない。

応答は記録済みメタデータの許可リストだけを返し、detail は記録時に
マスク済みでも出力時に再マスクする（旧形式・手置き行への最終防衛）。
壊れ行数（skipped_corrupt）と走査上限の切捨て（truncated）は
AuditLog.search の結果をそのまま明示し、黙って欠落させない。
"""
import re
from pathlib import Path

from .capability_registry import require_operation_switch
from .remote_ops import AuditLog, mask_secrets
from .remote_settings import SettingsError, require_allowed_client
from .retention import DEFAULT_AUDIT_RETENTION_DAYS
from .user_auth import is_admin_session

# 応答へ出す項目の許可リスト。ファイルに余分なキーがあっても出さない。
_ENTRY_FIELDS = ('ts', 'event', 'operation', 'job_id', 'target',
                 'status', 'duration_ms', 'target_sha', 'detail')
_QUERY_KEYS = frozenset(
    {'q', 'event', 'status', 'operation', 'limit', 'offset'})
_INT_TEXT = re.compile(r'-?\d+')


class AuditSearchError(ValueError):
    """検索条件・設定の明示エラー（code と HTTP status 付きで UI へ出す）。"""

    def __init__(self, message, code='AUDIT_SEARCH_INVALID', status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def audit_log_path(base):
    """SSH executor と同じ監査ログ基準パス（remote_service と一致させる）。"""
    return Path(base).parent / 'runtime' / 'remote-audit.jsonl'


def _retention_days(config):
    development = (config or {}).get('development')
    remote = development.get('remote') \
        if isinstance(development, dict) else None
    if isinstance(remote, dict) and 'audit_retention_days' in remote:
        return remote['audit_retention_days']
    return DEFAULT_AUDIT_RETENTION_DAYS


def _parse_int(params, name, default):
    raw = params.get(name)
    if raw is None or raw == '':
        return default
    if not isinstance(raw, str) or not _INT_TEXT.fullmatch(raw.strip()):
        raise AuditSearchError(f'{name} は整数で指定してください')
    return int(raw)


def parse_search_params(params):
    """クエリ文字列 dict を AuditLog.search の引数へ変換する。

    未知のキーは打ち間違いを黙って無視しないため明示エラーにする。
    空文字の絞り込みは未指定として扱う（画面の未選択と一致させる）。
    範囲・長さの最終検証は AuditLog.search 側に寄せる。
    """
    unknown = sorted(set(params) - _QUERY_KEYS)
    if unknown:
        raise AuditSearchError(
            f'未知の検索条件です: {", ".join(unknown)}'
            f'（使えるのは {", ".join(sorted(_QUERY_KEYS))}）')

    def text(name):
        value = params.get(name)
        if value is None or value == '':
            return None
        if not isinstance(value, str):
            raise AuditSearchError(f'{name} は文字列で指定してください')
        return value

    return {'q': text('q'), 'event': text('event'),
            'status': text('status'), 'operation': text('operation'),
            'limit': _parse_int(params, 'limit', 100),
            'offset': _parse_int(params, 'offset', 0)}


def _public_entry(entry):
    public = {name: entry.get(name) for name in _ENTRY_FIELDS}
    if public['detail']:
        # 記録時マスク済みが前提だが、旧形式・手置き行でも秘密を出さない。
        public['detail'] = mask_secrets(str(public['detail']))[:500]
    return public


def search_audit(base, config, params):
    """監査ログを検索し、画面・API 共通の応答 dict を返す。"""
    query = parse_search_params(params)
    try:
        log = AuditLog(audit_log_path(base),
                       retention_days=_retention_days(config))
    except ValueError as exc:
        raise AuditSearchError(
            f'監査ログ設定が不正です: {exc}',
            code='AUDIT_CONFIG_INVALID', status=500)
    try:
        result = log.search(**query)
    except ValueError as exc:
        raise AuditSearchError(str(exc))
    return {'entries': [_public_entry(e) for e in result['entries']],
            'total': result['total'],
            'skipped_corrupt': result['skipped_corrupt'],
            'truncated': result['truncated'],
            'limit': query['limit'], 'offset': query['offset']}


def require_audit_admin(request, config):
    """admin セッション／許可ネットワーク直接だけを通す（backup と同型）。"""
    from fastapi import HTTPException

    principal = getattr(request.state, 'principal', None) or {}
    if is_admin_session(principal):
        return
    if principal.get('kind') in ('gateway_user', 'gateway_key'):
        raise HTTPException(
            403, '監査ログの検索は、許可ネットワークからの直接アクセス、'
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


def install_audit(app, base, config):
    """GET /api/v1/admin/audit/search を登録し、検索関数を返す。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.get('/api/v1/admin/audit/search')
    def audit_search(request: Request):
        require_audit_admin(request, config)
        # §59共通判定: 監査検索はadmin.audit_readのスイッチで止まる。
        require_operation_switch(config, 'admin.audit_read')
        try:
            return search_audit(base, config, dict(request.query_params))
        except AuditSearchError as exc:
            return JSONResponse(
                {'error': str(exc), 'code': exc.code}, exc.status)

    return audit_search
