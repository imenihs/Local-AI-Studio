# -*- coding: utf-8 -*-
"""Web UI ユーザ別ログインとロール権限（admin / operator / developer / chat）。

従来は単一の API キー（api-key.txt）保有者が全権限を持っていた。本モジュールは
ユーザ単位のログインを追加し、機能カテゴリ単位でアクセスを絞る。

ロールとカテゴリ（機能のまとまり）:
  chat     … AI チャットのみ（チャット／プロジェクト／添付／OpenAI互換／タスク）
  operator … chat + 開発系（dev ジョブ／delegate／VRAM／IDE）+ 他PC制御の「操作」
             （SSH 固定操作・エージェントジョブ投入・GitHub検証）
  developer… 開発系と他PC制御の「操作」だけ。チャットは使えない（M-01）。
             開発の中での推論（委任・ジョブ）は使える
  admin    … operator + 設定系（remote設定・エージェント登録/失効・全体ルール・
             ユーザ管理・Continue設定の配布）+ MCP・未知経路

つまり「他PCを操作できるが、信頼の根（SSH対象・エージェント登録・許可
ネットワーク・ユーザ）は変えられない」のが operator、「ただのAIチャット」が
chat である。分類に無い経路は admin 必須（既定拒否）に倒し、新しい API を
追加したときに低権限ユーザへ自動で開かないようにする。

認証の優先順位（app.py のミドルウェアが実施）:
  1. エージェント polling 面 … エージェント固有トークン（従来どおり）
  2. /mcp の MCP 専用キー … 従来どおり
  3. Authorization: Bearer <api-key.txt> … 従来互換の全権限（admin 相当）。
     ただし中継（mcp_gateway）が署名付きユーザヘッダを付けた場合は、その
     ユーザのロールに降格して判定する（中継経由でもロールを効かせるため）。
     Bearer ヘッダがあるのにキーが違う場合は、セッションへフォールバック
     せず 401 にする（明示した資格情報の失敗を黙って別資格で通さない）。
  4. ユーザセッション Cookie（本モジュール）… ロールでカテゴリ判定。

ユーザ登録・変更は「ローカル管理のみ」: admin（APIキー含む）であり、かつ
許可ネットワーク（初期値は localhost だけ。LAN・VPN は config.local.json の
development.remote.config_allowed_networks）からの直接アクセスの場合だけ
API で行える。CLI（python -m studio.user_auth）も同じ DB を直接触る
ローカル管理経路として用意する。自己登録は無い。

一方、remote 設定変更・候補の正式反映・Web UI git 操作は、admin ロールの
ユーザセッション（直接ログイン、または中継経由の署名付きユーザ申告）が
あればプロキシ経由でも許可する（integration.py の共通ゲート）。
operator/chat セッションと、ユーザログインでない中継キーセッションは
プロキシ経由では不可で、従来どおり許可ネットワーク直接アクセスのみ。

パスワードは scrypt ハッシュのみ保存し平文は保存・記録しない。セッション
トークンも SHA-256 ハッシュのみ保存する。

データ所有者分離（studio/ownership.py）: チャット／プロジェクト／タスクは
所有者の不変 user_id（ユーザ作成時に発行する UUID）を持ち、管理者を含む
個別ユーザは本人のデータだけ見える。ユーザを削除して同名で再作成しても
user_id が変わるため旧データへはアクセスできない。管理操作の権限とは別。
共有保守資格（APIキー／MCPキー／中継キーセッション／IDE接続キー）の
従来互換は別工程で整理する。共有資格で作ったデータと移行前の既存データは
所有者なし（共有資格のみ閲覧可）になる。所有者なしデータの引き継ぎはローカル管理 CLI の
assign-owner / assign-unowned だけが行い、自動では割り当てない。
"""
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .access_audit import AccessAudit, WRITE_FAILED, request_by
from .auth_errors import UserAuthError
from .connections import ConnectionMixin
from .invitations import InvitationMixin
from .login_limiter import LoginLimiter
from .primary_admin import PrimaryAdminMixin

# ロール定義。使える機能の集合で、上下関係ではない。chat と developer は
# どちらも相手の機能を使えない（マルチユーザー設計 §1）。
ROLE_CATEGORIES = {
    'chat': frozenset({'chat'}),
    'developer': frozenset({'dev', 'remote'}),
    'operator': frozenset({'chat', 'dev', 'remote'}),
    'admin': frozenset({'chat', 'dev', 'remote', 'settings', 'admin'}),
}
ROLES = tuple(ROLE_CATEGORIES)
# 開発の資源を割り当てられるロール。
DEV_ROLES = frozenset(r for r, c in ROLE_CATEGORIES.items() if 'dev' in c)
# 自分の情報とパスワード変更。どの機能を使う人にも要る。
SELF_PATHS = ('/api/auth/me', '/api/auth/password', '/api/auth/connections')
# ユーザ名は識別子として安全な文字だけに限る（登録名の既存規則と同じ）。
_USERNAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
SESSION_COOKIE = 'localai_user_session'
# 中継が「このユーザとして中継した」ことを示す署名付きヘッダ。
USER_HEADER = 'x-localai-user'
USER_TS_HEADER = 'x-localai-user-ts'
USER_SIG_HEADER = 'x-localai-user-sig'
# 中継が「ユーザログインでないキーセッションとして中継した」ことを示す
# 署名付きマーカー。これが無いと中継経由のキーセッションは送信元
# localhost の直接アクセスに見え、設定変更等の許可ネットワーク判定を
# すり抜けてしまうため、ユーザ申告が無い中継にも必ず付ける。
GATEWAY_TS_HEADER = 'x-localai-gateway-ts'
GATEWAY_SIG_HEADER = 'x-localai-gateway-sig'
USER_SIG_WINDOW = 120  # 秒。中継→Studio は同一PC内の即時転送が前提。
# scrypt パラメータ。検証時は保存値を使うが、改竄された極端な値で
# 計算資源を食い潰されないよう上限を設ける。
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _SCRYPT_DKLEN = 16384, 8, 1, 32
# 存在しないユーザでも同じ計算量で失敗させるためのダミーハッシュ（照合は常に不一致）。
_DUMMY_HASH = 'scrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA==$' + 'A' * 43 + '='


