"""指定SHAの取得と一致検証（git実行の共通基盤を含む）。

役割:
- git実行は引数配列のsubprocessのみ（シェル解釈なし）で、hooksと
  任意コマンド実行トランスポートを無効化し、タイムアウトを付ける。
  その共通処理（_git）をここに置き、worktree.py / checks.py も
  同じ経路を通すことで、取得したコード側の設定でローカル実行が
  起きる経路を一箇所で塞ぐ。
- fetchは専用名前空間のref（refs/localai/github-source/<branch>）
  とFETCH_HEADだけを更新する。既存作業ツリー・現在のブランチ・
  mainへの直接操作（push / merge / pull / checkout / commit）は
  意図的に提供しない。
- 「GitHub側にそのSHAが存在する」裏付けを取ることが本モジュール
  の核心である。ローカルに偶然オブジェクトがあるだけでは合格に
  せず、作業ブランチ履歴に含まれるか、空の一時リポジトリへ直接
  fetchできて初めて検証済みとする。

状態（config / exe / lock / _fetched_shas）は source.py の
GitHubSource が所有し、本モジュールはその状態に対する操作だけを
mixinとして提供する。単体ではインスタンス化しない。
"""
import os
import subprocess
import tempfile
from pathlib import Path

from .validation import (GitHubSourceError, _redact, normalize_sha,
                         validate_remote)


