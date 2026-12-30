"""Relay Studio MCP, browser, and IDE (OpenAI-compatible) requests from the trusted LAN reverse proxy.

MCP accepts the fixed MCP connection key or an OAuth access token (oauth_server.py, for ChatGPT)."""

import argparse
import hmac
import json
import re
import secrets
import sqlite3
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, StreamingResponse

import failure_limit
import local_config
import login_code
from ide_relay import add_ide_routes
from oauth_server import add_oauth_routes
from studio.access_audit import SHARED_KEY, WRITE_FAILED

# 役割: 信頼済みLANのリバースプロキシ経由で届く外部リクエストの玄関。MCP・Web UI・IDEを
# 受け、用途ごとに別の接続キーで認証してから、ローカルのStudio(127.0.0.1:8765)へ中継する。
# 外部向けキーとStudio側キーを分けることで、外部キーが漏れてもStudioへ直接は届かない。
PREFIX = '/local-ai-studio'
WEB_ORIGIN = 'https://studio.example'  # placeholder; main() uses remote.public_url from the config
WEB_SESSION = 'localai_web_session'
SESSION_AGE = 30 * 24 * 60 * 60
# 認証なしで出してよいのは画面の殻だけ。APIは許可リスト方式で、列挙外の経路は存在しない扱いにする。
# 転送ヘッダも許可リストに限り、内部向けヘッダの持ち込み・漏出を防ぐ。
# index-*.css|js は '/' に内包されていた画面の殻の分離先（app.py の
# protect 許可リストと同じ列挙に保つこと）。
PUBLIC_PAGES = {'/', '/dev', '/remote', '/assets/tex-svg.js',
                '/invite', '/static/invite.js', '/static/invite.css',
                '/assets/index-invite.js', '/assets/index-connections.js',
                '/assets/index-local-rules.js',
                '/assets/index-plan.js', '/assets/index-sidebar.js',
                '/assets/index.css', '/assets/index-components.css',
                '/assets/index-accessibility.css', '/assets/index-highlight.css',
                '/assets/index-core.js', '/assets/index-history.js',
                '/assets/index-run.js', '/assets/index-ui.js',
                '/assets/index-render.js', '/assets/index-handlers.js',
                '/static/approvals.js', '/static/approvals.css',
                '/static/dev.css', '/static/remote.css',
                '/static/remote.js',
                '/static/remote-settings.js',
                '/static/dev-components.css',
                '/static/dev-accessibility.css',
                '/static/dev-core.js',
                '/static/dev-jobs.js',
                '/static/dev-workflows.js',
                '/static/dev-delegations.js',
                '/static/dev-runs.js', '/static/dev-works.js',
                '/static/remote-components.css',
                '/static/remote-accessibility.css',
                '/static/remote-ops.js',
                '/static/remote-admin.js',
                '/static/remote-settings-changes.js',
                '/static/remote-settings-save.js',
                '/static/remote-settings-grants.js',
                '/static/remote-permissions.js'}
# auth はユーザログインの me/password 用。ユーザ管理(/api/auth/users)は中継を
# 通っても Studio 側のローカル管理ゲート（許可NW直接+Origin）で落ちる。
# remote は /remote 画面用。ユーザセッションはロール判定（chat不可、
# operatorは他PC操作のみ、adminは設定変更も可）を通り、設定変更・正式反映・
# git操作の最終判定は Studio 側の共通ゲート（adminセッション必須）が行う。
WEB_RESOURCES = {'auth', 'chat', 'chats', 'continue-config', 'projects', 'render', 'settings', 'status'}
WEB_V1_RESOURCES = {'dev', 'remote', 'vram', 'delegate', 'verify'}
# admin配下は画面が使う資源だけ狭く通す（将来のadmin経路を自動で開けない）。
# 最終認可はStudio側ゲート（adminセッション／許可ネットワーク直接）。
WEB_V1_ADMIN_RESOURCES = {'backup', 'resource-grants', 'audit', 'models',
                          'capabilities'}
