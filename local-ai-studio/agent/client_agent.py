#!/usr/bin/env python3
"""C方式クライアントエージェント（対象PC側、単一ファイル・標準ライブラリのみ）。

設計書 docs/REMOTE_DEVELOPMENT_DESIGN.md §5 に対応。専用フォルダへ配置し、
OS環境・PATH・システムPythonは変更しない。対象PCから外向きHTTPS polling
のみで受信ポートは開けない。実行は固定操作 OPERATIONS のみ（任意シェル不可、
run_checks は設定内の固定argvプロファイルのみ）。許可ルート外・秘密ファイル・
シンボリックリンク脱出は拒否し、変更は独立git worktree内のみ。実行済み操作ID
と結果を state/ に記録して再実行を防ぎ、実行中落下は unknown として報告する。
状態/登録表が破損したら退避して明示エラーで止める。認証失敗（403）では
pollingを止め、通信断は指数バックオフする。更新は確認のみ（自動更新しない）。

設定（JSON）: server_url（https必須、httpはloopbackのみ）、agent_id、token、
workspaces {名前: 絶対パス} / allowed_roots [絶対パス]（許可リスト）、
worktree_root・state_dir（既定は設定ファイル隣の worktrees/・state/）、
test_profiles {名前: {"argv": [...], "timeout_seconds": 秒}}、
allowed_extensions、instruction_files、poll_interval_seconds、
heartbeat_interval_seconds、operation_timeout_seconds、update_check_url、
worktree_retention_days（既定7。期限切れで変更の残っていないworktreeだけを
起動時と作成時に自動削除する。実行中・dirty・作成時刻不明は残す）。
結果dictはサーバー側と共通: {"operation","ok","data","error":{"kind","message"}|None}
単一ファイル維持の判断は docs/DESIGN_RECORD.md §10。境界は §1〜§7 見出しで明示し、
実質1000行を超える機能追加時は zipapp（単一 .pyz 配置）への分割を再検討する。
"""
import argparse, hashlib, json, os, platform, re, shutil, signal, subprocess
import sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path, PurePosixPath
# §1 定数・許可/拒否ポリシー（操作集合・拡張子・秘密名・上限。分割時の policy 相当）
AGENT_VERSION, PROTOCOL_VERSION = '0.1.0', 1
OPERATIONS = ('probe', 'repo_state', 'read_instructions', 'list_files', 'read_files', 'create_worktree',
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

def validate_server_url(url):
    """https必須。httpはloopback（ローカル検証用）だけ許可する。"""
    if not url:
        raise ValueError('server_url is required')
    if url.startswith('https://') or re.match(
            r'^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)', url):
        return url.rstrip('/')
    raise ValueError('server_url must be https (http only for loopback)')
# §4 固定操作の実行部（コマンド実行・ファイル書込はこのクラス内だけに閉じる）
class FixedOperations:
    """固定操作の実行部。ここ以外でコマンド実行・ファイル書込をしない。"""
    # §4.1 初期化・パス安全・固定実行基盤（許可ルート外/秘密/リンク脱出を拒否）
    def __init__(self, config):
        self.config = config
        # 許可ルート: 名前付き workspaces と素の allowed_roots の両方を受ける。
        self.workspaces = {str(n): Path(r).expanduser()
                           for n, r in (config.get('workspaces') or {}).items()}
        for root in config.get('allowed_roots') or []:
            self.workspaces[str(Path(root).expanduser())] = Path(root).expanduser()
        self.worktree_root = Path(config['worktree_root']).expanduser()
        self.state_dir = Path(config['state_dir']).expanduser()
        exts = config.get('allowed_extensions')
        self.exts = {str(e).lower() for e in exts} if exts else set(DEFAULT_EXTS)
        self.instruction_files = list(config.get('instruction_files')
                                      or ['CLAUDE.md', 'AGENTS.md', 'Agents.md'])
        self.test_profiles = config.get('test_profiles') or {}
        self.operation_timeout = float(config.get('operation_timeout_seconds') or 600)
        # worktree保持日数（既定7日）。不正値は起動時に明示エラーにする。
        retention = config.get('worktree_retention_days', 7)
        if type(retention) is not int or not 1 <= retention <= 3650:
            raise ValueError('worktree_retention_days must be an int in 1..3650')
        self.worktree_retention_days = retention
        self._running, self._running_lock = {}, threading.Lock()  # cancel_checks用
        self._load_registry()  # 登録表破損は黙って空扱いせず起動時に止める
        # 自動クリーンアップ（起動時）。失敗しても起動は止めず、
        # 結果は last_worktree_cleanup に残す。
        try:
            self.last_worktree_cleanup = self.cleanup_expired_worktrees()
        except Exception as exc:
            self.last_worktree_cleanup = {
                'removed': [], 'skipped': [],
                'error': '%s: %s' % (type(exc).__name__, exc)}

    def _workspace_root(self, args):
        """args.workspace（名前）または args.root（許可リスト内の絶対パス）を解決する。"""
        name = args.get('workspace')
        if name is not None:
            root = self.workspaces.get(str(name))
            if root is None: raise OpError('rejected', 'workspace not allowed: ' + str(name))
            return str(name), root
        if args.get('root'):
            # 文字列一致ではなく解決後のパスで許可リストと照合する。
            target = Path(str(args['root'])).expanduser().resolve()
            for key, root in self.workspaces.items():
                if root.resolve() == target: return key, root
            raise OpError('rejected', 'root is not in the allowed list')
        if len(self.workspaces) == 1:
            return next(iter(self.workspaces.items()))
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
        root_resolved, target, cursor = root.resolve(), root.joinpath(*pure.parts), root
        for part in pure.parts:  # 存在する要素がリンクなら内側でも拒否（差し替え対策）
            cursor = cursor / part
            if cursor.is_symlink():
                raise OpError('rejected', 'symlink not permitted: ' + str(pure))
            if not cursor.exists(): break
        resolved = target.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise OpError('rejected', 'path escapes workspace: ' + str(pure))
        return target

    def _run_fixed(self, argv, cwd, timeout):
        """固定argvのみを shell=False・最小環境で実行する。

        タイムアウト時はプロセスグループごと止める。subprocess.run の
        既定（子だけ kill して communicate で待つ）だと、孫プロセスが
        stdout/stderr パイプを握ったまま残った場合に無期限に待つため、
        communicate の待ちにも上限を付け、パイプを閉じて打ち切る。
        """
        kwargs = {}
        if os.name == 'posix': kwargs['start_new_session'] = True
        elif os.name == 'nt' and hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP'):
            kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            proc = subprocess.Popen(argv, cwd=str(cwd), env=_clean_env(),
                                    shell=False, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True,
                                    encoding='utf-8',
                                    errors='replace', **kwargs)
        except OSError as exc:
            raise OpError('unavailable', 'cannot run %s: %s' % (argv[0], exc))
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'posix' and hasattr(os, 'killpg'):
                try: os.killpg(proc.pid, signal.SIGKILL)  # pgid == pid
                except (ProcessLookupError, PermissionError, OSError): pass
            try: proc.kill()
            except OSError: pass
            try:
                proc.communicate(timeout=2)  # 孫がパイプを握っても待たない
            except subprocess.TimeoutExpired:
                for stream in (proc.stdout, proc.stderr):
                    try:
                        if stream is not None: stream.close()
                    except Exception: pass
                try: proc.wait(timeout=2)
                except Exception: pass
            raise OpError('timeout', 'command timed out: ' + argv[0])
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)

    def _git(self, root, *git_args, timeout=60):
        proc = self._run_fixed(['git', '-C', str(root)] + list(git_args),
                               cwd=root, timeout=timeout)
        if proc.returncode != 0:
            raise OpError('execution_failed', 'git %s failed: %s' % (
                git_args[0], (proc.stderr or proc.stdout).strip()[:500]))
        return proc.stdout

    def _tool_version(self, name):
        exe = shutil.which(name)
        if not exe: return None
        try:
            proc = self._run_fixed([exe, '--version'], cwd=Path.cwd(), timeout=5)
            line = (proc.stdout or proc.stderr).strip().splitlines()
            return line[0][:200] if line else ''
        except OpError:
            return ''

    # §4.2 worktree登録表（破損時は空扱いせず退避して止める）
    def _registry_path(self): return self.state_dir / 'worktrees.json'

    def _load_registry(self):
        """worktree登録表を読む。破損時は退避して明示エラー（空扱いしない）。"""
        path = self._registry_path()
        try:
            _check_corrupt_marker(path, 'worktree登録表')
            if not path.exists(): return {}
            registry = json.loads(path.read_text(encoding='utf-8'))
        except StateCorruptError as exc:
            raise OpError('unknown', str(exc)) from exc
        except (OSError, ValueError):
            registry = None
        valid = isinstance(registry, dict) and all(
            isinstance(e, dict) and isinstance(e.get('path'), str) and e['path']
            and (e.get('workspace') is None or isinstance(e.get('workspace'), str))
            for e in registry.values()) if isinstance(registry, dict) else False
        if not valid:
            try:
                _quarantine_corrupt(path, 'worktree登録表')
            except StateCorruptError as exc:
                raise OpError('unknown', str(exc)) from exc
        return registry

    def _save_registry(self, registry):
        _atomic_write(self._registry_path(), json.dumps(
            registry, ensure_ascii=False, indent=1).encode('utf-8'))

    def _worktree(self, args):
        """登録済みworktreeだけを対象にする。パス直接指定は受け付けない。"""
        worktree_id = str(args.get('worktree_id') or '')
        entry = self._load_registry().get(worktree_id)
        if entry is None:
            raise OpError('not_found', 'unknown worktree_id: ' + worktree_id)
        path, workspace = Path(entry['path']), entry.get('workspace')
        # 登録表が改竄されても worktree_root の外は触らない。
        if self.worktree_root.resolve() not in path.resolve().parents:
            raise OpError('rejected', 'worktree path outside worktree_root')
        if not path.is_dir():
            raise OpError('not_found', 'worktree missing: ' + worktree_id)
        return worktree_id, path, workspace, self.workspaces.get(workspace)

    # §4.3 読取系操作（probe・状態・指示書・一覧・読取。書込なし）
    def probe(self, args):
        return {'agent_version': AGENT_VERSION, 'protocol_version': PROTOCOL_VERSION,
                'os': platform.system(), 'os_release': platform.release(),
                'python': platform.python_version(), 'git': self._tool_version('git'),
                'php': self._tool_version('php'),
                'workspaces': {n: {'exists': r.is_dir(), 'is_git': (r / '.git').exists()}
                               for n, r in self.workspaces.items()}}

    def _porcelain_z(self, root):
        """git status --porcelain -z を解析して [(status, path, orig)] を返す。

        -z 形式はパスを引用符で囲まず8進エスケープもしないため、
        日本語ファイル名がそのまま取れる（非-z形式では
        "\\346\\227\\245..." のように化けて実パスと一致しなかった）。
        rename/copy では次のNUL区切りフィールドが旧パスになる
        （非-z形式の "旧 -> 新" とは順序が逆）。
        """
        raw = self._git(root, 'status', '--porcelain=v1', '-z',
                        '--untracked-files=all')
        fields, entries, i = raw.split('\0'), [], 0
        while i < len(fields):
            entry = fields[i]
            i += 1
            if len(entry) <= 3:
                continue
            status, path, orig = entry[:2], entry[3:], None
            if status[0] in 'RC' or status[1] in 'RC':
                if i < len(fields) and fields[i]:
                    orig = fields[i]
                    i += 1
            entries.append((status, path, orig))
        return entries

    def repo_state(self, args):
        name, root = self._workspace_root(args)
        if not root.is_dir(): raise OpError('not_found', 'workspace missing: ' + name)
        if not (root / '.git').exists(): return {'workspace': name, 'is_git': False}
        status = self._porcelain_z(root)
        # 変更パスは上限付き。秘密らしい名前は件数だけに含め名前を出さない。
        changed = [{'status': st, 'path': path}
                   for st, path, _orig in status[:200]
                   if not any(is_secret_name(p)
                              for p in PurePosixPath(path).parts)]
        worktrees = [line[9:] for line in
                     self._git(root, 'worktree', 'list', '--porcelain').splitlines()
                     if line.startswith('worktree ')]
        return {'workspace': name, 'is_git': True,
                'branch': self._git(root, 'rev-parse', '--abbrev-ref', 'HEAD').strip(),
                'head': self._git(root, 'rev-parse', 'HEAD').strip(),
                'dirty_count': len(status), 'changed': changed,
                'worktrees': worktrees[:50]}

    def read_instructions(self, args):
        """指示書（CLAUDE.md等）をルート〜対象ファイルの親まで辿って集める。"""
        name, root = self._workspace_root(args)
        targets = args.get('files') or args.get('targets') or []
        if not isinstance(targets, list) or len(targets) > MAX_FILES_PER_OP:
            raise OpError('rejected', 'files must be a list')
        dirs = {PurePosixPath('.'): list(targets)}  # 対象ディレクトリ→効く対象ファイル
        for target in targets:
            for parent in self._safe_rel(str(target)).parents:
                dirs.setdefault(parent, [])
                if target not in dirs[parent]: dirs[parent].append(target)
        found = []
        for directory in sorted(dirs, key=lambda p: len(p.parts)):
            for filename in self.instruction_files:
                if '/' in filename or '\\' in filename or is_secret_name(filename):
                    continue
                rel = filename if str(directory) == '.' else str(directory) + '/' + filename
                try:
                    # ファイル自体だけでなく祖先ディレクトリの symlink も
                    # 追従しない（ワークスペース外の指示書を読ませない）。
                    path = self._resolve_inside(root, PurePosixPath(rel))
                except OpError:
                    continue
                if path.is_symlink() or not path.is_file(): continue
                data = path.read_bytes()
                if len(data) > MAX_FILE_BYTES:
                    raise OpError('rejected', 'instruction file too large: ' + rel)
                found.append({'path': rel, 'sha256': _sha256_bytes(data),
                              'content': data.decode('utf-8', errors='replace'),
                              'applies_to': dirs[directory]})
        return {'workspace': name, 'instructions': found,
                'searched': [str(d) for d in sorted(dirs, key=lambda p: len(p.parts))]}

    def list_files(self, args):
        name, root = self._workspace_root(args)
        subdir, base, prefix = args.get('subdir') or args.get('directory'), root, ''
        if subdir:  # ディレクトリ指定は拡張子チェックなしで検証する
            pure = PurePosixPath(str(subdir))
            if pure.is_absolute() or any(p in ('..', '.') or p.startswith('.')
                                         or is_secret_name(p) for p in pure.parts):
                raise OpError('rejected', 'subdir not permitted: ' + str(subdir))
            base = root.joinpath(*pure.parts)
            if base.is_symlink() or not base.is_dir():
                raise OpError('not_found', 'subdir missing: ' + str(subdir))
            if root.resolve() not in base.resolve().parents and base.resolve() != root.resolve():
                raise OpError('rejected', 'subdir escapes workspace')
            prefix = str(pure) + '/'
        files, truncated = [], False
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.')
                                 and not is_secret_name(d)
                                 and not (Path(dirpath) / d).is_symlink())
            for filename in sorted(filenames):
                if filename.startswith('.') or is_secret_name(filename): continue
                if Path(filename).suffix.lower() not in self.exts \
                        and filename not in SPECIAL_NAMES: continue
                files.append(prefix + (Path(dirpath) / filename).relative_to(base).as_posix())
                if len(files) >= MAX_LIST_FILES: truncated = True; break
            if truncated: break
        return {'workspace': name, 'files': files, 'truncated': truncated}

    def read_files(self, args):
        name, root = self._workspace_root(args)
        if args.get('worktree_id'):  # worktree内を読む場合は worktree_id 優先
            _, root, name, _ = self._worktree(args)
        files = args.get('files')
        if not isinstance(files, list) or not files or len(files) > MAX_FILES_PER_OP:
            raise OpError('rejected', 'files must be a non-empty list')
        entries, total_bytes = [], 0
        for item in files:
            if isinstance(item, dict):
                rel, start, end = item.get('path'), item.get('start_line'), item.get('end_line')
            else:
                rel, start, end = item, None, None
            pure = self._safe_rel(str(rel)); path = self._resolve_inside(root, pure)
            if not path.is_file():  # 新規予定ファイルの不存在確認（エラーにしない）
                entry = {'path': str(pure), 'exists': False, 'content': None,
                         'sha256': None, 'size': None}
            else:
                data = path.read_bytes()
                if len(data) > MAX_FILE_BYTES:
                    raise OpError('rejected', 'file too large: ' + str(pure))
                text = data.decode('utf-8', errors='replace')
                if start is not None or end is not None:
                    lines = text.splitlines(keepends=True)
                    text = ''.join(lines[max(1, int(start or 1)) - 1:
                                         min(len(lines), int(end or len(lines)))])
                entry = {'path': str(pure), 'exists': True, 'content': text,
                         'sha256': _sha256_bytes(data), 'size': len(data)}
            # 合計予算はJSON化後の実バイト数で数える（引用符や改行の
            # エスケープ膨張も含めるため）。超過時は有界なエラーで
            # 全体を拒否し、結果上限超過でジョブが詰まる形にしない。
            total_bytes += len(json.dumps(
                entry, ensure_ascii=False).encode('utf-8')) + 1
            if total_bytes > MAX_READ_TOTAL_BYTES:
                raise OpError(
                    'rejected',
                    'read_files total size exceeds budget '
                    f'({MAX_READ_TOTAL_BYTES} bytes) at {str(pure)[:200]}; '
                    'split the request or use start_line/end_line')
            entries.append(entry)
        return {'workspace': name, 'files': entries,
                'total_bytes': total_bytes,
                'total_budget_bytes': MAX_READ_TOTAL_BYTES}

    # §4.4 書込系操作（独立worktree作成・候補適用。既存作業ツリー不変）
    def _cleanup_partial_worktree(self, root, dest):
        """作成失敗時に部分的な dest とgit登録を掃除する（ベストエフォート）。"""
        try:
            self._run_fixed(['git', '-C', str(root), 'worktree', 'remove', '--force',
                             str(dest)], cwd=root, timeout=120)
        except Exception:
            pass
        try:
            if dest.is_symlink() or dest.is_file(): dest.unlink()
            elif dest.is_dir(): shutil.rmtree(dest, ignore_errors=True)
        except OSError:
            pass

    @staticmethod
    def _workspace_dir_name(name):
        """ワークスペース名を隔離ルート直下の安全な単一要素へ写像する。

        安全な名前はそのまま（既存配置互換）。絶対パス・区切り・.. を
        含む名前は、衝突しないよう名前全体のハッシュ付きへ変換する。
        先頭の '.' で通常名（英数字始まり）と衝突しない。
        """
        if re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$', name):
            return name
        slug = re.sub(r'[^A-Za-z0-9._-]+', '-',
                      Path(name).name or 'workspace').strip('.-')[:32]
        digest = hashlib.sha256(name.encode('utf-8')).hexdigest()[:16]
        return '.ws-%s-%s' % (slug or 'workspace', digest)

    def create_worktree(self, args):
        """明示されたフルSHAから独立worktreeを作る。既存作業ツリーには触らない。

        base_sha 省略時に HEAD を暗黙採用せず、短縮SHAも拒否する（基準ずれ防止）。
        作成途中で失敗したら部分 dest を掃除してから失敗を返す。
        """
        name, root = self._workspace_root(args)
        worktree_id = str(args.get('worktree_id') or args.get('job_id') or '')
        if not WORKTREE_ID_RE.match(worktree_id):
            raise OpError('rejected', 'invalid worktree_id')
        base_sha = args.get('base_sha')
        if not isinstance(base_sha, str) or not SHA_RE.match(base_sha.strip()):
            raise OpError('rejected', 'base_sha must be an explicit full commit SHA')
        base_sha = base_sha.strip().lower()
        if self._git(root, 'rev-parse', base_sha + '^{commit}').strip().lower() != base_sha:
            raise OpError('conflict', 'base_sha is not a commit SHA')  # タグ等は不可
        # 自動クリーンアップ（作成時）。今作るIDは除外し、同名が
        # 残っていれば従来どおり conflict にする。失敗で作成は止めない。
        try:
            self.last_worktree_cleanup = self.cleanup_expired_worktrees(
                exclude_ids={worktree_id})
        except Exception as exc:
            self.last_worktree_cleanup = {
                'removed': [], 'skipped': [],
                'error': '%s: %s' % (type(exc).__name__, exc)}
        registry = self._load_registry()
        if worktree_id in registry:
            raise OpError('conflict', 'worktree_id already exists: ' + worktree_id)
        # name は allowed_roots 由来の絶対パスや ../ を含みうる。そのまま
        # 連結すると worktree_root を脱出して実プロジェクト内に作られる
        # ため、安全な単一要素へ写像してから隔離ルート配下に置く。
        dest = self.worktree_root / self._workspace_dir_name(name) / worktree_id
        if dest.parent.is_symlink():
            raise OpError('rejected', 'worktree parent is a symlink')
        if dest.exists() or dest.is_symlink():
            raise OpError('conflict', 'worktree path already exists')
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if self.worktree_root.resolve() not in dest.resolve().parents:
                raise OpError('rejected', 'worktree path escapes worktree_root')
            self._git(root, 'worktree', 'add', '--detach', str(dest), base_sha, timeout=300)
            head = self._git(dest, 'rev-parse', 'HEAD').strip().lower()
            if head != base_sha:
                raise OpError('conflict', 'worktree HEAD does not match base_sha')
            registry[worktree_id] = {'workspace': name, 'path': str(dest),
                                     'base_sha': base_sha, 'created_at': time.time()}
            self._save_registry(registry)
        except BaseException:
            self._cleanup_partial_worktree(root, dest)  # 自作の部分destだけ掃除
            raise
        return {'worktree_id': worktree_id, 'workspace': name, 'base_sha': base_sha,
                'head': head}

    def apply_files(self, args):
        """候補ファイルをworktree内へ適用する。全件検証してから書く。

        盲目上書き防止に expected_sha256 か must_not_exist を必須とする
        （A方式と同等）。書込失敗時は適用済み分を復元し新規分を削除する。
        """
        worktree_id, root, name, _ = self._worktree(args)
        files = args.get('files')
        if not isinstance(files, list) or not files or len(files) > MAX_FILES_PER_OP:
            raise OpError('rejected', 'files must be a non-empty list')
        planned, seen, rollback_bytes = [], set(), 0
        for item in files:
            if not isinstance(item, dict) or 'path' not in item or 'content' not in item:
                raise OpError('rejected', 'each file needs path and content')
            pure = self._safe_rel(str(item['path']))
            if str(pure) in seen: raise OpError('rejected', 'duplicate path: ' + str(pure))
            seen.add(str(pure)); path = self._resolve_inside(root, pure)
            if not isinstance(item['content'], str):
                raise OpError('rejected', 'content must be text: ' + str(pure))
            data = item['content'].encode('utf-8')
            if len(data) > MAX_FILE_BYTES:
                raise OpError('rejected', 'file too large: ' + str(pure))
            expected = item.get('expected_sha256') or item.get('base_sha256')
            must_not_exist = bool(item.get('must_not_exist') or item.get('expect_absent'))
            if expected and must_not_exist:
                raise OpError('rejected', 'expected_sha256 and must_not_exist conflict: '
                              + str(pure))
            if not expected and not must_not_exist:  # 基準不明の上書きは拒否
                raise OpError('rejected', 'expected_sha256 or must_not_exist is required: '
                              + str(pure))
            if expected and not SHA256_RE.match(str(expected)):
                raise OpError('rejected', 'expected_sha256 must be a SHA-256 hex digest: '
                              + str(pure))
            original = path.read_bytes() if path.is_file() else None
            if must_not_exist and os.path.lexists(path):
                raise OpError('conflict', 'file already exists: ' + str(pure))
            if expected and (_sha256_bytes(original) if original is not None else None) \
                    != str(expected).lower():
                raise OpError('conflict', 'base hash mismatch: ' + str(pure))
            if original is not None:
                rollback_bytes += len(original)
                if rollback_bytes > MAX_ROLLBACK_BYTES:
                    raise OpError('rejected', 'files too large to apply with rollback')
            mode = path.stat().st_mode & 0o777 if original is not None else None
            planned.append((pure, path, data, original, mode))
        applied, created_dirs = [], []
        try:
            for pure, path, data, original, mode in planned:
                missing, cursor = [], path.parent
                while not cursor.exists() and cursor != root:
                    missing.append(cursor); cursor = cursor.parent
                path.parent.mkdir(parents=True, exist_ok=True)
                created_dirs.extend(missing)
                self._resolve_inside(root, pure)  # mkdir後のリンク差し替え再確認
                _atomic_write(path, data, mode=mode)
                applied.append((pure, path, original, mode))
        except BaseException as exc:  # 部分適用ロールバック（逆順に復元・削除）
            errors = []
            for pure, path, original, mode in reversed(applied):
                try:
                    if original is None: path.unlink(missing_ok=True)
                    else: _atomic_write(path, original, mode=mode)
                except Exception as rb_exc:  # 復元失敗は隠さず明示する
                    errors.append('%s: %s' % (pure, rb_exc))
            for directory in sorted(set(created_dirs), key=lambda d: len(d.parts),
                                    reverse=True):
                try: directory.rmdir()  # 空の場合だけ消える
                except OSError: pass
            if errors:
                raise OpError('unknown', 'apply_files failed (%s) and rollback was '
                              'incomplete: %s' % (exc, '; '.join(errors))) from exc
            raise
        return {'worktree_id': worktree_id, 'workspace': name,
                'applied': [{'path': str(p), 'sha256': _sha256_bytes(d)}
                            for p, _, d, _, _ in planned]}

    # §4.5 検査実行・停止（設定内の固定argvプロファイルのみ、任意コマンド拒否）
    def run_checks(self, args, cancel_event=None):
        """設定内の固定argvプロファイルだけを実行する。コマンド指定は拒否。

        POSIXではプロセスグループで起動し、停止時はグループ全体へ
        SIGTERM→猶予→SIGKILL。出力は読み捨てつつ末尾だけ保持する。
        """
        if any(k in args for k in ('command', 'argv', 'cmd', 'shell')):
            raise OpError('rejected', 'arbitrary commands are not accepted; use a profile')
        worktree_id, root, name, _ = self._worktree(args)
        profile_name = str(args.get('profile') or args.get('test_profile') or '')
        profile = self.test_profiles.get(profile_name)
        if profile is None:  # 未定義は「合格」ではなく unavailable
            raise OpError('unavailable', 'unknown test profile: ' + profile_name)
        if isinstance(profile, list): profile = {'argv': profile}
        argv = profile.get('argv')
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) and a for a in argv)):
            raise OpError('unavailable', 'test profile has no fixed argv: ' + profile_name)
        if Path(argv[0]).name.lower() in SHELL_NAMES:
            raise OpError('rejected', 'shell profiles are not permitted')
        timeout = max(1.0, min(float(profile.get('timeout_seconds')
                                     or self.operation_timeout),
                               self.operation_timeout, 3600.0))
        started, kwargs = time.monotonic(), {}
        if os.name == 'posix': kwargs['start_new_session'] = True  # 新プロセスグループ
        elif os.name == 'nt' and hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP'):
            kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            proc = subprocess.Popen(argv, cwd=str(root), env=_clean_env(), shell=False,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    bufsize=0, **kwargs)
        except OSError as exc:
            raise OpError('unavailable', 'cannot run profile: %s' % exc)
        proc._agent_pgid = proc.pid if os.name == 'posix' else None  # リーダー死後用
        proc._agent_stop_lock = threading.Lock()
        sink = {'tail': bytearray(), 'total': 0}
        reader = threading.Thread(target=self._drain_output, args=(proc.stdout, sink),
                                  daemon=True)
        reader.start()
        with self._running_lock: self._running[worktree_id] = proc
        timed_out = cancelled = False
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True; self._stop_process(proc); break
                if time.monotonic() - started > timeout:
                    timed_out = True; self._stop_process(proc); break
                time.sleep(0.05)
            else:  # 本体終了後もグループに子が残っていれば片付ける
                if self._group_alive(proc): self._stop_process(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._stop_process(proc, grace_seconds=0.5); proc.wait(timeout=10)
        finally:
            with self._running_lock: self._running.pop(worktree_id, None)
            reader.join(timeout=2)  # パイプを握る子がいても無限に待たない
            try:
                if proc.stdout is not None: proc.stdout.close()
            except Exception: pass
        log = bytes(sink['tail']).decode('utf-8', errors='replace')
        data = {'worktree_id': worktree_id, 'workspace': name, 'profile': profile_name,
                'exit_code': proc.returncode, 'timed_out': timed_out,
                'duration_seconds': round(time.monotonic() - started, 3),
                'cancelled': cancelled, 'log_excerpt': log[-MAX_LOG_CHARS:],
                'log_truncated': sink['total'] > len(sink['tail'])
                or len(log) > MAX_LOG_CHARS}
        if cancelled:
            return _err('run_checks', 'cancelled', 'checks cancelled') | {'data': data}
        if timed_out:
            return _err('run_checks', 'timeout', 'checks timed out') | {'data': data}
        if proc.returncode != 0:
            return _err('run_checks', 'execution_failed', 'checks failed with exit code %s'
                        % proc.returncode) | {'data': data}
        return _ok('run_checks', data)

    @staticmethod
    def _drain_output(stream, sink):
        """出力を読み捨てつつ末尾 MAX_LOG_BYTES だけ保持する（上限付き）。"""
        if stream is None: return
        read = getattr(stream, 'read1', None) or stream.read
        try:
            while True:
                chunk = read(8192)
                if not chunk: break
                if isinstance(chunk, str): chunk = chunk.encode('utf-8', errors='replace')
                sink['total'] += len(chunk); sink['tail'].extend(chunk)
                overflow = len(sink['tail']) - MAX_LOG_BYTES
                if overflow > 0: del sink['tail'][:overflow]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _group_alive(proc):
        pgid = getattr(proc, '_agent_pgid', None)
        if not pgid or not hasattr(os, 'killpg'): return False
        try:
            os.killpg(pgid, 0); return True
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True

    @classmethod
    def _stop_process(cls, proc, grace_seconds=3.0):
        """POSIXではグループ全体へ SIGTERM→猶予→SIGKILL。Windowsはterminate→kill。"""
        lock = getattr(proc, '_agent_stop_lock', None)
        if lock is not None and not lock.acquire(blocking=False):
            with lock: return  # 別スレッドの停止完了を待つ（二重送信防止）
        try:
            pgid = getattr(proc, '_agent_pgid', None)
            if pgid and hasattr(os, 'killpg'):
                try: os.killpg(pgid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError): pass
                deadline = time.monotonic() + max(0.0, grace_seconds)
                while time.monotonic() < deadline:
                    if proc.poll() is not None and not cls._group_alive(proc): return
                    time.sleep(0.05)
                if proc.poll() is None or cls._group_alive(proc):
                    try: os.killpg(pgid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError): pass
                try: proc.wait(timeout=5)
                except Exception: pass
                return
            try:
                proc.terminate(); proc.wait(timeout=max(0.5, grace_seconds))
            except Exception:
                try: proc.kill(); proc.wait(timeout=5)
                except Exception: pass
        finally:
            if lock is not None: lock.release()

    def cancel_checks(self, args):
        worktree_id = str(args.get('worktree_id') or '')
        with self._running_lock: proc = self._running.get(worktree_id)
        if proc is None or proc.poll() is not None:
            return {'worktree_id': worktree_id, 'stopped': False, 'reason': 'not_running'}
        self._stop_process(proc)
        return {'worktree_id': worktree_id, 'stopped': True}

    # §4.6 差分回収・worktree削除・操作ディスパッチ（未知操作は拒否）
    def collect_diff(self, args):
        worktree_id, root, name, _ = self._worktree(args)
        changed, paths = [], []
        # -z 形式で解析する。非-z形式は日本語ファイル名を8進
        # エスケープして引用符で囲むため、パスが実ファイルと
        # 一致せず差分取得から漏れていた。
        for status, path, orig in self._porcelain_z(root)[:500]:
            if any(is_secret_name(p) for p in PurePosixPath(path).parts): continue
            entry = {'status': status, 'path': path}
            if orig:
                entry['orig_path'] = orig
            changed.append(entry); paths.append(path)
            # rename/copy は旧パスも pathspec に入れないと
            # 差分が新規追加としてしか出ない。
            if orig and not any(is_secret_name(p)
                                for p in PurePosixPath(orig).parts):
                paths.append(orig)
        diff = (self._git(root, 'diff', '--no-ext-diff', 'HEAD', '--', *paths, timeout=120)
                if paths else '')
        return {'worktree_id': worktree_id, 'workspace': name,
                'head': self._git(root, 'rev-parse', 'HEAD').strip(), 'changed': changed,
                'diff': diff[:MAX_DIFF_CHARS], 'diff_truncated': len(diff) > MAX_DIFF_CHARS,
                'diff_sha256': _sha256_bytes(diff.encode('utf-8'))}

    def cleanup_expired_worktrees(self, now=None, exclude_ids=()):
        """保持期限を過ぎたworktreeだけを自動削除する（既定7日）。

        対象は登録表に作成時刻（created_at）があり、期限を超過し、
        検査実行中でなく、変更が残っていないものだけ。削除は
        forceなしの git worktree remove で、dirty なら git が拒否
        して残る。作成時刻不明・配置先外・symlink・ワークスペース
        不明のものは触らない。結果は removed / skipped（理由付き）。
        """
        now = time.time() if now is None else now
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            raise OpError('rejected', 'now must be epoch seconds')
        with self._running_lock:
            running = {wid for wid, proc in self._running.items()
                       if proc.poll() is None}
        registry = self._load_registry()
        removed, skipped, changed = [], [], False
        for worktree_id in sorted(registry):
            entry = registry[worktree_id]
            created = entry.get('created_at')
            if isinstance(created, bool) \
                    or not isinstance(created, (int, float)):
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'created_at_unknown'})
                continue
            if now - created <= self.worktree_retention_days * 86400:
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'within_retention'})
                continue
            if worktree_id in running or worktree_id in set(exclude_ids):
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'active'})
                continue
            path = Path(entry['path'])
            ws_root = self.workspaces.get(entry.get('workspace'))
            if path.is_symlink() or not path.is_dir() \
                    or self.worktree_root.resolve() not in path.resolve().parents \
                    or ws_root is None or not ws_root.is_dir():
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'unavailable'})
                continue
            try:
                # forceなし: 変更が残っていれば git が拒否して残る。
                self._git(ws_root, 'worktree', 'remove', str(path),
                          timeout=300)
            except Exception as exc:
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'remove_failed',
                                'detail': str(exc)[-500:]})
                continue
            if path.exists():
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'remove_failed',
                                'detail': 'still exists after remove'})
                continue
            removed.append(worktree_id)
            del registry[worktree_id]
            changed = True
        if changed:
            self._save_registry(registry)
        return {'removed': removed, 'skipped': skipped,
                'retention_days': self.worktree_retention_days}

    def remove_worktree(self, args):
        worktree_id, path, name, ws_root = self._worktree(args)
        if ws_root is None or not ws_root.is_dir():
            raise OpError('unavailable', 'workspace root missing for worktree')
        git_args = ['worktree', 'remove'] + (['--force'] if args.get('force') else [])
        self._git(ws_root, *(git_args + [str(path)]), timeout=300)
        registry = self._load_registry(); registry.pop(worktree_id, None)
        self._save_registry(registry)
        return {'worktree_id': worktree_id, 'workspace': name, 'removed': True}

    def execute(self, operation, args, cancel_event=None):
        """固定操作を実行し、例外を結果dictへ写像する。未知操作は拒否。"""
        args = args or {}
        if operation not in OPERATIONS:
            return _err(str(operation), 'rejected', 'unknown operation: ' + str(operation))
        if not isinstance(args, dict):
            return _err(operation, 'rejected', 'args must be an object')
        try:
            if operation == 'run_checks':
                return self.run_checks(args, cancel_event=cancel_event)
            return _ok(operation, getattr(self, operation)(args))
        except OpError as exc:
            return _err(operation, exc.kind, str(exc))
        except Exception as exc:  # 想定外も結果として返し、エージェントを落とさない
            return _err(operation, 'execution_failed', '%s: %s' % (type(exc).__name__, exc))