class GitFetchMixin:
    """GitHubSourceへ組み込む取得・検証系メソッド群（状態は持たない）。"""

    # --- git実行の共通処理 --------------------------------------------
    def _git(self, args, cwd=None, timeout=None, check=True):
        """引数配列でgitを実行する。シェルは経由しない。

        hooksと任意コマンド実行トランスポートを無効化し、対話的認証で
        ハングしないよう端末プロンプトも止める。取得したコード側の
        設定でローカル実行が起きる経路をできるだけ塞ぐためである。
        """
        env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C.UTF-8'}
        argv = [self.exe, '-C', str(cwd or self.config.repository_root),
                '-c', 'core.quotepath=false',
                '-c', f'core.hooksPath={os.devnull}',
                '-c', 'protocol.ext.allow=never',
                '-c', 'protocol.fd.allow=never', *args]
        try:
            result = subprocess.run(
                argv, capture_output=True, env=env,
                timeout=timeout or self.config.git_timeout_seconds)
        except subprocess.TimeoutExpired:
            raise GitHubSourceError(
                f'git {args[0]} がタイムアウトしました'
                f'（{timeout or self.config.git_timeout_seconds}秒）')
        out = result.stdout.decode('utf-8', 'replace')
        if check and result.returncode:
            detail = _redact(result.stderr.decode('utf-8', 'replace')).strip()
            raise GitHubSourceError(f'git {args[0]} に失敗しました: {detail[:800]}')
        return result.returncode, out

    def _require_repository(self):
        """repository_rootがgitリポジトリ（通常/bare）であることを確認する。"""
        root = self.config.repository_root
        if not root.is_dir():
            raise GitHubSourceError(f'リポジトリが存在しません: {root}')
        code, out = self._git(['rev-parse', '--is-bare-repository'], check=False)
        if code:
            raise GitHubSourceError(f'gitリポジトリではありません: {root}')
        if out.strip() == 'true':
            return {'bare': True, 'toplevel': None}
        code, out = self._git(['rev-parse', '--show-toplevel'], check=False)
        if code or Path(out.strip()).resolve() != root:
            raise GitHubSourceError(
                'repository_rootは作業ツリーのルート（またはbareリポジトリ）を'
                f'指定してください: {root}')
        return {'bare': False, 'toplevel': root}

    def _check_remote(self):
        """remoteを検証し (種別, 実際にfetchする宛先) を返す。

        remote名の場合は登録URLも検証する（設定側に認証情報が無いか）。
        宛先は、一時リポジトリからでも同じremoteへfetchできるよう
        URL・パスへ解決したものを返す。
        """
        kind = validate_remote(self.config.remote)
        if kind == 'name':
            code, out = self._git(['remote', 'get-url', self.config.remote],
                                  check=False)
            if code or not out.strip():
                raise GitHubSourceError(
                    f'remote {self.config.remote!r} がローカルリポジトリに'
                    '登録されていません')
            # 登録済みURLにuserinfoがあれば、fetch前に明示的に拒否する。
            # エラー文にURLそのもの（=秘密）を含めない。
            try:
                target_kind = validate_remote(out.strip())
            except GitHubSourceError:
                raise GitHubSourceError(
                    f'remote {self.config.remote!r} の登録URLが安全条件を'
                    '満たしません（userinfo付きURL等）。URLは表示しません')
            target = out.strip()
            if target_kind == 'path' and not Path(target).is_absolute():
                target = str((self.config.repository_root / target).resolve())
            return kind, target
        target = self.config.remote
        if kind == 'path' and not Path(target).is_absolute():
            target = str((self.config.repository_root / target).resolve())
        return kind, target

    def _fetch_sha_via_empty_repo(self, target, remote_target):
        """空の一時リポジトリ経由で指定SHAを取得し、remote側の存在を証明する。

        ローカルに既にオブジェクトがあると `git fetch <sha>` は転送
        なしで成功扱いになるため、そのままでは「GitHub側に存在する」
        裏付けにならない。空のリポジトリへ取得できて初めて裏付けと
        なる。取得後は一時リポジトリから本リポジトリへ取り込む。
        作業ブランチ履歴に含まれない場合のフォールバック専用であり、
        履歴全体の転送が起き得る点に注意（通常経路はブランチ取得）。
        """
        with tempfile.TemporaryDirectory(prefix='localai-fetch-') as tmp:
            staging = Path(tmp) / 'staging.git'
            env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0',
                   'LC_ALL': 'C.UTF-8'}
            try:
                init = subprocess.run(
                    [self.exe, 'init', '--bare', '-q', str(staging)],
                    capture_output=True, env=env,
                    timeout=self.config.git_timeout_seconds)
            except subprocess.TimeoutExpired:
                raise GitHubSourceError('一時リポジトリの作成がタイムアウトしました')
            if init.returncode:
                raise GitHubSourceError('一時リポジトリを作成できませんでした')
            code, _ = self._git(
                ['fetch', '--no-tags', '--no-recurse-submodules',
                 remote_target, target], cwd=staging, check=False)
            if code:
                return False
            code, out = self._git(
                ['rev-parse', '--verify', '--quiet', 'FETCH_HEAD^{commit}'],
                cwd=staging, check=False)
            if code or out.strip().lower() != target:
                return False
            # 裏付けが取れたオブジェクトを本リポジトリへ取り込む。
            code, _ = self._git(
                ['fetch', '--no-tags', '--no-recurse-submodules',
                 str(staging), target], check=False)
            if code:
                return False
            code, out = self._git(
                ['rev-parse', '--verify', '--quiet', 'FETCH_HEAD^{commit}'],
                check=False)
            return code == 0 and out.strip().lower() == target

    def _object_commit_sha(self, sha):
        """ローカルに存在するコミットなら正規化SHA、無ければNone。"""
        code, out = self._git(['rev-parse', '--verify', '--quiet',
                               f'{sha}^{{commit}}'], check=False)
        resolved = out.strip().lower()
        return resolved if code == 0 and resolved == sha else None

    def _is_ancestor(self, ancestor, descendant):
        code, _ = self._git(['merge-base', '--is-ancestor', ancestor, descendant],
                            check=False)
        return code == 0

    # --- 指定SHAの取得と検証 ------------------------------------------
    def fetch_sha(self, sha=None):
        """指定SHAをremoteから取得し、取得後にSHA一致を検証する。

        まず作業ブランチを取得し、指定SHAがその履歴に含まれるか確認
        する。含まれない場合は、空の一時リポジトリへSHAを直接fetch
        してremote側に存在することを証明する。ローカルに偶然オブジェ
        クトが存在するだけでは合格にしない（GitHub側に存在することの
        裏付けが必要なため）。
        取得失敗・不一致は明示エラーとし、既存作業ツリーは変更しない。
        """
        self._require_enabled()
        target = normalize_sha(sha if sha is not None else self.config.base_sha,
                               '取得対象SHA')
        with self.lock:
            self._require_repository()
            kind, remote_target = self._check_remote()
            branch = self.config.branch
            branch_ref = f'refs/localai/github-source/{branch}'
            fetched_via, branch_tip, failures = None, None, []

            # 1) 作業ブランチ経由。専用名前空間refだけを更新するので、
            #    ユーザーのリモート追跡ブランチや現在ブランチは不変。
            code, _ = self._git(
                ['fetch', '--no-tags', '--no-recurse-submodules',
                 self.config.remote,
                 f'+refs/heads/{branch}:{branch_ref}'], check=False)
            if code == 0:
                _, out = self._git(['rev-parse', f'{branch_ref}^{{commit}}'])
                branch_tip = out.strip().lower()
                if target == branch_tip or (
                        self._object_commit_sha(target)
                        and self._is_ancestor(target, branch_tip)):
                    fetched_via = 'branch'
                else:
                    failures.append(
                        f'指定SHAは作業ブランチ {branch} の履歴に含まれていません'
                        f'（ブランチ先端: {branch_tip}）')
            else:
                failures.append(f'作業ブランチ {branch} の取得に失敗しました')

            # 2) SHA直接fetch（到達可能なSHAを許可するremote向け）。
            #    ローカル既存オブジェクトによる見かけの成功を避けるため、
            #    空の一時リポジトリ経由でremote側の存在を証明する。
            if fetched_via is None:
                if self._fetch_sha_via_empty_repo(target, remote_target):
                    fetched_via = 'sha'
                else:
                    failures.append('指定SHAを直接取得できませんでした')

            if fetched_via is None:
                raise GitHubSourceError(
                    f'指定SHA {target} を取得・検証できませんでした: '
                    + ' / '.join(failures))
            if self._object_commit_sha(target) != target:
                raise GitHubSourceError(
                    f'取得後のSHA検証に失敗しました: {target}')

            # 基準SHA指定時は子孫であることを検証する。基準が取得できて
            # いない状態で「検証済み」とは言わない。
            base = self.config.base_sha
            if base is not None:
                if self._object_commit_sha(base) != base:
                    raise GitHubSourceError(
                        f'基準SHA {base} のオブジェクトが取得できていません')
                if not self._is_ancestor(base, target):
                    raise GitHubSourceError(
                        f'指定SHA {target} は基準SHA {base} の子孫ではありません')

            self._fetched_shas.add(target)
            return {'sha': target, 'verified': True, 'fetched_via': fetched_via,
                    'branch': branch, 'branch_tip': branch_tip,
                    'base_sha': base, 'remote_kind': kind}