REQUEST_HEADERS = ('accept', 'content-type', 'mcp-protocol-version', 'origin')
RESPONSE_HEADERS = (
    'allow', 'cache-control', 'content-disposition', 'content-encoding', 'content-length',
    'content-type', 'mcp-session-id', 'www-authenticate', 'x-content-type-options', 'x-frame-options',
    # 承認待ちになったことを、画面が文面ではなく符号で見分けるため（§88）。
    'x-error-code', 'x-approval-request-id',
    # 始まった作業を探すための番号（§106）。
    'x-request-id',
)


def upstream_failed(request, path, trace_id, started, status, error):
    """Studio から返事が無いときの応答。探す番号と、次にすることを書く。

    待ちきれなかった要求は、Studio の中で続いていることがある。同じ依頼を
    出し直すと二重になるので、先に確かめてもらう。
    """
    print('upstream failed: id=%s status=%d method=%s path=%s seconds=%.1f error=%s' % (
        trace_id, status, request.method, path, time.monotonic() - started,
        type(error).__name__), file=sys.stderr, flush=True)
    if isinstance(error, httpx.ConnectError):
        detail = 'Studio につながりません。要求は届いていません。Studio が起動しているか確かめてください。'
    else:
        detail = ('Studio の返事を受け取れませんでした。処理は続いている可能性があります。'
                  '出し直す前に、ジョブの検索か委任の一覧で、この通信番号の作業を探してください: ' + trace_id)
    return JSONResponse({'detail': detail, 'http_request_id': trace_id}, status_code=status,
                        headers={'Cache-Control': 'no-store', 'X-Request-Id': trace_id})


# Web UI APIの許可判定。空要素・'.'・'..'・バックスラッシュを含む経路は正規化の隙を突くため拒否し、
# 許可リストに載る資源だけを通す(新しいAPIは明示的に追加しないと外部から届かない)。
def web_api_allowed(path):
    parts = path.split('/')[1:]
    if any(part in ('', '.', '..') or '\\' in part for part in parts):
        return False
    if len(parts) < 2 or parts[0] != 'api':
        return False
    if parts[1] == 'v1':
        if len(parts) >= 3 and parts[2] in WEB_V1_RESOURCES:
            return True
        return (len(parts) >= 4 and parts[2] == 'admin'
                and parts[3] in WEB_V1_ADMIN_RESOURCES)
    return parts[1] in WEB_RESOURCES


