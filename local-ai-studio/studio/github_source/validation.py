"""入力検証と秘密情報マスク（B方式連携の安全境界）。

役割:
- SHA・作業ブランチ名・remote・固定テストプロファイル・コミット
  メッセージ規約といった「外部から渡る値」の検証をここに集約する。
  設定（config.py）も実行系（git_fetch.py / worktree.py /
  checks.py）も、検証を通っていない値を直接使わない。
- 認証情報をURLへ埋め込む運用や、main/masterを作業対象にする
  入口は、ここで例外なく拒否する。fetchの認証はSSH鍵や資格情報
  ヘルパーなどLocal AI Studioの外で管理される前提であり、本
  パッケージはPAT等の認証情報を保存も受け取りもしない。
- エラー文・ログへ出す文字列のマスク（_redact）もここに置く。
  秘密らしき文字列を外へ出さない判断を一箇所に寄せるためである。

このモジュールはgitもファイルシステムも触らない純粋な検証だけを
行う。副作用のある処理は実行系モジュール側の責務である。
"""
import re
from pathlib import Path
from urllib.parse import urlparse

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



def _redact(text):
    """URLのuserinfoやトークンらしき文字列をログ・エラーから除く。"""
    text = _USERINFO_RE.sub('://<redacted>@', str(text))
    return _SECRET_LIKE_RE.sub('<redacted>', text)


def normalize_sha(sha, label='SHA'):
    """フルSHA（40桁、またはSHA-256リポジトリの64桁）だけを正規化して返す。"""
    if not isinstance(sha, str) or not _SHA_RE.match(sha.strip()):
        raise GitHubSourceError(f'{label}はフルSHA（40桁の16進数）で指定してください')
    return sha.strip().lower()


def _validate_ref_name(branch, label, forbidden):
    if not isinstance(branch, str) or not branch.strip() or len(branch) > 200:
        raise GitHubSourceError(f'{label}を指定してください')
    name = branch.strip()
    if (name.lower() in forbidden
            or name.lower().startswith('refs/heads/')
            or name.startswith(('-', '/', '.')) or name.endswith(('/', '.', '.lock'))
            or '..' in name or '//' in name or '@{' in name
            or any(c in name for c in ' ~^:?*[\\\x00')
            or any(ord(c) < 32 for c in name)):
        raise GitHubSourceError(f'{label}として使えません: {branch!r}')
    return name


def validate_branch_name(branch):
    """作業ブランチ名を検証する。main/masterへの直接操作の入口を作らない。

    作業ブランチはプロジェクト（GitHubソース）ごとに1本固定で、
    機能ごとに増やさない。呼び出し側が任意のブランチを指定する
    経路は作らず、設定の branch だけを使う。
    """
    return _validate_ref_name(branch, '作業ブランチ名', _BRANCH_FORBIDDEN)


def validate_base_branch(branch):
    """基底ブランチ名を検証する。main/master は基底としてのみ許可する。"""
    return _validate_ref_name(branch, '基底ブランチ名', {'head'})


# gh --repo の形式: owner/repo、または GHES 用の host/owner/repo。
_GITHUB_REPO_RE = re.compile(
    r'^(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}/)?'
    r'[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/'
    r'[A-Za-z0-9._-]+$')


def validate_github_repo(repo):
    """gh CLI へ渡すリポジトリ指定（owner/repo）を検証する。

    認証情報（PAT等）はここにも含められない。gh の認証は gh 自身の
    ログイン（キーリング等、Local AI Studio の外）で管理する前提。
    """
    if repo is None or (isinstance(repo, str) and not repo.strip()):
        return None
    if not isinstance(repo, str) or len(repo.strip()) > 200 \
            or not _GITHUB_REPO_RE.match(repo.strip()) \
            or repo.strip().endswith(('.git', '/', '.')) \
            or '..' in repo:
        raise GitHubSourceError(
            f'github_repo は owner/repo 形式で指定してください: {repo!r}')
    return repo.strip()


def validate_job_id(job_id):
    """Job ID を検証する。検証記録・出口記録の束縛キーになる。"""
    if not isinstance(job_id, str) or not _JOB_ID_RE.match(job_id.strip()):
        raise GitHubSourceError(f'job_id が不正です: {job_id!r}')
    return job_id.strip()


def validate_pr_text(title, body):
    """PRタイトル・本文を検証する。秘密らしき文字列は通さない。"""
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200 \
            or any(ord(c) < 32 for c in title):
        raise GitHubSourceError('PRタイトルは1〜200文字の1行で指定してください')
    if body is None:
        body = ''
    if not isinstance(body, str) or len(body) > 20000 \
            or any(ord(c) < 32 and c not in '\n\t' for c in body):
        raise GitHubSourceError('PR本文は20000文字以内で指定してください')
    if _SECRET_LIKE_RE.search(title) or _SECRET_LIKE_RE.search(body) \
            or _USERINFO_RE.search(title) or _USERINFO_RE.search(body):
        raise GitHubSourceError('PRタイトル・本文に秘密情報らしき文字列が含まれています')
    return title.strip(), body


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
