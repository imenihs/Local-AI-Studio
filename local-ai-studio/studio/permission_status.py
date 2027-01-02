# 許可の実効状態と期限（確定設計 §51・§54、設計ID D）。
# 全 allow_* の設定値・実効状態・効いていない理由を作る。画面のスイッチ
# （permission_switches）と /remote の概要が使う。真偽と理由だけを出し、
# 設定値そのもの・鍵・パスは出さない。
"""Read-only effective-state listing for every allow_* permission flag."""
import os
from datetime import datetime, timezone

from .permission_labels import LABELS, SWITCHES, not_allowed

# development 直下の許可。実効判定は各ゲートの実装に合わせる。
_DEVELOPMENT_KEYS = tuple(
    key for key, scope, *_ in SWITCHES if scope == 'development')
_GIT_KEYS = ('allow_git_commit', 'allow_git_pull', 'allow_git_push')


def _row(scope, key, label, configured, effective, reason='', until=None):
    return {'scope': scope, 'key': key, 'label': label,
            'configured': bool(configured), 'effective': bool(effective),
            'until': until,
            'reason': reason if (bool(configured) != bool(effective)
                                 or until is not None) else ''}


def _needs(key):
    return '「' + LABELS[key] + '」も許可すると使えます'


def parse_deadline(text, now=None):
    """ISO8601期限文字列の解釈（§54）。戻り値は (期限切れか, 不正か)。

    タイムゾーンなしはローカル時刻として扱い、期限到達時点で
    期限切れとする。資源×操作拒否の期限（§64）も同じ解釈を使う。
    """
    try:
        deadline = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return False, True
    if deadline.tzinfo is None:
        deadline = deadline.replace(
            tzinfo=datetime.now().astimezone().tzinfo)
    current = now or datetime.now(timezone.utc)
    return deadline <= current, False


def until_text(until):
    """期限を、このPCの時刻で表す。"""
    moment = datetime.fromisoformat(until.strip().replace('Z', '+00:00'))
    return moment.astimezone().strftime('%Y-%m-%d %H:%M')


def permission_deadline(dev, key, now=None):
    """development.permission_until の期限判定（§54）。

    戻り値は (期限文字列 or None, 実効無効に倒すか, 理由)。
    期限未設定は従来どおり（倒さない）。期限切れ・不正な期限は
    実効無効に倒し、理由を返す。黙って無視して「有効だと思い込む」
    事故を作らないため、不正値は無効側へ倒す。
    """
    dev = dev if isinstance(dev, dict) else {}
    raw = dev.get('permission_until')
    if raw is None:
        return None, False, ''
    if not isinstance(raw, dict):
        return None, True, '期限の設定（permission_until）の書き方が正しくありません'
    if key not in raw:
        return None, False, ''
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        return str(value), True, '期限の書き方が正しくありません'
    text = value.strip()
    expired, invalid = parse_deadline(text, now=now)
    if invalid:
        return text, True, '期限の書き方が正しくありません'
    if expired:
        return text, True, '期限切れです'
    return text, False, ''


def why_not(config, key):
    """許可のスイッチ key が効いていない理由。断る文に付ける。"""
    row = next(r for r in permission_status(config) if r['key'] == key)
    return row['reason'] if row['configured'] else not_allowed(key)


def effective_permission(dev, key, configured=None, now=None):
    """設定値に期限判定を重ねた実効状態。各ゲートはこれを通す。

    設定読込時に倒す方式ではなく呼び出し時点で判定するため、
    稼働中に期限が来ても再起動なしで効く（§54）。
    """
    dev = dev if isinstance(dev, dict) else {}
    if configured is None:
        configured = dev.get(key, False)
    _until, blocked, _reason = permission_deadline(dev, key, now=now)
    return bool(configured) and not blocked


