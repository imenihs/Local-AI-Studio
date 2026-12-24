"""OAuth 2.1 authorization server for ChatGPT and Claude connectors (MCP authorization).

Their cloud connectors cannot send a fixed API key; they discover OAuth metadata
from the 401 on /mcp and run authorization code + PKCE (S256). This module is mounted
into the home-server relay (mcp_gateway.py), so everything lives under the public
Web UI URL (config remote.public_url) and the reverse proxy needs no change.

- A person approves with their own Studio login; the work done through that connection
  belongs to them. A shared key still works, and then the work has no owner.
- Clients register dynamically (RFC 7591), but only known redirect URIs are accepted:
  ChatGPT, Claude, and a loopback address of the person's own computer (Claude Code).
- Client ids, access and refresh tokens are HMAC-signed with a key under
  runtime/mcp-gateway/, so they survive relay restarts. Replacing that key revokes
  every token and registration at once. Authorization codes stay in memory (5 min).
"""

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

import failure_limit
from studio.auth_errors import UserAuthError

# 役割: 外部AIのコネクタ向けOAuth 2.1認可サーバ。固定APIキーを送れないクライアントに、
# 認可コード+PKCE(S256)でMCP用アクセストークンを発行する。承認には接続キーかWeb UIセッションが要る。
# トークン寿命は短いアクセス(1時間)と長いリフレッシュ(30日)に分け、認可コードは5分で失効させる。
# 本文サイズと失敗回数の上限は、巨大リクエストやキー総当たりで認可口を潰されないための歯止め。
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 24 * 3600
CODE_TTL = 300
SCOPE = 'mcp'
MAX_BODY = 16 * 1024
MAX_FAILURES = 10
FAILURE_WINDOW = 600
REDIRECT_EXACT = {'https://chatgpt.com/connector_platform_oauth_redirect',
                  'https://claude.ai/api/mcp/auth_callback'}
REDIRECT_PREFIX = 'https://chatgpt.com/connector/oauth/'
# 本人のPCで待つアプリ（Claude Code など）。ポートは毎回変わる（RFC 8252 §7.3）。
REDIRECT_LOOPBACK = re.compile(r'(http://(?:localhost|127\.0\.0\.1))(?::[0-9]{1,5})?(/callback(?:/[A-Za-z0-9_-]{1,64})?)')
PKCE_VALUE = re.compile(r'[A-Za-z0-9._~-]{43,128}')
AUTH_METHODS = ('none', 'client_secret_post', 'client_secret_basic')
NO_STORE = {'Cache-Control': 'no-store', 'Pragma': 'no-cache'}