def hash_password(password):
    """パスワードを scrypt ハッシュ文字列にする。平文は保持しない。"""
    if not isinstance(password, str) or not 8 <= len(password) <= 256:
        raise UserAuthError('パスワードは8〜256文字で指定してください')
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8'), salt=salt,
                            n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                            dklen=_SCRYPT_DKLEN)
    return 'scrypt${}${}${}${}${}'.format(
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
        base64.b64encode(salt).decode('ascii'),
        base64.b64encode(digest).decode('ascii'))


def verify_password(password, stored):
    """保存ハッシュと照合する。形式不正・過大パラメータは不一致として扱う。"""
    # hash_password 側の上限(256文字)を超える入力は正解になり得ない。
    # 未認証のログイン口で巨大パスワードを scrypt に食わせないため先に弾く。
    if not isinstance(password, str) or len(password) > 256 \
            or not isinstance(stored, str):
        return False
    try:
        scheme, n, r, p, salt_b64, digest_b64 = stored.split('$')
        n, r, p = int(n), int(r), int(p)
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(digest_b64, validate=True)
    except (ValueError, TypeError):
        return False
    if (scheme != 'scrypt' or n < 1024 or n > 131072 or n & (n - 1)
            or not 1 <= r <= 16 or not 1 <= p <= 8
            or not 8 <= len(salt) <= 64 or not 16 <= len(expected) <= 64):
        return False
    digest = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=n, r=r, p=p,
                            dklen=len(expected))
    return hmac.compare_digest(digest, expected)


def required_category(path):
    """経路に必要な機能カテゴリを返す。未知経路は admin（既定拒否）。

    分類は前方一致の許可リスト方式。新しい API はここへ明示追加しない限り
    admin 以外へ開かない。設定系（信頼の根を変える操作）は他PC制御の
    「操作」（remote）と分けるのが要点。
    """
    if not isinstance(path, str) or not path.startswith('/'):
        return 'admin'
    parts = path.split('/')[1:]
    if any(part in ('', '.', '..') or '\\' in part for part in parts):
        # 空要素・ドット要素・バックスラッシュは正規化の隙を突くため最上位扱い。
        # ただし末尾スラッシュだけの通常経路もここに落ちる（admin必須で安全側）。
        return 'admin'
    # 認証系: 自分の情報・パスワード変更は全ロール可、ユーザ管理は設定系。
    if is_self_path(path):
        return 'chat'
    if path in ('/api/auth/users', '/api/auth/invitations') or path.startswith(
            ('/api/auth/users/', '/api/auth/invitations/')):
        return 'settings'
    if path.startswith('/api/auth/'):
        return 'admin'
    # 設定系: remote設定・エージェント登録/失効（信頼の根）、全体ルール、
    # 接続キーの配布（渡すと他経路の全権限になるもの）。
    if path == '/api/v1/admin/resource-grants' or path.startswith(
            '/api/v1/admin/resource-grants/'):
        return 'settings'
    # バックアップ状態・手動作成（担当Y）。保存先パスと config.local.json
    # を含むため設定系とし、admin 以外へは開かない。実ゲートは
    # backup_api 側（adminセッション／許可ネットワーク直接）。
    if path == '/api/v1/admin/backup' or path.startswith(
            '/api/v1/admin/backup/'):
        return 'settings'
    # 監査ログ検索（担当AN）。対象・ジョブID・拒否理由を含むため設定系とし、
    # admin 以外へは開かない。実ゲートは audit_api 側（adminセッション／
    # 許可ネットワーク直接）。
    if path == '/api/v1/admin/audit' or path.startswith(
            '/api/v1/admin/audit/'):
        return 'settings'
    # 操作の許可（§79）。実ゲートは capability_settings_api 側で、adminの
    # 個人ログインだけを通す（共有キーでは見ることもできない）。
    if path == '/api/v1/admin/capabilities':
        return 'settings'
    # モデル更新確認・ワンクリック更新（担当F）。数GB取得と生成停止を
    # 伴う管理操作のため設定系とし、admin 以外へは開かない。実ゲートは
    # model_updates_api 側（adminセッション／許可ネットワーク直接）。
    if path == '/api/v1/admin/models' or path.startswith(
            '/api/v1/admin/models/'):
        return 'settings'
    if (path == '/api/v1/remote/settings'
            or path == '/api/v1/remote/agents'
            or path.startswith('/api/v1/remote/agents/')
            or path.startswith('/api/settings/')
            or path == '/api/continue-config'):
        return 'settings'
    # 他PC制御の操作系: SSH固定操作・エージェントジョブ・状態確認・GitHub検証。
    if path.startswith('/api/v1/remote/'):
        return 'remote'
    # 開発系: devジョブ/ワークフロー/git操作、delegate、検証、VRAM、IDE口。
    if (path.startswith('/api/v1/dev/') or path in ('/api/v1/delegate',
            '/api/v1/verify') or path.startswith('/api/v1/vram')
            or path.startswith('/ide/')):
        return 'dev'
    # チャット付随の IDE 記録設定だけは開発系（/api/chats 配下の例外）。
    if re.fullmatch(r'/api/chats/[^/]+/ide', path):
        return 'dev'
    # チャット系: チャット/プロジェクト/添付/要約/描画/状態/OpenAI互換/タスク。
    if (path == '/api/chat' or path.startswith('/api/chat/')
            or path == '/api/chats' or path.startswith('/api/chats/')
            or path == '/api/projects' or path.startswith('/api/projects/')
            or path in ('/api/status', '/api/render', '/api/inference/config',
                        '/v1/models', '/v1/chat/completions',
                        '/api/v1/tasks', '/api/v1/queue')
            or path.startswith(('/api/v1/tasks/', '/api/local-rules'))):
        return 'chat'
    # /mcp（開発・他PC制御を含む全ツール）と未知経路は admin のみ。
    return 'admin'


