# 一時的許可の可視化（DESIGN_RECORD §51、設計ID D）。
# 全 allow_* の設定値と実効状態を読み取り専用で一覧化する層。
# 変更経路は増やさず、値は真偽と食い違い理由だけを出す
# （設定値そのもの・鍵・パスは出さない）。正式な付与・失効・
# 期限は D-02 で置き換える暫定表示。
"""Read-only effective-state listing for every allow_* permission flag."""
import os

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


def _row(scope, key, label, configured, effective, reason=''):
    return {'scope': scope, 'key': key, 'label': label,
            'configured': bool(configured), 'effective': bool(effective),
            'reason': reason if bool(configured) != bool(effective) else ''}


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
    host_effective = bool(dev.get('allow_host_test_execution', False)) and host_env
    for key, label in _DEVELOPMENT_LABELS:
        configured = bool(dev.get(key, False))
        if key in _GIT_KEYS:
            effective = configured and git_tools
            reason = 'development.git_tools が無効のため実効は無効'
        elif key == 'allow_host_test_execution':
            effective = host_effective
            reason = ('環境変数 LOCALAI_ENABLE_UNSANDBOXED_TESTS=1 が'
                      '起動時に無いため実効は無効')
        else:
            effective = configured
            reason = ''
        rows.append(_row('development', key, label, configured,
                         effective, reason))
    # 既知一覧に無い allow_* は、表示漏れで戻し忘れる経路を作らない
    # よう実効判定不明として出す（黙って落とさない）。
    known = {key for key, _label in _DEVELOPMENT_LABELS}
    for key in sorted(dev):
        if key.startswith('allow_') and key not in known:
            rows.append({'scope': 'development', 'key': key, 'label': key,
                         'configured': bool(dev.get(key)),
                         'effective': None,
                         'reason': '実効判定が未登録のため不明'})
    allow_ssh = bool(remote.get('allow_ssh', False))
    allow_github = bool(remote.get('allow_github_source', False))
    rows.append(_row('development.remote', 'allow_ssh', 'SSH方式',
                     allow_ssh, allow_ssh))
    rows.append(_row('development.remote', 'allow_github_source',
                     'GitHub方式', allow_github, allow_github))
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