def b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def b64d(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


# クライアントID/トークンはDBを持たずHMAC署名付き自己完結形式にする。再起動後も有効だが、
# 署名鍵を差し替えれば全登録・全トークンを一括失効できる(漏洩時の最終手段)。
class Signer:
    def __init__(self, key):
        self.key = key

    def mac(self, text):
        return b64e(hmac.new(self.key, text.encode(), 'sha256').digest())

    def seal(self, kind, payload):
        head = kind + '.' + b64e(json.dumps(payload, separators=(',', ':')).encode())
        return head + '.' + self.mac(head)

    # 検証は種別・署名・期限をすべて満たす場合のみ成功。形式不正や改竄は例外にせずNoneで
    # 一律に拒否し、攻撃者に失敗理由の手掛かりを与えない。比較は定数時間(compare_digest)。
    def open(self, kind, token):
        if not isinstance(token, str) or len(token) > 4096 or token.count('.') != 2:
            return None
        k, body, mac = token.split('.')
        if k != kind or not hmac.compare_digest(mac, self.mac(k + '.' + body)):
            return None
        try:
            data = json.loads(b64d(body))
        except ValueError:
            return None
        if not isinstance(data, dict) or ('exp' in data and data['exp'] < time.time()):
            return None
        return data


# 動的登録(RFC 7591)を許す代わり、戻り先はChatGPT・Claudeの正規URIと、本人のPCだけに限定する。
# 任意URLを許すと認可コードを攻撃者サイトへ横流しできるため、ここが登録時の要。
def redirect_allowed(uri):
    if not isinstance(uri, str) or len(uri) > 512:
        return False
    if uri in REDIRECT_EXACT or REDIRECT_LOOPBACK.fullmatch(uri):
        return True
    tail = uri[len(REDIRECT_PREFIX):] if uri.startswith(REDIRECT_PREFIX) else ''
    return bool(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', tail))


def redirect_registered(uri, registered):
    """登録した戻り先か。本人のPCへ戻るときだけ、ポートの違いを許す。"""
    def key(value):
        match = REDIRECT_LOOPBACK.fullmatch(value)
        return match.groups() if match else value
    return isinstance(uri, str) and key(uri) in [key(r) for r in registered]


# メタデータ/登録/認可/トークンの各口を中継(mcp_gateway)へ組み込む。公開URL配下に置くことで
# リバースプロキシ側の変更なしに、401応答からの自動発見(discovery)が成立する。
def add_oauth_routes(app, prefix, origin, signing_key, password_ok, session_ok,
                     audit_ok=None, audit_refused=None, people=None):
    """Register metadata, registration, authorization and token endpoints.

    Returns an object whose access()/challenge() the MCP route uses.
    Call before any catch-all route under the same prefix.
    audit_ok / audit_refused は接続の許可を記録する関数（省略時は記録しない）。
    people は利用者のログインと接続の記録（省略時は共有キーだけで承認する）。
    """
    issuer = origin + prefix
    resource = issuer + '/mcp'
    prm_url = resource + '/.well-known/oauth-protected-resource'
    signer = Signer(signing_key)
    # 認可コードはメモリ内のみ・短命・使い切り。再起動で消えるのは安全側の挙動として許容する。
    codes = {}
    failures = failure_limit.FailureLimit(MAX_FAILURES, window=FAILURE_WINDOW)  # per sender

    resource_metadata = {
        'resource': resource, 'authorization_servers': [issuer], 'scopes_supported': [SCOPE],
        'bearer_methods_supported': ['header'], 'resource_name': 'Local AI Studio',
    }
    server_metadata = {
        'issuer': issuer,
        'authorization_endpoint': issuer + '/oauth/authorize',
        'token_endpoint': issuer + '/oauth/token',
        'registration_endpoint': issuer + '/oauth/register',
        'response_types_supported': ['code'],
        'grant_types_supported': ['authorization_code', 'refresh_token'],
        'code_challenge_methods_supported': ['S256'],
        'token_endpoint_auth_methods_supported': list(AUTH_METHODS),
        'scopes_supported': [SCOPE],
        'authorization_response_iss_parameter_supported': True,
    }

    def client_hash(client_id):
        return hashlib.sha256(client_id.encode()).hexdigest()[:32]

    # クライアントシークレットは保存せず署名鍵から都度導出する。漏洩面を鍵ファイル1つに絞るため。
    def client_secret(client_id):
        return signer.mac('client-secret:' + client_id)

    def json_error(error, description, status=400):
        return JSONResponse({'error': error, 'error_description': description},
                            status_code=status, headers=NO_STORE)

    # 本文は上限を超えた時点で打ち切る。読み切ってから判定するとメモリ枯渇を防げない。
    async def read_body(request):
        body = b''
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return None
        return body

    def form_of(body):
        try:
            return dict(parse_qsl(body.decode('utf-8'), keep_blank_values=True))
        except UnicodeDecodeError:
            return None

    # MCP口が使う判定器。aud(宛先)とscopeまで確認し、他用途トークンの流用を防ぐ。
    class OAuth:
        def access(self, request):
            """通してよければ {'username': 持ち主}。共有キーの接続は空文字、だめなら None。"""
            header = request.headers.get('authorization', '')
            if not header.startswith('Bearer '):
                return None
            data = signer.open('lat', header[7:])
            if not data or data.get('aud') != resource or SCOPE not in str(data.get('scp', '')).split():
                return None
            if 'con' not in data:
                return {'username': ''}
            # 接続が切られていないかを、使うたびに確かめる。
            user = people.user(data['con']) if people else None
            return {'username': user['username'], 'connection': data['con']} if user else None

        def challenge(self, request):
            value = f'Bearer resource_metadata="{prm_url}", scope="{SCOPE}"'
            if request.headers.get('authorization'):
                value += ', error="invalid_token"'
            return Response(status_code=401, headers={'WWW-Authenticate': value, **NO_STORE})

    def prm():
        return JSONResponse(resource_metadata)

    def asm():
        return JSONResponse(server_metadata)

    for path in ('/mcp/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource',
                 '/.well-known/oauth-protected-resource/mcp'):
        app.add_api_route(prefix + path, prm, methods=['GET'])
    for path in ('/.well-known/oauth-authorization-server', '/.well-known/openid-configuration'):
        app.add_api_route(prefix + path, asm, methods=['GET'])

    # 動的クライアント登録。戻り先URIと認証方式の許可リスト検証を通ったものだけIDを発行する。
    @app.post(prefix + '/oauth/register')
    async def register(request: Request):
        body = await read_body(request)
        try:
            meta = json.loads(body) if body else None
        except ValueError:
            meta = None
        if not isinstance(meta, dict):
            return json_error('invalid_client_metadata', 'Expected a JSON object')
        uris = meta.get('redirect_uris')
        if not isinstance(uris, list) or not 1 <= len(uris) <= 5 or not all(map(redirect_allowed, uris)):
            return json_error('invalid_redirect_uri', 'Only ChatGPT, Claude and loopback redirect URIs are accepted')
        method = meta.get('token_endpoint_auth_method', 'none')
        if method not in AUTH_METHODS:
            return json_error('invalid_client_metadata', 'Unsupported token_endpoint_auth_method')
        name = meta.get('client_name') if isinstance(meta.get('client_name'), str) else 'OAuth client'
        now = int(time.time())
        client_id = signer.seal('lsc', {'r': uris, 'n': name[:80], 'm': method, 'iat': now,
                                         'j': secrets.token_urlsafe(9)})
        result = {'client_id': client_id, 'client_id_issued_at': now, 'redirect_uris': uris,
                  'client_name': name[:80], 'token_endpoint_auth_method': method,
                  'grant_types': ['authorization_code', 'refresh_token'], 'response_types': ['code']}
        if method != 'none':
            result.update(client_secret=client_secret(client_id), client_secret_expires_at=0)
        return JSONResponse(result, status_code=201, headers=NO_STORE)

    # 認可リクエスト検証。未登録クライアント/戻り先不一致ではリダイレクトせず画面で止める
    # (検証できない戻り先へエラーすら返さない)。PKCEはS256必須で、平文方式は受け付けない。
    def check_request(params):
        """Validate an authorization request. Returns (client, redirect_error, page_error)."""
        client = signer.open('lsc', params.get('client_id', ''))
        redirect_uri = params.get('redirect_uri', '')
        if not client:
            return None, None, 'このアプリは登録されていません。アプリ側で接続をやり直してください。'
        if not redirect_registered(redirect_uri, client['r']):
            return None, None, '戻り先 URL が登録内容と一致しません。'
        if params.get('response_type') != 'code':
            return client, 'unsupported_response_type', None
        if params.get('code_challenge_method') != 'S256' or not PKCE_VALUE.fullmatch(params.get('code_challenge', '')):
            return client, 'invalid_request', None
        if params.get('resource') and params['resource'].rstrip('/') != resource:
            return client, 'invalid_target', None
        return client, None, None

    # 検証済み戻り先への復帰。stateはCSRF照合用にそのまま返し、issで発行者を明示する。
    def back(params, **values):
        query = {k: v for k, v in values.items()}
        if params.get('state'):
            query['state'] = params['state']
        query['iss'] = issuer
        return RedirectResponse(params['redirect_uri'] + '?' + urlencode(query), status_code=303, headers=NO_STORE)

    # 承認画面はフレーム埋め込み禁止・最小CSP・no-storeで、クリックジャッキングと
    # 認可情報のキャッシュ残留を防ぐ。
    def page(body, status=200, back_to=''):
        headers = {**NO_STORE, 'X-Frame-Options': 'DENY',
                   # not no-referrer: with it, Chrome sends 'Origin: null' on the form POST and the origin check rejects it
                   'Referrer-Policy': 'same-origin',
                   'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; "
                                              f"form-action 'self' {back_to}; frame-ancestors 'none'"}
        return HTMLResponse('<!doctype html><html lang="ja"><meta charset="utf-8">'
                            '<meta name="viewport" content="width=device-width,initial-scale=1">'
                            '<title>Local AI Studio への接続の承認</title>'
                            '<style>body{font-family:sans-serif;max-width:32rem;margin:2rem auto;padding:0 1rem;line-height:1.6}'
                            'input{width:100%;padding:.5rem;margin-bottom:.6rem;box-sizing:border-box;font:inherit}details{margin-top:1rem}'
                            'button{padding:.5rem 1.2rem;margin:.8rem .5rem 0 0}.error{color:#b00020}</style>'
                            + body + '</html>', status_code=status, headers=headers)

    sign_in_fields = (
        '<p>Studio のユーザー名とパスワードで承認すると、このアプリの作業はあなたの作業になります。'
        '開発管理の画面で、状態と結果を見られます。</p>'
        '<label>ユーザー名<input name="username" autocomplete="username" autocapitalize="off" spellcheck="false"></label>'
        '<label>パスワード<input type="password" name="password" autocomplete="current-password"></label>'
        '<p><small>この端末で Web UI にログイン中なら、空欄のまま承認できます。</small></p>')
    shared_key_field = (
        '<details' + ('' if people else ' open') + '><summary>接続用キーで承認する</summary>'
        '<p>共有の接続になります。作業は、個人の一覧には出ません。</p>'
        '<label>MCP 接続用キー または Web UI 接続用キー'
        '<input type="password" name="key" autocomplete="off"></label></details>')

    # 承認画面。クライアント名や戻り先ホストは利用者が判断できるよう表示し、HTMLエスケープする。
    # 本人のログイン、共有キー、同一端末のログイン済みセッションのどれかで承認できる。
    def consent(params, client, error='', status=401):
        hidden = ''.join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(params.get(k, ""))}">'
                         for k in ('response_type', 'client_id', 'redirect_uri', 'code_challenge',
                                   'code_challenge_method', 'state', 'scope', 'resource'))
        target = urlsplit(params['redirect_uri'])
        host = target.netloc
        loopback = '<p>戻り先は、この端末で動いているアプリです。自分で接続を始めたときだけ承認してください。</p>' \
            if target.scheme == 'http' else ''
        message = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ''
        return page(f'<h1>Local AI Studio への接続の承認</h1>'
                    f'<p><b>{html.escape(client["n"])}</b>（戻り先: {html.escape(host)}）が、'
                    'Local AI Studio の MCP ツール（ローカル LLM への依頼、開発ジョブ、Web ページ取得など）を使う許可を求めています。</p>'
                    + loopback + message +
                    f'<form method="post">{hidden}' + (sign_in_fields if people else '') +
                    ('<button name="action" value="approve">承認する</button>'
                     '<button name="action" value="deny">拒否する</button>'
                     + shared_key_field if people else shared_key_field +
                     '<button name="action" value="approve">承認する</button>'
                     '<button name="action" value="deny">拒否する</button>') + '</form>',
                    status if error else 200, f'{target.scheme}://{host}')

    @app.get(prefix + '/oauth/authorize')
    async def authorize_page(request: Request):
        params = dict(request.query_params)
        client, redirect_error, page_error = check_request(params)
        if page_error:
            return page(f'<h1>接続できません</h1><p>{html.escape(page_error)}</p>', 400)
        if redirect_error:
            return back(params, error=redirect_error)
        return consent(params, client)

    # 承認の実行。Origin照合で他サイトからの勝手な承認POST(CSRF)を弾き、
    # キー誤りは送信元ごとに数えて一時停止する(総当たり対策)。拒否も正規の応答として返す。
    @app.post(prefix + '/oauth/authorize')
    async def authorize(request: Request):
        if request.headers.get('origin') not in (None, origin):
            return Response(status_code=403)
        body = await read_body(request)
        params = form_of(body) if body is not None else None
        if params is None:
            return Response(status_code=400)
        client, redirect_error, page_error = check_request(params)
        if page_error:
            return page(f'<h1>接続できません</h1><p>{html.escape(page_error)}</p>', 400)
        if redirect_error:
            return back(params, error=redirect_error)
        if params.get('action') == 'deny':
            return back(params, error='access_denied')
        sender = failure_limit.client_key(request)
        # 拒否には、だれでも付けられるアプリ名を残さない。
        if failures.locked(sender):
            if audit_refused:
                audit_refused(request, 'connector_approved', 'キーの誤りが続いたため受付を停止中', once=True)
            return page('<h1>しばらく待ってください</h1><p>キーの誤りが続いたため、承認を一時停止しています。</p>', 429)
        key = params.get('key', '').strip().encode()
        username = params.get('username', '').strip()
        person, how = '', 'ログイン済みの画面'
        if people and not key:
            if username or params.get('password'):
                # パスワードの照合は重いので、ほかの要求を止めない枠で行う。
                user, status, message = await run_in_threadpool(
                    people.sign_in, request, username, params.get('password', ''))
                if user is None:
                    return consent(params, client, message, status)
                person, how = user['username'], '利用者名とパスワード'
            else:
                person = people.signed_in(request)
        if not person and not ((key and password_ok(key)) or (not key and session_ok(request))):
            failures.record(sender)
            if audit_refused:
                audit_refused(request, 'connector_approved', 'キーの違い、またはログインなし')
            return consent(params, client, 'キーが一致しません。' if key else 'ログインが確認できません。ユーザー名とパスワードを入力してください。'
                           if people else 'Web UI のログインが確認できません。キーを入力してください。')
        now = time.time()
        for stale in [c for c, v in codes.items() if v['exp'] < now]:
            del codes[stale]
        if len(codes) >= 100:
            return page('<h1>混み合っています</h1><p>少し待ってからやり直してください。</p>', 503)
        # 記録できない許可は成立させない。
        connection = None
        if person:
            try:
                connection = await run_in_threadpool(people.connect, request, person, client['n'], how)
            except UserAuthError as e:
                return consent(params, client, str(e) + '。', 403)
            except sqlite3.Error:
                return page('<h1>接続できません</h1><p>記録を書き込めないため、許可を取り消しました。</p>', 503)
        elif audit_ok and not audit_ok(request, 'connector_approved', target=client['n'],
                                     detail='キーの入力' if key else 'ログイン済みの画面'):
            return page('<h1>接続できません</h1><p>記録を書き込めないため、許可を取り消しました。</p>', 503)
        code = secrets.token_urlsafe(32)
        codes[code] = {'client': params['client_id'], 'redirect_uri': params['redirect_uri'],
                       'challenge': params['code_challenge'], 'exp': now + CODE_TTL, 'con': connection}
        return back(params, code=code)

    # confidentialクライアントの認証。'none'はPKCEが実質の証明になるためここでは通す。
    def client_authenticated(request, form, client_id, client):
        if client['m'] == 'none':
            return True
        supplied = form.get('client_secret', '')
        header = request.headers.get('authorization', '')
        if header.startswith('Basic '):
            try:
                user, _, supplied = b64d(header[6:].strip()).decode().partition(':')
            except ValueError:
                return False
            if user != client_id:
                return False
        return hmac.compare_digest(supplied, client_secret(client_id))

    # アクセス/リフレッシュを同時発行。cidはクライアントIDのハッシュで、トークン単体から
    # 登録内容(戻り先等)を復元できないようにする。
    # con は本人の接続の番号。持ち主の名前や権限はトークンに入れない。
    def tokens(client_id, connection=None):
        now = int(time.time())
        common = {'aud': resource, 'cid': client_hash(client_id), 'scp': SCOPE, 'iat': now}
        if connection:
            common['con'] = connection
        return JSONResponse({
            'access_token': signer.seal('lat', {**common, 'exp': now + ACCESS_TTL, 'jti': secrets.token_urlsafe(9)}),
            'token_type': 'Bearer', 'expires_in': ACCESS_TTL, 'scope': SCOPE,
            'refresh_token': signer.seal('lrt', {**common, 'exp': now + REFRESH_TTL, 'jti': secrets.token_urlsafe(9)}),
        }, headers=NO_STORE)

    # トークン交換。認可コードは取り出した時点で消費済みにし(再利用不可)、
    # クライアント・戻り先・PKCE検証子の一致をすべて確認してから発行する。
    # リフレッシュ時もaudとcidの一致を見て、別クライアントへの付け替えを防ぐ。
    @app.post(prefix + '/oauth/token')
    async def token(request: Request):
        body = await read_body(request)
        form = form_of(body) if body is not None else None
        if form is None:
            return json_error('invalid_request', 'Expected a form-encoded body')
        client_id = form.get('client_id', '')
        header = request.headers.get('authorization', '')
        if not client_id and header.startswith('Basic '):
            try:
                client_id = b64d(header[6:].strip()).decode().partition(':')[0]
            except ValueError:
                client_id = ''
        client = signer.open('lsc', client_id)
        if not client or not client_authenticated(request, form, client_id, client):
            return json_error('invalid_client', 'Unknown client or bad client credentials', 401)
        if form.get('resource') and form['resource'].rstrip('/') != resource:
            return json_error('invalid_target', 'Unknown resource')
        grant = form.get('grant_type')
        if grant == 'authorization_code':
            entry = codes.pop(form.get('code', ''), None)
            verifier = form.get('code_verifier', '')
            if (not entry or entry['exp'] < time.time() or entry['client'] != client_id
                    or entry['redirect_uri'] != form.get('redirect_uri')
                    or not PKCE_VALUE.fullmatch(verifier)
                    or not hmac.compare_digest(b64e(hashlib.sha256(verifier.encode()).digest()), entry['challenge'])):
                return json_error('invalid_grant', 'Invalid, expired or already used authorization code')
            return tokens(client_id, entry['con'])
        if grant == 'refresh_token':
            data = signer.open('lrt', form.get('refresh_token', ''))
            if not data or data.get('aud') != resource or data.get('cid') != client_hash(client_id):
                return json_error('invalid_grant', 'Invalid or expired refresh token')
            if 'con' in data and not (people and people.user(data['con'])):
                return json_error('invalid_grant', 'This connection was closed')
            return tokens(client_id, data.get('con'))
        return json_error('unsupported_grant_type', 'Use authorization_code or refresh_token')

    return OAuth()