def is_self_path(path):
    """だれでも、自分のことにだけ使える経路かどうか。"""
    return path in SELF_PATHS or path.startswith('/api/auth/connections/')


def role_allows(role, path):
    """ロールがその経路へアクセスできるかどうか。"""
    if is_self_path(path):
        return role in ROLE_CATEGORIES
    return required_category(path) in ROLE_CATEGORIES.get(role, frozenset())


def sign_user_header(api_key, username, timestamp):
    """中継→Studio のユーザ申告署名。鍵は Studio API キー（中継も保持する）。"""
    message = f'{username}.{int(timestamp)}'.encode('utf-8')
    return hmac.new(api_key.encode('utf-8'), message, hashlib.sha256).hexdigest()


def verify_user_header(api_key, username, timestamp, signature, now=None):
    """署名付きユーザ申告を検証する。期限切れ・形式不正は不一致。"""
    if not username or not _USERNAME.match(username):
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - ts) > USER_SIG_WINDOW:
        return False
    expected = sign_user_header(api_key, username, ts)
    return hmac.compare_digest(str(signature or ''), expected)


def sign_gateway_header(api_key, timestamp):
    """中継→Studio の中継マーカー署名。ユーザ申告とは別の文面で署名する。"""
    message = f'gateway-relay.{int(timestamp)}'.encode('utf-8')
    return hmac.new(api_key.encode('utf-8'), message, hashlib.sha256).hexdigest()


def verify_gateway_header(api_key, timestamp, signature, now=None):
    """署名付き中継マーカーを検証する。期限切れ・形式不正は不一致。"""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - ts) > USER_SIG_WINDOW:
        return False
    expected = sign_gateway_header(api_key, ts)
    return hmac.compare_digest(str(signature or ''), expected)


def is_admin_session(principal):
    """admin ロールのユーザセッションかどうか。

    直接ログイン（kind=user）と中継経由の署名付きユーザ申告
    （kind=gateway_user）の両方を含む。APIキー・中継キーセッションは
    role が admin 相当でもユーザログインではないため含めない。
    設定変更・正式反映・git 操作をプロキシ経由でも許可する根拠は
    この判定だけに寄せる。
    """
    return (isinstance(principal, dict)
            and principal.get('kind') in ('user', 'gateway_user')
            and principal.get('role') == 'admin')


# 第1段階（docs/設計/確定設計/マルチユーザー設計.md 第6.1節）+ 家族限定解禁（6.3節）:
# 共有資格の発行は閉じたまま、割当済み資源の実行経路だけを事故防止付きで開く。
# 共有保守資格（api_key / mcp_key / gateway_key）は従来経路を維持し、
# 主体を区別できない場合は fail closed（拒否）に倒す。
INDIVIDUAL_KINDS = frozenset({'user', 'gateway_user'})
SHARED_KINDS = frozenset({'api_key', 'mcp_key', 'gateway_key'})
# 本人がログインしてつないだ外のAI（§91）。/mcp だけで使い、作業の持ち主は
# その人になる。本人のログインではないので、INDIVIDUAL_KINDS には入れない。
CONNECTED_KIND = 'connected_ai'
# 渡すと共有資格そのものになる発行・配布経路（IDE接続キー）。
SHARED_CREDENTIAL_PATHS = frozenset({'/api/continue-config'})


_FAMILY_JOB = re.compile(
    r'^/api/v1/dev/jobs/[^/]+(?:/(?:events|diff|source|retry|reject))?$')


def _family_execution_path(method, path):
    """家族向けに解禁する実行経路の形かどうか（割当判定は別層）。"""
    if (method, path) in {
            ('GET', '/api/v1/dev/resources'),
            ('GET', '/api/v1/dev/health'),
            ('POST', '/api/v1/dev/read-source'),
            ('POST', '/api/v1/dev/jobs'),
            ('GET', '/api/v1/dev/jobs'),
            ('POST', '/api/v1/delegate'),
            ('POST', '/api/v1/verify')}:
        return True
    if method == 'GET' and re.fullmatch(
            r'/api/v1/dev/workspaces/[^/]+/files', path):
        return True
    # 委任の状態・取り消し・続き・採否（AD-02）。本人の記録だけが対象（§76）。
    if (method == 'GET' and re.fullmatch(
            r'/api/v1/dev/delegations(?:/[^/]+)?', path)) or (
            method == 'POST' and re.fullmatch(
                r'/api/v1/dev/delegations/[^/]+/(?:cancel|continue|outcome)',
                path)):
        return True
    # 裏で動く調査コマンドの状態と取り消し（AK-01）。本人の分だけが対象（§76）。
    if (method == 'GET' and re.fullmatch(
            r'/api/v1/dev/isolated-runs(?:/[^/]+)?', path)) or (
            method == 'POST' and re.fullmatch(
                r'/api/v1/dev/isolated-runs/[^/]+/cancel', path)):
        return True
    # 作業（AD-02・I-03）。見る・始める・止める・続ける。本人の分だけが対象。
    if method in ('GET', 'POST') and re.fullmatch(
            r'/api/v1/dev/works(?:/[^/]+(?:/(?:cancel|reopen|budget))?)?',
            path):
        return True
    # 承認窓口（§72）。見える範囲と決定権は approvals.py が本人で判定する。
    if (method == 'GET' and re.fullmatch(
            r'/api/v1/dev/approval-requests(?:/[^/]+)?', path)) or (
            method == 'POST' and re.fullmatch(
                r'/api/v1/dev/approval-requests/[^/]+/decision', path)):
        return True
    # まとめての許可（§93）。判定は承認窓口と同じ。
    if re.fullmatch(r'/api/v1/dev/approval-ranges(?:/[^/]+)?', path):
        return method in ('GET', 'POST', 'DELETE')
    if _FAMILY_JOB.fullmatch(path):
        # promote は正式反映であり実行解禁に含めない。
        return method in ('GET', 'POST', 'DELETE')
    return False


