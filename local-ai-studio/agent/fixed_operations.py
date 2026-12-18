"""固定操作の実行部（対象PC側。任意シェル不可、固定argvのみ）。

コマンド実行・ファイル書込はこのモジュールの FixedOperations 内だけに
閉じる。プロセスツリー停止は process_tree.py、共通定数・例外は
agent_common.py を使う。配布時は zipapp へ同梱する。
"""
import hashlib, json, os, platform, re, shutil, subprocess, threading, time
from pathlib import Path, PurePosixPath
try:
    from .agent_common import (  # noqa: F401  (再輸出ではなく内部利用)
        AGENT_VERSION, DEFAULT_EXTS, DENY_NAMES, MAX_DIFF_CHARS,
        MAX_FILE_BYTES, MAX_FILES_PER_OP, MAX_LIST_FILES, MAX_LOG_BYTES,
        MAX_LOG_CHARS, MAX_READ_TOTAL_BYTES, MAX_ROLLBACK_BYTES, OPERATIONS, OpError,
        PROTOCOL_VERSION, SHA256_RE, SHA_RE, SHELL_NAMES, SPECIAL_NAMES,
        StateCorruptError, WORKTREE_ID_RE, _atomic_write, _check_corrupt_marker,
        _clean_env, _err, _ok, _quarantine_corrupt, _sha256_bytes,
        is_secret_name, mask_secrets)
    from . import process_tree as _ptree
except ImportError:
    from agent_common import (  # noqa: F401
        AGENT_VERSION, DEFAULT_EXTS, DENY_NAMES, MAX_DIFF_CHARS,
        MAX_FILE_BYTES, MAX_FILES_PER_OP, MAX_LIST_FILES, MAX_LOG_BYTES,
        MAX_LOG_CHARS, MAX_READ_TOTAL_BYTES, MAX_ROLLBACK_BYTES, OPERATIONS, OpError,
        PROTOCOL_VERSION, SHA256_RE, SHA_RE, SHELL_NAMES, SPECIAL_NAMES,
        StateCorruptError, WORKTREE_ID_RE, _atomic_write, _check_corrupt_marker,
        _clean_env, _err, _ok, _quarantine_corrupt, _sha256_bytes,
        is_secret_name, mask_secrets)
    import process_tree as _ptree
try:
    from .fixed_operations_checks import FixedOperationsChecksMixin
except ImportError:
    from fixed_operations_checks import FixedOperationsChecksMixin