def permission_status(config):
    """全 allow_* の設定値・実効状態・食い違い理由の一覧を返す。

    設定値と実効値が食い違うものは理由を併記し、「有効化したつもり」
    と「実際に効いている」を誤読させない。未知の allow_* キーが
    設定にあっても落とさず、実効判定不明として明示する。
    """
    config = config if isinstance(config, dict) else {}
    dev = config.get('development')
    dev = dev if isinstance(dev, dict) else {}
    remote = dev.get('remote')
    remote = remote if isinstance(remote, dict) else {}
    rows = []
    git_tools = effective_permission(dev, 'git_tools')
    # ホスト試験は設定と環境変数の二重ゲート（test_runner の
    # host_execution_enabled と同じ判定。ここでは表示用に再計算する）。
    host_env = os.getenv('LOCALAI_ENABLE_UNSANDBOXED_TESTS') == '1'
    host_effective = effective_permission(dev, 'allow_host_test_execution') and host_env
    for key in _DEVELOPMENT_KEYS:
        configured = bool(dev.get(key, False))
        until, blocked, deadline_reason = permission_deadline(dev, key)
        if key in _GIT_KEYS:
            effective = configured and git_tools and not blocked
            reason = deadline_reason or _needs('git_tools')
        elif key == 'allow_host_test_execution':
            effective = host_effective
            reason = deadline_reason or (
                'local-ai-studio/start.local.bat に set "LOCALAI_ENABLE_'
                'UNSANDBOXED_TESTS=1" と書いて、Studioを起動し直すと使えます')
        else:
            effective = configured and not blocked
            reason = deadline_reason
        rows.append(_row('development', key, LABELS[key], configured,
                         effective, reason, until=until))
    # 既知一覧に無い allow_* は、表示漏れで戻し忘れる経路を作らない
    # よう実効判定不明として出す（黙って落とさない）。
    known = set(_DEVELOPMENT_KEYS)
    until_map = dev.get('permission_until')
    extra = set(until_map) if isinstance(until_map, dict) else set()
    for key in sorted(set(dev) | extra):
        if key.startswith('allow_') and key not in known:
            until, _blocked, deadline_reason = permission_deadline(dev, key)
            rows.append({'scope': 'development', 'key': key, 'label': key,
                         'configured': bool(dev.get(key)),
                         'effective': None, 'until': until,
                         'reason': deadline_reason or '実効判定が未登録のため不明'})
    # 隔離した調査コマンド（AK）。隔離の成立は対象の状態なので、ここでは
    # 許可だけを示し、成立の有無は対象ごとの能力に出す。
    isolated = bool(remote.get('allow_isolated_exec', False))
    iso_until, iso_blocked, iso_reason = permission_deadline(
        dev, 'allow_isolated_exec')
    source_read = effective_permission(dev, 'allow_source_read')
    rows.append(_row(
        'development.remote', 'allow_isolated_exec',
        LABELS['allow_isolated_exec'],
        isolated, isolated and not iso_blocked and source_read,
        iso_reason or _needs('allow_source_read'),
        until=iso_until))
    searching = bool(remote.get('allow_web_search', False))
    web_until, web_blocked, web_reason = permission_deadline(
        dev, 'allow_web_search')
    rows.append(_row(
        'development.remote', 'allow_web_search', LABELS['allow_web_search'],
        searching, searching and not web_blocked, web_reason,
        until=web_until))
    allow_ssh = bool(remote.get('allow_ssh', False))
    allow_github = bool(remote.get('allow_github_source', False))
    ssh_until, ssh_blocked, ssh_reason = permission_deadline(dev, 'allow_ssh')
    gh_until, gh_blocked, gh_reason = permission_deadline(
        dev, 'allow_github_source')
    allow_ssh = allow_ssh and not ssh_blocked
    allow_github = allow_github and not gh_blocked
    rows.append(_row('development.remote', 'allow_ssh', 'SSH方式',
                     bool(remote.get('allow_ssh', False)), allow_ssh,
                     ssh_reason, until=ssh_until))
    rows.append(_row('development.remote', 'allow_github_source',
                     'GitHub方式', bool(remote.get('allow_github_source', False)),
                     allow_github, gh_reason, until=gh_until))
    targets = remote.get('ssh_targets')
    if isinstance(targets, dict):
        for name in sorted(targets):
            data = targets[name] if isinstance(targets[name], dict) else {}
            allowed = bool(data.get('allowed', False))
            rows.append(_row('ssh_target:' + str(name), 'allowed',
                             'このSSH接続先の利用', allowed,
                             allowed and allow_ssh,
                             not_allowed('allow_ssh')))
            public = bool(data.get('allow_public_host', False))
            rows.append(_row(
                'ssh_target:' + str(name), 'allow_public_host',
                'LANの外のアドレスへの接続', public,
                public and allowed and allow_ssh,
                'SSH方式の有効化と、この接続先の許可の両方が要ります'))
    sources = remote.get('github_sources')
    if isinstance(sources, dict):
        for name in sorted(sources):
            data = sources[name] if isinstance(sources[name], dict) else {}
            check = bool(data.get('allow_check_execution', False))
            rows.append(_row(
                'github_source:' + str(name), 'allow_check_execution',
                'このGitHubソースのテストの実行', check,
                check and allow_github and host_effective,
                'GitHub方式の有効化と、「' + LABELS[
                    'allow_host_test_execution'] + '」の両方が要ります'))
            write = bool(data.get('allow_github_write', False))
            rows.append(_row(
                'github_source:' + str(name), 'allow_github_write',
                'このGitHubソースへの書き込み', write, write and allow_github,
                not_allowed('allow_github_source')))
    return rows
