"""Git tools for MCP on a registered workspace repository.

The default instance serves the Local AI Studio repository itself; other
instances serve workspaces registered locally in development.workspaces.

Read (status, log, diff), commit of explicitly listed changed files, and fetch /
fast-forward-only pull of the configured upstream, and push of the current
branch to that upstream. No reset, checkout, branch or amend, and never a
force push. Fetch/pull need development.allow_git_pull; push needs the
separate development.allow_git_push plus confirm=true. Secret files are refused by path, and the content of
files to be committed is checked for the actual key values before anything is staged.
Every output is redacted for those key values as well.

All paths accepted and returned are relative to the workspace root given here,
which may be a subdirectory of the repository (e.g. workspace self =
local-ai-studio/ inside the project repository). Git porcelain output is
repository-relative regardless of the working directory, so changed-path
verification converts between the two bases instead of comparing them
directly (that mismatch was the git_commit path-resolution bug).
"""
# 登録済みワークスペースのリポジトリに対する、範囲を絞ったGit操作。
# 読み取り（status/log/diff）、明示列挙ファイルだけのcommit、設定済み
# upstreamへのfetchとfast-forward限定pull、現在ブランチのupstreamへの
# push（force禁止・confirm必須）を提供する。
# reset・checkout・branch操作・amend は意図的に持たない。
# 各操作はローカル設定の個別許可（権限ゲート）を通過した場合だけ動く。
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path, PurePosixPath

# パス単位の拒否リスト。実行時データ・鍵・DB・候補作業領域は、
# 読み取り対象としてもコミット対象としても扱わない。
DENY_PARTS = {'.git', 'runtime', 'backup', 'ollama', '.venv', 'secrets', '.localai-work', '__pycache__', '.ssh'}
# config.local.json はユーザ設定(SSH対象・許可フラグ等)の置き場で、
# .gitignore が無い外部ワークスペースでも誤コミット・誤読取させない。
DENY_NAMES = {'api-key.txt', 'config.local.json'}
DENY_SUFFIXES = ('.sqlite3', '.sqlite3-wal', '.sqlite3-shm', '.sqlite3-journal', '.pem', '.key', '.pfx', '.p12', '.db', '.sqlite', '.local.json')
# 1回に扱うパス数と、秘密混入スキャンの対象サイズに上限を置く。
# 大量指定や巨大ファイルで検査をすり抜けたり固まったりするのを防ぐ。
MAX_PATHS = 50
MAX_SCAN_BYTES = 5 * 1024 * 1024
TRAILER = 'Via: Local AI Studio MCP'


