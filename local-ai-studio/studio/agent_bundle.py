"""対象PCへ渡すクライアントエージェント配置バンドルの生成。

エージェント登録で一度だけ表示されるトークンを前提に、対象PCで
展開して install スクリプトを実行するだけで常駐できる一式を作る:
client_agent.pyz（zipapp 1ファイル）/ agent-config.json（トークンは
ここにだけ入る）/ Windows・Linux の install・start・stop・status・
uninstall スクリプト / README / MANIFEST.json / SHA256SUMS.txt。

安全原則:
- トークンは設定ファイル以外（ファイル名・マニフェスト・チェック
  サム・例外・ログ）へ出さない。設定ファイル自体もチェックサム
  対象から外す（秘密のハッシュを配らない）。
- 既存ファイルを黙って上書きしない。展開先のパス脱出・symlink
  経由の書き込みを拒否する。
- 署名なし自動更新はしない。更新は新しいバンドルの手動配置のみ。
- 任意シェル実行入口は作らない。スクリプトは固定コマンドだけ。
"""
import hashlib
import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

BUNDLE_DIR_NAME = 'local-ai-studio-agent'
CONFIG_NAME = 'agent-config.json'
PYZ_NAME = 'client_agent.pyz'
# zipapp へ同梱する対象PC側モジュール（__main__ が本体）。
AGENT_MODULES = ('client_agent.py', 'agent_common.py', 'shared_text.py',
                 'shared_files.py',
                 'fixed_operations.py',
                 'fixed_operations_checks.py', 'process_tree.py',
                 'resident.py', 'resident_runtime.py')
_SHELL_NAMES = {'sh', 'bash', 'zsh', 'fish', 'cmd', 'cmd.exe', 'powershell',
                'powershell.exe', 'pwsh', 'pwsh.exe'}
_AGENT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
# zip 内の固定ファイル名だけを許可する（展開時の脱出防止）。
_MEMBER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
_FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)  # 再現性のため固定


class BundleError(ValueError):
    """バンドル生成・展開の失敗。秘密値は含めない。"""


def _validate_server_url(url):
    # agent/agent_common.validate_server_url と同じ規則（https必須、
    # http は loopback のみ）。サーバー側から agent パッケージを
    # import しないためここに複製する。
    if not isinstance(url, str) or not url:
        raise BundleError('server_url is required')
    if url.startswith('https://') or re.match(
            r'^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)', url):
        return url.rstrip('/')
    raise BundleError('server_url must be https (http only for loopback)')


def _validate_workspace_root(root):
    if not isinstance(root, str) or not root:
        raise BundleError('workspace root must be a non-empty string')
    absolute = root.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', root) \
        or root.startswith('\\\\')
    if not absolute:
        raise BundleError(
            'workspace root must be an absolute path on the target PC: %r'
            % (root,))
    if '..' in re.split(r'[\\/]', root):
        raise BundleError('workspace root must not contain ..: %r' % (root,))
    if any(c in root for c in ('\n', '\r', '\0')):
        raise BundleError('workspace root contains invalid characters')
    return root


