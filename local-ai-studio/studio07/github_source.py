"""B方式（GitHub直接編集）の検証連携基盤。

前提と責務の境界（docs/REMOTE_DEVELOPMENT_DESIGN.md §3.5）:
- GitHub上の編集主体は監督AIのGitHub連携であり、本モジュールは
  PAT等のGitHub認証情報を保存も受け取りもしない。fetchの認証は
  SSH鍵やOSの資格情報ヘルパーなど、Local AI Studioの外で管理される
  仕組みに委ねる。そのためremote URLへの認証情報の埋め込みは拒否する。
- 本モジュールが担うのは、指定コミットSHAの取得と一致検証、既存の
  作業ツリーに触らない独立worktreeでの固定チェック実行、結果の
  SHA + Job IDへの紐付け、検証記録の保存・照会（監査）だけである。
- mainへの直接操作（push / merge / pull / checkout / commit等）は
  APIとして提供しない。作業ブランチ名にmain/masterも指定できない。
  mergeや正式反映は人間・監督AIの別途承認による操作であり、本
  モジュールの範囲外である。

安全上の原則は既存モジュール（git_tools.py / test_runner.py）に合わせる:
- git実行は引数配列のsubprocessのみ（シェル解釈なし）、タイムアウト付き。
- 許可フラグは初期False。有効化はローカル設定でのみ行い、統合側は
  既存の二重opt-in（allow_host_test_execution + 環境変数）を確認した
  うえで allow_check_execution を立てること。取得したコードの実行は
  サンドボックスではない。
- 未実施（プロファイル未定義・実行未許可・事前条件違反）は合格扱いに
  せず、status='not_run' / passed=False として記録する。
- 検証結果の照会はSHA完全一致のみ。古いSHAの合格結果を別のSHAの
  合格として返すことは決してしない。
"""
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .git_tools import GitTools

# フルSHAのみ受け付ける（短縮SHAは曖昧さと取り違えの元になるため拒否）。
_SHA_RE = re.compile(r'^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$')
# Job IDはworktreeディレクトリ名になるため、パス区切り等を含めない。
_JOB_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
_REMOTE_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
# scp形式（git@github.com:owner/repo.git）。パスワードは表現できない形式。
_SCP_LIKE_RE = re.compile(r'^[^/@:\s]+@[^/:\s]+:.+$')
_BRANCH_FORBIDDEN = {'main', 'master', 'head'}
# test_runner.py と同じく、固定プロファイルにシェル解釈を持ち込ませない。
_SHELLS = {'sh', 'bash', 'zsh', 'fish', 'cmd', 'cmd.exe', 'powershell',
           'powershell.exe', 'pwsh', 'pwsh.exe'}
# エラー文に認証情報らしきものが混ざっても外へ出さないためのマスク。
_USERINFO_RE = re.compile(r'://[^/@\s]+@')
_SECRET_LIKE_RE = re.compile(
    r'(github_pat_[A-Za-z0-9_]+|gh[pousr]_[A-Za-z0-9]+|Bearer\s+\S+)')
_JAPANESE_RE = re.compile(r'[\u3040-\u30ff\u3400-\u9fff]')


class GitHubSourceError(ValueError):
    """B方式連携の明示エラー。既存コードのValueError処理で拾えるよう継承する。"""


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _redact(text):
    """URLのuserinfoやトークンらしき文字列をログ・エラーから除く。"""
    text = _USERINFO_RE.sub('://<redacted>@', str(text))
    return _SECRET_LIKE_RE.sub('<redacted>', text)


def normalize_sha(sha, label='SHA'):
    """フルSHA（40桁、またはSHA-256リポジトリの64桁）だけを正規化して返す。"""
    if not isinstance(sha, str) or not _SHA_RE.match(sha.strip()):
        raise GitHubSourceError(f'{label}はフルSHA（40桁の16進数）で指定してください')
    return sha.strip().lower()