# §5 操作記録（冪等性・再起動復旧。実行済み/不明な操作は再実行しない）
class AgentState:
    """操作IDごとの実行記録。冪等性と再起動復旧の要。

    started のまま残った操作は完了不明なので再実行せず unknown と報告する。
    ファイル破損時は空として読まず、退避＋明示エラーで起動を止める。
    """
    def __init__(self, state_dir):
        self.dir = Path(state_dir).expanduser()
        self.path, self._lock = self.dir / 'agent_state.json', threading.Lock()
        self._data = {'operations': {}}
        _check_corrupt_marker(self.path, 'エージェント状態ファイル')
        if not self.path.exists(): return
        try:
            loaded = json.loads(self.path.read_text(encoding='utf-8'))
        except ValueError:
            _quarantine_corrupt(self.path, 'エージェント状態ファイル')
        except OSError as exc:
            raise StateCorruptError(_corrupt_message(
                'エージェント状態ファイル', '読めません (%s): %s' % (self.path, exc))) from exc
        operations = loaded.get('operations') if isinstance(loaded, dict) else None
        valid = isinstance(operations, dict) and all(
            isinstance(e, dict) and e.get('status') in ('started', 'completed', 'unknown')
            and (e.get('result') is None or isinstance(e.get('result'), dict))
            for e in operations.values())
        if not valid: _quarantine_corrupt(self.path, 'エージェント状態ファイル')
        self._data = loaded

    def _save_locked(self):
        _atomic_write(self.path, json.dumps(self._data, ensure_ascii=False).encode('utf-8'))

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
            if entry: entry['acked'] = True; self._save_locked()

    def unacked_results(self):
        """結果送信が確認できていない操作（再送用。再実行はしない）。"""
        with self._lock:
            return [(op_id, dict(e)) for op_id, e in self._data['operations'].items()
                    if e.get('result') is not None and not e.get('acked')]

    def reconcile(self):
        """起動時照合: started のままの操作を unknown に確定する。"""
        unknown = []
        with self._lock:
            for op_id, entry in self._data['operations'].items():
                if entry.get('status') == 'started':
                    entry.update({'status': 'unknown', 'finished_at': time.time(),
                                  'result': _err(entry.get('operation') or 'unknown',
                                                 'unknown', 'agent restarted during '
                                                 'execution; not re-executed')})
                    unknown.append(op_id)
            if unknown: self._save_locked()
        return unknown