# ゲートウェイ本体を組み立てる。キーは用途別(MCP/Web UI/IDE/Studio上流)に分離して受け取る。
def create_gateway(remote_key, studio_key, proxy_ip, web_key, studio_web_key, ide_key=None, oauth_key=None,
                   web_origin=WEB_ORIGIN, user_store=None):
    # user_store（studio.user_auth.UserStore）があればユーザ名/パスワード
    # ログインも受ける。セッションにユーザ名を束縛し、中継時に署名付き
    # ヘッダで Studio へ申告してロール判定を効かせる。無ければ従来どおり
    # Web UI キー／ログインコードのみ（全権限の Web セッション）。
    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(timeout=httpx.Timeout(900, connect=5), trust_env=False) as client:
            app.state.upstream = client
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=lifespan)
    upstream = httpx.URL('http://127.0.0.1:8765')
    session_secret = hmac.digest(studio_web_key.encode(), web_key, 'sha256')
    codes = login_code.CodeBook()  # random one-time codes issued by /session/code
    code_failures = failure_limit.FailureLimit()  # wrong login codes, counted per sender
    password_failures = failure_limit.FailureLimit(per_sender=5)  # wrong user passwords
    # ログインの記録（マルチユーザー設計 §83）。Studio 本体と同じDBへ書く。
    audit = user_store.audit if user_store is not None else None

    def audit_by(request, name=None):
        return {'actor': name or SHARED_KEY, 'via': '公開URL',
                'client': failure_limit.client_key(request)}

    def audit_ok(request, event, name=None, **kw):
        """成功を記録する。書けなければ False を返し、呼び出し側が中止する。"""
        if audit is None:
            return True
        try:
            audit.record(event, by=audit_by(request, name), **kw)
            return True
        except sqlite3.Error as e:
            print('access audit write failed: ' + type(e).__name__, file=sys.stderr, flush=True)
            return False

    def audit_refused(request, event, detail, name=None, target=None, once=False):
        # name は登録済みの名前か「登録の無い名前」だけを受け取る。
        if audit is not None:
            audit.refused(event, target, detail,
                          {**audit_by(request), 'actor': name},
                          once_seconds=failure_limit.WINDOW if once else 0)

    def not_recorded():
        return JSONResponse({'detail': WRITE_FAILED}, status_code=503, headers={'Cache-Control': 'no-store'})

    def check_password(request, username, password, event):
        """名前とパスワードの照合。ログインと外部アプリの許可で、失敗の数え方をそろえる。"""
        sender = failure_limit.client_key(request)
        name = audit.known(username)
        if password_failures.locked(sender):
            audit_refused(request, event, '失敗が続いたため受付を停止中', name, name, once=True)
            return None, 429, 'ログイン失敗が続いたため、10分ほど受け付けを停止しています。'
        user = user_store.verify_credentials(username, password)
        if user is None:
            password_failures.record(sender)
            print(f'user login rejected; sender={sender}', file=sys.stderr, flush=True)
            audit_refused(request, event, '利用者名かパスワードの違い、または無効化中', name, name)
            return None, 401, 'ユーザ名かパスワードが違います。'
        return user, 200, ''

    # ログインコード認証。長いWeb UIキーをスマホへ打たせず、ログイン済み画面が出す8桁・短命・
    # 使い切りコードで代用する。誤りは送信元ごとに数え、総当たりを一時停止する。
    def login_code_ok(request):
        """An 8-digit code shown in a signed-in Web UI, instead of pasting the Web UI key."""
        credential = request.headers.get('authorization', '')
        code = login_code.normalize(credential[7:]) if credential.startswith('Bearer ') else ''
        if not login_code.CODE.fullmatch(code):
            return None
        sender = failure_limit.client_key(request)
        if code_failures.locked(sender):
            return 'locked'
        if not codes.redeem(code):
            code_failures.record(sender)
            print(f'login code rejected; sender={sender}', file=sys.stderr, flush=True)
            return 'bad'
        return 'ok'

    # Bearerキー照合は定数時間比較で行い、応答時間からキーを推測させない。
    def authorized(request, key):
        credential = request.headers.get('authorization', '').encode('utf-8')
        return hmac.compare_digest(credential, b'Bearer ' + key)

    def unauthorized():
        return Response(status_code=401, headers={'WWW-Authenticate': 'Bearer', 'Cache-Control': 'no-store'})

    # 利用者のセッションは、今のパスワードにも結び付ける。変更や無効化の後は、
    # 前に配ったCookieを使えない（マルチユーザー設計 §7）。
    def session_signature(payload, username=''):
        if username:
            payload += '\0' + str(user_store.credential_stamp(username) if user_store else None)
        return hmac.new(session_secret, payload.encode(), 'sha256').hexdigest()

    # Web UIセッションはサーバ側保存なしの署名付きCookie。期限と署名の両方を確認し、
    # 期限が未来すぎる細工Cookieも受け付けない。
    def session_stamp(request):
        raw = request.cookies.get(WEB_SESSION, '')
        stamp, _, proof = raw.rpartition('.')
        expires, _, rest = stamp.partition('-')
        nonce, _, username = rest.partition('.')
        if not (len(expires) == 10 and expires.isascii() and expires.isdecimal()
                and bool(nonce)
                and (not username or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', username))
                and 0 < int(expires) - int(time.time()) <= SESSION_AGE
                and hmac.compare_digest(proof.encode(), session_signature(stamp, username).encode())):
            return None
        return username  # '' は Web UI キー／ログインコードのセッション

    def session_valid(request):
        return session_stamp(request) is not None

    def session_user(request):
        return session_stamp(request) or ''

    def session_role(request):
        # ユーザセッションの現在のロール。無効化・削除済みは None。
        # キーセッション（ユーザ名なし）は従来どおり全権限扱いで 'admin'。
        username = session_stamp(request)
        if username is None:
            return None
        if not username:
            return 'admin'
        return user_store.get_role(username) if user_store is not None else None

    # Studioへの中継。本文は上限超過で即413とし、認証ヘッダは外部のものを捨ててStudio用キーへ
    # 差し替える。上流のタイムアウトは504、接続不能は502と、原因を切り分けられる形で返す。
    # user_key は利用者の申告に使う署名鍵。省略時は key と同じ。
    async def relay(request, path, key, max_body, user='', user_key=None, connection=''):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > max_body:
                return Response(status_code=413)
            body.extend(chunk)

        headers = {name: request.headers[name] for name in REQUEST_HEADERS if name in request.headers}
        # 外から来た番号は使わず、ここで決める（§106）。
        from studio.request_trace import HEADER, new_id
        trace_id, started = new_id(), time.monotonic()
        headers[HEADER] = trace_id
        if key is not None:
            headers['authorization'] = 'Bearer ' + key
            # 中継経由であることを署名付きで申告する。ユーザ申告が無い
            # キーセッションでも付け、Studio 側で localhost 直接アクセスと
            # 区別できるようにする（設定変更等は admin ユーザセッション必須）。
            from studio.user_auth import sign_gateway_header
            gateway_stamp = str(int(time.time()))
            headers['x-localai-gateway-ts'] = gateway_stamp
            headers['x-localai-gateway-sig'] = sign_gateway_header(key, gateway_stamp)
        if user:
            # ユーザログインの中継であることを Studio へ署名付きで申告する。
            # Studio は API キー全権限にせず、このユーザのロールで判定する。
            # 外部から来た同名ヘッダは REQUEST_HEADERS 許可リストで捨て済み。
            from studio.user_auth import sign_user_header
            stamp = str(int(time.time()))
            headers['x-localai-user'] = user
            headers['x-localai-user-ts'] = stamp
            headers['x-localai-user-sig'] = sign_user_header(user_key or key, user, stamp)
            if connection:
                from studio.mcp_person import CONNECTION_HEADER, sign_connection
                headers[CONNECTION_HEADER] = connection + '.' + sign_connection(
                    user_key or key, connection, user, stamp)
        client = request.app.state.upstream
        url = upstream.copy_with(path=path, query=request.scope['query_string'])
        outgoing = client.build_request(request.method, url, headers=headers, content=bytes(body))
        try:
            response = await client.send(outgoing, stream=True)
        except httpx.TimeoutException as e:
            return upstream_failed(request, path, trace_id, started, 504, e)
        except httpx.RequestError as e:
            return upstream_failed(request, path, trace_id, started, 502, e)
        response_headers = {
            name: response.headers[name] for name in RESPONSE_HEADERS if name in response.headers
        }
        return StreamingResponse(response.aiter_raw(), status_code=response.status_code,
                                 headers=response_headers, background=BackgroundTask(response.aclose))

    # 接続元が想定プロキシ以外なら全拒否。公開口をプロキシ経由だけに絞る最後の砦で、
    # X-Forwarded-For等の偽装前提をここで成立させる。
    @app.middleware('http')
    async def restrict_proxy(request, call_next):
        if request.client is None or request.client.host != proxy_ip:
            return Response(status_code=403)
        return await call_next(request)

    # MCP口。固定キーかOAuthトークンのどちらかで通す。未認証時はOAuth発見用の401チャレンジを返す。
    @app.api_route(PREFIX + '/mcp', methods=['GET', 'POST', 'DELETE'])
    @app.api_route('/mcp/mcp', methods=['GET', 'POST', 'DELETE'])
    async def mcp(request: Request):
        person = connection = ''
        if not authorized(request, remote_key):
            access = oauth.access(request) if oauth else None
            if access is None:
                return oauth.challenge(request) if oauth else unauthorized()
            person, connection = access['username'], access.get('connection', '')
        # 本人のログインでつないだ接続は、だれの作業かを Studio へ申告する（§91）。
        return await relay(request, '/mcp', studio_key, 2_000_000, user=person, user_key=studio_web_key,
                           connection=connection)

    # OAuth for ChatGPT, Claude and other connectors. A person signs in, or uses a shared key.
    class OAuthPeople:
        """承認画面から、利用者のログインと接続の記録を使う窓口（§91）。"""
        def sign_in(self, request, username, password):
            return check_password(request, username, password, 'connector_approved')

        def signed_in(self, request):
            return session_user(request)

        def connect(self, request, username, client, how):
            return user_store.create_connection(username, client, audit_by(request, username), how)

        def user(self, connection_id):
            return user_store.connection_user(connection_id)

    oauth = None
    if oauth_key is not None:
        def password_ok(key):
            return any(hmac.compare_digest(key, known) for known in (remote_key, web_key))
        oauth = add_oauth_routes(app, PREFIX, web_origin, oauth_key, password_ok,
                                 # 個別ユーザのadminセッションでは共有MCP資格を
                                 # 発行しない（第1段階）。キーセッションのみ。
                                 lambda request: not session_user(request)
                                 and session_role(request) == 'admin',
                                 audit_ok, audit_refused,
                                 people=OAuthPeople() if user_store is not None else None)

    # OpenAI-compatible IDE API (not MCP); must precede the Web UI catch-all route.
    add_ide_routes(app, PREFIX, ide_key, studio_web_key, relay, authorized, unauthorized)

    # Web UIログイン/ログアウト。Origin照合でCSRFを防ぎ、CookieはSecure+HttpOnly+SameSite=Strict。
    # CookieのPathはプロキシが示す公開プレフィックスを検証してから使う(任意Path指定を許さない)。
    @app.api_route(PREFIX + '/session', methods=['POST', 'DELETE'])
    async def web_session(request: Request):
        if request.headers.get('origin') != web_origin:
            return Response(status_code=403)
        response = Response(status_code=204, headers={'Cache-Control': 'no-store'})
        cookie_path = request.headers.get('x-localai-public-prefix', PREFIX + '/')
        if not re.fullmatch(r'/[a-z0-9][a-z0-9-]{0,62}/', cookie_path):
            return Response(status_code=400)
        cookie_scope = dict(path=cookie_path, secure=True, httponly=True, samesite='strict')
        if request.method == 'DELETE':
            # 記録できなくても、ログアウトは止めない。
            if session_valid(request):
                name = session_user(request)
                audit_ok(request, 'logout', name, target=name or SHARED_KEY)
            response.delete_cookie(WEB_SESSION, **cookie_scope)
            return response
        username, method = '', 'Web UI 接続用キー'
        if not authorized(request, web_key):
            # ユーザ名/パスワードログイン（JSON本文）。ユーザ名をセッションに
            # 束縛し、以降の中継でロール判定を効かせる。失敗は送信元単位で制限。
            credential = None
            if user_store is not None and 'application/json' in request.headers.get('content-type', ''):
                try:
                    credential = json.loads(await request.body() or b'{}')
                except ValueError:
                    credential = None
            if isinstance(credential, dict) and credential.get('username'):
                user, status, message = check_password(
                    request, credential.get('username'), credential.get('password'), 'login')
                if user is None:
                    return JSONResponse({'detail': message}, status_code=status, headers={'Cache-Control': 'no-store'})
                username, method = user['username'], '利用者名とパスワード'
            else:
                result, method = login_code_ok(request), 'ログインコード'
                if result == 'locked':
                    audit_refused(request, 'login', 'コードの誤りが続いたため受付を停止中', once=True)
                    return JSONResponse({'detail': 'ログインコードの誤りが続いたため、10分ほど受け付けを停止しています。'},
                                        status_code=429, headers={'Cache-Control': 'no-store'})
                if result == 'bad':
                    audit_refused(request, 'login', 'ログインコードの違い、期限切れ、または使用済み')
                    return JSONResponse({'detail': 'ログインコードが違うか、期限切れか、使用済みです。自宅PCで新しいコードを表示してください。'},
                                        status_code=401, headers={'Cache-Control': 'no-store'})
                if result != 'ok':
                    audit_refused(request, 'login', 'Web UI 接続用キーの違い')
                    return JSONResponse({'detail': 'Web UI 接続用キーが一致しません。MCP 用のキーとは別です。'},
                                        status_code=401, headers={'Cache-Control': 'no-store'})
        # 記録できないログインは成立させない（§6.3 と同じ扱い）。
        if not audit_ok(request, 'login', username, target=username or SHARED_KEY, detail=method):
            return not_recorded()
        stamp = f'{int(time.time()) + SESSION_AGE}-{secrets.token_urlsafe(16)}'
        if username:
            stamp += '.' + username
        response.set_cookie(WEB_SESSION, f'{stamp}.{session_signature(stamp, username)}',
                            max_age=SESSION_AGE, **cookie_scope)
        return response

    # 別端末ログイン用コードの発行口。発行できるのはログイン済みブラウザだけ。
    @app.get(PREFIX + '/session/code')
    async def session_code(request: Request):
        # コードで入ると全権限セッションになるため、発行は Web UI キーか
        # admin 相当セッションだけに限る（chat/operator ユーザには出さない）。
        # 個別ユーザ（admin含む）には発行しない。Web UIキーか、ユーザ
        # ログインでないキーセッションだけが共有資格を発行できる。
        if not (authorized(request, web_key)
                or (not session_user(request)
                    and session_role(request) == 'admin')):
            return JSONResponse({'detail': 'Web UI にログインしてから表示してください。'},
                                status_code=401, headers={'Cache-Control': 'no-store'})
        if not audit_ok(request, 'login_code_issued', target=SHARED_KEY):
            return not_recorded()
        code, until = codes.issue()
        return JSONResponse({'code': code, 'expires': until, 'url': web_origin + PREFIX + '/'},
                            headers={'Cache-Control': 'no-store'})

    # 招待を受ける入口。ログイン前に使うため、受け口(catch-all)より先に置く。
    if user_store is not None:
        from studio.invite_accept import add_invite_routes
        add_invite_routes(app, PREFIX, user_store, web_origin, local_config.load)

    # Web UIの受け口(catch-all)。公開ページ以外は許可リストAPIのみ。セッション認証の書き込みは
    # Origin一致を必須にし、他サイトからの操作(CSRF)を防ぐ。
    @app.api_route(PREFIX + '/{route:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
    async def web(request: Request, route: str):
        path = '/' + route
        if path in PUBLIC_PAGES and request.method == 'GET':
            return await relay(request, path, None, 0)
        if not web_api_allowed(path):
            return Response(status_code=404)
        origin = request.headers.get('origin')
        if origin not in (None, web_origin):
            return Response(status_code=403)
        user = ''
        if not authorized(request, web_key):
            if not session_valid(request):
                return JSONResponse({'detail': 'Web UI 接続用キー、またはユーザ名とパスワードでログインしてください。'},
                                    status_code=401, headers={'Cache-Control': 'no-store'})
            if request.method != 'GET' and origin != web_origin:
                return Response(status_code=403)
            user = session_user(request)
            if user:
                # ユーザセッションはロールで絞る。Studio 側でも同じ判定を
                # 行う（二重化）が、ここで止めれば上流へ届かない。
                from studio.user_auth import role_allows, stage1_denial
                role = session_role(request)
                if role is None:
                    return JSONResponse({'detail': 'ユーザが無効化されています。ログインし直してください。'},
                                        status_code=401, headers={'Cache-Control': 'no-store'})
                if not role_allows(role, path):
                    return JSONResponse({'detail': 'このロールでは利用できません。'},
                                        status_code=403, headers={'Cache-Control': 'no-store'})
                # 第1段階: 個別ユーザの開発実行・共有資格発行は中継前にも止める
                # （Studio側でも同じ判定を行う二重化）。
                denial = stage1_denial(
                    {'kind': 'gateway_user', 'role': role},
                    request.method, path)
                if denial:
                    return JSONResponse(
                        {'detail': 'この経路は現在利用できません。',
                         'code': denial},
                        status_code=403, headers={'Cache-Control': 'no-store'})
        return await relay(request, path, studio_web_key, 21 * 1024 * 1024, user=user)

    return app


# 起動処理。設定はローカルconfig(config.json+config.local.json)とキーファイルから読む。
# 権限や公開範囲に関わる値はコードやリモート操作でなく、このローカル設定だけが決める。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    config = local_config.load()
    parser.add_argument('--bind', required=True)
    parser.add_argument('--port', type=int, default=local_config.get(config, 'remote.gateway_port', 18766))
    parser.add_argument('--proxy-ip', default=local_config.get(config, 'remote.proxy_ip') or None,
                        help='The reverse proxy address (config remote.proxy_ip)')
    parser.add_argument('--public-url', default=local_config.public_url(config),
                        help='The public Web UI URL (config remote.public_url)')
    parser.add_argument('--remote-key-file', required=True, type=Path)
    parser.add_argument('--studio-key-file', required=True, type=Path)
    parser.add_argument('--web-key-file', required=True, type=Path)
    parser.add_argument('--studio-web-key-file', required=True, type=Path)
    parser.add_argument('--ide-key-file', type=Path)
    parser.add_argument('--oauth-signing-key-file', type=Path,
                        help='Enables OAuth for ChatGPT; created on first use. Replace it to revoke all tokens.')
    parser.add_argument('--cert', required=True, type=Path)
    parser.add_argument('--private-key', required=True, type=Path)
    args = parser.parse_args()
    if not args.proxy_ip:
        parser.error('Set remote.proxy_ip in config.local.json or pass --proxy-ip')
    # 公開URLはhttpsかつ想定プレフィックス配下でなければ起動しない。平文公開や経路の取り違えを
    # 設定ミスの段階で止める。
    public = urlsplit(args.public_url)
    if public.scheme != 'https' or not public.hostname or public.path.rstrip('/') != PREFIX:
        parser.error(f'remote.public_url must look like https://your-domain{PREFIX}/')
    web_origin = f'{public.scheme}://{public.netloc}'
    remote_key = args.remote_key_file.read_bytes().strip()
    studio_key = args.studio_key_file.read_text(encoding='utf-8-sig').strip()
    web_key = args.web_key_file.read_bytes().strip()
    studio_web_key = args.studio_web_key_file.read_text(encoding='utf-8-sig').strip()
    ide_key = args.ide_key_file.read_bytes().strip() if args.ide_key_file else None
    # OAuth署名鍵は初回だけ生成してファイルに残す。差し替えれば全トークンを一括失効できる。
    oauth_key = None
    if args.oauth_signing_key_file:
        if not args.oauth_signing_key_file.exists():
            args.oauth_signing_key_file.write_text(secrets.token_urlsafe(48) + '\n', encoding='ascii')
        oauth_key = args.oauth_signing_key_file.read_bytes().strip()
    # 用途別キーは空でなく互いに異なることを必須とする。同じキーを使い回すと分離の意味が消えるため。
    keys = [remote_key, studio_key.encode(), web_key, studio_web_key.encode()]
    keys += [k for k in (ide_key, oauth_key) if k is not None]
    if len(set(keys)) != len(keys) or b'' in keys:
        parser.error('Use distinct, nonempty keys for MCP, Web UI, IDE, and the Studio upstreams')
    # ユーザログインは Studio と同じ DB（chats.sqlite3 の auth_*）を参照する。
    # ユーザが0人なら従来のキー／ログインコード運用のまま。
    from studio.storage import open_db
    from studio.user_auth import UserStore
    base = Path(__file__).resolve().parent
    user_store = UserStore(lambda: open_db(base))
    app = create_gateway(remote_key, studio_key, args.proxy_ip, web_key, studio_web_key, ide_key, oauth_key,
                         web_origin, user_store=user_store)
    uvicorn.run(app, host=args.bind, port=args.port, ssl_certfile=args.cert,
                ssl_keyfile=args.private_key, proxy_headers=False)


if __name__ == '__main__':
    main()
