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
import hashlib
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path, PurePosixPath

# パス単位の拒否リスト。実行時データ・鍵・DB・候補作業領域は、
# 読み取り対象としてもコミット対象としても扱わない。
from .approval_context import ApprovalNeeded, is_approved
from .approval_ranges import PROTECTED_BRANCHES
from .permission_status import effective_permission
from .git_tools_safety import (  # noqa: F401 互換再輸出
    DENY_NAMES, DENY_PARTS, DENY_SUFFIXES, GitToolsSafetyMixin,
    MAX_PATHS, MAX_SCAN_BYTES, TRAILER)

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


def make_git_tools(root, config, secret_files, workspace=None, guard=None,
                   confirm_guard=None):
    root = Path(root).resolve()
    top = repo_toplevel(root)
    if top is None or not root.is_relative_to(top):
        return GitTools(root, config, secret_files, workspace=workspace,
                        guard=guard, confirm_guard=confirm_guard)
    return GitTools(top, config, secret_files, workspace=workspace,
                    workspace_root=root, guard=guard,
                    confirm_guard=confirm_guard)


# 1インスタンス＝1リポジトリ。secret_files は鍵ファイル所在を返す
# 呼び出し可能オブジェクトで、中身の読み取りは必要な場面に限定する。
# lock は同一リポジトリへの並行git実行による競合・破損を避けるため。
class GitTools(GitToolsSafetyMixin):
    def __init__(self, root, config, secret_files, workspace=None,
                 workspace_root=None, guard=None, confirm_guard=None):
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
        # 実際の対象（リポジトリ・ブランチ・リモート）への拒否の判定（§80）。
        # (操作ID, root, 対象を返す関数) を受け、止める理由の一覧を返す。
        self.guard = guard
        # 同じ形で「毎回確認」の理由を返す関数（§85）。
        self.confirm_guard = confirm_guard

    # --- settings ------------------------------------------------------------------
    # 読み取り許可とcommit許可は別フラグ。閲覧だけ許して書き込みは
    # 閉じる、という段階的な権限付与ができるように分けてある。
    def settings(self):
        dev = self.config.get('development', {})
        return bool(dev.get('git_tools', False)), effective_permission(dev, 'allow_git_commit')

    def pull_enabled(self):
        return effective_permission(self.config.get('development', {}), 'allow_git_pull')

    # pushは外向きのためpullとは別ゲート。キー不在（配布configに
    # 未記載）も含め、明示的にtrueでなければ無効として扱う。
    def push_enabled(self):
        return effective_permission(self.config.get('development', {}), 'allow_git_push')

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

    # --- 実際の対象（§80） ----------------------------------------------------------
    def _remote_name(self, branch):
        """この操作が通信するリモート名。gitの既定と同じ順で決める。"""
        name = self.run('config', f'branch.{branch}.remote',
                        check=False).strip() if branch else ''
        if name:
            return name
        names = self.run('remote').split()
        return names[0] if len(names) == 1 else 'origin'

    def target(self, operation_id):
        """操作が実際に変える (ブランチ, リモート) を返す。

        pushは手元の名前ではなく、送り先のブランチで判定する。手元で別名の
        ブランチからmainへ送る設定を、見落とさないため。
        """
        branch = self.run('branch', '--show-current').strip()
        remote = self._remote_name(branch)
        if operation_id == 'git.push':
            merge = self.run('config', f'branch.{branch}.merge',
                             check=False).strip() if branch else ''
            branch = merge.removeprefix('refs/heads/')
        return branch, remote

    def push_is_protected(self):
        """送り先が、共有の本流のブランチか。分からなければ、そうとみなす。"""
        branch, remote = self.target('git.push')
        default = self.run('symbolic-ref', '--short',
                           f'refs/remotes/{remote}/HEAD', check=False).strip()
        return not branch or branch in PROTECTED_BRANCHES \
            or default == f'{remote}/{branch}'

    def blocked(self, operation_id):
        """この操作を止める拒否の理由。実行はしない（入口での早い判定用）。"""
        return self.guard(operation_id, self.root,
                          lambda: self.target(operation_id)) \
            if self.guard else []

    def confirm_reasons(self, operation_id):
        """この操作に本人の承認が要る理由（§85）。実行はしない。"""
        return self.confirm_guard(operation_id, self.root,
                                  lambda: self.target(operation_id)) \
            if self.confirm_guard else []

    def _check_denied(self, operation_id):
        reasons = self.blocked(operation_id)
        if reasons:
            raise ValueError('共通判定で停止: ' + '; '.join(reasons))

    def _check_target(self, operation_id):
        # 入口の判定から実行までにブランチが変わり得るので、ロックの中で、
        # 書き込みや通信の直前にもう一度判定する。
        self._check_denied(operation_id)
        if is_approved(operation_id):
            return
        reasons = self.confirm_reasons(operation_id)
        if reasons:
            raise ApprovalNeeded(operation_id, reasons)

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
            self._check_target('git.status')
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
            self._check_target('git.log')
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
            self._check_target('git.diff')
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
            self._check_target('git.fetch')
            before = self.run('rev-parse', '--short', 'HEAD').strip()
            # 判定したリモートと必ず同じ所から取得する。fetch.all 等の
            # 設定で、対象が増えないようにする。
            remote = self.target('git.fetch')[1]
            out = self.run('fetch', '--prune', remote, timeout=120)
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
            self._check_target('git.pull')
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
    def push(self, confirm=False, expected_head=None):
        """Push the current branch to its configured upstream.

        Fixed operation only: no remote, ref or option arguments, never
        force. Requires confirm=True and development.allow_git_push.
        Fetches first and refuses when behind or diverged. expected_head
        is the full commit id the caller verified; a moved HEAD is refused.
        """
        self.require(push=True)
        if confirm is not True:
            raise ValueError('Git push requires confirm=true; nothing was pushed')
        if expected_head is not None and not (
                isinstance(expected_head, str) and
                re.fullmatch(r'[0-9a-fA-F]{40}|[0-9a-fA-F]{64}',
                             expected_head)):
            raise ValueError('expected_head must be a full commit id; nothing was pushed')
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
            # 「.」と「..」はリモート名ではなく、手元のフォルダーを指す。
            if not re.fullmatch(r'[A-Za-z0-9._-]+', remote or '') \
                    or remote in ('.', '..'):
                raise ValueError('Upstream remote is not a plain remote name; refusing to push')
            if not merge_ref.startswith('refs/heads/') or '..' in merge_ref:
                raise ValueError('Upstream merge ref is not a branch ref; refusing to push')
            self._check_target('git.push')
            # 検査したコミットを固定し、そのSHAだけを送る。検査から送信まで
            # の間に手元のブランチが動いても、別の内容を送らない。
            head = self.run('rev-parse', 'HEAD').strip()
            if expected_head is not None and head != expected_head.lower():
                raise ValueError('HEAD is ' + head + ', not expected_head '
                                 + expected_head.lower()
                                 + '; verify the new commit first. '
                                 'Nothing was pushed')
            try:
                self.run('fetch', '--prune', remote, timeout=120)
                counts = self.run('rev-list', '--left-right', '--count',
                                  '@{upstream}...' + head).split()
                behind, ahead = int(counts[0]), int(counts[1])
                if behind:
                    raise ValueError(
                        f'Upstream is ahead by {behind} commit(s) '
                        f'({"diverged" if ahead else "behind"}); '
                        'refusing to push. Fetch/pull first.')
                before = self.run('rev-parse', '@{upstream}').strip()
                if not ahead:
                    return {'workspace': self.workspace,
                            'repository': str(self.root), 'branch': branch,
                            'upstream': upstream, 'pushed': False,
                            'nothing_to_push': True, 'commits': 0,
                            'before': before, 'after': before, 'head': head}
                # 送るのは、このブランチ1本だけ。設定でタグやサブモジュール
                # まで送られないようにする。
                out = self.run('push', '--no-follow-tags',
                               '--recurse-submodules=no', remote,
                               f'{head}:{merge_ref}', timeout=180)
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

    # 承認要求に束縛する状態（§72）。承認後に別の内容をコミット・送信
    # しないよう、HEAD・送り先・コミット対象の中身を固定する。送り先URL
    # の資格情報は伏せる。戻り値は (状態, 承認者に見せる本文)。
    def approval_state(self, operation, detail=None):
        # detail は、コミットするファイルの一覧か、打ち消すコミットの番号。
        self.require()
        with self.lock:
            # 承認を頼むための下調べなので、「毎回確認」では止めない。
            self._check_denied(operation.replace('_', '.', 1))
            branch = self.run('branch', '--show-current', check=False).strip()
            upstream = self.run('rev-parse', '--abbrev-ref', '--symbolic-full-name',
                                '@{upstream}', check=False).strip()
            if upstream.startswith('@{'):
                upstream = ''
            state = {'repository': str(self.root), 'branch': branch,
                     'head': self.run('rev-parse', 'HEAD', check=False).strip()}
            preview = ''
            if operation != 'git_commit':
                remote = self.run('config', f'branch.{branch}.remote',
                                  check=False).strip() if branch else ''
                url = self.run('remote', 'get-url', remote,
                               check=False).strip() if remote else ''
                state['upstream'] = upstream
                state['remote_url'] = self.redact(
                    re.sub(r'://[^/@\s]+@', '://<redacted>@', url))
                if operation == 'git_push' and remote:
                    # 送信先だけを別のURLにする設定（pushurl）があるので、
                    # 承認する人には実際の送信先を見せ、変わったら無効にする。
                    urls = self.run('remote', 'get-url', '--push', '--all',
                                    remote, check=False).split()
                    state['push_urls'] = [self.redact(
                        re.sub(r'://[^/@\s]+@', '://<redacted>@', item))
                        for item in urls]
            if operation == 'git_push' and upstream:
                preview = '送信するコミット（手元の情報での比較）:\n' + self.run(
                    'log', '--format=%h %s', '@{upstream}..HEAD', check=False)
            if operation == 'git_revert':
                preview = '打ち消すコミット:\n' + self.run(
                    'show', '--stat', '--format=%h %s',
                    self.commit_id(detail), '--')
            if operation == 'git_commit':
                if not isinstance(detail, list) or not detail:
                    raise ValueError('paths must list changed files')
                wanted = sorted(set(self.check_paths(detail)))
                state['files'] = {}
                for rel in wanted:
                    file = self.workspace_root / rel
                    state['files'][rel] = hashlib.sha256(
                        file.read_bytes()).hexdigest() \
                        if file.is_file() else 'absent'
                repo_paths = [self._to_repo(p) for p in wanted]
                tracked = {p for p in self.run(
                    'ls-files', '-z', '--', *repo_paths).split('\0') if p}
                preview = self.run('diff', '--no-color', 'HEAD', '--',
                                   *repo_paths, check=False)
                for rel, repo in zip(wanted, repo_paths):
                    file = self.workspace_root / rel
                    if repo not in tracked and file.is_file():
                        preview += ('\n新規ファイル: ' + rel + '\n'
                                    + file.read_bytes().decode('utf-8', 'replace'))
        return state, self.redact(preview)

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
            self._check_target('git.commit')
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

    # 許可の設定画面の選択肢（§80）。手元と取得済みのブランチ名、リモート名。
    def ref_names(self, limit=500):
        self.require()
        remotes = self.run('remote', timeout=5).split()
        refs = self.run('for-each-ref', '--format=%(refname)', 'refs/heads',
                        'refs/remotes', timeout=5).splitlines()
        branches = set()
        for ref in refs:
            name = ref.removeprefix('refs/heads/')
            for remote in remotes:
                name = name.removeprefix(f'refs/remotes/{remote}/')
            if not name.startswith('refs/') and name != 'HEAD':
                branches.add(name)
        return {'branches': sorted(branches)[:limit], 'remotes': remotes}

    # Web UI 用の構造化状態。ブランチ・変更一覧・直近コミットを
    # 固定操作だけで返し、任意コマンドは受け付けない。
    def ui_status(self, limit=20):
        self.require()
        limit = max(1, min(50, int(limit)))
        with self.lock:
            self._check_target('git.status')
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
    @staticmethod
    def commit_id(commit):
        if not isinstance(commit, str) or not commit.isalnum() or not 4 <= len(commit) <= 40:
            raise ValueError('commit must be a hex commit id')
        return commit

    def revert(self, commit):
        self.require(commit=True)
        self.commit_id(commit)
        with self.lock:
            self._check_target('git.revert')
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
