"""クライアントエージェント共通基盤（定数・例外・設定検証）。

対象PC側専用。標準ライブラリのみ。client_agent.py（polling・CLI）と
fixed_operations.py（固定操作）が共有する。配布時は zipapp へ同梱する。
"""
import hashlib, json, os, re, sys, tempfile, time
from pathlib import Path, PurePosixPath
__all__ = [
    'AGENT_VERSION', 'PROTOCOL_VERSION', 'OPERATIONS', 'DEFAULT_EXTS',
    'SPECIAL_NAMES', 'DENY_NAMES', 'SECRET_RE', 'SHELL_NAMES',
    'WORKTREE_ID_RE', 'SHA_RE', 'SHA256_RE', 'MAX_FILE_BYTES',
    'MAX_FILES_PER_OP', 'MAX_LIST_FILES', 'MAX_DIFF_CHARS', 'MAX_LOG_CHARS',
    'MAX_LOG_BYTES', 'MAX_ROLLBACK_BYTES', 'MAX_READ_TOTAL_BYTES',
    'OpError', 'AuthError', 'StateCorruptError', 'is_secret_name',
    'load_config', 'validate_agent_config', 'validate_server_url',
    'mask_secrets',
]
# §1 定数・許可/拒否ポリシー（操作集合・拡張子・秘密名・上限。分割時の policy 相当）
AGENT_VERSION, PROTOCOL_VERSION = '0.1.0', 1
OPERATIONS = ('probe', 'repo_state', 'read_instructions', 'list_files', 'read_files',
              'read_file_page', 'search_text', 'create_worktree',
              'apply_files', 'run_checks', 'collect_diff', 'remove_worktree', 'cancel_checks')
# 既存 jobs.py の EXTS を土台に .php 等を追加。DENYも同じ考え方（秘密・生成物除外）。
DEFAULT_EXTS = {'.py', '.js', '.jsx', '.ts', '.tsx', '.vue', '.html', '.css', '.scss', '.md',
                '.json', '.txt', '.bat', '.ps1', '.sh', '.php', '.rb', '.go', '.rs', '.java',
                '.c', '.h', '.cpp', '.hpp', '.cs', '.sql', '.xml', '.yml', '.yaml', '.toml', '.ini', '.cfg'}
SPECIAL_NAMES = {'Makefile', 'Dockerfile', 'CLAUDE.md', 'AGENTS.md', 'Agents.md'}
DENY_NAMES = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.localai-work', 'api-key.txt',
              'config.json', 'config.local.json', 'start.local.bat', 'chats.sqlite3', 'ollama',
              'data', 'secrets', 'credentials', '.env', 'uploads', 'attachments'}
# ファイル名から秘密らしいものを弾く。誤検出より漏洩防止を優先する。
SECRET_RE = re.compile(r'(^|[._-])(secret|secrets|credential|credentials|password|passwd|'
                       r'api[-_]?key|access[-_]?token|private[-_]?key)([._-]|$)|'
                       r'^\.env($|\.)|\.(pem|key|p12|pfx|keystore)$|'
                       r'^id_(rsa|dsa|ecdsa|ed25519)($|\.)', re.IGNORECASE)
SHELL_NAMES = {'sh', 'bash', 'zsh', 'fish', 'cmd', 'cmd.exe', 'powershell',
               'powershell.exe', 'pwsh', 'pwsh.exe'}