def stage1_denial(principal, method, path):
    """第1段階で拒否すべき要求なら状態コードを、通してよければ None を返す。

    個別ユーザ（直接ログイン・中継申告とも）は、所有者adminを除き
    開発系（dev / delegate / VRAM / IDE）、他PC操作系（remote）、
    MCP と未知経路（admin カテゴリ）へ到達できない。adminはdev/remote
    だけ中継経由でも可（2026-12-17ユーザ決定）。チャット系と
    管理面の設定系（ユーザ管理・remote設定・エージェント失効等）は
    従来のロール判定と各ハンドラのゲートに委ねる。ただし共有資格の
    発行（Continue設定・エージェント登録トークン）は、設置PCへ直接
    ログインした admin だけに開く。以前はキーでのログインだけが使えた
    （マルチユーザー設計 §123）。
    """
    kind = principal.get('kind') if isinstance(principal, dict) else None
    if kind in SHARED_KINDS:
        return None
    if kind not in INDIVIDUAL_KINDS:
        # 主体不明・未分類は安全側に倒す（公開ページとエージェント面は
        # ミドルウェアがこの判定より前に分離している）。
        return 'EXECUTION_NOT_AVAILABLE'
    if path in SHARED_CREDENTIAL_PATHS or (
            method == 'POST' and path == '/api/v1/remote/agents'):
        return None if kind == 'user' and principal.get('role') == 'admin' \
            else 'SHARED_CREDENTIAL_ISSUANCE_CLOSED'
    # 所有者adminのみ解禁（2026-12-17ユーザ決定）: dev/remote（git・
    # 正式反映含む）は中継経由でも可。共有資格発行（上）とユーザ管理
    # ローカル限定（各ハンドラ）は維持し、MCP・未知経路は閉じたまま。
    if is_admin_session(principal) and required_category(path) in (
            'dev', 'remote'):
        return None
    # 家族限定・事故防止前提の解禁（2026-12-16ユーザ決定、設計6.3節）。
    # 割当済み資源のジョブ実行経路だけを開く。割当・所有者・実行前確認の
    # 実判定は integration 側で行い、ここでは経路の形だけを許可する。
    # 正式反映・git・workflow・IDE・VRAM・remote・MCP・未知経路は閉じたまま。
    if _family_execution_path(method, path):
        return None
    if required_category(path) in ('dev', 'remote', 'admin'):
        return 'EXECUTION_NOT_AVAILABLE'
    return None


# 権限不足・未認証の表示用ラベルと案内。既存の error/code/role/required は
# 互換のため残し、detail/message/next_action を追加するだけにする
# （画面側は detail を表示するため、ミドルウェア応答にも detail を入れる）。
CATEGORY_LABELS = {'chat': 'チャット', 'dev': '開発', 'remote': '他PC操作',
                   'settings': '設定', 'admin': '管理'}
_UNAUTHORIZED_MESSAGES = {
    'LOGIN_REQUIRED': 'ログインが必要です。ログインしてから再度お試しください',
    'SESSION_EXPIRED_OR_INVALID':
        'セッションが期限切れか無効になっています。再度ログインしてください',
    'INVALID_CREDENTIALS':
        '資格情報が正しくありません。ログインし直してください',
}
_DENIAL_MESSAGES = {
    'EXECUTION_NOT_AVAILABLE':
        'このアカウントではこの機能は利用できません。必要な場合は管理者に相談してください',
    'SHARED_CREDENTIAL_ISSUANCE_CLOSED':
        'この操作は、設置PCで管理者がログインしたときだけ使えます',
}


def error_payload(error, code, message, next_action, **extra):
    """認証・認可エラーの共通応答。detail は画面表示用に message と同文。"""
    return {'error': error, 'detail': message, 'code': code,
            'message': message, 'next_action': next_action, **extra}


def unauthorized_payload(code):
    """401応答。ユーザ存在有無など理由の詳細は区別しない。"""
    return error_payload('Unauthorized', code,
                         _UNAUTHORIZED_MESSAGES.get(
                             code, _UNAUTHORIZED_MESSAGES['LOGIN_REQUIRED']),
                         'login')


def forbidden_payload(code=None, role=None, required=None):
    """403応答。不足している権限と次アクション（管理者へ相談）を明示する。"""
    if code:
        return error_payload(
            'Forbidden', code,
            _DENIAL_MESSAGES.get(code, _DENIAL_MESSAGES[
                'EXECUTION_NOT_AVAILABLE']), 'contact_admin')
    label = CATEGORY_LABELS.get(required, required or '管理')
    return error_payload(
        'Forbidden', 'INSUFFICIENT_ROLE',
        f'この操作には「{label}」権限が必要です'
        f'（現在のアカウント: {role or "不明"}）。'
        '必要な場合は管理者に権限の変更を相談してください',
        'contact_admin', role=role, required=required, required_label=label)


