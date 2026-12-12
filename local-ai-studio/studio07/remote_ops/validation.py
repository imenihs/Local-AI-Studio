"""パスと識別子の検証。

役割: 作業ルート外脱出（../・絶対パス・シンボリックリンク）と
秘密ファイルへの読み書きを、転送方式によらず一律に拒否する。
安全判定はここに集約し、アダプタ側で独自に緩めないこと。
"""
import re
from pathlib import Path, PurePosixPath

from .protocol import MAX_PATH_CHARS, ErrorKind, RemoteOpError

# --- パス検証 --------------------------------------------------------------
# 作業ルート外脱出（../・絶対パス・シンボリックリンク）と秘密ファイルを拒否。
# Aligned with git_tools.DENY_* and test_runner snapshot rules, plus the
# SSH-specific entries from design 4.6 (.ssh, credentials, key files).
DENY_PARTS = {'.git', '.ssh', 'runtime', 'backup', 'ollama', '.venv', 'venv',
              'secrets', 'credentials', '.localai-work', '__pycache__',
              'node_modules'}
DENY_NAMES = {'api-key.txt', 'config.json', 'config.local.json',
              'chats.sqlite3', '.netrc', '.npmrc', '.pypirc'}
DENY_SUFFIXES = ('.pem', '.key', '.pfx', '.p12', '.sqlite3', '.sqlite3-wal',
                 '.sqlite3-shm', '.sqlite3-journal', '.keystore')
_SECRET_NAME = re.compile(r'(secret|credential|password|api[-_]?key)', re.I)
_KEY_FILE = re.compile(r'^id_(rsa|ed25519|ecdsa|dsa)(\..*)?$', re.I)


def is_secret_path(path):
    """True when a relative path names a secret/runtime/generated file."""
    p = PurePosixPath(str(path).replace('\\', '/'))
    name = p.name.lower()
    if any(part.lower() in DENY_PARTS for part in p.parts):
        return True
    if name in DENY_NAMES or name.endswith(DENY_SUFFIXES):
        return True
    if name.startswith('.env'):
        return True
    if _KEY_FILE.match(name) or _SECRET_NAME.search(name):
        return True
    return False


def validate_relative_path(path):
    """Validate and normalize a target-relative POSIX path.

    Refuses absolute paths, ``..``/``.``/empty components, backslashes,
    drive letters, control characters, option-like leading dashes and
    secret files. Returns the normalized path string.
    """
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise RemoteOpError('Each path must be a non-empty string')
    if '\\' in path or '//' in path or path.startswith('./') \
            or '/./' in path or path.endswith('/.') or '\x00' in path \
            or any(ord(c) < 0x20 for c in path):
        raise RemoteOpError('Paths must be plain POSIX relative paths: ' + path)
    p = PurePosixPath(path)
    if (p.is_absolute() or ':' in path.split('/')[0] or path.startswith('-')
            or any(part in ('', '.', '..') for part in p.parts)):
        raise RemoteOpError(
            'Paths must be relative, without ".." or options: ' + path)
    if is_secret_path(path):
        raise RemoteOpError('Refusing secret, runtime or generated file: ' + path,
                            ErrorKind.REFUSED)
    return str(p)


def resolve_within_root(root, relative, must_exist=False):
    """Resolve ``relative`` under a local ``root``, refusing symlink escapes.

    Used by local adapters and tests; the remote agent performs the same
    check on the target. Every existing component must not be a symlink,
    and the resolved path must stay inside the resolved root.
    """
    rel = validate_relative_path(relative)
    root = Path(root).resolve()
    current = root
    for part in PurePosixPath(rel).parts:
        current = current / part
        if current.is_symlink():
            raise RemoteOpError('Refusing symbolic link in path: ' + relative,
                                ErrorKind.REFUSED)
    resolved = (root / rel).resolve()
    if not resolved.is_relative_to(root):
        raise RemoteOpError('Path escapes the working root: ' + relative,
                            ErrorKind.REFUSED)
    if must_exist and not resolved.exists():
        raise RemoteOpError('Path does not exist: ' + relative)
    return resolved


_JOB_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_PROFILE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_SHA = re.compile(r'^[0-9a-f]{40}$|^[0-9a-f]{64}$')


def validate_job_id(job_id):
    if not isinstance(job_id, str) or not _JOB_ID.match(job_id):
        raise RemoteOpError('job_id must be 1-64 chars of [A-Za-z0-9_-]')
    return job_id


def validate_profile_name(name):
    if not isinstance(name, str) or not _PROFILE_NAME.match(name):
        raise RemoteOpError('test profile name must be 1-64 chars of [A-Za-z0-9_-]')
    return name


def validate_sha(sha, field_name='base_sha'):
    if not isinstance(sha, str) or not _SHA.match(sha):
        raise RemoteOpError(field_name + ' must be a full hex commit SHA')
    return sha