WORKTREE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
SHA_RE = re.compile(r'^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$')  # フルSHAのみ
SHA256_RE = re.compile(r'^[0-9a-fA-F]{64}$')
MAX_FILE_BYTES, MAX_FILES_PER_OP, MAX_LIST_FILES = 200 * 1024, 32, 500
MAX_DIFF_CHARS, MAX_LOG_CHARS = 200 * 1024, 32 * 1024
MAX_LOG_BYTES = MAX_LOG_CHARS * 2  # run_checks出力の保持上限（末尾のみ）
MAX_ROLLBACK_BYTES = 16 * 1024 * 1024  # apply_files復元用保持の合計上限
# read_files の合計予算（JSON化したエントリのバイト数）。サーバ側の
# 結果上限 2MiB（agent_server MAX_RESULT_BYTES）を超えると結果全体が
# 拒否されジョブが終端化しないため、包み紙の分を残して手前で止める。
# 1ファイル200KBでも11件で上限を超えるのが従来の不具合。
MAX_READ_TOTAL_BYTES = 1_800_000
# 検索抜粋・ログへ秘密らしき文字列を残さないマスク（サーバ側
# remote_ops.masking と同じパターン。対象PC側は標準ライブラリのみのため
# ここに同等品を持つ）。
_SECRET_PATTERNS = [
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----',
                re.S), '<redacted-private-key>'),
    (re.compile(r'(?i)\b(authorization\s*[:=]\s*)(?:bearer|basic|token)\s+\S+'),
     r'\1<redacted>'),
    (re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}'), 'Bearer <redacted>'),
    (re.compile(r'(?i)\b(api[-_]?key|access[-_]?token|auth[-_]?token|token|secret|'
                r'password|passwd|credential|private[-_]?key)\b(\s*[:=]\s*)'
                r'("[^"]*"|' + "'[^']*'" + r'|\S+)'),
     r'\1\2<redacted>'),
    (re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b'), '<redacted>'),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), '<redacted>'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), '<redacted>'),
    (re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'), '<redacted>'),
]


def mask_secrets(text):
    """秘密らしき文字列を伏せる。SHA等の束縛識別子は残す。"""
    if not text:
        return text or ''
    out = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


# §2 例外・共通基盤（認証判定・破損退避・原子書込・結果dict。§4〜§6 が共有）
class OpError(Exception):
    """kind付きの操作エラー。結果dictの error へ写像する。"""
    def __init__(self, kind, message):
        super().__init__(message); self.kind = kind

class AuthError(RuntimeError):
    """認証失敗（401/403）。トークン失効としてpollingを止める合図。"""

class StateCorruptError(RuntimeError):
    """状態ファイル破損。実行済みか不明なため黙って進まない合図。"""

def _is_auth_error(exc):
    if isinstance(exc, AuthError):
        return True
    if any(getattr(exc, a, None) in (401, 403) for a in ('code', 'status', 'status_code')):
        return True
    return getattr(getattr(exc, 'response', None), 'status_code', None) in (401, 403)

def _log_auth_stop(exc):
    print('認証失敗のためpollingを停止します（トークン失効の可能性）: %s。'
          '再登録またはトークン更新後に再起動してください。' % exc,
          file=sys.stderr, flush=True)

def _corrupt_message(label, detail):
    return ('%s: %s。実行済み操作が不明なため起動を止めます。内容を確認し、復旧するか、'
            '再実行リスクを承知のうえで退避ファイルを移動/削除してから再起動してください。'
            % (label, detail))

def _quarantine_corrupt(path, label):
    """破損ファイルを .corrupt-日時 へ退避し、明示エラーで止める（常時例外）。"""
    stamp = time.strftime('%Y%m%d-%H%M%S') + '-%06d' % (time.time_ns() % 1000000)
    dest = path.with_name(path.name + '.corrupt-' + stamp)
    try:
        os.replace(path, dest)
    except OSError as exc:
        raise StateCorruptError(_corrupt_message(
            label, '破損していますが退避できませんでした (%s): %s' % (path, exc))) from exc
    raise StateCorruptError(_corrupt_message(label, '破損していたため %s へ退避しました' % dest))

def _check_corrupt_marker(path, label):
    """過去に退避した破損ファイルが残っていれば、確認済みになるまで止める。"""
    try:
        markers = sorted(path.parent.glob(path.name + '.corrupt-*')) if path.parent.is_dir() else []
    except OSError as exc:
        raise StateCorruptError(_corrupt_message(
            label, '破損確認に失敗しました (%s): %s' % (path, exc))) from exc
    if markers:
        raise StateCorruptError(_corrupt_message(
            label, '破損退避ファイルが残っています: %s' % markers[0]))

def _atomic_write(path, data, mode=None):
    """同じフォルダの一時ファイル経由で置換し、途中状態を見せない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix='.tmp-')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

def _clean_env():
    """固定コマンド用の最小環境。対話認証で固まらないようにする。"""
    env = {k: os.environ[k] for k in ('PATH', 'SystemRoot', 'TEMP', 'TMP', 'HOME',
                                      'USERPROFILE') if k in os.environ}
    env['GIT_TERMINAL_PROMPT'] = '0'
    return env

def _sha256_bytes(data): return hashlib.sha256(data).hexdigest()
def _ok(operation, data):
    return {'operation': operation, 'ok': True, 'data': data, 'error': None}

def _err(operation, kind, message):
    return {'operation': operation, 'ok': False, 'data': {},
            'error': {'kind': kind, 'message': str(message)[:2000]}}
def is_secret_name(name): return name.lower() in DENY_NAMES or bool(SECRET_RE.search(name))
# §3 設定読込・接続先検証（相対パスは設定ファイル基準、https必須）
def load_config(path):
    """設定ファイルを読む。相対パスは設定ファイルの場所基準で解決する。"""
    path = Path(path).expanduser()
    config = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(config, dict):
        raise ValueError('config must be a JSON object')
    base = path.resolve().parent
    config['_config_dir'] = str(base)
    config.setdefault('state_dir', str(base / 'state'))
    config.setdefault('worktree_root', str(base / 'worktrees'))
    return config

def validate_agent_config(config):
    """常駐起動前の設定検証。不正は明示エラー（秘密値は含めない）。"""
    if not isinstance(config, dict):
        raise ValueError('config must be a JSON object')
    validate_server_url(config.get('server_url'))
    agent_id = config.get('agent_id')
    if not isinstance(agent_id, str) or not re.match(
            r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$', agent_id):
        raise ValueError('agent_id is missing or invalid')
    token = config.get('token')
    if not isinstance(token, str) or len(token) < 16 \
            or any(c.isspace() for c in token):
        raise ValueError('token is missing or invalid')
    workspaces = config.get('workspaces') or {}
    allowed = config.get('allowed_roots') or []
    if not isinstance(workspaces, dict) or not isinstance(allowed, list):
        raise ValueError('workspaces must be an object / allowed_roots a list')
    roots = list(workspaces.values()) + list(allowed)
    if not roots:
        raise ValueError('workspaces or allowed_roots is required')
    for root in roots:
        if not isinstance(root, str) or not root \
                or not (os.path.isabs(root)
                        or re.match(r'^[A-Za-z]:[\\/]', root)
                        or root.startswith('\\\\')):
            raise ValueError('workspace root must be an absolute path: %r'
                             % (root,))
        if '..' in re.split(r'[\\/]', root):
            raise ValueError('workspace root must not contain ..: %r' % (root,))
    profiles = config.get('test_profiles') or {}
    if not isinstance(profiles, dict):
        raise ValueError('test_profiles must be an object')
    for name, profile in profiles.items():
        argv = profile.get('argv') if isinstance(profile, dict) else profile
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) and a for a in argv)):
            raise ValueError('test profile %r has no fixed argv' % (name,))
        if Path(argv[0]).name.lower() in SHELL_NAMES:
            raise ValueError('shell test profiles are not permitted: %r'
                             % (name,))
    return config


def validate_server_url(url):
    """https必須。httpはloopback（ローカル検証用）だけ許可する。"""
    if not url:
        raise ValueError('server_url is required')
    if url.startswith('https://') or re.match(
            r'^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)', url):
        return url.rstrip('/')
    raise ValueError('server_url must be https (http only for loopback)')
