# -*- coding: utf-8 -*-
"""実際のアプリを一時ポートで立て、ログインした実ブラウザで画面を動かす。

画面のscriptは差し替えない。操作用のscriptを1つ足し、結果の文字列だけを
受け取る。アプリの写しとログイン用の利用者（root）は、呼び出し側が用意する。
"""
import subprocess
import tempfile
import threading
import time

import uvicorn

LOGIN = """fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({username:'root',password:'root-password'})}).then(()=>location.href='%s')"""


def run_in_browser(case, browser, app, page, drive, replies=None,
                   timeout=60):
    """page（例 '/'）を開いて drive を実行し、/__done へ送られた記録を返す。

    replies は、試験側の状態を画面から確かめるための {経路: 文字列を返す関数}。
    """
    done, result, replies = threading.Event(), {}, replies or {}
    path_only = page.partition('#')[0]

    async def served(scope, receive, send):
        """実アプリの前で、操作用scriptの配布と結果の回収だけを足す。"""
        path = scope.get('path', '')
        if scope['type'] != 'http' or not (
                path == path_only or path.startswith('/__')):
            return await app(scope, receive, send)
        if path == path_only:
            async def add(message):
                if message['type'] == 'http.response.start':
                    message['headers'] = [
                        h for h in message['headers']
                        if h[0].lower() != b'content-length']
                elif not message.get('more_body'):
                    message = {**message, 'body': message.get('body', b'')
                               + b'<script src="/__drive.js"></script>'}
                await send(message)
            return await app(scope, receive, add)
        body = {'/__login': '<script src="/__login.js"></script>',
                '/__login.js': LOGIN % page, '/__drive.js': drive}.get(path, '')
        if path in replies:
            body = replies[path]()
        if path == '/__done':
            data, more = b'', True
            while more:
                part = await receive()
                data += part.get('body', b'')
                more = part.get('more_body')
            result['log'] = data.decode('utf-8', 'replace')
            done.set()
        kind = b'text/javascript' if path.endswith('.js') else b'text/html'
        await send({'type': 'http.response.start', 'status': 200,
                    'headers': [(b'content-type',
                                 kind + b'; charset=utf-8')]})
        await send({'type': 'http.response.body',
                    'body': body.encode('utf-8')})

    server = uvicorn.Server(uvicorn.Config(
        served, host='127.0.0.1', port=0, log_level='error'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    case.addCleanup(thread.join, 10)
    case.addCleanup(setattr, server, 'should_exit', True)
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(profile.cleanup)
    process = subprocess.Popen(
        [browser, '--headless', '--disable-gpu', '--no-first-run',
         '--disable-extensions', '--disable-background-networking',
         '--user-data-dir=' + profile.name, '--window-size=1280,900',
         '--remote-debugging-port=0',
         'http://127.0.0.1:%d/__login' % port],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        finished = done.wait(timeout)
    finally:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            # PC が重いと、10秒では終わらない。結果は受け取っているので、止めて進む。
            process.kill()
            process.wait(30)
    case.assertTrue(finished, 'ブラウザから結果が返らない')
    return result['log']
