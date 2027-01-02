# -*- coding: utf-8 -*-
"""Local AI Studio 本体（FastAPI）の入口。起動は従来どおり `uvicorn app:app`。

機能ごとの実装は studio/ 配下に分割してある:
  runtime.py         共有状態（StudioContext）と定数
  schemas.py         API 入力スキーマ
  engine.py          推論エンジン（Ollama／クラウド送信・生成の振り分け）
  chats_api.py       チャット／プロジェクト API と生成ランの監視口
  memory.py          文脈構築と会話要約（長期記憶）
  openai_api.py      OpenAI 互換 API と永続タスク
  attachments_api.py 添付ファイル
  ide_api.py         IDE ゲートウェイ（Continue 向け）
  integration.py     開発管理 API（候補ジョブ・開発計画）
  user_auth.py       ユーザ別ログインとロール権限（admin/operator/chat）

ここでは設定・認証キー・共有状態の初期化と、各モジュールの組み込みだけを行う。
"""
import asyncio
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import types
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import local_config
from studio import (attachments_api, chats_api, engine, ide_api, local_rules_api, memory, work_plan,
                      openai_api, user_auth)
from studio.chat_tool_loop import InferenceLock
from studio.integration import install as install_v071
from studio.runtime import (CONTINUE_TOKEN_RATIO, MODES, SYSTEM, URL,
                              Incomplete, StudioContext)
from studio.backup_api import install_backup
from studio.copy_cleanup import install_copy_cleanup
from studio.audit_api import install_audit
from studio.loop_watchdog import install as install_loop_watchdog
from studio.mcp_person import CONNECTION_HEADER, signed_connection
from studio.model_updates_api import install_model_updates
from studio.body_limit import BodyLimitMiddleware
from studio.schemas import Chat, Policy
from studio.storage import (initialize_chat_db, normalize_chat_title,
                              open_db)
from studio import request_trace
from studio.capability_principals import (reset_current_principal,
                                          set_current_principal)
from studio.version import APP_VERSION

BASE = Path(__file__).resolve().parent
CONFIG = local_config.load(BASE)  # config.json + untracked config.local.json
MODELS = CONFIG['models']
CLOUD = CONFIG.get('cloud', {})
CLOUD_MODEL = os.getenv('LOCALAI_CLOUD_MODEL', CLOUD.get('model', ''))
CLOUD_KEY = os.getenv('LOCALAI_CLOUD_API_KEY', '')
app = FastAPI(title='Local AI Studio', version=APP_VERSION,
              docs_url=None, redoc_url=None, openapi_url=None)

# 認証キーは初回起動時に生成してファイルに残す。空キーのまま起動すると
# 無認証になるため、その場合は即座に落とす。
KEYFILE = BASE / 'api-key.txt'
if not KEYFILE.exists():
    with KEYFILE.open('x', encoding='utf-8') as f:
        f.write(secrets.token_urlsafe(32))
API_KEY = KEYFILE.read_text(encoding='utf-8').strip()
if not API_KEY:
    raise RuntimeError('API key is empty')

# GPU 推論は同時実行すると VRAM 競合・速度低下を招くため、全体で 1 本に直列化する。
lock = InferenceLock()


def db():
    return open_db(BASE)


initialize_chat_db(db)

# 共有状態。BASE/CONFIG/鍵/ロックを載せ、各モジュールの install(S) が
# 関数とルートを登録していく。モジュール同士は S 経由で呼び合う。
S = StudioContext()
S.BASE, S.CONFIG, S.MODELS = BASE, CONFIG, MODELS
S.CLOUD, S.CLOUD_MODEL, S.CLOUD_KEY = CLOUD, CLOUD_MODEL, CLOUD_KEY
S.API_KEY, S.app, S.lock, S.db = API_KEY, app, lock, db
# ユーザ別ログインの保存先（auth_* テーブル）。ミドルウェアが認証に使うため
# ルート登録より先に用意する。ユーザが0人でも従来のAPIキー運用は変わらない。
S.user_store = user_auth.UserStore(db)


