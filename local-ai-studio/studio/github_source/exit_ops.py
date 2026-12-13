"""B方式の出口実行経路（ブランチ作成・PR・マージ・ブランチ削除）。

設計（2026-12-13 ユーザ判断）:
- 作業ブランチはプロジェクト（GitHubソース）ごとに1本固定
  （設定 branch、例 feat/work）。機能ごとにブランチを切らない。
  マージ後に削除し、次回は同名で作り直す。呼び出し側が任意の
  ブランチ名を指定する入口は作らない。
- ブランチ作成・削除は git push（SSH鍵や資格情報ヘルパーなど
  Local AI Studio の外で管理される認証）で行い、PR作成・マージは
  gh CLI（gh 自身のログイン）で行う。PAT等の認証情報は保存も
  受け取りもしない。環境変数のトークン（GH_TOKEN等）も gh へ
  渡さない。gh が無い・未ログインなら明示エラーにする。
- 書き込みは二重ゲート: ローカル設定 allow_github_write（初期
  無効）と、呼び出しごとの confirm=true。dry_run=true の場合は
  事前条件だけ確認して何も実行しない（confirm 不要）。
- 基底SHA固定: ブランチ作成は指定した基底SHAが基底ブランチ履歴
  にある場合だけ、そのSHAから作る。同名ブランチがあれば上書き
  せず停止する（--force-with-lease の空期待値で競合時も守る）。
- PR・マージは検証記録（SHA + job_id + profile の最新記録が
  pass）と束縛する。未実施（not_run）・不合格・別SHA・別jobの
  合格では進めない。ブランチ先端が検証済みSHAから動いていたら
  停止する。マージは --match-head-commit で先端SHAを固定し、
  競合（CONFLICTING / DIRTY）は自動解決せず停止する。
  ブランチ保護を迂回する --admin や自動マージ予約は使わない。
- ブランチ削除はマージ済み証拠（マージ済みPRの head SHA 一致、
  または基底ブランチへの取り込み済み）がある場合だけ行い、
  先端SHAを lease で固定する。削除後に残っていれば明示エラー。
- 出口操作は成否とも記録（exit_record_path）へ残す。記録には
  秘密情報を含めない。

状態（config / lock / 検証記録 / 出口記録）は source.py の
GitHubSource が所有し、本モジュールはその状態に対する操作だけを
mixinとして提供する。単体ではインスタンス化しない。
"""
import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse

from .checks import _now_iso
from .validation import (GitHubSourceError, _redact, normalize_sha,
                         validate_job_id, validate_pr_text)

_MERGE_METHODS = ('merge', 'squash', 'rebase')
_PR_URL_RE = re.compile(r'/pull/(\d+)(?:[/?#]|$)')
# gh へ渡さないトークン環境変数。認証は gh 自身のログインに限る。
_TOKEN_ENV = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN',
              'GITHUB_ENTERPRISE_TOKEN')


