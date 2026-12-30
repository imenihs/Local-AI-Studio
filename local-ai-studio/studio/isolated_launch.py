# -*- coding: utf-8 -*-
"""隔離したコマンド実行の起動部（設計ID AK、実行能力設計 §3.4・§3.5）。

WSL2 の中で、名前空間の先頭プロセス（PID 1）として動く。Studio 本体からは
import せず、本文を標準入力で送って実行する（isolated_exec.py）。対象PCへ
ファイルを置かないので、WSL 側に古い版が残ることも無い。

標準入力の形式: 8桁の長さ + 設定JSON、続けて対象ファイルの tar。
以後、標準入力は閉じずに保つ。閉じたら（Studio の停止・取消）全体を終える。

元のソースを見せず写しだけを渡すので、ここで何が起きても元は変わらない。
"""
import base64
import ctypes
import io
import json
import os
import resource
import selectors
import struct
import subprocess
import tarfile
import threading
import time

ROOT = '/mnt'  # この名前空間の中だけで上書きする。Windowsドライブも隠れる。
CLONE_NEWNS, CLONE_NEWUSER = 0x00020000, 0x10000000
MNT_DETACH, MS_RDONLY, MS_REMOUNT, MS_BIND = 2, 1, 32, 4096
SYS_PIVOT_ROOT = 155  # x86_64
PR_SET_SECCOMP, PR_CAPBSET_DROP, PR_SET_NO_NEW_PRIVS = 22, 24, 38


def read_exact(stream, size):
    data = b''
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            os._exit(97)  # 送り側が途中で終わった
        data += chunk
    return data


def mount(*args):
    done = subprocess.run(['mount', *args], stdin=subprocess.DEVNULL,
                          capture_output=True)
    if done.returncode:
        raise OSError('mount %s: %s' % (
            ' '.join(args), done.stderr.decode('utf-8', 'replace').strip()))


def check(libc, result):
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def build_root(libc, config, archive):
    """新しいルートを作り、元のルート（ホーム・ドライブ）を切り離す。"""
    mount('--make-rprivate', '/')
    mount('-t', 'tmpfs', '-o', 'size=8m,mode=755', 'tmpfs', ROOT)
    for name in ('usr', 'etc', 'etc/alternatives', 'work', 'tmp', 'proc',
                 'dev', 'old'):
        os.mkdir(ROOT + '/' + name)
    # /etc は alternatives（awk などの実体への参照）だけを見せる。
    for name in ('usr', 'etc/alternatives'):
        mount('--rbind', '/' + name, ROOT + '/' + name)
        mount('-o', 'remount,bind,ro', ROOT + '/' + name)
    for name in ('bin', 'lib', 'lib64', 'sbin'):
        os.symlink('usr/' + name, ROOT + '/' + name)
    mount('-t', 'tmpfs', '-o', 'size=%dm,mode=755,nosuid,nodev'
          % config['work_mb'], 'tmpfs', ROOT + '/work')
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(ROOT + '/work', filter='data')
    mount('-o', 'remount,bind,ro,nosuid,nodev', ROOT + '/work')
    mount('-t', 'tmpfs', '-o', 'size=%dm,mode=1777,nosuid,nodev'
          % config['tmp_mb'], 'tmpfs', ROOT + '/tmp')
    mount('-t', 'proc', 'proc', ROOT + '/proc')
    for name in ('null', 'zero', 'urandom'):
        open(ROOT + '/dev/' + name, 'w').close()
        mount('--bind', '/dev/' + name, ROOT + '/dev/' + name)
    os.symlink('/proc/self/fd', ROOT + '/dev/fd')
    os.chdir(ROOT)
    check(libc, libc.syscall(SYS_PIVOT_ROOT, b'.', b'old'))
    os.chdir('/')
    check(libc, libc.umount2(b'/old', MNT_DETACH))
    os.rmdir('/old')
    check(libc, libc.mount(None, b'/', None,
                           MS_BIND | MS_REMOUNT | MS_RDONLY, None))


def socket_filter():
    """通信の種類を UNIX・IPv4・IPv6 に絞る seccomp の規則。

    ネットワーク名前空間は IP を遮断するが、vsock は遮断されず Windows 側へ
    届く。32ビット互換の呼び出しは規則を迂回できるので、まとめて止める。
    """
    def op(code, jt, jf, k):
        return struct.pack('HBBI', code, jt, jf, k)
    kill, deny, allow = 0x80000000, 0x00050001, 0x7FFF0000
    return [op(0x20, 0, 0, 4), op(0x15, 1, 0, 0xC000003E), op(6, 0, 0, kill),
            op(0x20, 0, 0, 0), op(0x35, 0, 1, 0x40000000), op(6, 0, 0, kill),
            op(0x15, 1, 0, 41), op(0x15, 0, 5, 53),  # socket / socketpair
            op(0x20, 0, 0, 16), op(0x15, 3, 0, 1), op(0x15, 2, 0, 2),
            op(0x15, 1, 0, 10), op(6, 0, 0, deny), op(6, 0, 0, allow)]


