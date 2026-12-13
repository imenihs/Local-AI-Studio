"""独立worktreeの作成・特定・差分取得・後片付け。

役割:
- 検証済みSHAからdetached HEADの独立worktreeを作り、既存作業
  ツリー（dirtyでも）には一切触らない。ブランチをチェックアウト
  しないため、mainや作業ブランチのローカルrefは動かない。
- 対象worktreeの特定では、配置先直下であること・symlinkでない
  こと・このリポジトリに登録されていることを毎回確認する。
  job_id由来のパスであっても、差し替えられた場所を操作しない
  ための安全側の確認である。
- 差分取得は読取のみ。未追跡ファイルの内容は含めず一覧だけを
  返し、秘密・生成ファイルは除外して明示する。削除は変更が
  残っていればforce明示なしに拒否し、検証記録は消さない。

状態は source.py の GitHubSource が所有し、本モジュールはその
状態に対する操作だけをmixinとして提供する。git実行は
git_fetch.py の _git 経由に統一する。
"""
import hashlib
import os
import time
from pathlib import Path

from ..git_tools import GitTools
from .validation import GitHubSourceError, _JOB_ID_RE, _redact, normalize_sha


class WorktreeMixin:
    """GitHubSourceへ組み込むworktree系メソッド群（状態は持たない）。"""

    # --- 独立worktree --------------------------------------------------
    @staticmethod
    def _check_job_id(job_id):
        if not isinstance(job_id, str) or not _JOB_ID_RE.match(job_id) \
                or '..' in job_id:
            raise GitHubSourceError(
                'job_idは英数字で始まる64文字以内の識別子にしてください')
        return job_id

    def _worktree_path(self, job_id):
        # job_id検証済みのため、配置先の直下以外にはなり得ない。
        return self.config.worktree_root / self._check_job_id(job_id)

    def _registered_worktrees(self):
        _, out = self._git(['worktree', 'list', '--porcelain'])
        entries, current = [], {}
        for line in out.splitlines():
            if not line.strip():
                if current:
                    entries.append(current)
                    current = {}
                continue
            key, _, value = line.partition(' ')
            current[key] = value
        if current:
            entries.append(current)
        return entries

    def _resolve_worktree(self, job_id):
        """対象worktreeを特定する。配置先外・未登録・symlinkは拒否する。"""
        path = self._worktree_path(job_id)
        if path.is_symlink():
            raise GitHubSourceError(f'worktreeがsymlinkのため拒否します: {job_id}')
        if not path.is_dir():
            raise GitHubSourceError(f'worktreeが存在しません: {job_id}')
        resolved = path.resolve()
        if resolved.parent != self.config.worktree_root:
            raise GitHubSourceError(f'worktree配置先の外を指しています: {job_id}')
        entry = next((e for e in self._registered_worktrees()
                      if e.get('worktree')
                      and Path(e['worktree']).resolve() == resolved), None)
        if entry is None or 'bare' in entry:
            raise GitHubSourceError(
                f'このリポジトリに登録されたworktreeではありません: {job_id}')
        _, out = self._git(['rev-parse', 'HEAD'], cwd=resolved)
        head = normalize_sha(out.strip(), 'worktreeのHEAD')
        if entry.get('HEAD', '').lower() not in ('', head):
            raise GitHubSourceError(f'worktreeのHEAD記録が一致しません: {job_id}')
        return resolved, head

    def _changed_paths(self, worktree):
        """worktree内の変更パス（未追跡含む）をporcelain -zで列挙する。"""
        _, out = self._git(
            ['status', '--porcelain=v1', '-z', '--untracked-files=all'],
            cwd=worktree)
        items, paths, i = out.split('\0'), [], 0
        while i < len(items):
            entry = items[i]
            if len(entry) > 3:
                paths.append(entry[3:])
                if entry[0] in 'RC':  # rename/copyは旧パスが次要素に入る
                    i += 1
                    if i < len(items) and items[i]:
                        paths.append(items[i])
            i += 1
        return sorted(set(paths))

    def create_worktree(self, sha, job_id):
        """検証済みSHAから独立worktreeを作成する（detached HEAD）。

        ブランチをチェックアウトしないため、mainや作業ブランチの
        ローカルrefは動かない。既存作業ツリーがdirtyでも触らない。
        同名のディレクトリ・登録が残っている場合は上書きせず明示
        エラーにする（勝手な削除・再利用をしないため）。
        """
        self._require_enabled()
        target = normalize_sha(sha)
        path = self._worktree_path(job_id)
        # 自動クリーンアップ: 保持期限切れの検証用worktreeを掃除する。
        # 今作る job_id 自体は除外し、同名が残っていれば従来どおり
        # 明示エラーにする。掃除の失敗で作成自体は止めないが、
        # 結果は last_worktree_cleanup に残して確認できるようにする。
        try:
            self.last_worktree_cleanup = self.cleanup_expired_worktrees(
                active_job_ids={job_id})
        except Exception as e:
            self.last_worktree_cleanup = {
                'removed': [], 'skipped': [],
                'error': f'{type(e).__name__}: {e}'[:500]}
        with self.lock:
            self._require_repository()
            if path.exists() or path.is_symlink():
                raise GitHubSourceError(f'同名のworktreeが既に存在します: {job_id}')
            if any(e.get('worktree')
                   and Path(e['worktree']).resolve() == path.resolve()
                   for e in self._registered_worktrees()):
                raise GitHubSourceError(
                    f'同名のworktree登録が残っています（自動では掃除しません）: {job_id}')
            # GitHub側に存在することの裏付けがあるSHAだけを対象にする。
            branch_ref = f'refs/localai/github-source/{self.config.branch}'
            code, out = self._git(
                ['rev-parse', '--verify', '--quiet', f'{branch_ref}^{{commit}}'],
                check=False)
            backed = target in self._fetched_shas or (
                code == 0 and self._object_commit_sha(target)
                and self._is_ancestor(target, out.strip().lower()))
            if not backed:
                raise GitHubSourceError(
                    f'SHA {target} は未取得です。先にfetch_shaで取得・検証してください')
            if self._object_commit_sha(target) != target:
                raise GitHubSourceError(f'SHA {target} のオブジェクトがありません')
            self.config.worktree_root.mkdir(parents=True, exist_ok=True)
            self._git(['worktree', 'add', '--detach', str(path), target])
            try:
                resolved, head = self._resolve_worktree(job_id)
                if head != target:
                    raise GitHubSourceError(
                        f'worktreeのHEADが指定SHAと一致しません: {head} != {target}')
                dirty = self._changed_paths(resolved)
                if dirty:
                    raise GitHubSourceError(
                        '作成直後のworktreeがクリーンではありません: '
                        + ', '.join(dirty[:10]))
            except Exception:
                # 自分が今作ったものだけを片付ける。失敗しても元の
                # エラーを優先して伝える。
                self._git(['worktree', 'remove', '--force', str(path)],
                          check=False)
                raise
            return {'job_id': job_id, 'sha': target, 'worktree': str(resolved),
                    'branch': self.config.branch,
                    'base_sha': self.config.base_sha, 'clean': True}

    # --- 差分取得と後片付け --------------------------------------------
    @staticmethod
    def _check_rel_path(path):
        """差分対象パスを検証する（git_toolsの拒否規則に合わせる）。"""
        if not isinstance(path, str) or not path or len(path) > 400:
            raise GitHubSourceError('パスは空でない文字列で指定してください')
        clean = path.replace('\\', '/')
        parts = clean.split('/')
        if clean.startswith(('/', '-')) or ':' in clean \
                or any(part in ('', '.', '..') for part in parts):
            raise GitHubSourceError(f'リポジトリ相対パスで指定してください: {path}')
        if GitTools.denied(clean):
            raise GitHubSourceError(f'秘密・生成ファイルは対象外です: {path}')
        return clean

    def collect_diff(self, job_id, paths=None, max_chars=None):
        """worktreeのHEADに対する差分を取得する（読取のみ）。

        未追跡ファイルの内容は差分に含めず、一覧だけを返す（秘密
        ファイルの混入を避けるため）。秘密・生成ファイルに該当する
        変更は除外して excluded_files に明示する。pathsで対象外
        パスを指定した場合は明示エラーにする。
        """
        self._require_enabled()
        cap = self.config.max_diff_chars if max_chars is None else max_chars
        if type(cap) is not int or not 1000 <= cap <= 100000:
            raise GitHubSourceError('max_charsは1000〜100000の整数で指定してください')
        wanted = None
        if paths is not None:
            if not isinstance(paths, (list, tuple)) or len(paths) > 50:
                raise GitHubSourceError('pathsは50件以内のリストで指定してください')
            wanted = sorted({self._check_rel_path(p) for p in paths})
        with self.lock:
            self._require_repository()
            worktree, head = self._resolve_worktree(job_id)
            changed = self._changed_paths(worktree)
            excluded = [p for p in changed if GitTools.denied(p)]
            visible = [p for p in changed if not GitTools.denied(p)]
            if wanted is not None:
                visible = [p for p in visible if p in wanted]
            args = ['diff', '--no-color', 'HEAD']
            if wanted is not None:
                args += ['--', *wanted]
            elif excluded:
                # 除外対象を差分本文にも入れない。
                args += ['--', '.', *[f':(exclude){p}' for p in excluded]]
            _, diff = self._git(args, cwd=worktree)
            diff = _redact(diff)
            _, untracked_out = self._git(
                ['ls-files', '--others', '--exclude-standard', '-z'],
                cwd=worktree)
            untracked = sorted(p for p in untracked_out.split('\0')
                               if p and not GitTools.denied(p)
                               and (wanted is None or p in wanted))
            return {'job_id': job_id, 'sha': head, 'worktree': str(worktree),
                    'changed_files': visible, 'excluded_files': excluded,
                    'untracked_files': untracked,
                    'diff_includes_untracked': False,
                    'diff_sha256': hashlib.sha256(diff.encode()).hexdigest(),
                    'total_chars': len(diff), 'truncated': len(diff) > cap,
                    'diff': diff[:cap]}

    # --- 保持期限クリーンアップ ----------------------------------------
    # 最終更新時刻の走査上限。これを超えるworktreeは判定できない
    # ものとして消さない（安全側）。
    _CLEANUP_SCAN_LIMIT = 20000

    def _worktree_last_activity(self, worktree):
        """worktree内の最終更新時刻（epoch秒）。判定不能ならNone。

        作成時刻の記録が無いため、配下ファイル・ディレクトリの
        最新mtimeを最終利用とみなす。リンクは辿らない。走査上限
        超過・読み取り失敗は None（消さない側）に倒す。
        """
        latest = None
        seen = 0
        stack = [worktree]
        while stack:
            current = stack.pop()
            try:
                stamp = current.lstat().st_mtime
            except OSError:
                return None
            latest = stamp if latest is None else max(latest, stamp)
            if current.is_symlink() or not current.is_dir():
                continue
            try:
                children = list(current.iterdir())
            except OSError:
                return None
            seen += len(children)
            if seen > self._CLEANUP_SCAN_LIMIT:
                return None
            stack.extend(children)
        return latest

    def cleanup_expired_worktrees(self, active_job_ids=(), now=None):
        """保持期限を過ぎた検証用worktreeだけを自動削除する。

        削除条件はすべて満たす場合のみ:
        - worktree_root 直下で、このリポジトリに登録済み
        - 最終更新から worktree_retention_days（既定7日）を超過
        - 変更が残っていない（dirty は証拠として残す）
        - git worktree lock されていない
        - active_job_ids に含まれない

        実行中判定: チェック実行・作成・差分・削除はすべて同じ
        lock の下で行われるため、本メソッドが lock を取れている
        間、同一インスタンスで実行中の操作は存在しない。別
        プロセスが使う場合は lock 済みworktreeと dirty を除外し、
        呼び出し側が active_job_ids で明示できる。
        未登録ディレクトリ・配置先外・symlink は触らない。
        検証記録は削除しない。結果は removed / skipped（理由付き）。
        """
        self._require_enabled()
        if now is None:
            now = time.time()
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            raise GitHubSourceError('now はepoch秒で指定してください')
        active = {str(j) for j in (active_job_ids or ())}
        retention = self.config.worktree_retention_days
        removed, skipped = [], []
        with self.lock:
            self._require_repository()
            root = self.config.worktree_root
            if not root.is_dir():
                return {'removed': removed, 'skipped': skipped,
                        'retention_days': retention}
            registered = {}
            for entry in self._registered_worktrees():
                if entry.get('worktree') and 'bare' not in entry:
                    registered[Path(entry['worktree']).resolve()] = entry
            for child in sorted(root.iterdir(), key=lambda p: p.name):
                job_id = child.name
                if not _JOB_ID_RE.match(job_id) or '..' in job_id:
                    continue  # 対象外の名前は列挙もしない
                if child.is_symlink() or not child.is_dir():
                    skipped.append({'job_id': job_id,
                                    'reason': 'not_a_worktree_dir'})
                    continue
                entry = registered.get(child.resolve())
                if entry is None:
                    skipped.append({'job_id': job_id,
                                    'reason': 'unregistered'})
                    continue
                if job_id in active:
                    skipped.append({'job_id': job_id, 'reason': 'active'})
                    continue
                if 'locked' in entry:
                    skipped.append({'job_id': job_id, 'reason': 'locked'})
                    continue
                last = self._worktree_last_activity(child.resolve())
                if last is None:
                    skipped.append({'job_id': job_id,
                                    'reason': 'activity_unknown'})
                    continue
                if now - last <= retention * 86400:
                    skipped.append({'job_id': job_id,
                                    'reason': 'within_retention'})
                    continue
                try:
                    dirty = self._changed_paths(child.resolve())
                except Exception:
                    skipped.append({'job_id': job_id,
                                    'reason': 'status_unknown'})
                    continue
                if dirty:
                    skipped.append({'job_id': job_id, 'reason': 'dirty',
                                    'dirty_files': dirty[:50]})
                    continue
                # force は付けない。直前に変更が入れば git が拒否し、
                # その場合は残して理由を返す。
                try:
                    self._git(['worktree', 'remove', str(child.resolve())])
                except Exception as e:
                    skipped.append({'job_id': job_id,
                                    'reason': 'remove_failed',
                                    'detail': str(e)[-500:]})
                    continue
                if child.exists():
                    skipped.append({'job_id': job_id,
                                    'reason': 'remove_failed',
                                    'detail': '削除後も残っています'})
                    continue
                removed.append(job_id)
        return {'removed': removed, 'skipped': skipped,
                'retention_days': retention}

    def remove_worktree(self, job_id, force=False):
        """検証用worktreeを片付ける。対象外・未登録の場所は消さない。

        変更が残っている場合はforce=Trueの明示が無い限り拒否する。
        検証記録は監査のため削除しない。
        """
        self._require_enabled()
        with self.lock:
            self._require_repository()
            worktree, head = self._resolve_worktree(job_id)
            dirty = self._changed_paths(worktree)
            if dirty and not force:
                raise GitHubSourceError(
                    f'worktreeに変更が残っているため削除しません'
                    f'（{len(dirty)}件）。force=Trueで明示してください')
            args = ['worktree', 'remove'] + (['--force'] if force else []) \
                + [str(worktree)]
            self._git(args)
            if worktree.exists():
                raise GitHubSourceError(f'worktreeを削除できませんでした: {job_id}')
            return {'job_id': job_id, 'sha': head, 'removed': True,
                    'forced': bool(force), 'dirty_files': dirty[:50]}