class ExitOpsMixin:
    """GitHubSourceへ組み込む出口実行系メソッド群（状態は持たない）。"""

    # --- 出口記録（監査） ---------------------------------------------
    def _load_exit_records(self):
        path = self.config.exit_record_path
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            records = data['records']
            if data.get('version') != 1 or not isinstance(records, list) \
                    or any(not isinstance(r, dict) for r in records):
                raise ValueError('形式が不正です')
            self._exit_records = records
        except (OSError, ValueError, KeyError, TypeError) as e:
            # 壊れた監査記録を黙って捨てて「未実施」に見せない。
            raise GitHubSourceError(f'出口操作記録を読み込めません: {path}（{e}）')

    def _save_exit_records(self):
        path = self.config.exit_record_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({'version': 1, 'records': self._exit_records},
                             ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(payload + '\n')
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _record_exit(self, record):
        record = {'at': _now_iso(), 'branch': self.config.branch,
                  'base_branch': self.config.base_branch, **record}
        self._exit_records.append(copy.deepcopy(record))
        self._save_exit_records()
        return copy.deepcopy(record)

    def list_exit_records(self, limit=20):
        """出口操作記録を新しい順に返す（監査用）。"""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise GitHubSourceError('limitは1〜200の整数で指定してください')
        with self.lock:
            return copy.deepcopy(list(reversed(self._exit_records))[:limit])

    # --- 共通ゲート ----------------------------------------------------
    def _require_write(self, confirm, dry_run):
        self._require_enabled()
        if dry_run:
            return
        if not self.config.allow_github_write:
            raise GitHubSourceError(
                'GitHub書き込みは無効です（ローカル設定で'
                'allow_github_writeを有効化してください）')
        if confirm is not True:
            raise GitHubSourceError(
                'GitHub書き込みには内容確認（confirm=true）が必要です')

    def _run_exit(self, operation, dry_run, body, record_fields):
        """出口操作を実行し、成否を記録する。dry-run は記録しない。"""
        try:
            result = body()
        except GitHubSourceError as e:
            if not dry_run:
                try:
                    self._record_exit({**record_fields, 'operation': operation,
                                       'status': 'failed',
                                       'detail': _redact(str(e))[:1000]})
                except Exception:
                    pass  # 記録失敗で元の明示エラーを覆わない
            raise
        if not dry_run and result.get('executed'):
            try:
                self._record_exit({**record_fields, 'operation': operation,
                                   'status': 'succeeded',
                                   'pr_number': result.get('pr_number'),
                                   'pr_url': result.get('pr_url'),
                                   'merge_commit_sha': result.get(
                                       'merge_commit_sha'),
                                   'detail': result.get('detail', '')})
            except Exception as e:
                # 外部操作は完了済みで戻せない。失敗扱いにせず、記録
                # できなかったことを結果へ明示する。
                result['record_warning'] = (
                    f'出口操作記録を保存できませんでした: {_redact(str(e))[:300]}')
        return result

    # --- remote のブランチ状態 -----------------------------------------
    def _remote_heads(self, remote_target):
        """remote のブランチ先端 {名前: SHA} を ls-remote で取得する。"""
        code, out = self._git(['ls-remote', '--heads', remote_target],
                              check=False)
        if code:
            raise GitHubSourceError(
                'remoteのブランチ一覧を取得できませんでした'
                '（認証はSSH鍵や資格情報ヘルパーなど外部で管理してください）')
        heads = {}
        for line in out.splitlines():
            sha, _, ref = line.partition('\t')
            if ref.startswith('refs/heads/') and len(sha.strip()) in (40, 64):
                heads[ref[len('refs/heads/'):]] = sha.strip().lower()
        return heads

    def _fetch_branch_tip(self, branch, expected_tip):
        """ブランチを専用名前空間refへ取得し、先端SHA一致を検証する。"""
        ref = f'refs/localai/github-source/{branch}'
        code, _ = self._git(
            ['fetch', '--no-tags', '--no-recurse-submodules',
             self.config.remote, f'+refs/heads/{branch}:{ref}'], check=False)
        if code:
            raise GitHubSourceError(f'ブランチ {branch} の取得に失敗しました')
        _, out = self._git(['rev-parse', f'{ref}^{{commit}}'])
        tip = out.strip().lower()
        if tip != expected_tip:
            raise GitHubSourceError(
                f'ブランチ {branch} の先端が取得中に変わりました'
                f'（{expected_tip} → {tip}）。再確認してください')
        return tip

    def _push_ref(self, remote_target, refspec, lease_ref, lease_expected):
        """lease付きで1本だけ push する。競合・拒否は明示エラー。"""
        code, _ = self._git(
            ['push', f'--force-with-lease={lease_ref}:{lease_expected}',
             remote_target, refspec], check=False)
        return code == 0

    # --- gh CLI ---------------------------------------------------------
    def _github_repo_slug(self, remote_target):
        """gh --repo 用の指定を返す。導出できなければ明示エラー。"""
        if self.config.github_repo:
            return self.config.github_repo
        target = remote_target.strip()
        host = path = None
        if '://' in target:
            parsed = urlparse(target)
            host, path = parsed.hostname, parsed.path.strip('/')
        elif '@' in target and ':' in target:
            host = target.split('@', 1)[1].split(':', 1)[0]
            path = target.split(':', 1)[1].strip('/')
        if host and path and path.endswith('.git'):
            path = path[:-4]
        parts = path.split('/') if path else []
        if not host or len(parts) != 2 or not all(parts):
            raise GitHubSourceError(
                'remoteからGitHubリポジトリ（owner/repo）を導出できません。'
                'ローカル設定で github_repo を指定してください')
        return f'{parts[0]}/{parts[1]}' if host == 'github.com' \
            else f'{host}/{parts[0]}/{parts[1]}'

    def _gh(self, args):
        """gh CLI を引数配列で実行し (終了コード, stdout) を返す。

        認証は gh 自身のログイン（キーリング等）に限る。トークン
        環境変数は渡さず、PATを保存・受け取りもしない。テストでは
        gh_runner（args -> (code, out, err)）を差し替えられる。
        """
        runner = getattr(self, 'gh_runner', None)
        if runner is not None:
            code, out, err = runner(list(args))
        else:
            exe = shutil.which('gh')
            if not exe:
                raise GitHubSourceError(
                    'gh CLI が見つかりません。PR作成・マージには gh の'
                    'インストールと gh auth login（認証はgh側で管理）が必要です')
            env = {k: v for k, v in os.environ.items() if k not in _TOKEN_ENV}
            env.update({'GH_PROMPT_DISABLED': '1', 'NO_COLOR': '1',
                        'GIT_TERMINAL_PROMPT': '0'})
            try:
                result = subprocess.run(
                    [exe, *args], capture_output=True, env=env,
                    timeout=self.config.git_timeout_seconds)
            except subprocess.TimeoutExpired:
                raise GitHubSourceError(
                    f'gh {args[0]} {args[1] if len(args) > 1 else ""} '
                    'がタイムアウトしました')
            code = result.returncode
            out = result.stdout.decode('utf-8', 'replace')
            err = result.stderr.decode('utf-8', 'replace')
        if code:
            detail = _redact(err).strip()[:800]
            raise GitHubSourceError(
                f'gh {" ".join(args[:2])} に失敗しました'
                '（gh auth login 済みか確認してください）'
                + (f': {detail}' if detail else ''))
        return out

    def _gh_json(self, args):
        out = self._gh(args)
        try:
            return json.loads(out)
        except ValueError:
            raise GitHubSourceError('gh の出力（JSON）を解釈できませんでした')

    def _list_prs(self, slug):
        """固定作業ブランチ→基底ブランチのPR一覧（全状態）を返す。"""
        prs = self._gh_json([
            'pr', 'list', '--repo', slug, '--head', self.config.branch,
            '--base', self.config.base_branch, '--state', 'all',
            '--limit', '20', '--json',
            'number,state,url,title,headRefOid,baseRefName,headRefName,'
            'mergedAt,mergeCommit,isDraft'])
        if not isinstance(prs, list):
            raise GitHubSourceError('gh pr list の出力形式が不正です')
        return [p for p in prs if isinstance(p, dict)
                and p.get('headRefName') == self.config.branch
                and p.get('baseRefName') == self.config.base_branch]

    def _view_pr(self, slug, pr_number):
        pr = self._gh_json([
            'pr', 'view', str(pr_number), '--repo', slug, '--json',
            'number,state,url,title,headRefOid,baseRefName,headRefName,'
            'mergeable,mergeStateStatus,mergedAt,mergeCommit,isDraft'])
        if not isinstance(pr, dict) or pr.get('number') != pr_number:
            raise GitHubSourceError(f'PR #{pr_number} の情報を取得できませんでした')
        return pr

    @staticmethod
    def _pr_summary(pr):
        merge_commit = pr.get('mergeCommit') or {}
        return {'pr_number': pr.get('number'), 'pr_url': pr.get('url'),
                'state': pr.get('state'), 'title': pr.get('title'),
                'head_sha': (pr.get('headRefOid') or '').lower() or None,
                'mergeable': pr.get('mergeable'),
                'merge_state_status': pr.get('mergeStateStatus'),
                'is_draft': bool(pr.get('isDraft')),
                'merged_at': pr.get('mergedAt'),
                'merge_commit_sha': (merge_commit.get('oid') or '').lower()
                if isinstance(merge_commit, dict) else None}

    def _require_passed_verification(self, sha, job_id, profile):
        """SHA+job_id+profile の最新検証記録が pass の場合だけ通す。"""
        record = self._latest_verification(sha, job_id, profile)
        if record is None:
            raise GitHubSourceError(
                f'SHA {sha} / job {job_id} / profile {profile} の検証記録が'
                'ありません。先に github_verify_sha で検証してください')
        if not record.get('passed') or record.get('status') != 'pass':
            raise GitHubSourceError(
                f'SHA {sha} / job {job_id} の最新検証は '
                f"{record.get('status')} です。不合格・未実施のSHAは"
                'PR・マージへ進めません')
        return record

    # --- 状態確認 -------------------------------------------------------
    def exit_status(self, job_id=None, profile='default'):
        """固定作業ブランチ・基底・PR・検証の現在状態を返す（読み取り専用）。"""
        self._require_enabled()
        if job_id is not None:
            job_id = validate_job_id(job_id)
        with self.lock:
            self._require_repository()
            _, remote_target = self._check_remote()
            heads = self._remote_heads(remote_target)
            branch_tip = heads.get(self.config.branch)
            result = {
                'branch': self.config.branch,
                'base_branch': self.config.base_branch,
                'branch_exists': branch_tip is not None,
                'branch_tip': branch_tip,
                'base_tip': heads.get(self.config.base_branch),
                'write_enabled': self.config.allow_github_write,
                'github_repo': None, 'pull_requests': [],
                'pr_unavailable_reason': None,
                'verification': None,
                'exit_records': copy.deepcopy(
                    list(reversed(self._exit_records))[:10]),
            }
            if branch_tip:
                result['verification'] = self._latest_verification(
                    branch_tip, job_id, profile if job_id else None)
            try:
                slug = self._github_repo_slug(remote_target)
                result['github_repo'] = slug
                result['pull_requests'] = [
                    self._pr_summary(p) for p in self._list_prs(slug)]
            except GitHubSourceError as e:
                # PR状態が取れないことを「PRなし」と混同させない。
                result['pr_unavailable_reason'] = str(e)
            return result

    # --- ブランチ作成 ---------------------------------------------------
    def create_work_branch(self, base_sha, job_id, confirm=False,
                           dry_run=False):
        """固定作業ブランチを基底SHAから作成する。同名があれば停止。"""
        base = normalize_sha(base_sha, '基底SHA')
        job_id = validate_job_id(job_id)
        with self.lock:
            def body():
                self._require_write(confirm, dry_run)
                self._require_repository()
                _, remote_target = self._check_remote()
                heads = self._remote_heads(remote_target)
                branch, base_branch = self.config.branch, self.config.base_branch
                if branch in heads:
                    raise GitHubSourceError(
                        f'固定作業ブランチ {branch} は既に存在します'
                        f'（先端 {heads[branch]}）。上書きせず停止します。'
                        '前回分をマージ・削除してから作り直してください')
                if base_branch not in heads:
                    raise GitHubSourceError(
                        f'基底ブランチ {base_branch} がremoteにありません')
                self._fetch_branch_tip(base_branch, heads[base_branch])
                if self._object_commit_sha(base) != base \
                        or not self._is_ancestor(base, heads[base_branch]):
                    raise GitHubSourceError(
                        f'基底SHA {base} は基底ブランチ {base_branch} の'
                        '履歴にありません。基底SHAを固定し直してください')
                result = {'branch': branch, 'base_branch': base_branch,
                          'base_sha': base, 'job_id': job_id,
                          'executed': False, 'dry_run': bool(dry_run),
                          'detail': f'{branch} を基底SHA {base} から作成'}
                if dry_run:
                    return result
                # 空期待値のleaseで「存在しない場合だけ作成」を競合時も守る。
                if not self._push_ref(remote_target,
                                      f'{base}:refs/heads/{branch}',
                                      f'refs/heads/{branch}', ''):
                    raise GitHubSourceError(
                        f'作業ブランチ {branch} の作成に失敗しました'
                        '（同名ブランチの競合・権限・認証を確認してください）')
                tip = self._remote_heads(remote_target).get(branch)
                if tip != base:
                    raise GitHubSourceError(
                        f'作成後の先端が基底SHAと一致しません（{tip}）。'
                        'ブランチの状態を確認してください')
                result['executed'] = True
                return result
            return self._run_exit('create_branch', dry_run, body,
                                  {'base_sha': base, 'job_id': job_id})

    # --- PR作成 ---------------------------------------------------------
    def create_pull_request(self, sha, job_id, title, body='',
                            profile='default', confirm=False, dry_run=False):
        """検証合格SHAで固定作業ブランチ→基底ブランチのPRを作成する。"""
        head = normalize_sha(sha, '先端SHA')
        job_id = validate_job_id(job_id)
        title, body = validate_pr_text(title, body)
        if not isinstance(profile, str) or not profile:
            raise GitHubSourceError('テストプロファイル名を指定してください')
        with self.lock:
            def run():
                self._require_write(confirm, dry_run)
                self._require_repository()
                _, remote_target = self._check_remote()
                heads = self._remote_heads(remote_target)
                branch, base_branch = self.config.branch, self.config.base_branch
                if heads.get(branch) != head:
                    raise GitHubSourceError(
                        f'作業ブランチ {branch} の先端 '
                        f"{heads.get(branch) or '（なし）'} が指定SHA {head} と"
                        '一致しません。先端が動いた場合は再検証してください')
                if base_branch not in heads:
                    raise GitHubSourceError(
                        f'基底ブランチ {base_branch} がremoteにありません')
                record = self._require_passed_verification(head, job_id, profile)
                self._fetch_branch_tip(base_branch, heads[base_branch])
                self._fetch_branch_tip(branch, head)
                if self._is_ancestor(head, heads[base_branch]):
                    raise GitHubSourceError(
                        '作業ブランチの変更は基底ブランチへ取り込み済みで、'
                        'PRに差分がありません')
                slug = self._github_repo_slug(remote_target)
                for pr in self._list_prs(slug):
                    if pr.get('state') == 'OPEN':
                        raise GitHubSourceError(
                            f"開いているPR #{pr.get('number')} が既にあります"
                            f"（{pr.get('url')}）。二重に作成しません")
                verification_note = (
                    '\n\n---\n検証記録（Local AI Studio）\n'
                    f'- 先端SHA: `{head}`\n- job_id: `{job_id}`\n'
                    f'- profile: `{profile}`\n'
                    f"- 結果: pass（{record.get('finished_at')}）\n"
                    f'- 固定作業ブランチ: `{branch}` → `{base_branch}`\n')
                result = {'branch': branch, 'base_branch': base_branch,
                          'head_sha': head, 'job_id': job_id,
                          'profile': profile, 'github_repo': slug,
                          'executed': False, 'dry_run': bool(dry_run),
                          'detail': f'PR作成 {branch} → {base_branch}（{head}）'}
                if dry_run:
                    return result
                out = self._gh([
                    'pr', 'create', '--repo', slug, '--base', base_branch,
                    '--head', branch, '--title', title,
                    '--body', (body or title) + verification_note])
                match = _PR_URL_RE.search(out)
                if not match:
                    raise GitHubSourceError(
                        'PR作成の結果（URL）を確認できませんでした。'
                        'ブランチは残っています。GitHub上で確認してください')
                try:
                    pr = self._view_pr(slug, int(match.group(1)))
                except GitHubSourceError as e:
                    raise GitHubSourceError(
                        f'PR #{match.group(1)} は作成されましたが状態を'
                        f'確認できませんでした（{e}）。GitHub上で確認して'
                        'ください') from None
                summary = self._pr_summary(pr)
                if summary['head_sha'] != head or pr.get('state') != 'OPEN':
                    raise GitHubSourceError(
                        f"PR #{summary['pr_number']} は作成されましたが先端が"
                        f"検証済みSHAと一致しません（{summary['head_sha']}）。"
                        'マージせず状態を確認してください')
                result.update(summary)
                result['executed'] = True
                return result
            return self._run_exit('create_pull_request', dry_run, run,
                                  {'head_sha': head, 'job_id': job_id,
                                   'profile': profile})

    # --- マージ ---------------------------------------------------------
    def merge_pull_request(self, pr_number, sha, job_id, profile='default',
                           method='merge', confirm=False, dry_run=False):
        """検証合格SHAのPRをマージする。競合は自動解決せず停止する。"""
        head = normalize_sha(sha, '先端SHA')
        job_id = validate_job_id(job_id)
        if type(pr_number) is not int or pr_number < 1:
            raise GitHubSourceError('pr_numberは正の整数で指定してください')
        if method not in _MERGE_METHODS:
            raise GitHubSourceError(
                'methodは merge / squash / rebase のいずれかで指定してください')
        if not isinstance(profile, str) or not profile:
            raise GitHubSourceError('テストプロファイル名を指定してください')
        with self.lock:
            def run():
                self._require_write(confirm, dry_run)
                self._require_repository()
                _, remote_target = self._check_remote()
                self._require_passed_verification(head, job_id, profile)
                slug = self._github_repo_slug(remote_target)
                pr = self._view_pr(slug, pr_number)
                summary = self._pr_summary(pr)
                if pr.get('headRefName') != self.config.branch \
                        or pr.get('baseRefName') != self.config.base_branch:
                    raise GitHubSourceError(
                        f'PR #{pr_number} は固定作業ブランチ '
                        f'{self.config.branch} → {self.config.base_branch} '
                        'のPRではありません')
                if pr.get('state') != 'OPEN':
                    raise GitHubSourceError(
                        f"PR #{pr_number} は {pr.get('state')} で、"
                        'マージできません')
                if summary['head_sha'] != head:
                    raise GitHubSourceError(
                        f'PR #{pr_number} の先端 {summary["head_sha"]} が'
                        f'検証済みSHA {head} と一致しません。再検証してください')
                if summary['is_draft']:
                    raise GitHubSourceError(
                        f'PR #{pr_number} はドラフトです。レビュー可能に'
                        'してからマージしてください')
                mergeable = pr.get('mergeable')
                state_status = pr.get('mergeStateStatus')
                if mergeable == 'CONFLICTING' or state_status == 'DIRTY':
                    raise GitHubSourceError(
                        f'PR #{pr_number} に競合があります。自動解決は'
                        'しません。作業ブランチ側で解消し、解消後のSHAを'
                        '再検証してからマージしてください')
                if mergeable != 'MERGEABLE':
                    raise GitHubSourceError(
                        f'PR #{pr_number} のマージ可否が確定していません'
                        f'（mergeable={mergeable}、'
                        f'mergeStateStatus={state_status}）。'
                        '少し待って状態確認からやり直してください')
                if state_status in ('BLOCKED', 'UNSTABLE'):
                    raise GitHubSourceError(
                        f'PR #{pr_number} は {state_status} です。'
                        '必須チェック・レビュー条件を満たしてから'
                        'マージしてください（保護の迂回はしません）')
                heads = self._remote_heads(remote_target)
                result = {'branch': self.config.branch,
                          'base_branch': self.config.base_branch,
                          'head_sha': head, 'job_id': job_id,
                          'profile': profile, 'method': method,
                          'base_tip': heads.get(self.config.base_branch),
                          'executed': False, 'dry_run': bool(dry_run),
                          'detail': f'PR #{pr_number} を{method}でマージ（{head}）',
                          **summary}
                if state_status == 'BEHIND':
                    result['warning'] = (
                        '基底ブランチが進んでいます。マージ後SHAの再検証を'
                        '必ず行ってください')
                if dry_run:
                    return result
                # --match-head-commit で検証済み先端以外をマージしない。
                # --admin / --auto / --delete-branch は使わない。
                self._gh(['pr', 'merge', str(pr_number), '--repo', slug,
                          f'--{method}', '--match-head-commit', head])
                try:
                    merged = self._pr_summary(self._view_pr(slug, pr_number))
                except GitHubSourceError as e:
                    raise GitHubSourceError(
                        f'PR #{pr_number} のマージ実行後に状態を確認'
                        f'できませんでした（{e}）。GitHub上で確認して'
                        'ください') from None
                if merged['state'] != 'MERGED' or not merged['merge_commit_sha']:
                    raise GitHubSourceError(
                        f'PR #{pr_number} のマージ完了を確認できませんでした'
                        f"（state={merged['state']}）。GitHub上で確認してください")
                result.update(merged)
                result['executed'] = True
                result['next_steps'] = [
                    f"マージ後SHA {merged['merge_commit_sha']} を "
                    'github_verify_sha で再検証する',
                    '再検証後に固定作業ブランチを削除する'
                    '（次回は同名で作り直す）',
                    '対象PCへの反映は別途承認する',
                ]
                return result
            return self._run_exit('merge_pull_request', dry_run, run,
                                  {'head_sha': head, 'job_id': job_id,
                                   'profile': profile, 'pr_number': pr_number})

    # --- ブランチ削除 ---------------------------------------------------
    def delete_work_branch(self, sha=None, job_id=None, confirm=False,
                           dry_run=False):
        """マージ済みの固定作業ブランチを削除する。失敗は明示する。"""
        expected = normalize_sha(sha, '先端SHA') if sha is not None else None
        if job_id is not None:
            job_id = validate_job_id(job_id)
        with self.lock:
            def run():
                self._require_write(confirm, dry_run)
                self._require_repository()
                _, remote_target = self._check_remote()
                heads = self._remote_heads(remote_target)
                branch, base_branch = self.config.branch, self.config.base_branch
                tip = heads.get(branch)
                if tip is None:
                    return {'branch': branch, 'base_branch': base_branch,
                            'executed': False, 'already_absent': True,
                            'dry_run': bool(dry_run),
                            'detail': f'{branch} は既にありません'}
                if expected is not None and expected != tip:
                    raise GitHubSourceError(
                        f'作業ブランチ {branch} の先端 {tip} が指定SHA '
                        f'{expected} と一致しません。削除せず停止します')
                # マージ済み証拠: (1) マージ済みPRの head SHA 一致、
                # (2) 基底ブランチへ取り込み済み（merge方式の場合）。
                evidence = None
                pr_reason = None
                try:
                    slug = self._github_repo_slug(remote_target)
                    for pr in self._list_prs(slug):
                        if pr.get('state') == 'OPEN':
                            raise GitHubSourceError(
                                f"開いているPR #{pr.get('number')} があるため"
                                f'{branch} は削除しません')
                        if pr.get('state') == 'MERGED' \
                                and (pr.get('headRefOid') or '').lower() == tip:
                            evidence = f"マージ済みPR #{pr.get('number')}"
                except GitHubSourceError as e:
                    if '開いているPR' in str(e):
                        raise
                    pr_reason = str(e)
                if evidence is None and base_branch in heads:
                    self._fetch_branch_tip(base_branch, heads[base_branch])
                    self._fetch_branch_tip(branch, tip)
                    if self._is_ancestor(tip, heads[base_branch]):
                        evidence = f'{base_branch} へ取り込み済み'
                if evidence is None:
                    raise GitHubSourceError(
                        f'{branch}（先端 {tip}）のマージ済み証拠が無いため'
                        '削除しません'
                        + (f'（PR確認不可: {pr_reason}）' if pr_reason else ''))
                result = {'branch': branch, 'base_branch': base_branch,
                          'head_sha': tip, 'job_id': job_id,
                          'evidence': evidence, 'executed': False,
                          'dry_run': bool(dry_run),
                          'detail': f'{branch} を削除（{evidence}、先端 {tip}）'}
                if dry_run:
                    return result
                if not self._push_ref(remote_target, f':refs/heads/{branch}',
                                      f'refs/heads/{branch}', tip):
                    raise GitHubSourceError(
                        f'作業ブランチ {branch} の削除に失敗しました。'
                        'ブランチは残っています（権限・保護設定・先端の'
                        '変化を確認してください）')
                remaining = self._remote_heads(remote_target).get(branch)
                if remaining is not None:
                    raise GitHubSourceError(
                        f'作業ブランチ {branch} の削除後も残っています'
                        f'（先端 {remaining}）。削除失敗として扱います')
                result['executed'] = True
                return result
            return self._run_exit('delete_branch', dry_run, run,
                                  {'head_sha': expected, 'job_id': job_id})