def validate_branch_name(branch):
    """作業ブランチ名を検証する。main/masterへの直接操作の入口を作らない。"""
    if not isinstance(branch, str) or not branch.strip() or len(branch) > 200:
        raise GitHubSourceError('作業ブランチ名を指定してください')
    name = branch.strip()
    if (name.lower() in _BRANCH_FORBIDDEN
            or name.lower().startswith('refs/heads/')
            or name.startswith(('-', '/', '.')) or name.endswith(('/', '.', '.lock'))
            or '..' in name or '//' in name or '@{' in name
            or any(c in name for c in ' ~^:?*[\\\x00')
            or any(ord(c) < 32 for c in name)):
        raise GitHubSourceError(f'作業ブランチ名として使えません: {branch!r}')
    return name


def validate_remote(remote):
    """remote名またはURLを検証し、種別（name/url/scp/path）を返す。

    認証情報をURLへ埋め込む運用を禁止するため、scheme付きURLに
    userinfo（ユーザー名・パスワード・トークン）が含まれる場合は
    例外なく拒否する。SSHはscp形式（git@github.com:...）か、URLを
    ローカル設定で管理するremote名を使ってください。
    """
    if not isinstance(remote, str) or not remote.strip() or len(remote) > 500:
        raise GitHubSourceError('remote名またはURLを指定してください')
    value = remote.strip()
    if (value.startswith('-') or '::' in value
            or any(c.isspace() or ord(c) < 32 for c in value)):
        # '::' は ext:: 等の任意コマンド実行トランスポートを指すため拒否。
        raise GitHubSourceError(f'remoteとして使えません: {remote!r}')
    if '://' in value:
        parsed = urlparse(value)
        if parsed.scheme not in ('https', 'ssh', 'git+ssh'):
            raise GitHubSourceError(
                f'対応しないremote URLスキームです: {parsed.scheme!r}'
                '（https / ssh のみ。httpやfileは使わない）')
        if parsed.username or parsed.password or '@' in parsed.netloc:
            raise GitHubSourceError(
                'remote URLにuserinfo（認証情報）を含めることはできません。'
                '認証はSSH鍵や資格情報ヘルパーなど外部で管理してください')
        if not parsed.hostname or not parsed.path.strip('/'):
            raise GitHubSourceError('remote URLにホストとリポジトリパスが必要です')
        if parsed.query or parsed.fragment:
            raise GitHubSourceError('remote URLにクエリやフラグメントは含められません')
        try:
            _ = parsed.port  # 不正なポート表記をここで弾く
        except ValueError:
            raise GitHubSourceError('remote URLのポート表記が不正です')
        return 'url'
    if _REMOTE_NAME_RE.match(value):
        return 'name'
    if _SCP_LIKE_RE.match(value):
        if value.split(':', 1)[1].startswith('-'):
            raise GitHubSourceError(f'remoteとして使えません: {remote!r}')
        return 'scp'
    # ローカルパス（ミラーやテスト用bareリポジトリ）。空白入りパスは
    # remote名としてgit設定側に持たせる運用とし、ここでは受け付けない。
    if '/' in value or '\\' in value or value in ('.', '..'):
        return 'path'
    raise GitHubSourceError(f'remoteとして解釈できません: {remote!r}')


def _validate_profiles(profiles):
    """固定テストプロファイルを検証・正規化する（test_runner.pyの形式に合わせる）。

    形式: {プロファイル名: {"commands": [[argv...], ...],
                            "timeout_seconds": 300}}
    または {プロファイル名: [[argv...], ...]} の短縮形。
    コマンドはargv列のみ。シェル、絶対パスの実行ファイル、worktree外を
    指す相対実行ファイルは拒否する。ジョブやモデルがコマンド文字列を
    指定する経路は作らない（プロファイルはローカル設定でのみ定義）。
    """
    if profiles is None:
        return {}
    if not isinstance(profiles, dict):
        raise GitHubSourceError('test_profilesはオブジェクトで指定してください')
    normalized = {}
    for name, profile in profiles.items():
        if not isinstance(name, str) or not name or len(name) > 64:
            raise GitHubSourceError(f'テストプロファイル名が不正です: {name!r}')
        if isinstance(profile, (list, tuple)):
            profile = {'commands': profile}
        if not isinstance(profile, dict) or set(profile) - {'commands', 'timeout_seconds'}:
            raise GitHubSourceError(f'テストプロファイル {name} の形式が不正です')
        commands = profile.get('commands')
        if not isinstance(commands, (list, tuple)) or not 1 <= len(commands) <= 10:
            raise GitHubSourceError(
                f'テストプロファイル {name} には1〜10個の固定コマンドが必要です')
        checked = []
        for argv in commands:
            if (not isinstance(argv, (list, tuple)) or not 1 <= len(argv) <= 20
                    or any(not isinstance(a, str) or not a or len(a) > 500
                           or '\x00' in a or '\n' in a for a in argv)):
                raise GitHubSourceError(
                    f'テストプロファイル {name} のコマンドはargv列で指定してください')
            exe = argv[0].replace('\\', '/')
            if Path(exe).name.lower() in _SHELLS:
                raise GitHubSourceError(
                    f'テストプロファイル {name} にシェルは指定できません')
            if exe.startswith('/') or ':' in exe.split('/')[0] or '..' in Path(exe).parts:
                raise GitHubSourceError(
                    f'テストプロファイル {name} の実行ファイルは'
                    '素の名前かworktree相対パスで指定してください')
            checked.append(tuple(argv))
        timeout = profile.get('timeout_seconds', 300)
        if type(timeout) is not int or not 1 <= timeout <= 1800:
            raise GitHubSourceError(
                f'テストプロファイル {name} のtimeout_secondsは1〜1800の整数です')
        normalized[name] = {'commands': tuple(checked), 'timeout_seconds': timeout}
    return normalized


