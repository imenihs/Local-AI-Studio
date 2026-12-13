"""ssh呼び出しの組み立てと応答の解釈。

役割: 固定リテラルのssh argv・stdinペイロードの構築、接続前の
鍵ファイル確認（statのみ）、エージェント応答JSONの検証。
ユーザー入力をシェル文字列へ入れないこと、読めない応答や矛盾した
応答を成功扱いにしないことが安全上の要点。実行の順序制御や
監査は executor 側の責務であり、ここは状態を持たない関数群とする。
"""
import json
import os
import stat

from ..remote_ops import (ErrorKind, OpResult, OpStatus, RemoteOpError,
                          mask_secrets)
from .failures import classify_ssh_failure


def build_ssh_argv(cfg, resolved_ip=None):
    argv = ['ssh',
            '-p', str(cfg.port),
            '-i', cfg.key_path,          # パスのみ渡す。中身は読まない
            '-o', 'BatchMode=yes',       # 対話認証を一切しない
            '-o', 'IdentitiesOnly=yes',
            '-o', 'PasswordAuthentication=no',
            '-o', 'KbdInteractiveAuthentication=no',
            '-o', 'StrictHostKeyChecking=yes',  # 初回自動受入をしない
            '-o', 'ConnectTimeout=%d' % cfg.connect_timeout_seconds,
            '-o', 'ForwardAgent=no',
            '-o', 'ForwardX11=no',
            '-o', 'ClearAllForwardings=yes',
            # ssh_config 側の正規化で接続先名を書き換えさせない。
            '-o', 'CanonicalizeHostname=no',
            '-o', 'ServerAliveInterval=15',
            '-o', 'ServerAliveCountMax=4']
    if resolved_ip and resolved_ip != cfg.host:
        # 検証済みIPへ接続先を固定し、検証と接続の間の再解決
        # （DNSリバインディングのTOCTOU）を挟ませない。宛先表示と
        # ssh_config の Host 照合は元のホスト名のままにし、ホスト鍵
        # 照合も HostKeyAlias で従来のホスト名キーに束縛する。
        argv += ['-o', 'Hostname=' + resolved_ip,
                 '-o', 'HostKeyAlias=' + cfg.host]
    if cfg.known_hosts_path:
        argv += ['-o', 'UserKnownHostsFile=' + cfg.known_hosts_path]
    argv.append('%s@%s' % (cfg.user, cfg.host))
    if cfg.agent_mode == 'stdin':
        # 固定リテラルのみ。ユーザー入力はリモートコマンドに入らない。
        argv += ['python3', '-']
    return argv


def build_stdin(cfg, request, agent_script):
    request_json = json.dumps(request.to_dict(), ensure_ascii=False)
    if cfg.agent_mode == 'forced_command':
        return request_json.encode('utf-8')
    # repr()でエスケープした文字列リテラルとして埋め込むため、
    # ファイル内容がコードとして解釈されることはない。
    payload = ('AGENT_CONFIG_JSON = %r\nREQUEST_JSON = %r\n'
               % (json.dumps(cfg.agent_config(),
                             ensure_ascii=False), request_json))
    return (payload + agent_script).encode('utf-8')


def check_key_files(cfg, is_windows):
    """接続前チェック（statのみ・鍵の中身は読まない）。

    鍵ファイルの不在・ディレクトリ・権限過大（POSIXで group/other に
    読み書き権限）、known_hosts_path 指定時の不在を auth 種別で拒否
    する。ssh の曖昧な失敗にせず、設定ミスとして明示するため。
    """
    try:
        key_stat = os.stat(os.path.expanduser(cfg.key_path))
    except OSError as e:
        return ('SSH key file is not accessible: %s (%s)'
                % (cfg.key_path, e.strerror or e))
    if not stat.S_ISREG(key_stat.st_mode):
        return 'SSH key path is not a regular file: %s' % cfg.key_path
    if not is_windows and key_stat.st_mode & 0o066:
        return ('SSH key file permissions are too open (group/other '
                'read/write): %s; restrict to owner only (chmod 600)'
                % cfg.key_path)
    if cfg.known_hosts_path:
        try:
            known_stat = os.stat(os.path.expanduser(cfg.known_hosts_path))
        except OSError as e:
            return ('known_hosts file is not accessible: %s (%s)'
                    % (cfg.known_hosts_path, e.strerror or e))
        if not stat.S_ISREG(known_stat.st_mode):
            return ('known_hosts path is not a regular file: %s'
                    % cfg.known_hosts_path)
    return None


