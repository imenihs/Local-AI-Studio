"""固定チェック実行と検証記録（監査）。

役割:
- worktree内で、ローカル設定に定義された固定テストプロファイル
  （argv列のみ）だけを実行する。ジョブやモデルがコマンド文字列を
  指定する経路は作らず、シェルも使わない。資格情報を含む環境
  変数は子プロセスへ渡さない。取得したコードの実行はサンド
  ボックスではないため、実行許可（allow_check_execution）は
  統合側が既存の二重opt-inを確認したうえで立てる前提である。
- 結果はworktreeの実HEAD（SHA）とJob IDに紐付けて記録する。
  未実施（プロファイル未定義・実行未許可・事前条件違反）は
  status='not_run' / passed=False とし、合格と混同できない形で
  残す。照会はSHA完全一致のみで、古いSHAの合格を別のSHAの合格
  として返すことは決してしない。
- 検証記録ファイルは原子的に置き換え、壊れた記録は黙って捨てず
  明示エラーにする（「未検証」に見せないため）。

状態（config / lock / _records）は source.py の GitHubSource が
所有し、本モジュールはその状態に対する操作だけをmixinとして
提供する。worktreeの特定は worktree.py の _resolve_worktree を
通し、開始時点でdirtyな場合はそのSHAの検証として実行しない。
"""
import copy
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone

from .validation import GitHubSourceError, _redact, normalize_sha


def _now_iso():
    return datetime.now(timezone.utc).isoformat()



