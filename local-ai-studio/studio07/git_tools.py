"""Git tools for MCP on a registered workspace repository.

The default instance serves the Local AI Studio repository itself; other
instances serve workspaces registered locally in development.workspaces.

Read (status, log, diff), commit of explicitly listed changed files, and fetch /
fast-forward-only pull of the configured upstream. No push, reset, checkout, branch
or amend. Fetch and pull need their own opt-in (development.allow_git_pull). Secret files are refused by path, and the content of
files to be committed is checked for the actual key values before anything is staged.
Every output is redacted for those key values as well.
"""
import os
import shutil
import subprocess
import threading
from pathlib import Path, PurePosixPath

DENY_PARTS = {'.git', 'runtime', 'backup', 'ollama', '.venv', 'secrets', '.localai-work', '__pycache__'}
DENY_NAMES = {'api-key.txt'}
DENY_SUFFIXES = ('.sqlite3', '.sqlite3-wal', '.sqlite3-shm', '.sqlite3-journal', '.pem', '.key', '.pfx', '.p12')
MAX_PATHS = 50
MAX_SCAN_BYTES = 5 * 1024 * 1024
TRAILER = 'Via: Local AI Studio MCP'


class GitTools:
    def __init__(self, root, config, secret_files, workspace=None):
        self.root = Path(root).resolve()
        self.workspace = workspace
        self.config = config
        self.secret_files = secret_files  # callable -> iterable of Paths holding keys
        self.exe = shutil.which('git')
        self.lock = threading.Lock()

    # --- settings ------------------------------------------------------------------
    def settings(self):
        dev = self.config.get('development', {})
        return bool(dev.get('git_tools', False)), bool(dev.get('allow_git_commit', False))

    def pull_enabled(self):
        return bool(self.config.get('development', {}).get('allow_git_pull', False))

    def require(self, commit=False, pull=False):
        enabled, allow_commit = self.settings()
        if not enabled:
            raise ValueError('Git tools are disabled (config.json development.git_tools)')
        if commit and not allow_commit:
            raise ValueError('Git commit is disabled (config.json development.allow_git_commit)')
        if pull and not self.pull_enabled():
            raise ValueError('Git fetch/pull is disabled (config.json development.allow_git_pull)')
        if not self.exe:
            raise ValueError('git executable not found')

    # --- helpers -------------------------------------------------------------------
    def run(self, *args, check=True, timeout=30):
        env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0', 'LC_ALL': 'C.UTF-8'}
        result = subprocess.run([self.exe, '-C', str(self.root), '-c', 'core.quotepath=false', *args],
                                capture_output=True, env=env, timeout=timeout)
        out = result.stdout.decode('utf-8', 'replace')
        if check and result.returncode:
            raise ValueError('git ' + args[0] + ' failed: ' + self.redact(result.stderr.decode('utf-8', 'replace'))[:800])
        return out

    def secrets(self):
        values = set()
        for path in self.secret_files():
            try:
                text = Path(path).read_text(encoding='utf-8-sig').strip()
            except (OSError, UnicodeDecodeError):
                continue
            for value in (text, text.removeprefix('Bearer ').strip()):
                if len(value) >= 16:
                    values.add(value)
        return values

    def redact(self, text):
        for value in self.secrets():
            text = text.replace(value, '<redacted>')
        return text

    @staticmethod
    def denied(path):
        p = PurePosixPath(path)
        name = p.name.lower()
        return (any(part.lower() in DENY_PARTS for part in p.parts) or name in DENY_NAMES
                or name.endswith(DENY_SUFFIXES) or name.startswith('.env'))

    def check_path(self, path):
        if not isinstance(path, str) or not path or len(path) > 400:
            raise ValueError('Each path must be a non-empty string')
        clean = path.replace('\\', '/')
        p = PurePosixPath(clean)
        if p.is_absolute() or ':' in clean or clean.startswith('-') or any(part in ('', '.', '..') for part in p.parts):
            raise ValueError('Paths must be relative to the repository, without ".." or options: ' + path)
        if self.denied(clean):
            raise ValueError('Refusing secret, runtime or generated file: ' + path)
        return str(p)

    def changed(self):
        """Paths with changes (including untracked, not ignored) from porcelain -z."""
        raw = self.run('status', '--porcelain=v1', '-z', '--untracked-files=all')
        items = raw.split('\0')
        paths, i = set(), 0
        while i < len(items):
            entry = items[i]
            if len(entry) > 3:
                paths.add(entry[3:])
                if entry[0] in 'RC':
                    i += 1
                    if i < len(items) and items[i]:
                        paths.add(items[i])
            i += 1
        return paths

    # --- tools ---------------------------------------------------------------------
    def status(self):
        self.require()
        with self.lock:
            out = self.run('status', '--short', '--branch', '--untracked-files=all')
        return {'workspace': self.workspace, 'repository': str(self.root), 'status': self.redact(out)[:20000]}

    def log(self, limit=20, path=None):
        self.require()
        limit = max(1, min(50, int(limit)))
        args = ['log', f'-n{limit}', '--date=iso-strict', '--format=%h %ad %an%n    %s']
        if path:
            args += ['--', self.check_path(path)]
        with self.lock:
            out = self.run(*args)
        return {'log': self.redact(out)}

    def diff(self, paths=None, staged=False, commit=None, offset=0, limit=12000):
        self.require()
        offset = max(0, int(offset))
        limit = max(1000, min(20000, int(limit)))
        if commit is not None:
            if not isinstance(commit, str) or not commit.isalnum() or not 4 <= len(commit) <= 40:
                raise ValueError('commit must be a hex commit id')
            args = ['show', '--stat', '--patch', '--no-color', '--format=%H%n%an %ad%n%n%B', commit]
        else:
            args = ['diff', '--no-color'] + (['--cached'] if staged else [])
        if paths:
            if not isinstance(paths, list) or len(paths) > MAX_PATHS:
                raise ValueError(f'paths must be a list of at most {MAX_PATHS}')
            args += ['--'] + [self.check_path(p) for p in paths]
        with self.lock:
            out = self.redact(self.run(*args))
        return {'total_chars': len(out), 'offset': offset, 'text': out[offset:offset + limit],
                'next_offset': offset + limit if offset + limit < len(out) else None}

    def fetch(self):
        """Fetch the configured remote (no remote/branch arguments accepted)."""
        self.require(pull=True)
        with self.lock:
            before = self.run('rev-parse', '--short', 'HEAD').strip()
            out = self.run('fetch', '--prune', timeout=120)
            status = self.run('status', '--short', '--branch', '--untracked-files=all')
        return {'workspace': self.workspace, 'repository': str(self.root), 'head': before,
                'fetch': self.redact(out)[:4000], 'status': self.redact(status)[:20000]}

    def pull(self):
        """Fast-forward-only pull of the current branch upstream.

        Refused unless the working tree is completely clean (no staged, unstaged
        or untracked changes), so a pull can never overwrite local work. No
        remote, branch or option arguments are accepted.
        """
        self.require(pull=True)
        with self.lock:
            dirty = sorted(self.changed())
            if dirty:
                raise ValueError('Working tree is not clean; refusing to pull. Changed: '
                                 + ', '.join(dirty[:20]))
            upstream = self.run('rev-parse', '--abbrev-ref', '--symbolic-full-name',
                                '@{upstream}', check=False).strip()
            if not upstream or upstream.startswith('@{'):
                raise ValueError('Current branch has no upstream; refusing to pull')
            before = self.run('rev-parse', 'HEAD').strip()
            out = self.run('pull', '--ff-only', timeout=120)
            after = self.run('rev-parse', 'HEAD').strip()
            status = self.run('status', '--short', '--branch', '--untracked-files=all')
        return {'workspace': self.workspace, 'repository': str(self.root), 'upstream': upstream,
                'before': before, 'after': after, 'updated': before != after,
                'pull': self.redact(out)[:4000], 'status': self.redact(status)[:20000]}

    def commit(self, paths, message):
        self.require(commit=True)
        if not isinstance(message, str) or not message.strip() or len(message) > 4000:
            raise ValueError('message must be 1–4000 characters')
        if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_PATHS:
            raise ValueError(f'paths must list 1–{MAX_PATHS} changed files')
        wanted = sorted({self.check_path(p) for p in paths})
        with self.lock:
            changed = self.changed()
            missing = [p for p in wanted if p not in changed]
            if missing:
                raise ValueError('Not a changed or untracked (non-ignored) file: ' + ', '.join(missing))
            values = self.secrets()
            for rel in wanted:
                file = self.root / rel
                if file.is_file():
                    if file.stat().st_size > MAX_SCAN_BYTES:
                        raise ValueError('File too large to commit via MCP: ' + rel)
                    data = file.read_bytes().decode('utf-8', 'replace')
                    if any(value in data for value in values):
                        raise ValueError('Refusing to commit: a key value appears in ' + rel)
            self.run('add', '-A', '--', *wanted)
            self.run('commit', '-q', '-m', message.strip() + '\n\n' + TRAILER, '--only', '--', *wanted)
            head = self.run('show', '--stat', '--format=%H%n%s', 'HEAD')
        return {'committed': True, 'summary': self.redact(head)[:6000]}