@dataclass(frozen=True)
class GitHubSourceConfig:
    """B方式連携のローカル設定。権限系はすべて初期無効。

    repository_root: 取得先オブジェクトを保持するローカルリポジトリ
        （通常のcloneでもbareでもよい）。既存作業ツリーがdirtyでも
        本モジュールはそこへ書き込まない。
    worktree_root: 検証用worktreeの配置先。repository_rootの内側・
        外側どちらに重なってもいけない（既存ツリーを汚さないため）。
    branch: 監督AIが編集する作業ブランチ名（main/master不可）。
    remote: remote名またはURL（userinfo付きURL不可）。
    base_sha: 基準コミットSHA。指定時は、取得したSHAがその子孫で
        あることを検証し、結果にも記録する。fetch_sha()の省略時の
        対象にもなる。
    enabled: 本連携全体の許可フラグ（初期False）。
    allow_check_execution: 取得コードの固定チェック実行の許可
        （初期False）。統合側で既存の二重opt-inを確認して立てる。
    test_profiles: 固定テストプロファイル（ローカル設定のみ）。
    verification_record_path: 検証記録JSONの保存先（任意）。
        未指定ならプロセス内メモリのみに保持する。
    """
    repository_root: object
    worktree_root: object
    branch: str
    remote: str = 'origin'
    base_sha: object = None
    enabled: bool = False
    allow_check_execution: bool = False
    test_profiles: dict = field(default_factory=dict)
    verification_record_path: object = None
    git_timeout_seconds: int = 120
    max_log_chars: int = 12000
    max_diff_chars: int = 20000

    def __post_init__(self):
        # frozen dataclassのため、検証と正規化はobject.__setattr__で行う。
        repo = Path(self.repository_root).expanduser().resolve()
        worktrees = Path(self.worktree_root).expanduser().resolve()
        if repo == worktrees or repo.is_relative_to(worktrees) \
                or worktrees.is_relative_to(repo):
            raise GitHubSourceError(
                'worktree_rootはrepository_rootと重ならない別ディレクトリにしてください')
        object.__setattr__(self, 'repository_root', repo)
        object.__setattr__(self, 'worktree_root', worktrees)
        object.__setattr__(self, 'branch', validate_branch_name(self.branch))
        validate_remote(self.remote)
        object.__setattr__(self, 'remote', self.remote.strip())
        if self.base_sha is not None:
            object.__setattr__(self, 'base_sha', normalize_sha(self.base_sha, '基準SHA'))
        object.__setattr__(self, 'enabled', bool(self.enabled))
        object.__setattr__(self, 'allow_check_execution',
                           bool(self.allow_check_execution))
        object.__setattr__(self, 'test_profiles',
                           _validate_profiles(copy.deepcopy(self.test_profiles)))
        if self.verification_record_path is not None:
            object.__setattr__(self, 'verification_record_path',
                               Path(self.verification_record_path).expanduser().resolve())
        for label, value, lo, hi in (
                ('git_timeout_seconds', self.git_timeout_seconds, 5, 600),
                ('max_log_chars', self.max_log_chars, 1000, 100000),
                ('max_diff_chars', self.max_diff_chars, 1000, 100000)):
            if type(value) is not int or not lo <= value <= hi:
                raise GitHubSourceError(f'{label}は{lo}〜{hi}の整数で指定してください')