class ChecksMixin:
    """GitHubSourceへ組み込むチェック・記録系メソッド群（状態は持たない）。"""

    # --- 固定チェック実行と検証記録 ------------------------------------
    def _load_records(self):
        path = self.config.verification_record_path
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            records = data['records']
            if data.get('version') != 1 or not isinstance(records, list):
                raise ValueError('形式が不正です')
            for record in records:
                sha = normalize_sha(record['sha'], '検証記録のSHA')
                if not isinstance(record, dict) or record.get('sha') != sha:
                    raise ValueError('検証記録のSHAが不正です')
                self._records.setdefault(sha, []).append(record)
        except (OSError, ValueError, KeyError, TypeError) as e:
            # 壊れた監査記録を黙って捨てて「未検証」に見せない。
            raise GitHubSourceError(f'検証記録を読み込めません: {path}（{e}）')

    def _save_records(self):
        path = self.config.verification_record_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        records = [r for sha in sorted(self._records)
                   for r in self._records[sha]]
        payload = json.dumps({'version': 1, 'records': records},
                             ensure_ascii=False, indent=2)
        # 原子的に置き換え、途中終了で監査記録を壊さない。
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

    def _record(self, record):
        self._records.setdefault(record['sha'], []).append(copy.deepcopy(record))
        self._save_records()
        return copy.deepcopy(record)

    def get_verification(self, sha, job_id=None, profile=None):
        """SHA完全一致の最新検証記録を返す。無ければNone。

        短縮SHAや別SHAの記録は決して返さない。同一SHAでも最新の記録が
        not_run/failならそれを返し、古い合格で上書きしない。
        """
        target = normalize_sha(sha)
        with self.lock:
            return self._latest_verification(target, job_id, profile)

    def _latest_verification(self, sha, job_id=None, profile=None):
        """ロック保持中の内部照会。最新記録だけを返し、古い合格で覆わない。"""
        for record in reversed(self._records.get(sha, [])):
            if job_id is not None and record.get('job_id') != job_id:
                continue
            if profile is not None and record.get('profile') != profile:
                continue
            return copy.deepcopy(record)
        return None

    def list_verifications(self, sha):
        """SHA完全一致の検証記録を古い順にすべて返す（監査用）。"""
        target = normalize_sha(sha)
        with self.lock:
            return copy.deepcopy(self._records.get(target, []))

    def _not_run_record(self, sha, job_id, profile, detail):
        """未実施を合格と混同できない形で記録して返す。"""
        now = _now_iso()
        return self._record({
            'sha': sha, 'job_id': job_id, 'profile': profile,
            'status': 'not_run', 'passed': False, 'exit_code': None,
            'started_at': now, 'finished_at': now, 'duration_seconds': 0.0,
            'branch': self.config.branch, 'base_sha': self.config.base_sha,
            'commands': [], 'log_tail': '', 'log_truncated': False,
            'detail': detail})

    @staticmethod
    def _clean_env(worktree):
        """資格情報を含む環境変数をチェック実行へ渡さない（test_runner方式）。"""
        env = {k: v for k, v in os.environ.items() if k.upper() in
               ('PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'TEMP',
                'TMP', 'LANG', 'LC_ALL', 'USERPROFILE', 'HOME', 'APPDATA',
                'LOCALAPPDATA', 'SYSTEMDRIVE', 'HOMEDRIVE', 'HOMEPATH')}
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUNBUFFERED'] = '1'
        env['PYTHONPATH'] = str(worktree)
        env['GIT_TERMINAL_PROMPT'] = '0'
        return env

    def _run_argv(self, argv, worktree, env, timeout):
        """固定argvを1つ実行し (status, exit_code, log, truncated, 秒) を返す。"""
        argv = list(argv)
        exe = argv[0].replace('\\', '/')
        if '/' in exe:
            # worktree相対の実行ファイルは、実体がworktree内にある場合のみ。
            resolved = (worktree / exe).resolve()
            if not resolved.is_relative_to(worktree) or not resolved.is_file():
                return 'error', None, f'実行ファイルがworktree内にありません: {argv[0]}', False, 0.0
            argv[0] = str(resolved)
        started = time.monotonic()
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(
                    argv, cwd=str(worktree), env=env, stdout=output,
                    stderr=subprocess.STDOUT, timeout=timeout)
                status = 'pass' if result.returncode == 0 else 'fail'
                exit_code = result.returncode
            except subprocess.TimeoutExpired:
                # 子プロセスは止めるが、孫プロセスの完全な停止は保証しない
                # （既存test_runnerと同じくベストエフォート）。
                status, exit_code = 'timeout', None
            except OSError as e:
                status, exit_code = 'error', None
                output.write(f'起動できませんでした: {argv[0]}: {e}'.encode())
            duration = time.monotonic() - started
            size = output.tell()
            cap = self.config.max_log_chars
            # ログは末尾を上限付きで保持する。巨大出力でメモリを圧迫しない。
            output.seek(max(0, size - cap * 4))
            log = _redact(output.read().decode('utf-8', 'replace'))
            truncated = size > cap * 4 or len(log) > cap
            return status, exit_code, log[-cap:], truncated, duration

    def run_checks_in_worktree(self, job_id, profile='default', expected_sha=None):
        """worktree内で固定テストプロファイルを実行し、結果を記録する。

        結果はworktreeの実HEAD（SHA）とJob IDに紐付ける。呼び出し側が
        SHAを偽れないよう、SHAはworktreeから読み取る。expected_shaと
        異なる場合や、開始時点でworktreeがdirtyな場合は実行せず、
        not_runとして記録したうえで明示エラーにする（そのSHAの状態を
        検証したことにはならないため）。
        プロファイル未定義・実行未許可は、not_runの記録を返して
        合格扱いにしない。
        """
        self._require_enabled()
        if not isinstance(profile, str) or not profile:
            raise GitHubSourceError('テストプロファイル名を指定してください')
        with self.lock:
            self._require_repository()
            worktree, head = self._resolve_worktree(job_id)
            if expected_sha is not None \
                    and normalize_sha(expected_sha, '期待SHA') != head:
                self._not_run_record(
                    head, job_id, profile,
                    f'期待SHA {normalize_sha(expected_sha)} とworktreeのHEAD '
                    f'{head} が一致しないため実行しませんでした')
                raise GitHubSourceError(
                    f'worktreeのHEAD {head} が期待SHAと一致しません')
            dirty = self._changed_paths(worktree)
            if dirty:
                self._not_run_record(
                    head, job_id, profile,
                    '開始時点でworktreeに変更があるため実行しませんでした: '
                    + ', '.join(dirty[:10]))
                raise GitHubSourceError(
                    'worktreeに変更があるため、そのSHAの検証として実行できません: '
                    + ', '.join(dirty[:10]))
            if not self.config.allow_check_execution:
                return self._not_run_record(
                    head, job_id, profile,
                    'チェック実行が許可されていません'
                    '（allow_check_executionが無効）。未実施であり合格ではありません')
            definition = self.config.test_profiles.get(profile)
            if definition is None:
                return self._not_run_record(
                    head, job_id, profile,
                    f'テストプロファイル {profile!r} がローカル設定にありません。'
                    '未実施であり合格ではありません')

            started_at, started = _now_iso(), time.monotonic()
            deadline = started + definition['timeout_seconds']
            env = self._clean_env(worktree)
            results, overall, overall_exit = [], 'pass', 0
            for argv in definition['commands']:
                if overall != 'pass':
                    # 前段が失敗したら後段は未実施として明示する。
                    results.append({'argv': list(argv), 'status': 'not_run',
                                    'exit_code': None, 'duration_seconds': 0.0,
                                    'log_tail': '', 'log_truncated': False})
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    status, exit_code, log, truncated, duration = \
                        'timeout', None, '', False, 0.0
                else:
                    status, exit_code, log, truncated, duration = self._run_argv(
                        argv, worktree, env, remaining)
                results.append({'argv': list(argv), 'status': status,
                                'exit_code': exit_code,
                                'duration_seconds': round(duration, 3),
                                'log_tail': log, 'log_truncated': truncated})
                if status != 'pass':
                    overall, overall_exit = status, exit_code
            duration = time.monotonic() - started
            log_tail = results[-1]['log_tail'] if results else ''
            record = self._record({
                'sha': head, 'job_id': job_id, 'profile': profile,
                'status': overall, 'passed': overall == 'pass',
                'exit_code': overall_exit,
                'started_at': started_at, 'finished_at': _now_iso(),
                'duration_seconds': round(duration, 3),
                'branch': self.config.branch, 'base_sha': self.config.base_sha,
                'commands': results,
                'log_tail': log_tail[-self.config.max_log_chars:],
                'log_truncated': any(r['log_truncated'] for r in results),
                # チェック自体が生成した変更は監査情報として残す。
                'changed_after': self._changed_paths(worktree)[:50],
                'detail': ('全コマンドが終了コード0で完了しました'
                           if overall == 'pass'
                           else f'チェック結果は {overall} です')})
            return {**record, 'worktree': str(worktree)}