# §4 固定操作の実行部（コマンド実行・ファイル書込はこのクラス内だけに閉じる）
class FixedOperations(FixedOperationsChecksMixin):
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
        try:
            proc, guard = _ptree.spawn_with_tree_guard(
                argv, {'cwd': str(cwd), 'env': _clean_env(), 'shell': False,
                       'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE,
                       'text': True, 'encoding': 'utf-8',
                       'errors': 'replace'})
        except OSError as exc:
            raise OpError('unavailable', 'cannot run %s: %s' % (argv[0], exc))
        except _ptree.JobObjectError as exc:
            # 再開できず止めた場合は成功扱いにせず明示エラーにする。
            raise OpError('unavailable', 'cannot run %s: %s' % (argv[0], exc))
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            guard.stop(proc, grace_seconds=1.0)  # 孫プロセスまで止める
            try:
                proc.communicate(timeout=2)  # 孫がパイプを握っても待たない
            except subprocess.TimeoutExpired:
                for stream in (proc.stdout, proc.stderr):
                    try:
                        if stream is not None: stream.close()
                    except Exception: pass
                try: proc.wait(timeout=2)
                except Exception: pass
            raise OpError('timeout', 'command timed out: ' + argv[0]
                          + (' (%s)' % guard.warning if guard.warning else ''))
        finally:
            guard.close()  # Job ハンドル後始末（残った孫も止まる）
        completed = subprocess.CompletedProcess(argv, proc.returncode, out, err)
        completed._agent_process_tree = guard.info()  # フォールバック明示用
        return completed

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
        # 一覧はカーソルで続きを取得できる。応答上限は探索全体の
        # 打切りではなく、total と next_cursor で続き位置を明示する。
        limit = args.get('limit', MAX_LIST_FILES)
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_FILES:
            raise OpError('rejected', 'limit must be an int in 1..%d'
                          % MAX_LIST_FILES)
        cursor = args.get('cursor')
        try:
            offset = int(cursor) if cursor is not None else 0
        except (TypeError, ValueError):
            raise OpError('rejected', 'cursor is invalid')
        if offset < 0:
            raise OpError('rejected', 'cursor is invalid')
        files = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.')
                                 and not is_secret_name(d)
                                 and not (Path(dirpath) / d).is_symlink())
            for filename in sorted(filenames):
                if filename.startswith('.') or is_secret_name(filename): continue
                if Path(filename).suffix.lower() not in self.exts \
                        and filename not in SPECIAL_NAMES: continue
                files.append(prefix + (Path(dirpath) / filename).relative_to(base).as_posix())
        files.sort()
        page = files[offset:offset + limit]
        next_offset = offset + len(page)
        return {'workspace': name, 'files': page, 'total': len(files),
                'next_cursor': (str(next_offset)
                                if next_offset < len(files) else None),
                'truncated': next_offset < len(files)}

    def _read_root(self, args):
        # worktree_id 指定時はその中を、無ければワークスペースを読む。
        if args.get('worktree_id'):
            _, root, name, _ = self._worktree(args)
            return name, root
        return self._workspace_root(args)

    def read_file_page(self, args):
        # バイト単位ページ取得。全文SHAと続き位置を明示し、大きな
        # ファイルの中間・末尾も取得できる（SSH側と同等）。
        name, root = self._read_root(args)
        pure = self._safe_rel(str(args.get('path') or ''))
        path = self._resolve_inside(root, pure)
        if not path.is_file():
            raise OpError('not_found', 'file missing: ' + str(pure))
        offset = args.get('offset_bytes', 0)
        limit = args.get('limit_bytes', 16384)
        if type(offset) is not int or offset < 0:
            raise OpError('rejected', 'offset_bytes must be a non-negative int')
        if type(limit) is not int or not 1 <= limit <= MAX_FILE_BYTES:
            raise OpError('rejected', 'limit_bytes must be an int in 1..%d'
                          % MAX_FILE_BYTES)
        data = path.read_bytes()
        chunk = data[offset:offset + limit]
        # UTF-8文字を途中で切らない。末尾の不完全列は次ページへ送る。
        text = chunk.decode('utf-8', errors='ignore')
        consumed = len(text.encode('utf-8'))
        if consumed == 0 and chunk:
            consumed = len(chunk)
            text = chunk.decode('utf-8', errors='replace')
        next_offset = offset + consumed
        return {'workspace': name, 'path': str(pure), 'text': text,
                'offset_bytes': offset, 'next_offset': (
                    next_offset if next_offset < len(data) else None),
                'file_size': len(data), 'sha256': _sha256_bytes(data),
                'truncated': next_offset < len(data)}

    def search_text(self, args):
        # リテラル全文検索。一致行・バイト位置・続きカーソルを返す。
        name, root = self._read_root(args)
        terms = args.get('terms')
        if (not isinstance(terms, list) or not terms or len(terms) > 10
                or any(not isinstance(t, str) or not t or len(t) > 200
                       for t in terms)):
            raise OpError('rejected', 'terms must be 1..10 non-empty strings')
        max_hits = args.get('max_hits', 50)
        if type(max_hits) is not int or not 1 <= max_hits <= 200:
            raise OpError('rejected', 'max_hits must be an int in 1..200')
        cursor = args.get('cursor')
        try:
            skip = int(cursor) if cursor is not None else 0
        except (TypeError, ValueError):
            raise OpError('rejected', 'cursor is invalid')
        if skip < 0:
            raise OpError('rejected', 'cursor is invalid')
        listed = self.list_files({**args, 'limit': MAX_LIST_FILES})
        paths = list(listed['files'])
        while listed['next_cursor'] is not None:
            listed = self.list_files(
                {**args, 'limit': MAX_LIST_FILES,
                 'cursor': listed['next_cursor']})
            paths.extend(listed['files'])
        hits, seen = [], 0
        for rel in paths:
            try:
                path = self._resolve_inside(root, PurePosixPath(rel))
                data = path.read_bytes()
            except (OpError, OSError):
                continue
            if len(data) > MAX_FILE_BYTES:
                continue
            text = data.decode('utf-8', errors='replace')
            byte_pos = 0
            for line_no, line in enumerate(text.splitlines(), 1):
                for term in terms:
                    start = line.find(term)
                    if start < 0:
                        continue
                    seen += 1
                    if seen <= skip:
                        continue
                    if len(hits) < max_hits:
                        hits.append({
                            'path': rel, 'line': line_no, 'term': term,
                            'byte_offset': byte_pos + len(
                                line[:start].encode('utf-8')),
                            'excerpt': mask_secrets(line.strip())[:200]})
                byte_pos += len(line.encode('utf-8')) + 1
        next_cursor = (str(skip + len(hits))
                       if seen > skip + len(hits) else None)
        return {'workspace': name, 'hits': hits, 'total_hits': seen,
                'next_cursor': next_cursor,
                'truncated': next_cursor is not None}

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