def drop_privileges(libc, limits):
    """子プロセスで、命令を始める直前に特権を捨てる。"""
    # もう一段の名前空間に入ると、上で付けた読取専用を外せなくなる。
    check(libc, libc.unshare(CLONE_NEWUSER | CLONE_NEWNS))
    for name, text in (('setgroups', 'deny'), ('uid_map', '1000 0 1'),
                       ('gid_map', '1000 0 1')):
        with open('/proc/self/' + name, 'w') as handle:
            handle.write(text)
    os.setsid()
    os.nice(10)
    for name, value in limits.items():
        resource.setrlimit(getattr(resource, name), (value, value))
    for capability in range(64):
        libc.prctl(PR_CAPBSET_DROP, capability, 0, 0, 0)
    check(libc, libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))
    rules = socket_filter()
    code = ctypes.create_string_buffer(b''.join(rules))
    program = ctypes.create_string_buffer(
        struct.pack('HxxxxxxQ', len(rules), ctypes.addressof(code)))
    check(libc, libc.prctl(PR_SET_SECCOMP, 2, ctypes.byref(program), 0, 0))


def supervise(process, seconds, output_limit, stream=False):
    """出力を上限まで集め、終了か時間切れまで待つ。

    stream では、集めた分を1行ずつすぐに送り、結果には本文を入れない。
    """
    started = time.monotonic()
    deadline = started + seconds
    streams = {'stdout': [b'', 0], 'stderr': [b'', 0]}
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, 'stdout')
    selector.register(process.stderr, selectors.EVENT_READ, 'stderr')
    open_streams, drain_until, termination = 2, None, 'exited'
    while open_streams:
        now = time.monotonic()
        if process.poll() is not None and drain_until is None:
            # 本体は終わったが、残した子が出力を持ち続けることがある。
            drain_until = now + 0.3
        if drain_until is not None and now >= drain_until:
            break
        if now >= deadline:
            termination = 'time_limit'
            break
        for key, _ in selector.select(min(0.1, deadline - now)):
            chunk = os.read(key.fileobj.fileno(), 65536)
            if not chunk:
                selector.unregister(key.fileobj)
                open_streams -= 1
                continue
            entry = streams[key.data]
            entry[1] += len(chunk)
            kept = chunk[:max(0, output_limit - len(entry[0]))]
            entry[0] += kept
            if stream and kept:
                reply({'s': key.data,
                       'b': base64.b64encode(kept).decode('ascii')}, True)
    if termination == 'exited' and process.poll() is None:
        try:
            process.wait(max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            termination = 'time_limit'
    result = {'termination': termination, 'exit_code': process.poll(),
              'seconds': round(time.monotonic() - started, 3)}
    for name, (data, total) in streams.items():
        if not stream:
            result[name] = data.decode('utf-8', 'replace')
        result[name + '_bytes'] = total
        result[name + '_truncated'] = total > len(data)
    return result


def reply(value, line=False):
    data = json.dumps(value).encode('ascii') + (b'\n' if line else b'')
    while data:
        data = data[os.write(1, data):]


def main():
    stream = os.fdopen(os.dup(0), 'rb', buffering=0)
    config = json.loads(read_exact(stream, int(read_exact(stream, 8))))
    with open('/proc/sys/kernel/random/boot_id') as handle:
        boot = handle.read().strip()
    # 確認した環境（WSLの起動単位）と違うなら、何も実行せずに返す。
    if config.get('expected_boot') not in (None, boot):
        reply({'refused': 'environment_changed', 'boot': boot})
        os._exit(0)
    archive = read_exact(stream, config['archive_bytes'])
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        build_root(libc, config, archive)
        del archive
        process = subprocess.Popen(
            ['/usr/bin/bash', '-c', config['command']], cwd='/work',
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={'PATH': '/usr/bin:/bin', 'HOME': '/tmp', 'TMPDIR': '/tmp',
                 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'},
            preexec_fn=lambda: drop_privileges(libc, config['limits']))
    except Exception as error:
        # 隔離を作れなかったら実行しない。隔離なしへは切り替えない。
        reply({'refused': 'isolation_failed', 'boot': boot,
               'detail': str(error)[:500]})
        os._exit(0)

    def lifeline():
        while stream.read(1):
            pass
        os._exit(98)
    threading.Thread(target=lifeline, daemon=True).start()
    result = supervise(process, config['seconds'], config['output_limit'],
                       config.get('stream', False))
    result['boot'] = boot
    result['processes_stopped'] = sum(
        1 for name in os.listdir('/proc') if name.isdigit() and int(name) > 1)
    reply(result)
    # 先頭プロセスが終わると、残った子もカーネルがすべて止める。
    os._exit(0)


if __name__ == '__main__':
    main()