# 無認証で出すのは画面の殻だけ。index-*.css|js は '/' に内包されていた
# CSS/JS の分離先で、公開範囲は分割前と変わらない（mcp_gateway の
# PUBLIC_PAGES と同じ列挙に保つこと）。/remote とその静的ファイルも
# 殻だけを公開し、API は認証必須のままにする（ブラウザのページ遷移では
# Authorization ヘッダを付けられないため）。設定変更・正式反映・git 操作は
# 許可ネットワーク直接アクセス、または admin ユーザセッション（中継経由の
# 署名付きユーザ申告を含む）の場合だけ許可する（integration.py）。
PUBLIC_PAGES = ('/', '/dev', '/remote', '/assets/tex-svg.js',
                '/invite', '/static/invite.js', '/static/invite.css',
                '/assets/index-invite.js', '/assets/index-connections.js',
                '/assets/index-local-rules.js',
                '/assets/index-plan.js', '/assets/index-sidebar.js',
                '/assets/index-header.js',
                '/assets/index-compose.js',
                '/assets/index.css',
                '/assets/index-components.css',
                '/assets/index-accessibility.css',
                '/assets/index-highlight.css',
                '/assets/index-core.js',
                '/assets/index-history.js',
                '/assets/index-run.js',
                '/assets/index-ui.js',
                '/assets/index-render.js',
                '/assets/index-handlers.js',
                '/static/approvals.js',
                '/static/approvals.css',
                '/static/dev.css',
                '/static/remote.css',
                '/static/remote.js',
                '/static/remote-settings.js',
                '/static/dev-components.css',
                '/static/dev-accessibility.css',
                '/static/dev-core.js',
                '/static/dev-jobs.js', '/static/dev-gpu.js',
                '/static/dev-workflows.js',
                '/static/dev-delegations.js',
                '/static/dev-runs.js',
                '/static/dev-works.js',
                '/static/remote-components.css',
                '/static/remote-accessibility.css',
                '/static/remote-ops.js',
                '/static/remote-admin.js',
                '/static/remote-settings-changes.js',
                '/static/remote-settings-save.js',
                '/static/remote-settings-grants.js',
                '/static/remote-switches.js',
                '/static/remote-permissions.js')
# クライアントエージェントの polling 面だけは Studio API キーを要求せず、
# ハンドラ側のエージェント固有トークン認証（integration._agent_auth）に
# 委ねる。免除は実在する4経路の POST だけに絞り、管理面
# /api/v1/remote/agent/* や前方一致の派生経路は免除しない。
AGENT_ROUTE = re.compile(
    r'/api/v1/agent/(?:poll|heartbeat|jobs/[^/]+/(?:running|result))')


# ログイン/ログアウトだけは未認証で受ける（資格照合・失効はハンドラ側）。
# ユーザ管理や自分の情報取得は通常の認証・カテゴリ判定を通す。
AUTH_PUBLIC = {('POST', '/api/auth/login'), ('POST', '/api/auth/logout')}


