# -*- coding: utf-8 -*-
"""実際の使い方を、本物のモデルで最初から最後まで通して確かめる（自律作業設計 §8.2）。

    .venv\\Scripts\\python.exe -B tools\\check_real_use.py

製品の写しを一時フォルダで動かすので、稼働中のデータには触れない。GPU は
稼働中の Studio と共有する。使っていないときに動かす。

部品のテストは、モデルを偽物に替えて動かす。そのため「答えは正しいが、同じ
会話を何度も読み直す」「余計に何度も呼ぶ」は見つからない。ここでは、答え・
モデルを呼んだ回数・読み直しの3つを、質問ごとに見る。
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_web_sources import AppCopyCase  # noqa: E402

# 続きの質問で読む時間の上限。最初の質問で読んだ時間に対する割合。
# 全部を読み直すと 1.0 に近く、続きだけを読むと 0.1 を下回る。
REREAD = 0.4

BILLING = '''from rates import rate_for


def total(items, kind):
    """請求の合計。税率は種類ごとに違う。"""
    subtotal = sum(i.price * i.quantity for i in items)
    return round(subtotal * (1 + rate_for(kind)))
'''
RATES = '''STANDARD = 0.10
REDUCED = 0.08


def rate_for(kind):
    return REDUCED if kind == "food" else STANDARD
'''
SPEC = ('ログインの仕様: セッションの有効時間は45分。切れたらログイン画面へ戻す。',
        '在庫の仕様: 月末の最終営業日17時に締める。締めた後の入力は翌月分。')
CODE = '\n'.join(
    f'def step_{i}(stock, day):\n'
    f'    value = stock.get("item_{i}", 0) + day * {i % 7}\n'
    f'    return max(0, value - {i % 5})\n' for i in range(150))


class Product(AppCopyCase):
    """製品の写し。モデルの呼び出しを、そばで数える。"""
    real_model = True

    def runTest(self):
        pass

    def setUp(self):
        super().setUp()
        self.calls = []
        real = self.m.infer

        async def counted(h, model, messages, stream=False, **extra):
            async for frame in real(h, model, messages, stream, **extra):
                if frame.get('done'):
                    self.calls.append(
                        {'model': model,
                         'input': frame.get('prompt_eval_count') or 0,
                         'read': (frame.get('prompt_eval_duration') or 0) / 1e9,
                         'made': frame.get('eval_count') or 0})
                yield frame
        self.m.infer = counted
        files = Path(self.tmp.name) / 'shop'
        files.mkdir()
        (files / 'billing.py').write_text(BILLING, encoding='utf-8')
        (files / 'rates.py').write_text(RATES, encoding='utf-8')
        development = self.m.CONFIG.setdefault('development', {})
        development.update(enabled=True, allow_source_read=True)
        development.setdefault('workspaces', {})['shop'] = str(files)

    def chat(self, chat_id, text):
        reply = ''
        with self.c.stream('POST', '/api/chat', json={
                'chat_id': chat_id, 'text': text, 'mode': 'auto'}) as r:
            for line in r.iter_lines():
                event = json.loads(line) if line else {}
                if event.get('type') == 'token':
                    reply += event.get('text') or ''
        return reply

    def editor(self, chat_id, talk, text):
        talk.append({'role': 'user', 'content': text})
        r = self.c.post(f'/ide/{chat_id}/v1/chat/completions', json={
            'model': 'qwen', 'messages': talk, 'max_tokens': 1024})
        r.raise_for_status()
        reply = r.json()['choices'][0]['message']['content']
        talk.append({'role': 'assistant', 'content': reply})
        return reply

    def delegate(self, text):
        r = self.c.post('/api/v1/delegate', json={
            'role': 'review', 'prompt': text, 'workspace': 'shop',
            'files': ['billing.py', 'rates.py']})
        r.raise_for_status()
        return json.dumps(r.json(), ensure_ascii=False)


def scenes(product):
    """(場面, 質問, 送る処理, 答えに要る語, 呼ぶ回数の上限, 続きの質問か)。"""
    new = lambda: product.c.post('/api/chats', json={}).json()['id']
    chat, editor, talk = new(), new(), []
    for text in SPEC:
        connection = product.m.db()
        connection.execute('INSERT INTO messages(chat_id,role,content) '
                           'VALUES(?,?,?)', (editor, 'user', text))
        connection.commit()
        connection.close()
    ask = lambda text: lambda: product.chat(chat, text)
    edit = lambda text: lambda: product.editor(editor, talk, text)
    return [
        ('チャット', '調べて答える', ask(
            '登録済みの shop で、食品の請求合計に使う税率はいくつ？'
            'ソースを読んで、値と、それを決めているファイル名を答えて'),
         ('0.08|8%|8％|8 %', 'rates.py'), 8, False),
        ('チャット', '一言だけ送る', ask('OK'), (), 2, True),
        ('VS Code', 'コードを貼って聞く', edit(
            'このコードの step_3 は何を返す？1文で。\n```python\n' + CODE + '```'),
         ('0',), 1, False),
        ('VS Code', '仕様を聞く', edit('セッションの有効時間は仕様では何分？'),
         ('45',), 1, True),
        ('VS Code', '一言だけ送る', edit('OK'), (), 1, True),
        ('委任', 'ファイルを渡して頼む', lambda: product.delegate(
            '食品の請求合計に使う税率の値と、それを決めている関数名を答える'),
         ('0.08|8%|8％', 'rate_for'), 3, False),
    ]


def judge(reply, calls, words, limit, follow, first_read):
    """不合格の理由。無ければ空。"""
    bad = []
    missing = [w for w in words
               if not any(part in reply for part in w.split('|'))]
    if not reply.strip() or missing:
        bad.append('答えに無い: ' + '、'.join(missing or ['本文']))
    if len(calls) > limit:
        bad.append(f'モデルを {len(calls)} 回呼んだ（上限 {limit}）')
    read = max((c['read'] for c in calls), default=0)
    if follow and first_read and read > first_read * REREAD:
        bad.append(f'会話を読み直した（{read:.1f}秒。最初は {first_read:.1f}秒）')
    return bad


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scene', help='この場面だけ（チャット・VS Code・委任）')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    product, failed, first_read = Product(), 0, 0
    product.setUp()
    try:
        for scene, name, send, words, limit, follow in scenes(product):
            if args.scene and scene != args.scene:
                continue
            product.calls.clear()
            started = time.monotonic()
            try:
                reply = send()
            except Exception as error:
                reply, bad = '', [f'{type(error).__name__}: {error}']
            else:
                bad = judge(reply, product.calls, words, limit, follow, first_read)
            seconds, calls = time.monotonic() - started, list(product.calls)
            if not follow:
                # 前の場面の文が残っていると短く出るので、読んだ量からも見積もる。
                first_read = max((c['read'] for c in calls), default=0)
            failed += bool(bad)
            print(f'{"不合格" if bad else "合格"} {scene} {name}: {seconds:.1f}秒、'
                  f'呼んだ回数 {len(calls)}、読む時間 '
                  f'{sum(c["read"] for c in calls):.1f}秒、入力 '
                  f'{max((c["input"] for c in calls), default=0)}', flush=True)
            for reason in bad:
                print('   ' + reason)
            if bad:
                print('   答え: ' + reply[-300:].replace('\n', ' '))
    finally:
        product.tearDown()
    print('全部合格' if not failed else f'不合格 {failed} 件')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
