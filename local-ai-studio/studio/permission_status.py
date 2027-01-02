# 一時的許可の可視化と期限（確定設計 §51・§54、設計ID D）。
# 全 allow_* の設定値と実効状態を読み取り専用で一覧化する層。
# 変更経路は増やさず、値は真偽と食い違い理由だけを出す
# （設定値そのもの・鍵・パスは出さない）。正式な付与・失効・
# 期限は D-02 で置き換える暫定表示。
"""Read-only effective-state listing for every allow_* permission flag."""
import os
from datetime import datetime, timezone

# development 直下の許可と表示名。実効判定は各ゲートの実装に合わせる。
_DEVELOPMENT_LABELS = (
    ('allow_source_read', 'ソース読み取り'),
    ('allow_supervisor_patch', '監督パッチ'),
    ('allow_deterministic_patch', '決定的パッチ'),
    ('allow_existing_test_edits', '既存テスト編集'),
    ('allow_auto_promote', '候補の自動適用'),
    ('allow_mcp_restart', 'MCP経由の再起動'),
    ('allow_host_test_execution', 'ホスト試験実行'),
    ('allow_git_commit', 'Gitコミット'),
    ('allow_git_pull', 'Git取得・pull'),
    ('allow_git_push', 'Git push'),
)
_GIT_KEYS = ('allow_git_commit', 'allow_git_pull', 'allow_git_push')


def _row(scope, key, label, configured, effective, reason='', until=None):
    return {'scope': scope, 'key': key, 'label': label,
            'configured': bool(configured), 'effective': bool(effective),
            'until': until,
            'reason': reason if (bool(configured) != bool(effective)
                                 or until is not None) else ''}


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
        return None, True, 'permission_until がオブジェクトでないため実効は無効'
    if key not in raw:
        return None, False, ''
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        return str(value), True, '期限の形式が不正なため実効は無効'
    text = value.strip()
    expired, invalid = parse_deadline(text, now=now)
    if invalid:
        return text, True, '期限の形式が不正なため実効は無効'
    if expired:
        return text, True, '期限切れのため実効は無効'
    return text, False, ''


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
    git_tools = bool(dev.get('git_tools', False))
    # ホスト試験は設定と環境変数の二重ゲート（test_runner の
    # host_execution_enabled と同じ判定。ここでは表示用に再計算する）。
    host_env = os.getenv('LOCALAI_ENABLE_UNSANDBOXED_TESTS') == '1'
    host_effective = effective_permission(dev, 'allow_host_test_execution') and host_env
    for key, label in _DEVELOPMENT_LABELS:
        configured = bool(dev.get(key, False))
        until, blocked, deadline_reason = permission_deadline(dev, key)
        if key in _GIT_KEYS:
            effective = configured and git_tools and not blocked
            reason = deadline_reason or 'development.git_tools が無効のため実効は無効'
        elif key == 'allow_host_test_execution':
            effective = host_effective
            reason = deadline_reason or ('環境変数 LOCALAI_ENABLE_UNSANDBOXED_TESTS=1 が'
                      '起動時に無いため実効は無効')
        else:
            effective = configured and not blocked
            reason = deadline_reason
        rows.append(_row('development', key, label, configured,
                         effective, reason, until=until))
    # 既知一覧に無い allow_* は、表示漏れで戻し忘れる経路を作らない
    # よう実効判定不明として出す（黙って落とさない）。
    known = {key for key, _label in _DEVELOPMENT_LABELS}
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
        'development.remote', 'allow_isolated_exec', '隔離した調査コマンド',
        isolated, isolated and not iso_blocked and source_read,
        iso_reason or 'ソース読み取りが無効のため実効は無効',
        until=iso_until))
    searching = bool(remote.get('allow_web_search', False))
    web_until, web_blocked, web_reason = permission_deadline(
        dev, 'allow_web_search')
    rows.append(_row(
        'development.remote', 'allow_web_search', 'チャットからのWeb検索',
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
                             'SSHターゲット許可', allowed,
                             allowed and allow_ssh,
                             'SSH方式（allow_ssh）が無効のため実効は無効'))
            public = bool(data.get('allow_public_host', False))
            rows.append(_row(
                'ssh_target:' + str(name), 'allow_public_host',
                '公開ホスト許可', public,
                public and allowed and allow_ssh,
                'SSH方式またはターゲット許可が無効のため実効は無効'))
    sources = remote.get('github_sources')
    if isinstance(sources, dict):
        for name in sorted(sources):
            data = sources[name] if isinstance(sources[name], dict) else {}
            check = bool(data.get('allow_check_execution', False))
            rows.append(_row(
                'github_source:' + str(name), 'allow_check_execution',
                'GitHub check実行', check,
                check and allow_github and host_effective,
                'GitHub方式またはホスト試験実行が無効のため実効は無効'))
            write = bool(data.get('allow_github_write', False))
            rows.append(_row(
                'github_source:' + str(name), 'allow_github_write',
                'GitHub書き込み', write, write and allow_github,
                'GitHub方式（allow_github_source）が無効のため実効は無効'))
    return rows