@app.middleware('http')
async def protect(request: Request, call_next):
    # 認証の関所。優先順位は studio/user_auth.py の冒頭に明記したとおり:
    # エージェント固有トークン > MCP専用キー(/mcp) > APIキー(Bearer) >
    # ユーザセッションCookie。比較はタイミング攻撃を避ける compare_digest。
    # 応答にはキャッシュ禁止・nosniff・フレーム埋め込み禁止を付ける。
    path = request.url.path
    # 中継が付けた番号を引き継ぐ。直接の接続では、来た番号を使わない（§106）。
    trace_id = request_trace.accept(
        request.headers.get(request_trace.HEADER)
        if request.headers.get(user_auth.GATEWAY_SIG_HEADER) else None)

    async def run():
        # §67: 認証済みprincipalをPrincipalResolver状態へ入れ、共通
        # 判定が主体×操作の明示拒否を評価できるようにする。主体は
        # サーバ導出のみで、リクエスト終了時に必ず復元する。
        token = set_current_principal(
            getattr(request.state, 'principal', None))
        try:
            with request_trace.use(trace_id):
                return finish(await call_next(request))
        finally:
            reset_current_principal(token)

    def finish(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers[request_trace.HEADER] = trace_id
        return response

    if path in PUBLIC_PAGES or (request.method, path) in AUTH_PUBLIC:
        request.state.principal = {'kind': 'public', 'username': None,
                                   'user_id': None, 'role': None}
        return await run()
    agent_route = (request.method == 'POST'
                   and AGENT_ROUTE.fullmatch(path) is not None)
    if agent_route:
        # 認証はハンドラ側のエージェント固有トークンに委ねる（従来どおり）。
        request.state.principal = {'kind': 'agent', 'username': None,
                                   'user_id': None, 'role': None}
        return await run()
    authorization = request.headers.get('authorization', '')
    mcp_key = os.environ.get('LOCALAI_MCP_API_KEY', '')
    if (path == '/mcp' and mcp_key
            and hmac.compare_digest(authorization, 'Bearer ' + mcp_key)):
        person = request.headers.get(user_auth.USER_HEADER, '')
        if person:
            # 本人のログインでつないだ外のAI（§91）。申告には中継だけが持つ
            # APIキーの署名を要求する。MCPキーでは、他人を名乗れない。
            owner = S.user_store.get_principal_user(person) \
                if user_auth.verify_user_header(
                    S.API_KEY, person,
                    request.headers.get(user_auth.USER_TS_HEADER, ''),
                    request.headers.get(user_auth.USER_SIG_HEADER, '')) \
                else None
            if owner is None or owner['role'] not in user_auth.DEV_ROLES:
                return finish(JSONResponse(user_auth.unauthorized_payload(
                    'INVALID_CREDENTIALS'), 401))
            request.state.principal = {
                'kind': user_auth.CONNECTED_KIND, 'username': person,
                'user_id': owner['user_id'], 'role': owner['role'],
                'connection_id': signed_connection(
                    S.API_KEY, request.headers.get(CONNECTION_HEADER, ''),
                    person, request.headers[user_auth.USER_TS_HEADER])}
            return await run()
        # 共有資格は admin 相当（全データ可、新規作成は所有者なし）。
        request.state.principal = {'kind': 'mcp_key', 'username': None,
                                   'user_id': None, 'role': 'admin'}
        return await run()
    if authorization:
        # 明示された Bearer 資格が違う場合はセッションへ落とさず拒否する。
        if not hmac.compare_digest(authorization, 'Bearer ' + S.API_KEY):
            return finish(JSONResponse(user_auth.unauthorized_payload('INVALID_CREDENTIALS'), 401))
        forwarded_user = request.headers.get(user_auth.USER_HEADER, '')
        if forwarded_user:
            # 中継（mcp_gateway）がユーザログインとして転送した要求。署名が
            # 正しくても APIキー全権限にはせず、そのユーザのロールで判定する。
            if not user_auth.verify_user_header(
                    S.API_KEY, forwarded_user,
                    request.headers.get(user_auth.USER_TS_HEADER, ''),
                    request.headers.get(user_auth.USER_SIG_HEADER, '')):
                return finish(JSONResponse(user_auth.unauthorized_payload('INVALID_CREDENTIALS'), 401))
            forwarded = S.user_store.get_principal_user(forwarded_user)
            if forwarded is None:
                return finish(JSONResponse(user_auth.unauthorized_payload('INVALID_CREDENTIALS'), 401))
            role = forwarded['role']
            # user_id は所有者判定用の不変 ID（同名再作成と区別するため）。
            request.state.principal = {'kind': 'gateway_user',
                                       'username': forwarded_user,
                                       'user_id': forwarded['user_id'],
                                       'role': role}
            denial = user_auth.stage1_denial(
                request.state.principal, request.method, path)
            if denial:
                return finish(JSONResponse(
                    user_auth.forbidden_payload(code=denial), 403))
            if not user_auth.role_allows(role, path):
                return finish(JSONResponse(
                    user_auth.forbidden_payload(
                        role=role,
                        required=user_auth.required_category(path)), 403))
            return await run()
        if request.headers.get(user_auth.GATEWAY_SIG_HEADER, ''):
            # 中継経由だがユーザログインではないキーセッション。送信元は
            # localhost に見えるため、直接アクセスと区別して記録する。
            # 設定変更・正式反映・git 操作は admin ユーザセッションでは
            # ないのでプロキシ経由としては拒否される（integration.py）。
            if not user_auth.verify_gateway_header(
                    S.API_KEY,
                    request.headers.get(user_auth.GATEWAY_TS_HEADER, ''),
                    request.headers.get(user_auth.GATEWAY_SIG_HEADER, '')):
                return finish(JSONResponse(user_auth.unauthorized_payload('INVALID_CREDENTIALS'), 401))
            request.state.principal = {'kind': 'gateway_key',
                                       'username': None, 'user_id': None,
                                       'role': 'admin'}
            return await run()
        # 従来互換: APIキー保有者は全権限（admin相当）。
        request.state.principal = {'kind': 'api_key', 'username': None,
                                   'user_id': None, 'role': 'admin'}
        return await run()
    # ユーザセッションCookie。ロールで機能カテゴリを判定し、書き込み系は
    # Origin照合（CSRF対策、SameSite=Strict と二重）も行う。
    session_cookie = request.cookies.get(user_auth.SESSION_COOKIE, '')
    user = S.user_store.resolve_session(session_cookie)
    if user is None:
        # Cookieの有無だけ区別する（期限切れ案内用。ユーザ存在は漏らさない）。
        return finish(JSONResponse(user_auth.unauthorized_payload(
            'SESSION_EXPIRED_OR_INVALID' if session_cookie
            else 'LOGIN_REQUIRED'), 401))
    request.state.principal = {'kind': 'user', 'username': user['username'],
                               'user_id': user['user_id'],
                               'role': user['role'],
                               'session_expires': user.get('session_expires')}
    denial = user_auth.stage1_denial(
        request.state.principal, request.method, path)
    if denial:
        return finish(JSONResponse(
            user_auth.forbidden_payload(code=denial), 403))
    if not user_auth.role_allows(user['role'], path):
        return finish(JSONResponse(
            user_auth.forbidden_payload(
                role=user['role'],
                required=user_auth.required_category(path)), 403))
    if request.method not in ('GET', 'HEAD', 'OPTIONS') \
            and not user_auth.origin_ok(request):
        return finish(JSONResponse(user_auth.error_payload(
            'Forbidden', 'ORIGIN_MISMATCH',
            '送信元（Origin）が一致しないため受け付けられません。'
            '画面を再読み込みして再度お試しください', 'reload_page'), 403))
    return await run()


# 本文サイズ上限は認証(protect)より外側に置く。dict入力の巨大本文を
# 認証・JSON解析の前に413で止めるためで、後から追加したミドルウェアが
# 外側になる Starlette の登録順を利用する(studio/body_limit.py)。
app.add_middleware(BodyLimitMiddleware)

# 機能モジュールの組み込み。ルート登録順は分割前の app.py と概ね同じに保つ。
user_auth.install(S)
chats_api.install(S)
engine.install(S)
local_rules_api.install(S)
work_plan.install(S)
memory.install(S)
openai_api.install(S)
attachments_api.install(S)
ide_api.install(S)

# 開発管理 API（候補ジョブ・開発計画など）。専門モデル呼び出しと計測プローブを渡す。
dev_jobs = install_v071(app, db, BASE, CONFIG, S.ask_specialist,
                        S.SERVERS.urls(), S.benchmark_probe, lock,
                        layer_fit=S.LAYER_FIT.status)
S.dev_jobs = dev_jobs

# モデル更新確認・ワンクリック更新（担当F）。対象は config 定義済み
# モデルだけ。生成・開発ジョブ実行中は開始を拒否し、更新中は GPU
# ロックを保持して新しい生成を開始させない。
def _active_job_counts():
    jobs = getattr(S.dev_jobs, 'active', {}) or {}
    workflows = getattr(getattr(S.dev_jobs, 'workflows', None),
                        'active', {}) or {}
    return len(jobs), len(workflows)


S.model_updates = install_model_updates(
    app, CONFIG, S.SERVERS, lock, _active_job_counts)

# バックアップ管理APIと定期実行（担当Y）。保存先は config.local.json の
# backup.destination で指定し、未指定なら作成しない（明示エラー）。
# 設定は実行のたびに読み直すため、保存先変更に再起動は不要。
S.backup_service = install_backup(
    app, BASE, lambda: local_config.load(BASE), config=CONFIG)

# 判断の済んだ候補の写しを、保持日数の後に片づける（I-03）。
S.copy_cleaner = install_copy_cleanup(
    app, BASE, dev_jobs, lambda: local_config.load(BASE))

# 監査ログ検索の管理API（担当AN）。AuditLog.search を admin 向けに露出する。
S.audit_search = install_audit(app, BASE, CONFIG, S.user_store)

# イベントループ停止の監視（MCP無応答の原因調査）。停止したら全スレッドの
# スタックを runtime/logs/loop-stall-YYYY-MM-DD.log へ記録する。
S.loop_watchdog = install_loop_watchdog(app, BASE.parent / 'runtime' / 'logs')

# 従来の app モジュール属性として公開する（テスト・外部からの参照互換）。
# 差し替え（m.infer = fake など）は下の転送機構が S へも反映する。
infer, checked, complete = S.infer, S.checked, S.complete
policy_for, request_policy = S.policy_for, S.request_policy
context_ceiling, cloud_stream, cloud_config = S.context_ceiling, S.cloud_stream, S.cloud_config
run_engine, event = S.run_engine, S.event
ask_specialist, benchmark_probe = S.ask_specialist, S.benchmark_probe
validate_mode, get_chat, get_project = S.validate_mode, S.get_chat, S.get_project
build_context, retrieve = S.build_context, S.retrieve
summary_due, summarize_locked = S.summary_due, S.summarize_locked
available, selected, image_inputs = S.available, S.selected, S.image_inputs
render_markdown, output_tokens, completion = S.render_markdown, S.output_tokens, S.completion
ide_settings, ide_payload, ide_client = S.ide_settings, S.ide_payload, S.ide_client
ide_workspace_chat = S.ide_workspace_chat
continue_context_length = S.continue_context_length
web_sources_for = S.web_sources_for
SERVERS, CHAT_RUNS = S.SERVERS, S.CHAT_RUNS

# app モジュール属性への代入を共有状態 S へ転送する仕組み。
# テストが m.infer / m.cloud_stream / m.CLOUD_MODEL などを差し替えたとき、
# 分割先モジュール（S 経由で参照）にも同じ差し替えが効くようにする。
_FORWARDED = {
    'infer', 'checked', 'complete', 'policy_for', 'request_policy',
    'context_ceiling', 'cloud_stream', 'cloud_config', 'run_engine', 'event',
    'ask_specialist', 'benchmark_probe', 'validate_mode', 'get_chat', 'get_project',
    'build_context', 'retrieve', 'summary_due', 'summarize_locked',
    'available', 'selected', 'image_inputs', 'render_markdown',
    'output_tokens', 'completion', 'ide_settings', 'ide_payload',
    'ide_client', 'ide_workspace_chat', 'continue_context_length',
    'web_sources_for', 'SERVERS', 'CHAT_RUNS', 'dev_jobs',
    'BASE', 'CONFIG', 'MODELS', 'CLOUD', 'CLOUD_MODEL', 'CLOUD_KEY',
    'API_KEY', 'app', 'lock', 'db',
}


class _ForwardingModule(types.ModuleType):
    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        ctx = self.__dict__.get('S')
        if ctx is not None and name in _FORWARDED:
            setattr(ctx, name, value)


try:
    sys.modules[__name__].__class__ = _ForwardingModule
except Exception:
    pass  # 転送が効かなくても通常起動には影響しない