def parse_outcome(request, outcome):
    # transport が壊れた戻り値（None・属性欠落）を返しても落とさない。
    exit_code = getattr(outcome, 'exit_code', None)
    if type(exit_code) is not int:
        return OpResult(operation=request.operation,
                        status=OpStatus.FAILED,
                        error_kind=ErrorKind.PROTOCOL,
                        error_message='Transport returned no exit code')
    raw_out = getattr(outcome, 'stdout', b'')
    raw_err = getattr(outcome, 'stderr', b'')
    stdout = raw_out.decode('utf-8', 'replace') \
        if isinstance(raw_out, (bytes, bytearray)) else str(raw_out or '')
    stderr = raw_err.decode('utf-8', 'replace') \
        if isinstance(raw_err, (bytes, bytearray)) else str(raw_err or '')
    line = stdout.strip().splitlines()[-1] if stdout.strip() else ''
    try:
        data = json.loads(line)
    except ValueError:
        data = None
    if not isinstance(data, dict) or 'status' not in data:
        # 応答が読めない＝実施結果不明。成功扱いには決してしない。
        # stderr からホスト鍵不一致・接続拒否・名前解決失敗等を分類し、
        # 理由（秘密マスク済み）を error_message に含める。
        kind, reason = classify_ssh_failure(stderr)
        if kind is None:
            kind = ErrorKind.UNREACHABLE if exit_code == 255 \
                else ErrorKind.PROTOCOL
            reason = 'no valid agent response'
        detail = mask_secrets(stderr.strip().splitlines()[-1][:300]) \
            if stderr.strip() else ''
        return OpResult(operation=request.operation,
                        status=OpStatus.FAILED,
                        exit_code=exit_code, error_kind=kind,
                        error_message='SSH failed: %s (ssh exit %s)%s'
                        % (reason, exit_code,
                           ': ' + detail if detail else ''),
                        log=mask_secrets(stderr))
    if data.get('operation') != request.operation.value:
        # 固定操作以外への応答・取り違えは拒否として扱う。
        return OpResult(operation=request.operation,
                        status=OpStatus.REFUSED,
                        exit_code=exit_code,
                        error_kind=ErrorKind.PROTOCOL,
                        error_message='Agent replied for unexpected '
                        'operation: %r' % (data.get('operation'),),
                        log=mask_secrets(stderr))
    try:
        result = OpResult.from_dict(data)
    except RemoteOpError as e:
        return OpResult(operation=request.operation,
                        status=OpStatus.FAILED,
                        exit_code=exit_code,
                        error_kind=ErrorKind.PROTOCOL,
                        error_message=str(e), log=mask_secrets(stderr))
    if result.succeeded and (exit_code != 0
                             or result.exit_code not in (0, None)):
        # exit_code 非0 なのに succeeded は矛盾応答。成功扱いしない。
        bad = exit_code if exit_code != 0 else result.exit_code
        result.status = OpStatus.FAILED
        result.error_kind = ErrorKind.PROTOCOL
        result.error_message = (
            'Agent reported succeeded with non-zero exit code %s; '
            'treating as failure' % bad)
        if stderr.strip() and not result.log:
            result.log = mask_secrets(stderr)[-12000:]
    if result.exit_code is None:
        result.exit_code = exit_code
    return result