class UserStore(PrimaryAdminMixin, InvitationMixin, ConnectionMixin):
    """ユーザとセッションの保存（chats.sqlite3 内の auth_* テーブル）。

    db_factory は sqlite3 接続（row_factory=Row）を返す呼び出し可能オブジェクト。
    Studio 本体は S.db、中継と CLI は同じ DB ファイルへの接続を渡す。
    """

    def __init__(self, db_factory, clock=time.time):
        self.db_factory = db_factory
        self.clock = clock
        # ログインと利用者変更の記録（§83）。同じDB・同じtxへ書く。
        self.audit = AccessAudit(db_factory, clock)
        with closing(self.db_factory()) as c:
            self.audit.create_table(c)
            self._create_primary_table(c)
            self._create_invitation_table(c)
            self._create_connection_table(c)
            c.executescript(
                'CREATE TABLE IF NOT EXISTS auth_users('
                ' username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,'
                ' role TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0,'
                ' created REAL NOT NULL, updated REAL NOT NULL,'
                ' user_id TEXT);'
                'CREATE TABLE IF NOT EXISTS auth_sessions('
                ' token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,'
                ' created REAL NOT NULL, expires REAL NOT NULL);'
                'CREATE INDEX IF NOT EXISTS auth_sessions_username'
                ' ON auth_sessions(username);')
            c.commit()
            # 既存ユーザへの不変 user_id の付与（冪等な移行）。Studio 本体と
            # 中継プロセスが同じ DB を開くため、書き込みロックを取ってから
            # 不足分だけを埋める。既に付いた ID は二度と変えない。
            columns = [r['name'] for r in
                       c.execute('PRAGMA table_info(auth_users)')]
            if 'user_id' not in columns:
                try:
                    c.execute('ALTER TABLE auth_users ADD COLUMN user_id TEXT')
                    c.commit()
                except sqlite3.OperationalError:
                    c.rollback()  # 同時起動した別プロセスが先に追加した場合
            c.execute('BEGIN IMMEDIATE')
            try:
                rows = c.execute(
                    'SELECT username FROM auth_users'
                    " WHERE user_id IS NULL OR user_id=''").fetchall()
                for row in rows:
                    c.execute('UPDATE auth_users SET user_id=?'
                              ' WHERE username=?',
                              (uuid.uuid4().hex, row['username']))
                c.execute('CREATE UNIQUE INDEX IF NOT EXISTS'
                          ' auth_users_user_id ON auth_users(user_id)')
                self._settle_primary(c)
                c.commit()
            except BaseException:
                c.rollback()
                raise

    @staticmethod
    def _public(row):
        # user_id は所有者判定に使う不変 ID。同名再作成では変わる。
        return {'username': row['username'], 'user_id': row['user_id'],
                'role': row['role'], 'disabled': bool(row['disabled']),
                'created': row['created'], 'updated': row['updated']}

    @staticmethod
    def _check_username(username):
        if not isinstance(username, str) or not _USERNAME.match(username):
            raise UserAuthError(
                f'ユーザ名が不正です（英数字と ._- のみ、64文字まで）: {username!r}')
        return username

    @staticmethod
    def _check_role(role):
        if role not in ROLE_CATEGORIES:
            raise UserAuthError(f'ロールは {"/".join(ROLES)} のいずれかです: {role!r}')
        return role

    @staticmethod
    def _hash_password(password):
        return hash_password(password)

    def create_user(self, username, password, role='chat', by=None):
        self._check_username(username)
        self._check_role(role)
        password_hash = hash_password(password)
        with closing(self.db_factory()) as c:
            # 途中で例外になれば、確定せずに接続を閉じるので何も残らない。
            c.execute('BEGIN IMMEDIATE')
            self._create_user_in_tx(c, username, password_hash, role, by)
            c.commit()
        return self.get_user(username)

    def _create_user_in_tx(self, c, username, password_hash, role, by=None,
                           note=None):
        """呼出側のBEGIN IMMEDIATE内で登録と記録を行う。招待の受諾も使う。"""
        if c.execute('SELECT 1 FROM auth_users WHERE username=?',
                     (username,)).fetchone():
            raise UserAuthError(f'ユーザ {username} は既に存在します')
        now = self.clock()
        c.execute(
            'INSERT INTO auth_users(username,password_hash,role,disabled,'
            'created,updated,user_id) VALUES (?,?,?,0,?,?,?)',
            (username, password_hash, role, now, now, uuid.uuid4().hex))
        self._settle_primary(c)
        self.audit.write(c, 'user_created', target=username,
                         detail='、'.join(filter(None, (f'ロール: {role}',
                                                       note))), by=by)

    def get_user(self, username):
        with closing(self.db_factory()) as c:
            row = c.execute('SELECT * FROM auth_users WHERE username=?',
                            (username,)).fetchone()
        return self._public(row) if row else None

    def list_users(self):
        with closing(self.db_factory()) as c:
            rows = c.execute(
                'SELECT * FROM auth_users ORDER BY username').fetchall()
        return [self._public(row) for row in rows]

    def get_role(self, username):
        """有効ユーザのロール。存在しない・無効化済みは None（中継の判定用）。"""
        user = self.get_principal_user(username)
        return user['role'] if user else None

    def get_principal_user(self, username):
        """有効ユーザの公開情報（user_id 含む）。中継申告の主体解決用。"""
        user = self.get_user(username)
        return user if user and not user['disabled'] else None

    # 外のAIをつなげるのは、開発の権限がある人だけ（§91）。
    connection_roles = DEV_ROLES

    def credential_stamp(self, username):
        """今の資格の印。パスワードの変更や同名の再登録で変わる。"""
        with closing(self.db_factory()) as c:
            row = c.execute('SELECT user_id,password_hash FROM auth_users'
                            ' WHERE username=? AND disabled=0',
                            (username,)).fetchone()
        return hashlib.sha256('\0'.join(tuple(row)).encode()).hexdigest() \
            if row else None

    def verify_credentials(self, username, password):
        """資格照合。成功時は公開ユーザ情報、失敗時は None（理由は区別しない）。"""
        with closing(self.db_factory()) as c:
            # 登録規則に合わないユーザ名は存在し得ないのでDB照会自体を省く
            # (巨大文字列をクエリ・制限キーへ流さない)。ダミー照合は下で実施。
            row = c.execute('SELECT * FROM auth_users WHERE username=?',
                            (username,)).fetchone() \
                if isinstance(username, str) and _USERNAME.match(username) else None
        # ユーザ不在でもダミー照合で同じ計算量にし、存在有無を時間で漏らさない。
        ok = verify_password(password, row['password_hash'] if row else _DUMMY_HASH)
        if not ok or row is None or row['disabled']:
            return None
        return self._public(row)

    def _guard_last_admin(self, c, username, *, removing_admin,
                          action='削除・無効化・降格'):
        """最後の有効 admin を消す・無効化・降格する操作を止める（締め出し防止）。

        どの操作を止めたか・対象は誰か・次に何をすれば通るかを文言へ
        入れる（タスクAW）。従来は3操作共通の文言で、降格を試したのか
        無効化を試したのか、無効化中の admin がいる場合に有効化でも
        通ることが分からなかった。
        """
        if not removing_admin:
            return
        row = c.execute('SELECT role,disabled FROM auth_users WHERE username=?',
                        (username,)).fetchone()
        if row and row['role'] == 'admin' and not row['disabled']:
            count = c.execute(
                "SELECT COUNT(*) FROM auth_users WHERE role='admin' AND disabled=0"
            ).fetchone()[0]
            if count <= 1:
                raise UserAuthError(
                    f'最後の有効な admin「{username}」は{action}できません。'
                    '先に別の有効な admin を追加するか、無効化中の admin を'
                    f'有効化してから、もう一度{action}してください')

    def update_user(self, username, *, role=None, disabled=None,
                    password=None, by=None, password_by='other'):
        """ロール・無効化・パスワード変更。変更時は既存セッションを全失効する。

        password_by は、パスワードを変える人が本人（'self'）か、ほかの人
        （'other'）か。消せない管理者のパスワードは本人だけが変えられる。
        """
        if role is not None:
            self._check_role(role)
        if disabled is not None and not isinstance(disabled, bool):
            raise UserAuthError('disabled は true / false で指定してください')
        password_hash = hash_password(password) if password is not None else None
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                result = self._update_user_in_tx(c, username, role=role,
                                                 disabled=disabled, password_hash=password_hash,
                                                 by=by, password_by=password_by)
                c.commit()
                return result
            except BaseException:
                c.rollback()
                raise

    def _update_user_in_tx(self, c, username, *, role=None, disabled=None,
                           password_hash=None, by=None, password_by='other'):
        """呼出側のBEGIN IMMEDIATEを使用。例外時も確定・取消・closeしない。

        password_hashは公開ラッパーまたは信頼された呼出側が検証・生成する。
        書込ロック種別の保証は呼出側の責任。
        """
        if not c.in_transaction:
            raise UserAuthError('呼出側のトランザクションが必要です')
        if role is not None:
            self._check_role(role)
        if disabled is not None and not isinstance(disabled, bool):
            raise UserAuthError('disabled は true / false で指定してください')
        row = c.execute('SELECT * FROM auth_users WHERE username=?',
                        (username,)).fetchone()
        if row is None:
            raise UserAuthError(f'ユーザ {username} は存在しません')
        removing_admin = (role is not None and role != 'admin') or disabled is True
        # 降格と無効化を同時に行う場合は両方を名指しする（タスクAW）。
        actions = [label for label, on in
                   (('降格', role is not None and role != 'admin'),
                    ('無効化', disabled is True)) if on]
        self._guard_primary(c, row, action='・'.join(actions),
                            password_by=password_by
                            if password_hash is not None else None)
        self._guard_last_admin(c, username, removing_admin=removing_admin,
                               action='・'.join(actions) or '変更')
        c.execute(
            'UPDATE auth_users SET role=?, disabled=?, password_hash=?,'
            ' updated=? WHERE username=?',
            (role if role is not None else row['role'],
             int(disabled) if disabled is not None else row['disabled'],
             password_hash if password_hash is not None else row['password_hash'],
             self.clock(), username))
        self._settle_primary(c)
        # 権限変更と旧セッション失効を同じ接続で確定する。
        c.execute('DELETE FROM auth_sessions WHERE username=?', (username,))
        if password_hash is not None or disabled:
            self._drop_connections(c, row['user_id'])
        changes = [text for text, on in (
            (f"ロール: {row['role']} → {role}",
             role is not None and role != row['role']),
            ('無効化' if disabled else '有効化',
             disabled is not None and disabled != bool(row['disabled'])),
            ('パスワード変更', password_hash is not None)) if on]
        self.audit.write(c, 'user_updated', target=username,
                         detail='、'.join(changes) or '値の変更なし', by=by)
        return self._public(c.execute('SELECT * FROM auth_users WHERE username=?',
                                      (username,)).fetchone())

    def delete_user(self, username, by=None):
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                result = self._delete_user_in_tx(c, username, by)
                c.commit()
                return result
            except BaseException:
                c.rollback()
                raise

    def _delete_user_in_tx(self, c, username, by=None):
        """呼出側のBEGIN IMMEDIATE内で最終admin検査と削除を行う。"""
        if not c.in_transaction:
            raise UserAuthError('呼出側のトランザクションが必要です')
        row = c.execute('SELECT * FROM auth_users WHERE username=?',
                        (username,)).fetchone()
        if row is None:
            raise UserAuthError(f'ユーザ {username} は存在しません')
        self._guard_primary(c, row, action='削除')
        self._guard_last_admin(c, username, removing_admin=True, action='削除')
        c.execute('DELETE FROM auth_sessions WHERE username=?', (username,))
        self._drop_connections(c, row['user_id'])
        c.execute('DELETE FROM auth_users WHERE username=?', (username,))
        self.audit.write(c, 'user_deleted', target=username, by=by)
        return {'username': username, 'deleted': True}

    # --- セッション。トークン平文は Cookie にだけ置き、DB にはハッシュのみ。 ---
    @staticmethod
    def _token_hash(token):
        return hashlib.sha256(token.encode('utf-8')).hexdigest()

    def create_session(self, username, ttl_seconds, by=None, event='login'):
        """ログイン済みの印を発行する。event=None は、利用者の操作としての
        ログインではないとき（パスワード変更後の入れ直し）に使う。"""
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with closing(self.db_factory()) as c:
            # 有効性確認と発行を書込ロック内で直列化し、無効化・削除と
            # 並行しても無効ユーザのセッションが残らないようにする。
            c.execute('BEGIN IMMEDIATE')
            try:
                self._create_session_in_tx(c, username, token, ttl_seconds, now)
                if event:
                    self.audit.write(c, event, target=username,
                                     detail='利用者名とパスワード', by=by)
                c.commit()
            except BaseException:
                c.rollback()
                raise
        return token

    def _create_session_in_tx(self, c, username, token, ttl_seconds, now=None):
        """呼出側のBEGIN IMMEDIATE内で有効性確認とセッション発行を行う。

        ユーザが存在しない・無効化済みの場合は発行せず UserAuthError。
        例外時も確定・取消・closeしない（呼出側の責任）。
        """
        if not c.in_transaction:
            raise UserAuthError('呼出側のトランザクションが必要です')
        row = c.execute('SELECT disabled FROM auth_users WHERE username=?',
                        (username,)).fetchone() if isinstance(username, str) else None
        if row is None or row['disabled']:
            raise UserAuthError('有効なユーザではありません')
        now = self.clock() if now is None else now
        c.execute('DELETE FROM auth_sessions WHERE expires<=?', (now,))
        c.execute('INSERT INTO auth_sessions VALUES (?,?,?,?)',
                  (self._token_hash(token), username, now, now + ttl_seconds))

    def resolve_session(self, token):
        """セッショントークンから有効ユーザを引く。期限切れは掃除して None。"""
        if not token or not isinstance(token, str):
            return None
        now = self.clock()
        with closing(self.db_factory()) as c:
            row = c.execute(
                'SELECT u.*, s.expires AS session_expires'
                ' FROM auth_sessions s JOIN auth_users u'
                ' ON u.username=s.username WHERE s.token_hash=? AND s.expires>?',
                (self._token_hash(token), now)).fetchone()
            if row is None:
                c.execute('DELETE FROM auth_sessions WHERE expires<=?', (now,))
                c.commit()
                return None
        user = self._public(row)
        if user['disabled']:
            return None
        # 画面が期限切れ前に案内できるよう、セッション期限も返す。
        user['session_expires'] = row['session_expires']
        return user

    def revoke_session(self, token):
        """セッションを消し、持ち主の名前を返す（無ければ None）。"""
        if not token:
            return None
        with closing(self.db_factory()) as c:
            row = c.execute('SELECT username FROM auth_sessions'
                            ' WHERE token_hash=?',
                            (self._token_hash(token),)).fetchone()
            c.execute('DELETE FROM auth_sessions WHERE token_hash=?',
                      (self._token_hash(token),))
            c.commit()
        return row['username'] if row else None

    def revoke_other_sessions(self, username, keep_token):
        with closing(self.db_factory()) as c:
            c.execute('DELETE FROM auth_sessions WHERE username=? AND token_hash<>?',
                      (username, self._token_hash(keep_token or '')))
            c.commit()


