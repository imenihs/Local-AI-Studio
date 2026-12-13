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
from studio import (attachments_api, chats_api, engine, ide_api, memory,
                      openai_api)
from studio.integration import install as install_v071
from studio.runtime import (CONTINUE_TOKEN_RATIO, MODES, SYSTEM, URL,
                              Incomplete, StudioContext)
from studio.schemas import Chat, Policy
from studio.storage import (initialize_chat_db, normalize_chat_title,
                              open_db)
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
lock = asyncio.Lock()


def db():
    return open_db(BASE)


initialize_chat_db(db)

# 共有状態。BASE/CONFIG/鍵/ロックを載せ、各モジュールの install(S) が
# 関数とルートを登録していく。モジュール同士は S 経由で呼び合う。
S = StudioContext()
S.BASE, S.CONFIG, S.MODELS = BASE, CONFIG, MODELS
S.CLOUD, S.CLOUD_MODEL, S.CLOUD_KEY = CLOUD, CLOUD_MODEL, CLOUD_KEY
S.API_KEY, S.app, S.lock, S.db = API_KEY, app, lock, db


# 無認証で出すのは画面の殻だけ。index-*.css|js は '/' に内包されていた
# CSS/JS の分離先で、公開範囲は分割前と変わらない（mcp_gateway の
# PUBLIC_PAGES と同じ列挙に保つこと）。/remote とその静的ファイルも
# 殻だけを公開し、API は Bearer キー必須のままにする（ブラウザの
# ページ遷移では Authorization ヘッダを付けられないため。設定変更は
# 許可ネットワーク判定が別途かかる。外部公開ゲートウェイには
# /remote を載せない＝直接アクセス専用）。
PUBLIC_PAGES = ('/', '/dev', '/remote', '/assets/tex-svg.js',
                '/assets/index.css',
                '/assets/index-highlight.css',
                '/assets/index-core.js',
                '/assets/index-history.js',
                '/assets/index-run.js',
                '/assets/index-ui.js',
                '/assets/index-render.js',
                '/assets/index-handlers.js',
                '/static/remote.css',
                '/static/remote.js',
                '/static/remote-settings.js')
# クライアントエージェントの polling 面だけは Studio API キーを要求せず、
# ハンドラ側のエージェント固有トークン認証（integration._agent_auth）に
# 委ねる。免除は実在する4経路の POST だけに絞り、管理面
# /api/v1/remote/agent/* や前方一致の派生経路は免除しない。
AGENT_ROUTE = re.compile(
    r'/api/v1/agent/(?:poll|heartbeat|jobs/[^/]+/(?:running|result))')


@app.middleware('http')
async def protect(request: Request, call_next):
    # 認証の関所。静的ページ以外は Bearer キー必須で、比較はタイミング攻撃を
    # 避ける compare_digest を使う。/mcp だけは専用キーでも通す。
    # 応答にはキャッシュ禁止・nosniff・フレーム埋め込み禁止を付ける。
    mcp_key = os.environ.get('LOCALAI_MCP_API_KEY', '')
    mcp_authorized = (request.url.path == '/mcp' and bool(mcp_key) and
                      hmac.compare_digest(request.headers.get('authorization', ''),
                                          'Bearer ' + mcp_key))
    agent_route = (request.method == 'POST'
                   and AGENT_ROUTE.fullmatch(request.url.path) is not None)
    if (request.url.path not in PUBLIC_PAGES
            and not agent_route
            and not mcp_authorized
            and not hmac.compare_digest(request.headers.get('authorization', ''),
                                        'Bearer ' + S.API_KEY)):
        return JSONResponse({'error': 'Unauthorized'}, 401)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    return response


# 機能モジュールの組み込み。ルート登録順は分割前の app.py と概ね同じに保つ。
chats_api.install(S)
engine.install(S)
memory.install(S)
openai_api.install(S)
attachments_api.install(S)
ide_api.install(S)

# 開発管理 API（候補ジョブ・開発計画など）。専門モデル呼び出しと計測プローブを渡す。
dev_jobs = install_v071(app, db, BASE, CONFIG, S.ask_specialist,
                        S.SERVERS.urls(), S.benchmark_probe, lock)
S.dev_jobs = dev_jobs

# 従来の app モジュール属性として公開する（テスト・外部からの参照互換）。
# 差し替え（m.infer = fake など）は下の転送機構が S へも反映する。
infer, checked, complete = S.infer, S.checked, S.complete
policy_for, request_policy = S.policy_for, S.request_policy
context_ceiling, cloud_stream, cloud_config = S.context_ceiling, S.cloud_stream, S.cloud_config
run_engine, event = S.run_engine, S.event
ask_specialist, benchmark_probe = S.ask_specialist, S.benchmark_probe
validate_mode, get_chat = S.validate_mode, S.get_chat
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
    'ask_specialist', 'benchmark_probe', 'validate_mode', 'get_chat',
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