# §6 pollingクライアント（外向きHTTPS・heartbeat・結果再送・更新確認のみ）
class ClientAgent:
    """pollingループ。transport差し替えでテスト可能にしてある。

    transport(method, path, payload) -> dict が既定のHTTPS送信の代わり。
    認証失敗（401/403）では明示ログを出して停止し、通信断は指数バックオフする。
    """
    def __init__(self, config, transport=None, operations=None):
        self.config = config
        self.server_url = validate_server_url(config.get('server_url'))
        self.agent_id, self.token = config.get('agent_id'), config.get('token')
        if not self.agent_id or not self.token:
            raise ValueError('agent_id and token are required')
        self.operations = operations or FixedOperations(config)
        self.state = AgentState(config['state_dir'])
        self.transport = transport or self._https_transport
        self.poll_interval = float(config.get('poll_interval_seconds') or 5)
        self.heartbeat_interval = float(config.get('heartbeat_interval_seconds') or 30)
        self._stop = threading.Event()

    def _https_transport(self, method, path, payload):
        """外向きHTTPSのみ。証明書検証は無効化しない（urllib既定）。"""
        request = urllib.request.Request(
            self.server_url + path, data=json.dumps(payload or {}).encode('utf-8'),
            method=method, headers={'Content-Type': 'application/json',
                                    'Authorization': 'Bearer ' + str(self.token),
                                    'X-Agent-Id': str(self.agent_id),
                                    'X-Agent-Version': AGENT_VERSION,
                                    'X-Protocol-Version': str(PROTOCOL_VERSION)})
        try:
            timeout = float(self.config.get('http_timeout_seconds') or 35)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):  # トークン失効はリトライで直らない
                raise AuthError('HTTP %s: agent authentication failed' % exc.code) from exc
            raise

    def _send_result(self, job, result):
        response = self.transport('POST', '/api/v1/agent/jobs/%s/result' % job['job_id'],
                                  {'lease_id': job.get('lease_id'), 'result': result})
        self.state.mark_acked(job['operation_id'])
        return response

    def flush_unacked(self):
        """未確認の結果を再送する。操作の再実行は決してしない。"""
        sent = 0
        for operation_id, entry in self.state.unacked_results():
            if not entry.get('job_id'): continue
            try:
                self.transport('POST', '/api/v1/agent/jobs/%s/result' % entry['job_id'],
                               {'lease_id': None, 'result': entry['result']})
                self.state.mark_acked(operation_id); sent += 1
            except Exception as exc:
                if _is_auth_error(exc): raise AuthError(str(exc)) from exc
                break  # 通信できない間は次のpoll周期に回す
        return sent

    def handle_job(self, job):
        """1ジョブを処理する。実行済み・不明な操作は再実行しない。"""
        operation_id, operation = str(job['operation_id']), job['operation']
        entry = self.state.get(operation_id)
        if entry is not None and entry.get('result') is not None:
            self._send_result(job, entry['result'])  # 記録済み結果を返すだけ
            return entry['result']
        if entry is not None and entry.get('status') == 'started':
            result = _err(operation, 'unknown',
                          'previous execution state unknown; not re-executed')
            self.state.record_result(operation_id, result, status='unknown')
            self._send_result(job, result)
            return result
        # 実行前に started を記録する。これが再起動時の二重実行防止になる。
        self.state.record_started(operation_id, job['job_id'], operation)
        cancel_event = threading.Event()
        heartbeat = threading.Thread(target=self._heartbeat_loop,
                                     args=(job, cancel_event), daemon=True)
        try:
            self.transport('POST', '/api/v1/agent/jobs/%s/running' % job['job_id'],
                           {'lease_id': job.get('lease_id')})
        except Exception as exc:
            if _is_auth_error(exc):  # 失効していたら実行を始めない
                cancel_event.set(); raise AuthError(str(exc)) from exc
            pass  # running報告失敗で操作は止めない（lease延長はheartbeatで）
        heartbeat.start()
        try:
            result = self.operations.execute(operation, job.get('args') or {},
                                             cancel_event=cancel_event)
        finally:
            cancel_event.set()  # heartbeat停止の合図を兼ねる
            heartbeat.join(timeout=2)
        self.state.record_result(operation_id, result)
        try:
            self._send_result(job, result)
        except Exception as exc:
            if _is_auth_error(exc): raise AuthError(str(exc)) from exc
            pass  # 未確認として残り、flush_unacked / 再配送で再送される
        return result

    def _heartbeat_loop(self, job, cancel_event):
        """実行中のheartbeat。キャンセル要求を受けたら実行側へ伝える。

        cancel_event は「キャンセル要求」と「heartbeat停止」の両方に使うため、
        実行側が見るのは run_checks のみ（他操作は短時間で終わる前提）。
        認証失敗時は明示ログを出し、pollingと実行中checksを止める。
        """
        while not cancel_event.wait(self.heartbeat_interval):
            try:
                response = self.transport(
                    'POST', '/api/v1/agent/heartbeat',
                    {'job_id': job['job_id'], 'lease_id': job.get('lease_id'),
                     'agent_version': AGENT_VERSION})
            except Exception as exc:
                if _is_auth_error(exc):
                    _log_auth_stop(exc); self._stop.set(); cancel_event.set(); return
                continue
            if response.get('cancel_requested'):
                cancel_event.set(); return

    def run_once(self, wait_seconds=0):
        """1回pollして、ジョブがあれば処理する。処理したら True。"""
        response = self.transport('POST', '/api/v1/agent/poll',
                                  {'wait_seconds': wait_seconds,
                                   'agent_version': AGENT_VERSION})
        if not response.get('job'): return False
        self.handle_job(response['job'])
        return True

    def run_forever(self):
        """常駐ループ。再起動照合→未確認結果の再送→pollを繰り返す。

        認証失敗は明示ログを出して停止し、通信断は指数バックオフで再試行する。
        """
        self.state.reconcile()
        backoff = self.poll_interval
        while not self._stop.is_set():
            try:
                self.flush_unacked()
                handled = self.run_once(wait_seconds=25)
                backoff = self.poll_interval
                if not handled: self._stop.wait(self.poll_interval)
            except Exception as exc:
                if _is_auth_error(exc):
                    _log_auth_stop(exc); self._stop.set(); break
                self._stop.wait(backoff)  # 通信断では指数的に待つ
                backoff = min(backoff * 2, 300)

    def stop(self): self._stop.set()

    def check_update(self, fetcher=None):
        """最新バージョンを確認するだけ。署名なし自動更新はしない。"""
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
        result['update_available'] = (bool(latest)
                                      and _version_tuple(latest) > _version_tuple(AGENT_VERSION))
        return result
