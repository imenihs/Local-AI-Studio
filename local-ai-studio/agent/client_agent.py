#!/usr/bin/env python3
"""C方式クライアントエージェント（対象PC側、単一ファイル・標準ライブラリのみ）。

設計書 docs/REMOTE_DEVELOPMENT_DESIGN.md §5 に対応する。

- 専用フォルダへ配置して使う。OS環境・PATH・システムPythonは変更しない
  （インストールも環境変数の書き換えも行わない）。
- 対象PCから Local AI Studio へ外向きHTTPS polling のみ。受信ポートは開けない。
- 実行できるのは固定操作集合 OPERATIONS のみ。任意シェルは実行しない。
  run_checks は設定ファイル内の固定argv列（テストプロファイル）だけを実行する。
- 作業ルート許可リストの外、秘密ファイル、シンボリックリンク経由の脱出は拒否。
- 変更は独立git worktree内のみ。既存作業ツリーには書き込まない。
- 実行済み操作IDと結果を state/ に記録し、再配送・再起動時に再実行しない。
  実行中に落ちた操作は「不明」として報告し、勝手に再実行しない。
- 更新: バージョン確認のみ実装する。署名なし自動更新はしない。
  更新は手動配置または明示承認による差し替えのみ。

設定ファイル（JSON）の項目:
    server_url            接続先（https必須。httpはloopbackのみ許可）
    agent_id / token      登録時に発行された資格情報
    workspaces            {名前: プロジェクトルートの絶対パス} 許可リスト
    allowed_roots         [絶対パス, ...]（workspaces の代替・追加）
    worktree_root         worktree配置先（既定: 設定ファイル隣の worktrees/）
    state_dir             状態記録先（既定: 設定ファイル隣の state/）
    test_profiles         {名前: {"argv": [...], "timeout_seconds": 秒}}
    allowed_extensions    許可拡張子（既定は DEFAULT_EXTS）
    instruction_files     指示書ファイル名（既定 CLAUDE.md/AGENTS.md/Agents.md）
    poll_interval_seconds / heartbeat_interval_seconds / operation_timeout_seconds
    update_check_url      バージョン確認先（任意。確認のみで自動更新しない）

結果dictの形はサーバー側 agent_server.py と共通:
    {"operation": str, "ok": bool, "data": dict,
     "error": {"kind": str, "message": str} | None}
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

AGENT_VERSION = '0.1.0'
PROTOCOL_VERSION = 1

OPERATIONS = (
    'probe', 'repo_state', 'read_instructions', 'list_files', 'read_files',
    'create_worktree', 'apply_files', 'run_checks', 'collect_diff',
    'remove_worktree', 'cancel_checks',
)

# 既存 jobs.py の EXTS を土台に、外部プロジェクト向けに .php 等を追加した集合。
DEFAULT_EXTS = {
    '.py', '.js', '.jsx', '.ts', '.tsx', '.vue', '.html', '.css', '.scss',
    '.md', '.json', '.txt', '.bat', '.ps1', '.sh', '.php', '.rb', '.go',
    '.rs', '.java', '.c', '.h', '.cpp', '.hpp', '.cs', '.sql', '.xml',
    '.yml', '.yaml', '.toml', '.ini', '.cfg',
}
SPECIAL_NAMES = {'Makefile', 'Dockerfile', 'CLAUDE.md', 'AGENTS.md', 'Agents.md'}
# 既存 jobs.py の DENY と同じ考え方。設定・秘密・生成物は対象外にする。
DENY_NAMES = {
    '.git', '.venv', 'venv', 'node_modules', '__pycache__', '.localai-work',
    'api-key.txt', 'config.json', 'config.local.json', 'start.local.bat',
    'chats.sqlite3', 'ollama', 'data', 'secrets', 'credentials', '.env',
    'uploads', 'attachments',
}
# ファイル名から秘密らしいものを弾く。誤検出より漏洩防止を優先する。
SECRET_RE = re.compile(
    r'(^|[._-])(secret|secrets|credential|credentials|password|passwd|'
    r'api[-_]?key|access[-_]?token|private[-_]?key)([._-]|$)|'
    r'^\.env($|\.)|\.(pem|key|p12|pfx|keystore)$|^id_(rsa|dsa|ecdsa|ed25519)($|\.)',
    re.IGNORECASE)
SHELL_NAMES = {'sh', 'bash', 'zsh', 'fish', 'cmd', 'cmd.exe', 'powershell',
               'powershell.exe', 'pwsh', 'pwsh.exe'}
WORKTREE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
SHA_RE = re.compile(r'^[0-9a-fA-F]{7,64}$')

MAX_FILE_BYTES = 200 * 1024
MAX_FILES_PER_OP = 32
MAX_LIST_FILES = 500
MAX_DIFF_CHARS = 200 * 1024
MAX_LOG_CHARS = 32 * 1024


class OpError(Exception):
    """kind付きの操作エラー。結果dictの error へ写像する。"""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _ok(operation, data):
    return {'operation': operation, 'ok': True, 'data': data, 'error': None}


def _err(operation, kind, message):
    return {'operation': operation, 'ok': False, 'data': {},
            'error': {'kind': kind, 'message': str(message)[:2000]}}


def is_secret_name(name):
    return name.lower() in DENY_NAMES or bool(SECRET_RE.search(name))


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


def validate_server_url(url):
    """https必須。httpはloopback（ローカル検証用）だけ許可する。"""
    if not url:
        raise ValueError('server_url is required')
    if url.startswith('https://'):
        return url.rstrip('/')
    if re.match(r'^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)', url):
        return url.rstrip('/')
    raise ValueError('server_url must be https (http only for loopback)')


class FixedOperations:
    """固定操作の実行部。ここ以外でコマンド実行・ファイル書込をしない。"""

    def __init__(self, config):
        self.config = config
        # 許可ルート: 名前付き workspaces と素の allowed_roots の両方を受ける。
        self.workspaces = {}
        for name, root in (config.get('workspaces') or {}).items():
            self.workspaces[str(name)] = Path(root).expanduser()
        for root in config.get('allowed_roots') or []:
            self.workspaces[str(Path(root).expanduser())] = Path(root).expanduser()
        self.worktree_root = Path(config['worktree_root']).expanduser()
        self.state_dir = Path(config['state_dir']).expanduser()
        exts = config.get('allowed_extensions')
        self.exts = {str(e).lower() for e in exts} if exts else set(DEFAULT_EXTS)
        self.instruction_files = list(
            config.get('instruction_files') or ['CLAUDE.md', 'AGENTS.md', 'Agents.md'])
        self.test_profiles = config.get('test_profiles') or {}
        self.operation_timeout = float(config.get('operation_timeout_seconds') or 600)
        # cancel_checks から実行中プロセスを止めるための登録表。
        self._running = {}
        self._running_lock = threading.Lock()

    # -- パス検証 -----------------------------------------------------------
    def _workspace_root(self, args):
        """args.workspace（名前）または args.root（許可リスト内の絶対パス）を解決する。"""
        name = args.get('workspace')
        if name is not None:
            root = self.workspaces.get(str(name))
            if root is None:
                raise OpError('rejected', 'workspace not allowed: ' + str(name))
            return str(name), root
        raw = args.get('root')
        if raw:
            # 文字列一致ではなく解決後のパスで許可リストと照合する。
            target = Path(str(raw)).expanduser().resolve()
            for key, root in self.workspaces.items():
                if root.resolve() == target:
                    return key, root
            raise OpError('rejected', 'root is not in the allowed list')
        if len(self.workspaces) == 1:
            name, root = next(iter(self.workspaces.items()))
            return name, root
        raise OpError('rejected', 'workspace is required')

    def _safe_rel(self, name):
        """相対POSIXパスを検証する。絶対パス・..・隠し・秘密名を拒否。"""
        if not isinstance(name, str) or not name or '\\' in name:
            raise OpError('rejected', 'invalid path: ' + repr(name))
        pure = PurePosixPath(name)
        if pure.is_absolute() or not pure.parts:
            raise OpError('rejected', 'path must be relative: ' + name)
        for part in pure.parts:
            if part in ('..', '.') or part.startswith('.') or is_secret_name(part):
                raise OpError('rejected', 'path not permitted: ' + name)
        if pure.suffix.lower() not in self.exts and pure.name not in SPECIAL_NAMES:
            raise OpError('rejected', 'file type not permitted: ' + name)
        return pure

    def _resolve_inside(self, root, pure):
        """root配下に閉じ込める。シンボリックリンク経由の脱出も拒否する。"""
        root_resolved = root.resolve()
        target = root.joinpath(*pure.parts)
        # 存在する要素がリンクなら、解決先が内側でも拒否（差し替え競合対策）。
        cursor = root
        for part in pure.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise OpError('rejected', 'symlink not permitted: ' + str(pure))
            if not cursor.exists():
                break
        resolved = target.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise OpError('rejected', 'path escapes workspace: ' + str(pure))
        return target

    # -- git等の固定コマンド --------------------------------------------------
    def _run_fixed(self, argv, cwd, timeout):
        """固定argvのみを shell=False で実行する。環境は最小限に絞る。"""
        env = {k: os.environ[k] for k in
               ('PATH', 'SystemRoot', 'TEMP', 'TMP', 'HOME', 'USERPROFILE')
               if k in os.environ}
        env['GIT_TERMINAL_PROMPT'] = '0'  # 対話認証で固まらないようにする
        try:
            proc = subprocess.run(argv, cwd=str(cwd), env=env, shell=False,
                                  capture_output=True, text=True,
                                  errors='replace', timeout=timeout)
        except subprocess.TimeoutExpired:
            raise OpError('timeout', 'command timed out: ' + argv[0])
        except OSError as exc:
            raise OpError('unavailable', 'cannot run %s: %s' % (argv[0], exc))
        return proc

    def _git(self, root, *git_args, timeout=60):
        proc = self._run_fixed(['git', '-C', str(root)] + list(git_args),
                               cwd=root, timeout=timeout)
        if proc.returncode != 0:
            raise OpError('execution_failed',
                          'git %s failed: %s' % (git_args[0],
                                                  (proc.stderr or proc.stdout).strip()[:500]))
        return proc.stdout

    def _tool_version(self, name):
        exe = shutil.which(name)
        if not exe:
            return None
        try:
            proc = self._run_fixed([exe, '--version'], cwd=Path.cwd(), timeout=5)
            line = (proc.stdout or proc.stderr).strip().splitlines()
            return line[0][:200] if line else ''
        except OpError:
            return ''

    # -- worktree登録表 --------------------------------------------------------
    def _registry_path(self):
        return self.state_dir / 'worktrees.json'

    def _load_registry(self):
        try:
            return json.loads(self._registry_path().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def _save_registry(self, registry):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._registry_path().with_suffix('.tmp')
        tmp.write_text(json.dumps(registry, ensure_ascii=False, indent=1),
                       encoding='utf-8')
        os.replace(tmp, self._registry_path())

    def _worktree(self, args):
        """登録済みworktreeだけを対象にする。パス直接指定は受け付けない。"""
        worktree_id = str(args.get('worktree_id') or '')
        entry = self._load_registry().get(worktree_id)
        if entry is None:
            raise OpError('not_found', 'unknown worktree_id: ' + worktree_id)
        path = Path(entry['path'])
        # 登録表が改竄されても worktree_root の外は触らない。
        root = self.worktree_root.resolve()
        if root not in path.resolve().parents:
            raise OpError('rejected', 'worktree path outside worktree_root')
        if not path.is_dir():
            raise OpError('not_found', 'worktree missing: ' + worktree_id)
        workspace = entry.get('workspace')
        ws_root = self.workspaces.get(workspace)
        return worktree_id, path, workspace, ws_root

    # -- 各操作 ----------------------------------------------------------------
    def probe(self, args):
        workspaces = {}
        for name, root in self.workspaces.items():
            workspaces[name] = {'exists': root.is_dir(),
                                'is_git': (root / '.git').exists()}
        return {'agent_version': AGENT_VERSION,
                'protocol_version': PROTOCOL_VERSION,
                'os': platform.system(), 'os_release': platform.release(),
                'python': platform.python_version(),
                'git': self._tool_version('git'),
                'php': self._tool_version('php'),
                'workspaces': workspaces}

    def repo_state(self, args):
        name, root = self._workspace_root(args)
        if not root.is_dir():
            raise OpError('not_found', 'workspace missing: ' + name)
        if not (root / '.git').exists():
            return {'workspace': name, 'is_git': False}
        branch = self._git(root, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
        head = self._git(root, 'rev-parse', 'HEAD').strip()
        status = self._git(root, 'status', '--porcelain').splitlines()
        # 変更パス一覧は上限付き。秘密らしい名前は件数だけに含め名前を出さない。
        changed = []
        for line in status[:200]:
            path = line[3:].strip().strip('"')
            if any(is_secret_name(p) for p in PurePosixPath(path).parts):
                continue
            changed.append({'status': line[:2], 'path': path})
        worktrees = []
        for line in self._git(root, 'worktree', 'list', '--porcelain').splitlines():
            if line.startswith('worktree '):
                worktrees.append(line[len('worktree '):])
        return {'workspace': name, 'is_git': True, 'branch': branch,
                'head': head, 'dirty_count': len(status), 'changed': changed,
                'worktrees': worktrees[:50]}

    def read_instructions(self, args):
        """指示書（CLAUDE.md等）をルート〜対象ファイルの親まで辿って集める。"""
        name, root = self._workspace_root(args)
        targets = args.get('files') or args.get('targets') or []
        if not isinstance(targets, list) or len(targets) > MAX_FILES_PER_OP:
            raise OpError('rejected', 'files must be a list')
        # 探索対象ディレクトリ（相対）と、そこに効く対象ファイルの対応を作る。
        dirs = {PurePosixPath('.'): list(targets)}
        for target in targets:
            pure = self._safe_rel(str(target))
            for parent in pure.parents:
                dirs.setdefault(parent, [])
                if target not in dirs[parent]:
                    dirs[parent].append(target)
        found = []
        for directory in sorted(dirs, key=lambda p: len(p.parts)):
            for filename in self.instruction_files:
                if '/' in filename or '\\' in filename or is_secret_name(filename):
                    continue
                rel = filename if str(directory) == '.' else str(directory) + '/' + filename
                path = root.joinpath(*PurePosixPath(rel).parts)
                if path.is_symlink() or not path.is_file():
                    continue
                data = path.read_bytes()
                if len(data) > MAX_FILE_BYTES:
                    raise OpError('rejected', 'instruction file too large: ' + rel)
                found.append({'path': rel,
                              'content': data.decode('utf-8', errors='replace'),
                              'sha256': _sha256_bytes(data),
                              'applies_to': dirs[directory]})
        return {'workspace': name, 'instructions': found,
                'searched': [str(d) for d in sorted(dirs, key=lambda p: len(p.parts))]}

    def list_files(self, args):
        name, root = self._workspace_root(args)
        subdir = args.get('subdir') or args.get('directory')
        base = root
        prefix = ''
        if subdir:
            # ディレクトリ指定は拡張子チェックなしで検証する。
            pure = PurePosixPath(str(subdir))
            if pure.is_absolute() or any(
                    p in ('..', '.') or p.startswith('.') or is_secret_name(p)
                    for p in pure.parts):
                raise OpError('rejected', 'subdir not permitted: ' + str(subdir))
            base = root.joinpath(*pure.parts)
            if base.is_symlink() or not base.is_dir():
                raise OpError('not_found', 'subdir missing: ' + str(subdir))
            if root.resolve() not in base.resolve().parents \
                    and base.resolve() != root.resolve():
                raise OpError('rejected', 'subdir escapes workspace')
            prefix = str(pure) + '/'
        files = []
        truncated = False
        for dirpath, dirnames, filenames in os.walk(base):
            # 隠し・拒否・リンクのディレクトリへは降りない。
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith('.') and not is_secret_name(d)
                and not (Path(dirpath) / d).is_symlink())
            for filename in sorted(filenames):
                if filename.startswith('.') or is_secret_name(filename):
                    continue
                if Path(filename).suffix.lower() not in self.exts \
                        and filename not in SPECIAL_NAMES:
                    continue
                rel = (Path(dirpath) / filename).relative_to(base).as_posix()
                files.append(prefix + rel)
                if len(files) >= MAX_LIST_FILES:
                    truncated = True
                    break
            if truncated:
                break
        return {'workspace': name, 'files': files, 'truncated': truncated}

    def read_files(self, args):
        name, root = self._workspace_root(args)
        # worktree内を読む場合は worktree_id 指定を優先する。
        if args.get('worktree_id'):
            _, root, name, _ = self._worktree(args)
        files = args.get('files')
        if not isinstance(files, list) or not files \
                or len(files) > MAX_FILES_PER_OP:
            raise OpError('rejected', 'files must be a non-empty list')
        entries = []
        for item in files:
            if isinstance(item, dict):
                rel, start, end = item.get('path'), item.get('start_line'), item.get('end_line')
            else:
                rel, start, end = item, None, None
            pure = self._safe_rel(str(rel))
            path = self._resolve_inside(root, pure)
            if not path.is_file():
                # 新規予定ファイルの不存在確認として返す（エラーにしない）。
                entries.append({'path': str(pure), 'exists': False,
                                'content': None, 'sha256': None, 'size': None})
                continue
            data = path.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                raise OpError('rejected', 'file too large: ' + str(pure))
            text = data.decode('utf-8', errors='replace')
            if start is not None or end is not None:
                lines = text.splitlines(keepends=True)
                lo = max(1, int(start or 1))
                hi = min(len(lines), int(end or len(lines)))
                text = ''.join(lines[lo - 1:hi])
            entries.append({'path': str(pure), 'exists': True, 'content': text,
                            'sha256': _sha256_bytes(data), 'size': len(data)})
        return {'workspace': name, 'files': entries}

    def create_worktree(self, args):
        """基準SHAから独立worktreeを作る。既存作業ツリーには触らない。"""
        name, root = self._workspace_root(args)
        worktree_id = str(args.get('worktree_id') or args.get('job_id') or '')
        if not WORKTREE_ID_RE.match(worktree_id):
            raise OpError('rejected', 'invalid worktree_id')
        base_sha = str(args.get('base_sha') or '').strip()
        if base_sha and not SHA_RE.match(base_sha):
            raise OpError('rejected', 'base_sha must be a commit SHA')
        if not base_sha:
            base_sha = self._git(root, 'rev-parse', 'HEAD').strip()
        else:
            base_sha = self._git(root, 'rev-parse', base_sha + '^{commit}').strip()
        registry = self._load_registry()
        if worktree_id in registry:
            raise OpError('conflict', 'worktree_id already exists: ' + worktree_id)
        dest = self.worktree_root / name / worktree_id
        if dest.exists():
            raise OpError('conflict', 'worktree path already exists')
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._git(root, 'worktree', 'add', '--detach', str(dest), base_sha,
                  timeout=300)
        head = self._git(dest, 'rev-parse', 'HEAD').strip()
        if head != base_sha:
            # 基準と違うものができたら残さずに片付けて失敗にする。
            self._run_fixed(['git', '-C', str(root), 'worktree', 'remove',
                             '--force', str(dest)], cwd=root, timeout=120)
            raise OpError('conflict', 'worktree HEAD does not match base_sha')
        registry[worktree_id] = {'workspace': name, 'path': str(dest),
                                 'base_sha': base_sha, 'created_at': time.time()}
        self._save_registry(registry)
        return {'worktree_id': worktree_id, 'workspace': name,
                'base_sha': base_sha, 'head': head}

    def apply_files(self, args):
        """候補ファイルをworktree内へ適用する。全件検証してから書く。"""
        worktree_id, root, name, _ = self._worktree(args)
        files = args.get('files')
        if not isinstance(files, list) or not files \
                or len(files) > MAX_FILES_PER_OP:
            raise OpError('rejected', 'files must be a non-empty list')
        planned = []
        for item in files:
            if not isinstance(item, dict) or 'path' not in item \
                    or 'content' not in item:
                raise OpError('rejected', 'each file needs path and content')
            pure = self._safe_rel(str(item['path']))
            path = self._resolve_inside(root, pure)
            content = item['content']
            if not isinstance(content, str):
                raise OpError('rejected', 'content must be text: ' + str(pure))
            data = content.encode('utf-8')
            if len(data) > MAX_FILE_BYTES:
                raise OpError('rejected', 'file too large: ' + str(pure))
            expected = item.get('expected_sha256') or item.get('base_sha256')
            if expected:
                current = _sha256_bytes(path.read_bytes()) if path.is_file() else None
                if current != expected:
                    # 基準が変わっていたら全体を中止し、部分適用を残さない。
                    raise OpError('conflict',
                                  'base hash mismatch: ' + str(pure))
            elif item.get('must_not_exist') and path.exists():
                raise OpError('conflict', 'file already exists: ' + str(pure))
            planned.append((pure, path, data))
        applied = []
        for pure, path, data in planned:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 同じフォルダの一時ファイル経由で置換し、途中状態を見せない。
            fd, tmp_name = tempfile.mkstemp(dir=str(path.parent),
                                            prefix='.apply-')
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(data)
                os.replace(tmp_name, path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            applied.append({'path': str(pure), 'sha256': _sha256_bytes(data)})
        return {'worktree_id': worktree_id, 'workspace': name, 'applied': applied}

    def run_checks(self, args, cancel_event=None):
        """設定内の固定argvプロファイルだけを実行する。コマンド指定は拒否。"""
        if any(key in args for key in ('command', 'argv', 'cmd', 'shell')):
            raise OpError('rejected',
                          'arbitrary commands are not accepted; use a profile')
        worktree_id, root, name, _ = self._worktree(args)
        profile_name = str(args.get('profile') or args.get('test_profile') or '')
        profile = self.test_profiles.get(profile_name)
        if profile is None:
            # 未定義プロファイルは「合格」ではなく unavailable として返す。
            raise OpError('unavailable', 'unknown test profile: ' + profile_name)
        if isinstance(profile, list):
            profile = {'argv': profile}
        argv = profile.get('argv')
        if not isinstance(argv, list) or not argv \
                or not all(isinstance(a, str) and a for a in argv):
            raise OpError('unavailable',
                          'test profile has no fixed argv: ' + profile_name)
        if Path(argv[0]).name.lower() in SHELL_NAMES:
            raise OpError('rejected', 'shell profiles are not permitted')
        timeout = float(profile.get('timeout_seconds')
                        or self.operation_timeout)
        timeout = max(1.0, min(timeout, self.operation_timeout, 3600.0))
        env = {k: os.environ[k] for k in
               ('PATH', 'SystemRoot', 'TEMP', 'TMP', 'HOME', 'USERPROFILE')
               if k in os.environ}
        env['GIT_TERMINAL_PROMPT'] = '0'
        started = time.monotonic()
        try:
            proc = subprocess.Popen(argv, cwd=str(root), env=env, shell=False,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True,
                                    errors='replace')
        except OSError as exc:
            raise OpError('unavailable', 'cannot run profile: %s' % exc)
        with self._running_lock:
            self._running[worktree_id] = proc
        timed_out = cancelled = False
        output = ''
        try:
            while True:
                try:
                    output, _ = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        self._stop_process(proc)
                        output, _ = proc.communicate()
                        break
                    if time.monotonic() - started > timeout:
                        timed_out = True
                        self._stop_process(proc)
                        output, _ = proc.communicate()
                        break
        finally:
            with self._running_lock:
                self._running.pop(worktree_id, None)
        duration = round(time.monotonic() - started, 3)
        log = output or ''
        data = {'worktree_id': worktree_id, 'workspace': name,
                'profile': profile_name, 'exit_code': proc.returncode,
                'duration_seconds': duration, 'timed_out': timed_out,
                'cancelled': cancelled,
                'log_excerpt': log[-MAX_LOG_CHARS:],
                'log_truncated': len(log) > MAX_LOG_CHARS}
        if cancelled:
            return _err('run_checks', 'cancelled', 'checks cancelled') | {'data': data}
        if timed_out:
            return _err('run_checks', 'timeout', 'checks timed out') | {'data': data}
        if proc.returncode != 0:
            return _err('run_checks', 'execution_failed',
                        'checks failed with exit code %s' % proc.returncode) | {'data': data}
        return _ok('run_checks', data)

    @staticmethod
    def _stop_process(proc):
        """プロセス停止はベストエフォート（terminate→kill）。"""
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def cancel_checks(self, args):
        worktree_id = str(args.get('worktree_id') or '')
        with self._running_lock:
            proc = self._running.get(worktree_id)
        if proc is None or proc.poll() is not None:
            return {'worktree_id': worktree_id, 'stopped': False,
                    'reason': 'not_running'}
        self._stop_process(proc)
        return {'worktree_id': worktree_id, 'stopped': True}

    def collect_diff(self, args):
        worktree_id, root, name, _ = self._worktree(args)
        head = self._git(root, 'rev-parse', 'HEAD').strip()
        status = self._git(root, 'status', '--porcelain').splitlines()
        changed, paths = [], []
        for line in status[:500]:
            path = line[3:].strip().strip('"')
            if ' -> ' in path:
                path = path.split(' -> ')[-1]
            # 秘密ファイルが生成されていても差分・一覧へ出さない。
            if any(is_secret_name(p) for p in PurePosixPath(path).parts):
                continue
            changed.append({'status': line[:2], 'path': path})
            paths.append(path)
        diff = ''
        if paths:
            diff = self._git(root, 'diff', '--no-ext-diff', 'HEAD', '--',
                             *paths, timeout=120)
        return {'worktree_id': worktree_id, 'workspace': name, 'head': head,
                'changed': changed,
                'diff': diff[:MAX_DIFF_CHARS],
                'diff_truncated': len(diff) > MAX_DIFF_CHARS,
                'diff_sha256': _sha256_bytes(diff.encode('utf-8'))}

    def remove_worktree(self, args):
        worktree_id, path, name, ws_root = self._worktree(args)
        if ws_root is None or not ws_root.is_dir():
            raise OpError('unavailable', 'workspace root missing for worktree')
        git_args = ['worktree', 'remove']
        if args.get('force'):
            git_args.append('--force')
        git_args.append(str(path))
        self._git(ws_root, *git_args, timeout=300)
        registry = self._load_registry()
        registry.pop(worktree_id, None)
        self._save_registry(registry)
        return {'worktree_id': worktree_id, 'workspace': name, 'removed': True}

    def execute(self, operation, args, cancel_event=None):
        """固定操作を実行し、例外を結果dictへ写像する。未知操作は拒否。"""
        args = args or {}
        if operation not in OPERATIONS:
            return _err(str(operation), 'rejected',
                        'unknown operation: ' + str(operation))
        if not isinstance(args, dict):
            return _err(operation, 'rejected', 'args must be an object')
        try:
            if operation == 'run_checks':
                return self.run_checks(args, cancel_event=cancel_event)
            handler = getattr(self, operation)
            return _ok(operation, handler(args))
        except OpError as exc:
            return _err(operation, exc.kind, str(exc))
        except Exception as exc:  # 想定外も結果として返し、エージェントを落とさない
            return _err(operation, 'execution_failed',
                        '%s: %s' % (type(exc).__name__, exc))


class AgentState:
    """操作IDごとの実行記録。冪等性と再起動復旧の要。

    started のまま残った操作は、完了したかどうか不明なので再実行せず
    unknown として報告する（設計書 §5.4）。
    """

    def __init__(self, state_dir):
        self.dir = Path(state_dir).expanduser()
        self.path = self.dir / 'agent_state.json'
        self._lock = threading.Lock()
        self._data = {'operations': {}}
        try:
            loaded = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(loaded, dict) and isinstance(
                    loaded.get('operations'), dict):
                self._data = loaded
        except (OSError, ValueError):
            pass

    def _save_locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self._data, ensure_ascii=False),
                       encoding='utf-8')
        os.replace(tmp, self.path)

    def get(self, operation_id):
        with self._lock:
            entry = self._data['operations'].get(str(operation_id))
            return dict(entry) if entry else None

    def record_started(self, operation_id, job_id, operation):
        with self._lock:
            self._data['operations'][str(operation_id)] = {
                'status': 'started', 'job_id': job_id, 'operation': operation,
                'started_at': time.time(), 'result': None, 'acked': False}
            self._save_locked()

    def record_result(self, operation_id, result, status='completed'):
        with self._lock:
            entry = self._data['operations'].setdefault(
                str(operation_id), {'job_id': None, 'operation': None})
            entry.update({'status': status, 'result': result,
                          'finished_at': time.time(), 'acked': False})
            self._save_locked()

    def mark_acked(self, operation_id):
        with self._lock:
            entry = self._data['operations'].get(str(operation_id))
            if entry:
                entry['acked'] = True
                self._save_locked()

    def unacked_results(self):
        """結果送信が確認できていない操作（再送用。再実行はしない）。"""
        with self._lock:
            return [(op_id, dict(entry)) for op_id, entry
                    in self._data['operations'].items()
                    if entry.get('result') is not None and not entry.get('acked')]

    def reconcile(self):
        """起動時照合: started のままの操作を unknown に確定する。"""
        unknown = []
        with self._lock:
            for op_id, entry in self._data['operations'].items():
                if entry.get('status') == 'started':
                    entry['status'] = 'unknown'
                    entry['result'] = _err(
                        entry.get('operation') or 'unknown', 'unknown',
                        'agent restarted during execution; not re-executed')
                    entry['finished_at'] = time.time()
                    unknown.append(op_id)
            if unknown:
                self._save_locked()
        return unknown


class ClientAgent:
    """pollingループ。transport差し替えでテスト可能にしてある。

    transport(method, path, payload) -> dict が既定のHTTPS送信の代わり。
    想定エンドポイントは agent_server.ENDPOINT_PLAN と対応する。
    """

    def __init__(self, config, transport=None, operations=None):
        self.config = config
        self.server_url = validate_server_url(config.get('server_url'))
        self.agent_id = config.get('agent_id')
        self.token = config.get('token')
        if not self.agent_id or not self.token:
            raise ValueError('agent_id and token are required')
        self.operations = operations or FixedOperations(config)
        self.state = AgentState(config['state_dir'])
        self.transport = transport or self._https_transport
        self.poll_interval = float(config.get('poll_interval_seconds') or 5)
        self.heartbeat_interval = float(
            config.get('heartbeat_interval_seconds') or 30)
        self._stop = threading.Event()

    # -- 通信 -------------------------------------------------------------------
    def _https_transport(self, method, path, payload):
        """外向きHTTPSのみ。証明書検証は無効化しない（urllib既定）。"""
        body = json.dumps(payload or {}).encode('utf-8')
        request = urllib.request.Request(
            self.server_url + path, data=body, method=method,
            headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer ' + str(self.token),
                     'X-Agent-Id': str(self.agent_id),
                     'X-Agent-Version': AGENT_VERSION,
                     'X-Protocol-Version': str(PROTOCOL_VERSION)})
        timeout = float(self.config.get('http_timeout_seconds') or 35)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))

    def _send_result(self, job, result):
        response = self.transport(
            'POST', '/api/v1/agent/jobs/%s/result' % job['job_id'],
            {'lease_id': job.get('lease_id'), 'result': result})
        self.state.mark_acked(job['operation_id'])
        return response

    def flush_unacked(self):
        """未確認の結果を再送する。操作の再実行は決してしない。"""
        sent = 0
        for operation_id, entry in self.state.unacked_results():
            if not entry.get('job_id'):
                continue
            try:
                self.transport(
                    'POST', '/api/v1/agent/jobs/%s/result' % entry['job_id'],
                    {'lease_id': None, 'result': entry['result']})
                self.state.mark_acked(operation_id)
                sent += 1
            except Exception:
                break  # 通信できない間は次のpoll周期に回す
        return sent

    # -- ジョブ処理 ---------------------------------------------------------------
    def handle_job(self, job):
        """1ジョブを処理する。実行済み・不明な操作は再実行しない。"""
        operation_id = str(job['operation_id'])
        operation = job['operation']
        entry = self.state.get(operation_id)
        if entry is not None and entry.get('result') is not None:
            # 完了済み（または unknown 確定済み）: 記録済み結果を返すだけ。
            self._send_result(job, entry['result'])
            return entry['result']
        if entry is not None and entry.get('status') == 'started':
            # 前回実行中に落ちた。再実行せず unknown として報告する。
            result = _err(operation, 'unknown',
                          'previous execution state unknown; not re-executed')
            self.state.record_result(operation_id, result, status='unknown')
            self._send_result(job, result)
            return result
        # 実行前に started を記録する。これが再起動時の二重実行防止になる。
        self.state.record_started(operation_id, job['job_id'], operation)
        cancel_event = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat_loop, args=(job, cancel_event),
            daemon=True)
        try:
            self.transport('POST',
                           '/api/v1/agent/jobs/%s/running' % job['job_id'],
                           {'lease_id': job.get('lease_id')})
        except Exception:
            pass  # running報告の失敗で操作自体は止めない（lease延長はheartbeatで）
        heartbeat.start()
        try:
            result = self.operations.execute(
                operation, job.get('args') or {}, cancel_event=cancel_event)
        finally:
            cancel_event.set()  # heartbeatスレッド停止の合図を兼ねる
            heartbeat.join(timeout=2)
        self.state.record_result(operation_id, result)
        try:
            self._send_result(job, result)
        except Exception:
            pass  # 未確認として残り、flush_unacked / 再配送で再送される
        return result

    def _heartbeat_loop(self, job, cancel_event):
        """実行中のheartbeat。サーバーのキャンセル要求を受けたら実行側へ伝える。

        cancel_event は「キャンセル要求」と「heartbeat停止」の両方に使うため、
        実行側が見るのは run_checks のみ（他操作は短時間で終わる前提）。
        """
        while not cancel_event.wait(self.heartbeat_interval):
            try:
                response = self.transport(
                    'POST', '/api/v1/agent/heartbeat',
                    {'job_id': job['job_id'], 'lease_id': job.get('lease_id'),
                     'agent_version': AGENT_VERSION})
            except Exception:
                continue
            if response.get('cancel_requested'):
                cancel_event.set()
                return

    def run_once(self, wait_seconds=0):
        """1回pollして、ジョブがあれば処理する。処理したら True。"""
        response = self.transport(
            'POST', '/api/v1/agent/poll',
            {'wait_seconds': wait_seconds, 'agent_version': AGENT_VERSION})
        job = response.get('job')
        if not job:
            return False
        self.handle_job(job)
        return True

    def run_forever(self):
        """常駐ループ。再起動照合→未確認結果の再送→pollを繰り返す。"""
        self.state.reconcile()
        backoff = self.poll_interval
        while not self._stop.is_set():
            try:
                self.flush_unacked()
                handled = self.run_once(wait_seconds=25)
                backoff = self.poll_interval
                if not handled:
                    self._stop.wait(self.poll_interval)
            except Exception:
                # 通信断では指数的に待つ。ジョブを勝手に進めない。
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 300)

    def stop(self):
        self._stop.set()

    # -- 更新確認（自動更新はしない） ----------------------------------------------
    def check_update(self, fetcher=None):
        """最新バージョンを確認するだけ。取得・差し替えは行わない。

        署名なし自動更新はしない方針のため、更新は手動配置または
        明示承認による差し替えのみ。ここでは有無の表示材料を返す。
        """
        url = self.config.get('update_check_url')
        result = {'current_version': AGENT_VERSION, 'latest_version': None,
                  'update_available': False, 'auto_update': False,
                  'note': '署名なし自動更新はしない。更新は手動/明示承認のみ。'}
        if not url and fetcher is None:
            result['note'] += ' update_check_url 未設定のため確認不可。'
            return result
        if fetcher is not None:
            payload = fetcher(url)
        else:
            validate_server_url(url.rsplit('/', 1)[0] if '/' in url[8:] else url)
            with urllib.request.urlopen(url, timeout=15) as response:
                payload = json.loads(response.read().decode('utf-8'))
        latest = str(payload.get('latest_version') or '')
        result['latest_version'] = latest or None
        result['update_available'] = bool(latest) and \
            _version_tuple(latest) > _version_tuple(AGENT_VERSION)
        return result


def _version_tuple(version):
    parts = []
    for piece in re.split(r'[.\-+]', str(version)):
        parts.append(int(piece) if piece.isdigit() else 0)
    return tuple(parts)


def self_test(config=None):
    """実サーバー不要の自己診断。固定操作を1件ローカル実行して結果を返す。"""
    if config and (config.get('workspaces') or config.get('allowed_roots')):
        operations = FixedOperations(config)
        return operations.execute('probe', {})
    # 設定がなければ一時ワークスペースで read_files を実行する。
    with tempfile.TemporaryDirectory(prefix='agent-self-test-') as tmp:
        root = Path(tmp) / 'workspace'
        root.mkdir()
        (root / 'hello.txt').write_text('hello from self-test\n',
                                        encoding='utf-8')
        config = {'workspaces': {'selftest': str(root)},
                  'worktree_root': str(Path(tmp) / 'worktrees'),
                  'state_dir': str(Path(tmp) / 'state')}
        operations = FixedOperations(config)
        return operations.execute(
            'read_files', {'workspace': 'selftest', 'files': ['hello.txt']})


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Local AI Studio client agent (C方式)')
    parser.add_argument('--config', help='設定ファイル（JSON）のパス')
    parser.add_argument('--self-test', action='store_true',
                        help='固定操作を1件ローカル実行して結果を表示する')
    parser.add_argument('--check-update', action='store_true',
                        help='バージョン確認のみ（自動更新はしない）')
    parser.add_argument('--once', action='store_true',
                        help='1回だけpollして終了する')
    args = parser.parse_args(argv)
    config = load_config(args.config) if args.config else None
    if args.self_test:
        result = self_test(config)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result['ok'] else 1
    if config is None:
        parser.error('--config is required')
    agent = ClientAgent(config)
    if args.check_update:
        print(json.dumps(agent.check_update(), ensure_ascii=False, indent=1))
        return 0
    if args.once:
        agent.state.reconcile()
        agent.flush_unacked()
        agent.run_once(wait_seconds=0)
        return 0
    agent.run_forever()
    return 0


if __name__ == '__main__':
    sys.exit(main())