def origin_ok(request):
    """Cookie 認証の CSRF 対策。Origin があれば自ホスト宛ての場合だけ通す。"""
    origin = request.headers.get('origin')
    if not origin:
        return True
    return urlsplit(origin).netloc == request.headers.get('host', '')


def install(S):
    """認証 API ルートを登録し、S.user_store を用意する。

    ミドルウェア（app.py）が認証・カテゴリ判定を済ませ、request.state.principal
    に主体を入れる。ここではログイン発行と、ユーザ管理の追加ゲート
    （許可ネットワーク直接アクセス）を担う。
    """
    store = getattr(S, 'user_store', None) or UserStore(S.db)
    S.user_store = store
    # 失敗は入口ごとに数える。全体の上限を共有すると、外やLANからの失敗で
    # 設置PCのログインまで止まり、消せない管理者が入れなくなる（§90）。
    S.login_limiter = LoginLimiter()
    limiters = {'relay': LoginLimiter(), 'lan': LoginLimiter(),
                'local': S.login_limiter}
    state = store.primary_state()
    if not state['ok']:
        print(time.strftime('%Y-%m-%d %H:%M:%S ') + 'WARNING: '
              + state['reason'], file=sys.stderr, flush=True)

    def session_ttl():
        hours = (S.CONFIG.get('auth') or {}).get('session_ttl_hours', 12)
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            hours = 12
        return int(min(max(hours, 1), 720) * 3600)

    def cookie_secure(request):
        configured = (S.CONFIG.get('auth') or {}).get('cookie_secure')
        if isinstance(configured, bool):
            return configured
        return request.url.scheme == 'https'

    def principal(request):
        return getattr(request.state, 'principal', None) or {}

    def write_failed(e):
        # 記録できない変更は、変更ごと取り消している（§6.3）。成功に見せない。
        print('auth write failed: ' + type(e).__name__, file=sys.stderr,
              flush=True)
        return HTTPException(503, WRITE_FAILED)

    @S.app.post('/api/auth/login')
    def login(p: dict, request: Request):
        if not origin_ok(request):
            raise HTTPException(403, 'Origin が一致しません')
        username = p.get('username')
        host = request.client.host if request.client else ''
        # 中継を通った要求は、送信元が自PCに見える。
        limiter = limiters[
            'relay' if GATEWAY_SIG_HEADER in request.headers else
            'local' if host in ('127.0.0.1', '::1') else 'lan']
        key = f'{username}|{host}'
        by = request_by(request, store.audit.known(username))
        if limiter.locked(key):
            wait = limiter.retry_after(key)
            # 停止中の試行は、10分に1件だけ残す。
            store.audit.refused('login', by['actor'],
                                '失敗が続いたため受付を停止中', by,
                                once_seconds=600)
            message = ('ログイン失敗が続いたため、しばらく受け付けを'
                       f'停止しています。約{wait}秒後に再度お試しください')
            return JSONResponse(
                {'detail': message, 'code': 'LOGIN_RATE_LIMITED',
                 'message': message, 'next_action': 'wait_and_retry',
                 'retry_after_seconds': wait},
                status_code=429, headers={'Retry-After': str(wait)})
        user = store.verify_credentials(username, p.get('password'))
        if user is None:
            limiter.record(key)
            store.audit.refused('login', by['actor'],
                                '利用者名かパスワードの違い、または無効化中', by)
            # ユーザ不在・パスワード違い・無効化を区別しない。
            return JSONResponse(
                {'detail': 'ユーザ名かパスワードが違います',
                 'code': 'INVALID_CREDENTIALS',
                 'message': 'ユーザ名かパスワードが違います',
                 'next_action': 'check_credentials'}, status_code=401)
        ttl = session_ttl()
        try:
            token = store.create_session(user['username'], ttl, by)
        except sqlite3.Error as e:
            raise write_failed(e) from None
        except UserAuthError:
            # 照合後に無効化・削除された場合も理由を区別しない。
            limiter.record(key)
            store.audit.refused('login', by['actor'],
                                '照合の直後に無効化または削除', by)
            return JSONResponse(
                {'detail': 'ユーザ名かパスワードが違います',
                 'code': 'INVALID_CREDENTIALS',
                 'message': 'ユーザ名かパスワードが違います',
                 'next_action': 'check_credentials'}, status_code=401)
        response = JSONResponse({**user, 'categories': sorted(
            ROLE_CATEGORIES[user['role']]),
            'session_expires_at': int(time.time()) + ttl,
            'session_ttl_seconds': ttl})
        response.set_cookie(SESSION_COOKIE, token, max_age=ttl, path='/',
                            httponly=True, samesite='strict',
                            secure=cookie_secure(request))
        return response

    @S.app.post('/api/auth/logout')
    def logout(request: Request):
        if not origin_ok(request):
            raise HTTPException(403, 'Origin が一致しません')
        name = store.revoke_session(request.cookies.get(SESSION_COOKIE, ''))
        if name:
            # 記録できなくても、ログアウトは止めない。
            store.audit.note('logout', target=name,
                             by=request_by(request, name))
        response = JSONResponse({'ok': True})
        response.delete_cookie(SESSION_COOKIE, path='/', httponly=True,
                               samesite='strict', secure=cookie_secure(request))
        return response

    @S.app.get('/api/auth/me')
    def me(request: Request):
        who = principal(request)
        role = who.get('role') or 'admin'
        expires = who.get('session_expires')
        return {'username': who.get('username'),
                'user_id': who.get('user_id'), 'role': role,
                'kind': who.get('kind'),
                'categories': sorted(ROLE_CATEGORIES.get(role, ())),
                # 崩れていることは、直せる管理者にだけ知らせる。
                'primary_problem': store.primary_state()['reason']
                if role == 'admin' else None,
                # 直接ログイン時のみ期限が分かる（中継・APIキーは null）。
                'session_expires_at': expires,
                'session_expires_in_seconds': (
                    max(0, int(expires - time.time()))
                    if isinstance(expires, (int, float)) else None)}

    @S.app.post('/api/auth/password')
    def change_password(p: dict, request: Request):
        who = principal(request)
        if who.get('kind') != 'user' or not who.get('username'):
            raise HTTPException(400, 'ユーザログイン中のみパスワード変更できます')
        if store.verify_credentials(who['username'],
                                     p.get('current_password')) is None:
            store.audit.refused('user_updated', who['username'],
                                '現在のパスワードの違い', request_by(request))
            raise HTTPException(401, '現在のパスワードが違います')
        try:
            # update_user は全セッションを失効させるため、現在のセッションだけ
            # 新規発行し直してログイン状態を維持する（他端末は失効）。
            store.update_user(who['username'], password=p.get('new_password'),
                              by=request_by(request), password_by='self')
        except UserAuthError as e:
            raise HTTPException(400, str(e)) from None
        except sqlite3.Error as e:
            raise write_failed(e) from None
        ttl = session_ttl()
        try:
            token = store.create_session(who['username'], ttl, event=None)
        except UserAuthError:
            raise HTTPException(401, 'ユーザが有効ではありません') from None
        response = JSONResponse({'ok': True,
                                 'session_expires_at': int(time.time()) + ttl,
                                 'session_ttl_seconds': ttl})
        response.set_cookie(SESSION_COOKIE, token, max_age=ttl, path='/',
                            httponly=True, samesite='strict',
                            secure=cookie_secure(request))
        return response

    from .users_api import install as install_users
    install_users(S, store, principal, write_failed)


def _cli(argv=None):
    """ローカル管理 CLI（実体は user_auth_cli。import互換のため残す）。"""
    from .user_auth_cli import _cli as _run_cli
    return _run_cli(argv)



if __name__ == '__main__':
    raise SystemExit(_cli())