# GitTools 構築前にワークスペースをリポジトリトップレベルへ正規化する。
# ワークスペースがリポジトリのサブディレクトリ（self =
# local-ai-studio/ 等）の場合、そのまま root にすると cwd 基準の
# pathspec とリポジトリ相対の porcelain 出力が混ざり commit 検証が
# 失敗しうる。トップレベルを root、ワークスペース自体を
# workspace_root として渡し、パス入出力はワークスペース相対のまま
# git 実行だけトップレベル基準に揃える。git リポジトリでない場合は
# 正規化せず従来どおり渡す（操作時のエラーで明示される）。
def repo_toplevel(root):
    exe = shutil.which('git')
    if not exe:
        return None
    try:
        result = subprocess.run(
            [exe, '-C', str(root), 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return Path(result.stdout.strip()).resolve()


def make_git_tools(root, config, secret_files, workspace=None):
    root = Path(root).resolve()
    top = repo_toplevel(root)
    if top is None or not root.is_relative_to(top):
        return GitTools(root, config, secret_files, workspace=workspace)
    return GitTools(top, config, secret_files, workspace=workspace,
                    workspace_root=root)


# 1インスタンス＝1リポジトリ。secret_files は鍵ファイル所在を返す
# 呼び出し可能オブジェクトで、中身の読み取りは必要な場面に限定する。
# lock は同一リポジトリへの並行git実行による競合・破損を避けるため。
class GitTools:
    def __init__(self, root, config, secret_files, workspace=None,
                 workspace_root=None):
        # root はリポジトリトップレベルへ正規化済みの前提
        # （integration.make_git_tools が rev-parse で確定する）。
        # workspace_root はワークスペース自体の場所で、トップレベル
        # 配下のサブディレクトリでありうる。パス入出力は従来どおり
        # ワークスペース相対、git 実行はトップレベル基準で行う。
        # 以前はサブディレクトリをそのまま root にしていたため、
        # cwd 基準の pathspec とリポジトリ相対の porcelain 出力が
        # 混ざり、環境によって commit 検証が失敗していた。
        self.root = Path(root).resolve()
        self.workspace_root = (Path(workspace_root).resolve()
                               if workspace_root else self.root)
        self.workspace = workspace
        self.config = config
        self.secret_files = secret_files  # callable -> iterable of Paths holding keys
        self.exe = shutil.which('git')
        self.lock = threading.Lock()
        self._prefix_cache = None

    # --- settings ------------------------------------------------------------------
    # 読み取り許可とcommit許可は別フラグ。閲覧だけ許して書き込みは
    # 閉じる、という段階的な権限付与ができるように分けてある。
    def settings(self):
        dev = self.config.get('development', {})
        return bool(dev.get('git_tools', False)), bool(dev.get('allow_git_commit', False))

    def pull_enabled(self):
        return bool(self.config.get('development', {}).get('allow_git_pull', False))

    # pushは外向きのためpullとは別ゲート。キー不在（配布configに
    # 未記載）も含め、明示的にtrueでなければ無効として扱う。
    def push_enabled(self):
        return bool(self.config.get('development', {}).get('allow_git_push', False))

    # 全操作の共通ゲート。fetch/pull はさらに専用許可を要求する
    # （外部ネットワークと作業ツリー更新を伴うため）。
    # git実行ファイルが無ければ、失敗を装わず明示的にエラーにする。
    def require(self, commit=False, pull=False, push=False):
        enabled, allow_commit = self.settings()
        if not enabled:
            raise ValueError('Git tools are disabled (config.json development.git_tools)')
        if commit and not allow_commit:
            raise ValueError('Git commit is disabled (config.json development.allow_git_commit)')
        if pull and not self.pull_enabled():
            raise ValueError('Git fetch/pull is disabled (config.json development.allow_git_pull)')
        if push and not self.push_enabled():
            raise ValueError('Git push is disabled (config.json development.allow_git_push)')
        if not self.exe:
            raise ValueError('git executable not found')

    # --- helpers -------------------------------------------------------------------
    # gitはシェルを介さずargv配列で実行し、引数注入の余地をなくす。
    # GIT_TERMINAL_PROMPT=0 で認証待ちの対話停止を防ぎ、失敗時は
    # stderrを秘匿処理してから短く返す（鍵の漏洩防止）。
    def run(self, *args, check=True, timeout=30):
        env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0', 'LC_ALL': 'C.UTF-8'}
        result = subprocess.run([self.exe, '-C', str(self.root), '-c', 'core.quotepath=false', *args],
                                capture_output=True, env=env, timeout=timeout)
        out = result.stdout.decode('utf-8', 'replace')
        if check and result.returncode:
            raise ValueError('git ' + args[0] + ' failed: ' + self.redact(result.stderr.decode('utf-8', 'replace'))[:800])
        return out

    # .env 形式（KEY=value の行集合）から個別の値を取り出す。ファイル全体を
    # 1つの秘密として扱うと、個別キーが単独で diff 等に現れたときに
    # 置換もコミット拒否も効かず漏れる。export 前置・引用符・行末コメント
    # （空白の後の #）は dotenv の通常の書き方として剥がす。
    @staticmethod
    def _env_values(text):
        values = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            if line.startswith('export '):
                line = line[len('export '):].lstrip()
            _, _, value = line.partition('=')
            value = value.strip()
            if value[:1] in ('\'', '"') and value.find(value[0], 1) > 0:
                # 引用符付き（後ろにコメントが続く形も含む）は中身だけ取る。
                value = value[1:value.find(value[0], 1)]
            else:
                # 引用符なしの値では「空白+#」以降はコメント。
                for sep in (' #', '\t#'):
                    if sep in value:
                        value = value.split(sep, 1)[0].rstrip()
            if value:
                values.append(value)
        return values

    # 鍵ファイルから実際の鍵値を集める。短すぎる値は通常文字列との
    # 誤一致で出力を壊すため対象外（16文字未満は秘匿対象にしない）。
    # 読めないファイルは無視するが、パス単位の拒否は別途効いている。
    # .env は個別値を、それ以外（api-key.txt 等）はファイル全体を対象にする。
    def secrets(self):
        values = set()
        for path in self.secret_files():
            path = Path(path)
            try:
                text = path.read_text(encoding='utf-8-sig').strip()
            except (OSError, UnicodeDecodeError):
                continue
            if path.name.lower().startswith('.env'):
                candidates = self._env_values(text)
            else:
                candidates = [text]
            for value in candidates:
                for candidate in (value, value.removeprefix('Bearer ').strip()):
                    if len(candidate) >= 16:
                        values.add(candidate)
        return values

    # 外部へ返す全出力に鍵値の置換をかける。diffやログに偶然混ざった
    # 鍵がMCP応答経由で漏れる経路を、出口で一括して塞ぐ。
    def redact(self, text):
        for value in self.secrets():
            text = text.replace(value, '<redacted>')
        return text

    @staticmethod
    def denied(path):
        p = PurePosixPath(path)
        name = p.name.lower()
        return (any(part.lower() in DENY_PARTS for part in p.parts) or name in DENY_NAMES
                or name.endswith(DENY_SUFFIXES) or name.startswith('.env')
                or name in ('credentials', 'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa')
                or name.startswith(('credentials.', 'id_rsa.', 'id_ed25519.', 'id_ecdsa.', 'id_dsa.')))

    # --- diff の秘密保護 ---------------------------------------------------
    # paths 明示時は check_paths が拒否対象を弾くが、commit 指定・paths
    # 省略時はコミット全体が対象になり、過去に誤って混入した拒否対象
    # ファイル(.env・config.local.json・鍵・DB 等)の中身まで表示されて
    # しまう。既知の鍵値 redact だけでは未知の秘密は守れないため、
    # diff 出力のファイル単位セクションで a/b 両側のパスを denied() に
    # 照合し、該当セクションは本文ごと伏せる。作業ツリー/staged 差分
    # (paths 省略)にも同じ後処理を適用する。
    @classmethod
    def _stat_denied(cls, path):
        # --stat の rename 表記 'old => new' / 'dir/{old => new}/file' は
        # 両側を候補にして、どちらかが拒否対象なら伏せる。
        path = path.strip().strip('"')
        candidates = [path]
        brace = re.search(r'\{([^{}]*) => ([^{}]*)\}', path)
        if brace:
            candidates = [path[:brace.start()] + brace.group(i)
                          + path[brace.end():] for i in (1, 2)]
        elif ' => ' in path:
            candidates = path.split(' => ')
        return any(cls.denied(c.strip().strip('"'))
                   for c in candidates if c.strip())

    @classmethod
    def _section_denied(cls, section):
        paths = []
        first = section[0].rstrip('\r\n')
        if first.startswith('diff --cc '):
            paths.append(first[len('diff --cc '):].strip())
        elif first.startswith('diff --combined '):
            paths.append(first[len('diff --combined '):].strip())
        else:
            rest = first[len('diff --git '):].strip().strip('"')
            if rest.startswith('a/'):
                # パスに空白があると a/b の境界は曖昧なため、これは補助。
                # 主判定は下の ---/+++ と rename/copy 行で行う。
                idx = rest.rfind(' b/')
                if idx > 0:
                    paths += [rest[2:idx], rest[idx + 3:]]
                else:
                    paths.append(rest[2:])
        for line in section[1:]:
            if line.startswith('@@'):
                break
            stripped = line.rstrip('\r\n')
            matched = False
            for prefix in ('--- ', '+++ '):
                if stripped.startswith(prefix):
                    target = stripped[len(prefix):].strip().strip('"')
                    if target[:2] in ('a/', 'b/'):
                        target = target[2:]
                    paths.append(target)
                    matched = True
                    break
            if matched:
                continue
            for prefix in ('rename from ', 'rename to ',
                           'copy from ', 'copy to '):
                if stripped.startswith(prefix):
                    paths.append(stripped[len(prefix):].strip().strip('"'))
                    break
            else:
                binary = re.match(
                    r'Binary files (?:a/(.*)|/dev/null) and '
                    r'(?:b/(.*)|/dev/null) differ', stripped)
                if binary:
                    paths += [g for g in binary.groups() if g]
        return any(cls.denied(p) for p in paths if p and p != '/dev/null')

    @classmethod
    def _hide_denied_diff(cls, text):
        out, section, in_stat = [], None, False

        def flush():
            nonlocal section
            if section is None:
                return
            if cls._section_denied(section):
                out.append('diff --git <refused file> '
                           '(content hidden: secret, runtime or '
                           'generated file)\n')
            else:
                out.extend(section)
            section = None

        for line in text.splitlines(keepends=True):
            if line.startswith(('diff --git ', 'diff --cc ',
                                'diff --combined ')):
                flush()
                section, in_stat = [line], False
            elif section is not None:
                section.append(line)
            elif line.rstrip('\r\n') == '---':
                # git show --stat の区切り。以降の統計行もパスを伏せる
                # (コミットメッセージ本文は対象にしない)。
                in_stat = True
                out.append(line)
            elif in_stat and line.strip():
                stat = re.match(r' (.+?) \| ', line)
                if stat and cls._stat_denied(stat.group(1)):
                    out.append(' <refused file> | (hidden)\n')
                else:
                    out.append(line)
            else:
                in_stat = False
                out.append(line)
        flush()
        return ''.join(out)

    # パスはリポジトリ相対のみ。絶対パス・親参照・先頭ハイフン
    # （gitオプションとして解釈される形）を拒否し、拒否リストも照合する。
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

    # ワークスペースルートのリポジトリ内位置（prefix）を確定する。
    # ルート自体がリポジトリルートなら ''、local-ai-studio/ のような
    # サブディレクトリなら 'local-ai-studio'。porcelain 出力は cwd に
    # 関係なくリポジトリ相対で返るため、検証・表示の前にこの prefix で
    # ワークスペース相対へ変換しないと、親ディレクトリ基準のパスと
    # 比較して「変更なし」誤判定や秘密スキャン対象の取り違えになる。
    def _prefix(self):
        if self._prefix_cache is None:
            # integration 側でトップレベルへ正規化済みでも、直接
            # 構築された場合（テスト等）に備えて rev-parse で
            # 確定し、root をトップレベルに揃える。
            top = Path(self.run('rev-parse', '--show-toplevel')
                       .strip()).resolve()
            if not self.workspace_root.is_relative_to(top):
                raise ValueError('Workspace is outside the git repository: '
                                 + str(self.workspace_root))
            self.root = top
            relative = self.workspace_root.relative_to(top).as_posix()
            self._prefix_cache = '' if relative == '.' else relative
        return self._prefix_cache

    def _scope_pathspec(self):
        """ワークスペース配下に限定する pathspec（トップレベル基準）。"""
        return self._prefix() or '.'

    def _to_repo(self, path):
        prefix = self._prefix()
        return prefix + '/' + path if prefix else path

    # リポジトリ相対パスをワークスペース相対へ。ワークスペース外
    # （親や兄弟ディレクトリ）の変更は None で、対象範囲に含めない。
    def _to_workspace(self, path):
        prefix = self._prefix()
        if not prefix:
            return path
        if path.startswith(prefix + '/'):
            return path[len(prefix) + 1:]
        return None

    # 拒否判定はワークスペース相対だけでなくリポジトリ相対でも行う。
    # ワークスペース自体が secrets/ 等の配下にある場合に、相対パスだけ
    # 見て拒否リストをすり抜けないため。
    def check_paths(self, paths):
        if not isinstance(paths, list) or len(paths) > MAX_PATHS:
            raise ValueError(f'paths must be a list of at most {MAX_PATHS}')
        cleaned = [self.check_path(p) for p in paths]
        for path in cleaned:
            if self.denied(self._to_repo(path)):
                raise ValueError('Refusing secret, runtime or generated file: ' + path)
        return cleaned

    # porcelain -z 形式で変更パスを取得する。空白や引用符を含む
    # ファイル名でも壊れず、rename/copy の旧パスも拾える形式。
    # 戻り値はリポジトリ相対（git の生出力の基準）。
    def _changed_repo(self):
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

    def changed(self):
        """Changed paths relative to the workspace root (outside excluded)."""
        return {rel for path in self._changed_repo()
                if (rel := self._to_workspace(path)) is not None}

    def _relativize_status(self, out):
        """status --short のパスをワークスペース相対へ戻す。

        git 実行はトップレベル基準のため、そのままだと
        'local-ai-studio/a.py' のように prefix 付きで出る。
        表示は従来どおりワークスペース相対に揃える。
        """
        prefix = self._prefix()
        if not prefix:
            return out
        lines = []
        for line in out.splitlines():
            if len(line) > 3 and not line.startswith('##'):
                head, path = line[:3], line[3:]
                path = path.replace('"' + prefix + '/', '"')
                if path.startswith(prefix + '/'):
                    path = path[len(prefix) + 1:]
                path = path.replace(' -> ' + prefix + '/', ' -> ')
                path = path.replace(' -> "' + prefix + '/', ' -> "')
                line = head + path
            lines.append(line)
        return '\n'.join(lines) + ('\n' if out.endswith('\n') else '')

    def _status_text(self):
        out = self.run('status', '--short', '--branch',
                       '--untracked-files=all', '--', self._scope_pathspec())
        return self._relativize_status(out)

    # --- tools ---------------------------------------------------------------------
    # 状態表示は秘匿済み・長さ上限付きで返す。巨大な未追跡一覧で
    # 応答が膨らむのを防ぐ。
    def status(self):
        self.require()
        with self.lock:
            # '.' でワークスペース配下に限定する。サブディレクトリが
            # ワークスペースの場合に親側の変更（../top.txt 等）を
            # このワークスペースの状態として見せないため。
            out = self._status_text()
        return {'workspace': self.workspace, 'repository': str(self.root), 'status': self.redact(out)[:20000]}

    # 履歴は件数上限付きの読み取り専用。パス指定時も check_paths を通し、
    # 拒否対象ファイルの履歴照会を受け付けない。パスはワークスペース相対。
    # パス省略時はワークスペース配下に触れたコミットだけを返す。
    def log(self, limit=20, path=None):
        self.require()
        limit = max(1, min(50, int(limit)))
        args = ['log', f'-n{limit}', '--date=iso-strict', '--format=%h %ad %an%n    %s']
        with self.lock:
            if path:
                args += ['--', self._to_repo(self.check_paths([path])[0])]
            elif self._prefix():
                args += ['--', self._scope_pathspec()]
            out = self.run(*args)
        return {'log': self.redact(out)}

    # 差分は作業ツリー／ステージ済み／単一コミットのいずれか。
    # コミット指定は16進ID形式のみを受け付け、任意のrev指定や
    # オプション混入を防ぐ。出力は秘匿後にページングして返す。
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
        with self.lock:
            if paths:
                # パスはワークスペース相対（cwd 基準の pathspec として効く）。
                args += ['--'] + [self._to_repo(p) for p in self.check_paths(paths)]
            elif commit is None:
                # パス省略時の作業ツリー差分はワークスペース配下に限定し、
                # 親ディレクトリ側の変更を混ぜない。単一コミット表示は
                # コミット全体が対象のため限定しない。
                args += ['--', self._scope_pathspec()]
            # 拒否対象ファイルのセクション本文を伏せてから鍵値 redact。
            out = self.redact(self._hide_denied_diff(self.run(*args)))
        return {'total_chars': len(out), 'offset': offset, 'text': out[offset:offset + limit],
                'next_offset': offset + limit if offset + limit < len(out) else None}

    # fetch先は設定済みremote固定で、remote名やブランチの引数は受けない。
    # 任意URLからの取得経路を作らないための固定化。
    def fetch(self):
        """Fetch the configured remote (no remote/branch arguments accepted)."""
        self.require(pull=True)
        with self.lock:
            before = self.run('rev-parse', '--short', 'HEAD').strip()
            out = self.run('fetch', '--prune', timeout=120)
            status = self._status_text()
        return {'workspace': self.workspace, 'repository': str(self.root), 'head': before,
                'fetch': self.redact(out)[:4000], 'status': self.redact(status)[:20000]}

    # pullはfast-forward限定かつ作業ツリー完全クリーン時のみ。
    # 未コミット変更や未追跡ファイルがある状態では拒否し、ローカル作業を
    # 上書き・競合させる経路を持たない。upstream未設定時も明示的に止める。
    def pull(self):
        """Fast-forward-only pull of the current branch upstream.

        Refused unless the working tree is completely clean (no staged, unstaged
        or untracked changes), so a pull can never overwrite local work. No
        remote, branch or option arguments are accepted.
        """
        self.require(pull=True)
        with self.lock:
            # pull はリポジトリ全体を更新するため、クリーン判定も
            # ワークスペース外を含めたリポジトリ全体（リポジトリ相対）で行う。
            dirty = sorted(self._changed_repo())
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
            status = self._status_text()
        return {'workspace': self.workspace, 'repository': str(self.root), 'upstream': upstream,
                'before': before, 'after': after, 'updated': before != after,
                'pull': self.redact(out)[:4000], 'status': self.redact(status)[:20000]}

    # pushは外向き操作のためpullより一段厳しくする。現在ブランチを
    # 設定済みupstreamへ送る固定操作のみで、remote・ref・オプションの
    # 引数は受け付けず、force pushの経路を持たない。confirm=trueが
    # 無ければ実行せず理由を返す。push前にfetchしてbehind/divergedを
    # 検出し、リモート側の新しいコミットを上書き・競合させる前に止める。
    # 認証情報はgit側の設定（資格情報ヘルパー等）に委ね、remote URLや
    # トークンを結果・エラーへ出さない（URL内資格情報は伏せる）。
    def push(self, confirm=False):
        """Push the current branch to its configured upstream.

        Fixed operation only: no remote, ref or option arguments, never
        force. Requires confirm=True and development.allow_git_push.
        Fetches first and refuses when behind or diverged.
        """
        self.require(push=True)
        if confirm is not True:
            raise ValueError('Git push requires confirm=true; nothing was pushed')
        with self.lock:
            branch = self.run('branch', '--show-current', check=False).strip()
            if not branch:
                raise ValueError('Detached HEAD; refusing to push')
            upstream = self.run('rev-parse', '--abbrev-ref', '--symbolic-full-name',
                                '@{upstream}', check=False).strip()
            if not upstream or upstream.startswith('@{'):
                raise ValueError('Current branch has no upstream; refusing to push')
            # 送り先はブランチ設定から確定する。呼び出し側の引数では
            # 変えられない。remote名とmerge refの形式も検証する。
            remote = self.run('config', f'branch.{branch}.remote',
                              check=False).strip()
            merge_ref = self.run('config', f'branch.{branch}.merge',
                                 check=False).strip()
            if not re.fullmatch(r'[A-Za-z0-9._-]+', remote or ''):
                raise ValueError('Upstream remote is not a plain remote name; refusing to push')
            if not merge_ref.startswith('refs/heads/') or '..' in merge_ref:
                raise ValueError('Upstream merge ref is not a branch ref; refusing to push')
            try:
                self.run('fetch', '--prune', remote, timeout=120)
                counts = self.run('rev-list', '--left-right', '--count',
                                  '@{upstream}...HEAD').split()
                behind, ahead = int(counts[0]), int(counts[1])
                if behind:
                    raise ValueError(
                        f'Upstream is ahead by {behind} commit(s) '
                        f'({"diverged" if ahead else "behind"}); '
                        'refusing to push. Fetch/pull first.')
                before = self.run('rev-parse', '@{upstream}').strip()
                head = self.run('rev-parse', 'HEAD').strip()
                if not ahead:
                    return {'workspace': self.workspace,
                            'repository': str(self.root), 'branch': branch,
                            'upstream': upstream, 'pushed': False,
                            'nothing_to_push': True, 'commits': 0,
                            'before': before, 'after': before, 'head': head}
                out = self.run('push', remote, f'HEAD:{merge_ref}', timeout=180)
            except ValueError as e:
                # remote URLに資格情報が埋まっている場合に備え、
                # エラー文中のURL資格情報を伏せてから返す。
                raise ValueError(re.sub(r'://[^/@\s]+@', '://<redacted>@',
                                        str(e))) from e
            after = self.run('rev-parse', '@{upstream}').strip()
            status = self._status_text()
        return {'workspace': self.workspace, 'repository': str(self.root),
                'branch': branch, 'upstream': upstream, 'pushed': True,
                'nothing_to_push': False, 'commits': ahead,
                'before': before, 'after': after, 'head': head,
                'push': self.redact(out)[:4000],
                'status': self.redact(status)[:20000]}

    # commitは明示列挙され、実際に変更のあるファイルだけが対象。
    # paths はワークスペース相対。変更有無の検証も秘密スキャンも
    # ワークスペース相対で統一する（porcelain のリポジトリ相対パスと
    # 直接比較すると、サブディレクトリ型ワークスペースで常に不一致に
    # なり、リポジトリ相対で指定された場合はスキャン対象ファイルが
    # 実在せず検査をすり抜ける、というのが従来のバグ）。
    # ステージ前に内容を走査し、実際の鍵値を含むファイルは拒否する
    # （パス名が無害でも中身で漏れる事故を防ぐ）。
    # --only 指定で列挙外のステージ済み変更を巻き込まず、トレーラーで
    # MCP経由のコミットであることを履歴に残す。
    def commit(self, paths, message):
        self.require(commit=True)
        if not isinstance(message, str) or not message.strip() or len(message) > 4000:
            raise ValueError('message must be 1–4000 characters')
        if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_PATHS:
            raise ValueError(f'paths must list 1–{MAX_PATHS} changed files')
        with self.lock:
            wanted = sorted(set(self.check_paths(paths)))
            changed = self.changed()
            missing = [p for p in wanted if p not in changed]
            if missing:
                raise ValueError('Not a changed or untracked (non-ignored) file: ' + ', '.join(missing))
            values = self.secrets()
            for rel in wanted:
                file = self.workspace_root / rel
                if file.is_file():
                    if file.stat().st_size > MAX_SCAN_BYTES:
                        raise ValueError('File too large to commit via MCP: ' + rel)
                    data = file.read_bytes().decode('utf-8', 'replace')
                    if any(value in data for value in values):
                        raise ValueError('Refusing to commit: a key value appears in ' + rel)
            # ステージ済み rename の旧パスは作業ツリーにも index にも無く、
            # add の pathspec として渡すと fatal になる。実在するか
            # index に残っている（未ステージ削除）パスだけ add し、
            # 旧パスは commit --only 側の指定で削除として含める。
            # git 実行はトップレベル基準なので pathspec は
            # リポジトリ相対へ変換する（ワークスペース相対のまま
            # 渡すとサブディレクトリ型ワークスペースで対象がずれる）。
            repo_wanted = [self._to_repo(p) for p in wanted]
            tracked = {p for p in self.run(
                'ls-files', '-z', '--', *repo_wanted).split('\0') if p}
            addable = [repo for rel, repo in zip(wanted, repo_wanted)
                       if (self.workspace_root / rel).exists()
                       or repo in tracked]
            if addable:
                self.run('add', '-A', '--', *addable)
            self.run('commit', '-q', '-m', message.strip() + '\n\n' + TRAILER, '--only', '--', *repo_wanted)
            head = self.run('show', '--stat', '--format=%H%n%s', 'HEAD')
        return {'committed': True, 'workspace': self.workspace, 'paths': wanted,
                'summary': self.redact(head)[:6000]}

    # Web UI 用の構造化状態。ブランチ・変更一覧・直近コミットを
    # 固定操作だけで返し、任意コマンドは受け付けない。
    def ui_status(self, limit=20):
        self.require()
        limit = max(1, min(50, int(limit)))
        with self.lock:
            branch = self.run('rev-parse', '--abbrev-ref', 'HEAD', check=False).strip()
            raw = self.run('status', '--porcelain=v1', '-z', '--untracked-files=all')
            changed, items, i = [], raw.split('\0'), 0
            while i < len(items):
                entry = items[i]
                if len(entry) > 3:
                    # porcelain はリポジトリ相対。UI がそのまま commit へ
                    # 渡せるようワークスペース相対へ変換し、外の変更は除く。
                    rel = self._to_workspace(entry[3:])
                    if rel is not None:
                        changed.append({'status': entry[:2],
                                        'path': self.redact(rel)})
                    if entry[0] in 'RC':
                        i += 1
                i += 1
            log_args = ['log', f'-n{limit}', '--date=iso-strict',
                        '--format=%H%x09%h%x09%ad%x09%an%x09%s']
            if self._prefix():
                log_args += ['--', self._scope_pathspec()]
            log = self.run(*log_args, check=False)
            commits = []
            for line in log.splitlines():
                parts = line.split('\t', 4)
                if len(parts) == 5:
                    commits.append({'hash': parts[0], 'short': parts[1],
                                    'date': parts[2], 'author': self.redact(parts[3]),
                                    'subject': self.redact(parts[4])})
        return {'workspace': self.workspace, 'repository': str(self.root),
                'branch': branch, 'changed': changed[:200],
                'changed_count': len(changed), 'commits': commits}

    # revert は単一コミット (16進ID) のみ。競合したら自動解決せず
    # revert を中止して明示エラーにする。作業ツリーが汚れている場合も拒否。
    def revert(self, commit):
        self.require(commit=True)
        if not isinstance(commit, str) or not commit.isalnum() or not 4 <= len(commit) <= 40:
            raise ValueError('commit must be a hex commit id')
        with self.lock:
            # revert もリポジトリ全体の操作のため、クリーン判定は全体で行う。
            dirty = sorted(self._changed_repo())
            if dirty:
                raise ValueError('Working tree is not clean; refusing to revert. Changed: '
                                 + ', '.join(dirty[:20]))
            try:
                out = self.run('revert', '--no-edit', commit, timeout=120)
            except ValueError as e:
                # 競合時は進行中 revert を中止し、元の状態へ戻してから報告する。
                self.run('revert', '--abort', check=False)
                raise ValueError('Revert failed (conflict is not auto-resolved; '
                                 'revert aborted): ' + str(e)[:600]) from e
            head = self.run('show', '--stat', '--format=%H%n%s', 'HEAD')
        return {'reverted': commit, 'summary': self.redact(head)[:6000],
                'output': self.redact(out)[:2000]}