def validate_japanese_commit_message(message):
    """監督AIが作るコミットのメッセージ規約チェック（任意利用のヘルパー）。

    規約: 件名は日本語を含み72文字以内、本文がある場合は2行目を
    空行にする、全体4000文字以内、秘密情報らしき文字列を含めない。
    戻り値は {valid, errors, warnings, subject}。例外は投げない。
    """
    errors, warnings = [], []
    if not isinstance(message, str) or not message.strip():
        return {'valid': False, 'errors': ['コミットメッセージが空です'],
                'warnings': [], 'subject': ''}
    if len(message) > 4000:
        errors.append('コミットメッセージは4000文字以内にしてください')
    if any(ord(c) < 32 and c not in '\n\t' for c in message):
        errors.append('制御文字を含めることはできません')
    if _SECRET_LIKE_RE.search(message) or _USERINFO_RE.search(message):
        errors.append('秘密情報らしき文字列が含まれています')
    lines = message.strip('\n').split('\n')
    subject = lines[0]
    if subject != subject.strip():
        errors.append('件名の前後に空白を入れないでください')
    if len(subject) > 72:
        errors.append('件名は72文字以内にしてください')
    if not _JAPANESE_RE.search(subject):
        errors.append('件名に日本語を含めてください')
    if subject.endswith(('。', '.')):
        warnings.append('件名の末尾に句点は付けないのが一般的です')
    if len(lines) > 1:
        if lines[1].strip():
            errors.append('本文の前に空行を1行入れてください')
        elif not any(line.strip() for line in lines[2:]):
            warnings.append('本文が空です')
        if any(len(line) > 100 for line in lines[1:]):
            warnings.append('本文の1行が100文字を超えています')
    else:
        warnings.append('本文（変更理由・確認方法）がありません')
    return {'valid': not errors, 'errors': errors,
            'warnings': warnings, 'subject': subject}


class GitHubSource:
    """指定SHAの取得・独立worktreeでの検証・監査記録を担う。

    push/merge/pull/checkout/commit等のmainや既存ツリーを変更する
    操作は意図的に存在しない。fetchは専用名前空間のref
    （refs/localai/github-source/<branch>）とFETCH_HEADだけを更新し、
    既存作業ツリー・現在のブランチには触らない。
    """

    def __init__(self, config):
        if not isinstance(config, GitHubSourceConfig):
            raise GitHubSourceError('GitHubSourceConfigを指定してください')
        self.config = config
        self.exe = shutil.which('git')
        self.lock = threading.Lock()
        # このプロセスでfetch検証済みのSHA。再起動後は作業ブランチref
        # の祖先であること、または再fetchで裏付け直す。
        self._fetched_shas = set()
        self._records = {}  # sha -> [検証記録, ...]（古い順）
        self._load_records()

    # --- 基本情報 -----------------------------------------------------
    def describe(self):
        """設定の要約（秘密情報は含まない）。未許可でも参照できる。"""
        cfg = self.config
        return {'branch': cfg.branch, 'remote': _redact(cfg.remote),
                'remote_kind': validate_remote(cfg.remote),
                'base_sha': cfg.base_sha, 'enabled': cfg.enabled,
                'allow_check_execution': cfg.allow_check_execution,
                'repository_root': str(cfg.repository_root),
                'worktree_root': str(cfg.worktree_root),
                'test_profiles': sorted(cfg.test_profiles),
                'verification_record_path': (
                    str(cfg.verification_record_path)
                    if cfg.verification_record_path else None)}

    @staticmethod
    def validate_commit_message(message):
        return validate_japanese_commit_message(message)

    def _require_enabled(self):
        if not self.config.enabled:
            raise GitHubSourceError(
                'GitHub検証連携は無効です（ローカル設定でenabledを有効化してください）')
        if not self.exe:
            raise GitHubSourceError('git実行ファイルが見つかりません')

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
            records = self._records.get(target, [])
            for record in reversed(records):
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