# §7 CLI・自己診断（_version_tuple は §6 の更新確認の補助）
def _version_tuple(version):
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r'[.\-+]', str(version)))

def self_test(config=None):
    """実サーバー不要の自己診断。固定操作を1件ローカル実行して結果を返す。"""
    if config and (config.get('workspaces') or config.get('allowed_roots')):
        return FixedOperations(config).execute('probe', {})
    with tempfile.TemporaryDirectory(prefix='agent-self-test-') as tmp:
        root = Path(tmp) / 'workspace'; root.mkdir()
        (root / 'hello.txt').write_text('hello from self-test\n', encoding='utf-8')
        config = {'workspaces': {'selftest': str(root)},
                  'worktree_root': str(Path(tmp) / 'worktrees'),
                  'state_dir': str(Path(tmp) / 'state')}
        return FixedOperations(config).execute(
            'read_files', {'workspace': 'selftest', 'files': ['hello.txt']})

def main(argv=None):
    parser = argparse.ArgumentParser(description='Local AI Studio client agent (C方式)')
    parser.add_argument('--config', help='設定ファイル（JSON）のパス')
    parser.add_argument('--self-test', action='store_true',
                        help='固定操作を1件ローカル実行して結果を表示する')
    parser.add_argument('--check-update', action='store_true',
                        help='バージョン確認のみ（自動更新はしない）')
    parser.add_argument('--once', action='store_true', help='1回だけpollして終了する')
    args = parser.parse_args(argv)
    config = load_config(args.config) if args.config else None
    if args.self_test:
        result = self_test(config)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result['ok'] else 1
    if config is None: parser.error('--config is required')
    agent = ClientAgent(config)
    if args.check_update:
        print(json.dumps(agent.check_update(), ensure_ascii=False, indent=1)); return 0
    if args.once:
        agent.state.reconcile(); agent.flush_unacked(); agent.run_once(wait_seconds=0)
        return 0
    agent.run_forever()
    return 0

if __name__ == '__main__':
    sys.exit(main())