def validate_bundle_inputs(server_url, workspaces, test_profiles=None,
                           poll_interval_seconds=None,
                           heartbeat_interval_seconds=None):
    """登録前に検証できる入力を全部検証する（登録後の失敗で
    トークン不明の孤児エージェントを作らないため）。"""
    server_url = _validate_server_url(server_url)
    if not isinstance(workspaces, dict) or not workspaces:
        raise BundleError('workspaces must be a non-empty object '
                          '{name: absolute_path_on_target_pc}')
    clean_workspaces = {}
    for name, root in workspaces.items():
        if not isinstance(name, str) or not re.match(
                r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$', name):
            raise BundleError('invalid workspace name: %r' % (name,))
        clean_workspaces[name] = _validate_workspace_root(root)
    clean_profiles = {}
    if test_profiles is not None:
        if not isinstance(test_profiles, dict):
            raise BundleError('test_profiles must be an object')
        for name, profile in test_profiles.items():
            if not isinstance(name, str) or not re.match(
                    r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$', name):
                raise BundleError('invalid test profile name: %r' % (name,))
            argv = profile.get('argv') if isinstance(profile, dict) \
                else profile
            timeout = profile.get('timeout_seconds') \
                if isinstance(profile, dict) else None
            if (not isinstance(argv, list) or not argv
                    or not all(isinstance(a, str) and a for a in argv)):
                raise BundleError(
                    'test profile %r has no fixed argv' % (name,))
            if Path(argv[0]).name.lower() in _SHELL_NAMES:
                raise BundleError(
                    'shell test profiles are not permitted: %r' % (name,))
            entry = {'argv': list(argv)}
            if timeout is not None:
                if isinstance(timeout, bool) \
                        or not isinstance(timeout, (int, float)) \
                        or not 1 <= timeout <= 3600:
                    raise BundleError(
                        'test profile %r timeout_seconds must be 1..3600'
                        % (name,))
                entry['timeout_seconds'] = timeout
            clean_profiles[name] = entry
    intervals = {}
    for label, value, default in (
            ('poll_interval_seconds', poll_interval_seconds, 5),
            ('heartbeat_interval_seconds', heartbeat_interval_seconds, 30)):
        if value is None:
            intervals[label] = default
        elif isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 1 <= value <= 3600:
            raise BundleError('%s must be 1..3600' % label)
        else:
            intervals[label] = value
    return {'server_url': server_url, 'workspaces': clean_workspaces,
            'test_profiles': clean_profiles, **intervals}


def _agent_source_dir(source_dir=None):
    if source_dir:
        return Path(source_dir)
    # studio/agent_bundle.py の隣の agent/ が対象PC側ソース。
    return Path(__file__).resolve().parent.parent / 'agent'


def agent_version(source_dir=None):
    text = (_agent_source_dir(source_dir) / 'agent_common.py').read_text(
        encoding='utf-8')
    match = re.search(r"AGENT_VERSION, PROTOCOL_VERSION = '([^']+)'", text)
    if not match:
        raise BundleError('agent version not found in agent_common.py')
    return match.group(1)


def build_pyz(source_dir=None):
    """対象PC側モジュールを zipapp（単一 .pyz）へ決定的に詰める。"""
    source = _agent_source_dir(source_dir)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in AGENT_MODULES:
            path = source / name
            if not path.is_file():
                raise BundleError('agent module missing: %s' % name)
            member = '__main__.py' if name == 'client_agent.py' else name
            info = zipfile.ZipInfo(member, date_time=_FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    # shebang 付きでも zip として読める（Linux で直接実行も可能）。
    return b'#!/usr/bin/env python3\n' + buffer.getvalue()


def _windows_script(command):
    # 固定コマンドだけ。引数は転送しない（任意コマンド入口を作らない）。
    lines = [
        '@echo off',
        'rem Local AI Studio client agent: %s (fixed command only)' % command,
        'setlocal',
        'cd /d "%~dp0"',
    ]
    if command == 'install':
        # 設定ファイル（トークン入り）の ACL を自分だけに絞る。
        # 失敗したら警告を出して続ける（黙って成功扱いにしない）。
        lines += [
            'icacls "agent-config.json" /inheritance:r '
            '/grant:r "%USERNAME%:F" >nul 2>&1',
            'if errorlevel 1 echo [warn] could not restrict ACL of '
            'agent-config.json; please check its permissions manually.',
        ]
    lines += [
        'where py >nul 2>&1',
        'if %errorlevel%==0 (',
        '  py -3 "client_agent.pyz" %s --config "agent-config.json"' % command,
        ') else (',
        '  python "client_agent.pyz" %s --config "agent-config.json"'
        % command,
        ')',
        'exit /b %errorlevel%',
        '',
    ]
    if command == 'install':
        # 登録後にそのまま起動する（失敗したら終了コードで明示）。
        lines = lines[:-2] + [
            'if errorlevel 1 exit /b %errorlevel%',
            'call "%~dp0start-windows.bat"',
            'exit /b %errorlevel%',
            '',
        ]
    return '\r\n'.join(lines).encode('utf-8')


def _linux_script(command):
    lines = [
        '#!/bin/sh',
        '# Local AI Studio client agent: %s (fixed command only)' % command,
        'set -eu',
        'cd "$(dirname "$0")"',
    ]
    if command == 'install':
        lines.append('chmod 600 agent-config.json')
    lines.append(
        'exec python3 client_agent.pyz %s --config agent-config.json'
        % command)
    if command == 'install':
        lines[-1] = ('python3 client_agent.pyz install '
                     '--config agent-config.json')
        lines.append('exec ./start-linux.sh')
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _readme(agent_id, version):
    return f"""# Local AI Studio クライアントエージェント配置バンドル

対象PCで展開し、install スクリプトを実行すると常駐エージェント
（外向き HTTPS polling、固定操作のみ）がログオン時起動で登録されます。
管理者権限は不要です。受信ポートは開けません。

- agent_id: {agent_id}
- agent version: {version}
- 必要環境: Python 3.10 以上、git（worktree 操作用）

## 配置手順

1. このフォルダを対象PCの固定場所へ置く（例: Windows
   `C:\\Users\\<you>\\local-ai-studio-agent`、Linux
   `~/local-ai-studio-agent`）。後から移動したら uninstall して
   再度 install してください（登録は絶対パスを指します）。
2. `agent-config.json` の `workspaces` が対象PC上の実パスか確認する。
   **このファイルにはトークンが入っています。他人へ渡したり、
   git へコミットしたりしないでください。** install 時に権限を
   自分だけへ絞ります（Windows: icacls、Linux: chmod 600）。
   漏れた場合はサーバー側でエージェントを失効し、再登録してください。
3. install を実行する:
   - Windows: `install-windows.bat`
   - Linux: `./install-linux.sh`（systemd user ユニットを登録）
4. 状態確認: `status-windows.bat` / `./status-linux.sh`
   ログは設定ファイル隣の `logs/agent-YYYYMMDD.log`（日時付き、
   14日保持）に出ます。

## 操作

| 操作 | Windows | Linux |
|---|---|---|
| 登録+起動 | install-windows.bat | ./install-linux.sh |
| 起動 | start-windows.bat | ./start-linux.sh |
| 停止 | stop-windows.bat | ./stop-linux.sh |
| 状態確認 | status-windows.bat | ./status-linux.sh |
| 登録解除 | uninstall-windows.bat | ./uninstall-linux.sh |

既に別内容で登録されている場合は上書きせずエラーになります。
先に uninstall するか、内容を確認してから再登録してください。
既存の `agent-config.json` がある場所へ展開で上書きしないで
ください（トークンと作業ルートが差し替わります）。

## 整合性確認・更新

`MANIFEST.json` / `SHA256SUMS.txt` で各ファイルの SHA-256 を
確認できます（トークン入り設定ファイルは対象外です）。
署名なし自動更新はしません。更新は新しいバンドルを手動配置し、
uninstall → 差し替え → install の順で行ってください。
""".encode('utf-8')


def build_bundle_files(agent_id, token, validated, source_dir=None,
                       now=None):
    """バンドルのファイル一式 {相対名: bytes} とマニフェストを返す。

    validated は validate_bundle_inputs の戻り値。トークンは
    agent-config.json にだけ入れる。
    """
    if not isinstance(agent_id, str) or not _AGENT_ID_RE.match(agent_id):
        raise BundleError('invalid agent_id')
    if not isinstance(token, str) or len(token) < 16 \
            or any(c.isspace() for c in token):
        # トークン自体は例外へ含めない。
        raise BundleError('invalid token for bundle')
    version = agent_version(source_dir)
    config = {
        'server_url': validated['server_url'],
        'agent_id': agent_id,
        'token': token,
        'workspaces': validated['workspaces'],
        'test_profiles': validated['test_profiles'],
        'poll_interval_seconds': validated['poll_interval_seconds'],
        'heartbeat_interval_seconds': validated['heartbeat_interval_seconds'],
        'worktree_retention_days': 7,
        'log_retention_days': 14,
    }
    files = {
        PYZ_NAME: build_pyz(source_dir),
        CONFIG_NAME: (json.dumps(config, ensure_ascii=False, indent=1)
                      + '\n').encode('utf-8'),
        'README.md': _readme(agent_id, version),
    }
    for command in ('install', 'start', 'stop', 'status', 'uninstall'):
        files['%s-windows.bat' % command] = _windows_script(command)
        files['%s-linux.sh' % command] = _linux_script(command)
    created_at = time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                time.gmtime(now or time.time()))
    manifest_files = []
    for name in sorted(files):
        if name == CONFIG_NAME:
            continue  # 秘密ファイルのハッシュは配らない
        data = files[name]
        manifest_files.append({
            'path': name, 'size': len(data),
            'sha256': hashlib.sha256(data).hexdigest()})
    manifest = {
        'bundle': 'local-ai-studio-client-agent',
        'agent_id': agent_id,
        'agent_version': version,
        'created_at': created_at,
        'config_file': CONFIG_NAME,
        'config_checksum_excluded': 'contains the agent token',
        'files': manifest_files,
    }
    files['MANIFEST.json'] = (json.dumps(manifest, ensure_ascii=False,
                                         indent=1) + '\n').encode('utf-8')
    sums = []
    for name in sorted(files):
        if name == CONFIG_NAME:
            continue
        sums.append('%s  %s' % (hashlib.sha256(files[name]).hexdigest(),
                                name))
    files['SHA256SUMS.txt'] = ('\n'.join(sums) + '\n').encode('utf-8')
    return files, manifest


def bundle_zip_bytes(files):
    """ファイル一式を決定的な zip にする（設定は 0600、sh は 0755）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            if not _MEMBER_RE.match(name):
                raise BundleError('invalid bundle member name: %r' % (name,))
            info = zipfile.ZipInfo('%s/%s' % (BUNDLE_DIR_NAME, name),
                                   date_time=_FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o600 if name == CONFIG_NAME else \
                0o755 if name.endswith('.sh') else 0o644
            info.external_attr = mode << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def bundle_filename(agent_id):
    if not isinstance(agent_id, str) or not _AGENT_ID_RE.match(agent_id):
        raise BundleError('invalid agent_id')
    return 'local-ai-studio-agent-%s.zip' % agent_id


def write_bundle_files(dest_dir, files, overwrite=False):
    """バンドルを展開先へ書く。既存は黙って上書きせず、脱出を拒否する。

    dest_dir 自体や途中の symlink 経由では書かない。設定ファイルは
    POSIX で 0600、.sh は 0755 にする。途中失敗時は書いた分を戻す。
    """
    dest = Path(dest_dir).expanduser()
    if dest.is_symlink():
        raise BundleError('destination is a symlink: %s' % dest)
    for name in files:
        if not _MEMBER_RE.match(name):
            raise BundleError('invalid bundle member name: %r' % (name,))
    existing = [name for name in files if (dest / name).exists()
                or (dest / name).is_symlink()]
    if existing and not overwrite:
        raise BundleError(
            'refusing to overwrite existing files in %s: %s '
            '(move them away or pass overwrite=True explicitly)'
            % (dest, ', '.join(sorted(existing))))
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    written = []
    try:
        for name in sorted(files):
            target = dest / name
            if target.is_symlink():
                raise BundleError('refusing to write through symlink: %s'
                                  % target)
            if target.resolve().parent != dest_resolved:
                raise BundleError('bundle member escapes destination: %r'
                                  % (name,))
            mode = 0o600 if name == CONFIG_NAME else \
                0o755 if name.endswith('.sh') else 0o644
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                         mode)
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(files[name])
            except BaseException:
                raise
            if os.name == 'posix':
                os.chmod(target, mode)
            written.append(name)
    except BaseException:
        if not overwrite:
            for name in written:  # 部分展開を残さない
                try:
                    (dest / name).unlink()
                except OSError:
                    pass
        raise
    return sorted(written)


def extract_bundle_zip(data, dest_dir, overwrite=False):
    """zip バンドルを安全に展開する（脱出・symlink・上書き拒否）。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise BundleError('invalid bundle zip: %s' % exc)
    files = {}
    for info in archive.infolist():
        name = info.filename
        # ディレクトリ要素は固定の BUNDLE_DIR_NAME 1階層だけ許可する。
        parts = name.split('/')
        if name.endswith('/') and len(parts) == 2 \
                and parts[0] == BUNDLE_DIR_NAME:
            continue
        if len(parts) != 2 or parts[0] != BUNDLE_DIR_NAME \
                or not _MEMBER_RE.match(parts[1]):
            raise BundleError('invalid bundle member path: %r' % (name,))
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise BundleError('symlink member is not permitted: %r'
                              % (name,))
        files[parts[1]] = archive.read(info)
    if not files:
        raise BundleError('bundle zip is empty')
    return write_bundle_files(dest_dir, files, overwrite=overwrite)
