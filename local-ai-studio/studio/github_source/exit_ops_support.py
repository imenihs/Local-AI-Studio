"""B方式出口実行の記録・gh輸送・PR照会（R-02機能分割）。

ブランチ作成・PR・マージ・削除の出口操作そのものは exit_ops が持ち、
ここは出口記録の保存、gh/git実行の輸送部、PR状態の照会と
検証合格の束縛確認をmixinとして提供する。状態は GitHubSource 側。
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
from .validation import GitHubSourceError, _redact

_PR_URL_RE = re.compile(r'/pull/(\d+)(?:[/?#]|$)')
# gh へ渡さないトークン環境変数。認証は gh 自身のログインに限る。
_TOKEN_ENV = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN',
              'GITHUB_ENTERPRISE_TOKEN')


class ExitOpsSupportMixin:
    """ExitOpsMixinへ組み込む記録・輸送・照会系メソッド群（状態は持たない）。"""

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
