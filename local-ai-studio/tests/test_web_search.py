# -*- coding: utf-8 -*-
"""チャットから、Webを検索して答える（チャットエージェント設計 §133、AD-01）。

検索サービスとページは偽物に替える。本物の検索ページが読めるかと、答えの良し悪しは
tools/check_real_use.py の「Web」で確かめる。
"""
import asyncio
import json
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from studio import web_prices, web_search, web_sources
from studio.markdown import render_markdown
from tests.test_web_sources import AppCopyCase

SHOP, SPEC, SHUT = ('https://shop.example/item', 'https://maker.example/spec',
                    'https://closed.example/')
PAGES = {
    SHOP: '卓上CNC 3018\n価格 ¥25,484 税込 在庫あり\n加工範囲 300×180mm',
    SPEC: '# 卓上CNC の仕様\n' + '保守の説明。' * 2000
          + '\n# 主軸\n主軸の回転数は毎分一万回転',
}
HITS = [{'title': '卓上CNC の店', 'url': SHOP, 'about': '店の説明'},
        {'title': '卓上CNC の仕様', 'url': SPEC, 'about': '仕様の説明'},
        {'title': '開けない店', 'url': SHUT, 'about': '閉じた店の説明'}]


def result_page(*results):
    return '<html><body>' + ''.join(
        f'<div class="result results_links {kind}"><h2 class="result__title">'
        f'<a class="result__a" href="{url}">{title}</a></h2>'
        f'<a class="result__snippet" href="{url}">説明 <b>{title}</b></a></div>'
        for kind, url, title in results) + '</body></html>'


class TestSearchService(unittest.TestCase):
    """検索サービスとのやり取り。"""

    def setUp(self):
        for p in (patch.object(web_search, 'INTERVAL_SECONDS', 0),
                  patch.object(web_search, '_lock', asyncio.Lock())):
            p.start()
            self.addCleanup(p.stop)

    def search(self, text, status=200, fail=None):
        self.sent = []

        def answer(request):
            self.sent.append(request)
            if fail:
                raise fail
            return httpx.Response(status, text=text)
        real = httpx.AsyncClient
        with patch.object(web_search.httpx, 'AsyncClient', lambda **k: real(
                transport=httpx.MockTransport(answer))):
            return asyncio.run(web_search.search('卓上CNC'))

    def test_reads_results_and_drops_ads(self):
        hits = self.search(result_page(
            ('ad', 'https://duckduckgo.com/y.js?ad_domain=x', '広告'),
            ('web', '//duckduckgo.com/l/?uddg=https%3A%2F%2Fshop.example%2F'
                    '%25E5%258D%2593%3Fa%3D1&amp;rut=x', '店 &amp; 会社'),
            ('web', 'https://maker.example/', '作った会社'),
            ('web', 'https://maker.example/', '同じページ'),
            ('web', 'javascript:alert(1)', '開けないもの')))
        self.assertEqual(hits, [
            {'title': '店 & 会社', 'url': 'https://shop.example/卓?a=1',
             'about': '説明 店 & 会社'},
            {'title': '作った会社', 'url': 'https://maker.example/',
             'about': '説明 作った会社'}])
        # ブラウザーのふりをしない。
        self.assertEqual(self.sent[0].headers['user-agent'], 'Local-AI-Studio')

    def test_nothing_found_is_not_a_failure(self):
        self.assertEqual(self.search('<div class="no-results">'), [])

    def test_refusal_and_other_failures_are_told_apart(self):
        for status, text in ((202, ''), (403, ''), (200, 'anomaly-modal')):
            with self.assertRaises(web_search.SearchRefused):
                self.search(text, status)
        for made in (lambda: self.search('別の画面'),
                     lambda: self.search('', 500),
                     lambda: self.search('', fail=httpx.ConnectError('x'))):
            with self.assertRaises(ValueError) as caught:
                made()
            self.assertNotIsInstance(caught.exception, web_search.SearchRefused)

    def test_a_result_about_anomalies_is_not_a_refusal(self):
        self.assertEqual(len(self.search(result_page(
            ('web', 'https://a.example/', 'anomaly detection')))), 1)

    def test_searches_keep_a_distance(self):
        with patch.object(web_search, 'INTERVAL_SECONDS', .2), \
                patch.object(web_search, '_sent', time.monotonic()):
            started = time.monotonic()
            self.search('<div class="no-results">')
            self.assertGreaterEqual(time.monotonic() - started, .15)

    def test_words_that_must_not_leave(self):
        self.assertEqual(web_search.words_of({'query': ' ESP32   価格 '}),
                         'ESP32 価格')
        for bad in ('', None, 'x' * 201, 'api_key=abcd1234efgh5678'):
            with self.assertRaises(ValueError):
                web_search.words_of({'query': bad})

    def test_readable_address_keeps_its_meaning(self):
        for url, shown in (
                ('https://a.example/%E5%8D%93%E4%B8%8A?q=%E5%8D%93+x%20y',
                 'https://a.example/卓上?q=卓+x%20y'),
                # 読点に戻すと、文の中のURLがそこで切れる。
                ('https://a.example/%E5%8D%93%E3%80%81x',
                 'https://a.example/卓%E3%80%81x'),
                ('https://a.example/%2F%E5', 'https://a.example/%2F%E5')):
            self.assertEqual(web_search.readable(url), shown)
            self.assertEqual(httpx.URL(shown).raw_path, httpx.URL(url).raw_path)


class TestPrices(unittest.TestCase):
    def test_only_amounts_missing_from_the_pages(self):
        seen = ['本体 ￥25,484（税込） 送料 1,200円', '予算は5万円']
        self.assertEqual(web_prices.unseen(
            '本体は¥25,484、約¥25,500。予算50,000円以内。送料1200円', seen), [])
        self.assertEqual(web_prices.unseen(
            '¥39,800〜、3万円、¥10〜25万円', seen),
            ['¥39,800', '3万円', '¥10万', '25万円'])
        self.assertEqual(web_prices.note('300mm、v3.4.3、2027年', seen), '')


class TestLinks(unittest.TestCase):
    def html(self, text):
        return render_markdown({'text': text})['html']

    def test_links_open_in_a_new_tab_and_show_where_they_go(self):
        out = self.html('[公式の店](https://shop.example/a)')
        self.assertIn('href="https://shop.example/a"', out)
        self.assertIn('target="_blank"', out)
        self.assertIn('rel="noopener noreferrer"', out)
        self.assertIn('公式の店</a>（shop.example）', out)

    def test_bare_addresses_become_links(self):
        out = self.html('店は https://shop.example/a_b_c?x=1&y=卓上。'
                        '\n\n- **値段**: https://b.example/(x)')
        self.assertIn('>https://shop.example/a_b_c?x=1&amp;y=卓上</a>。', out)
        self.assertIn('href="https://b.example/(x)"', out)
        self.assertEqual(out.count('<a '), 2)

    def test_code_and_math_stay_as_written(self):
        out = self.html('`https://a.example/`\n\n```\nhttps://b.example/\n```'
                        '\n\n$x=https://c.example/$')
        self.assertNotIn('<a ', out)

    def test_nothing_but_web_addresses(self):
        for text in ('[x](javascript:alert(1))', '[x](file:///c:/a)',
                     '[x](data:text/html,a)', '<a href="/x">x</a>',
                     '[x](/api/chats)'):
            self.assertNotIn('<a ', self.html(text), text)

    def test_image_is_never_loaded(self):
        # 表示しただけで外へ通信しない。押せるリンクにはなってよい。
        self.assertNotIn('<img', self.html('![x](https://a.example/a.png)'))


class TestSearchInChat(AppCopyCase):
    """検索してから答えるまで。"""

    def setUp(self):
        super().setUp()
        self.replies, self.offered, self.searched, self.opened = [], [], [], []
        self.answer = '店は ' + SHOP
        self.hits = HITS

        async def infer(h, model, messages, stream=False, **extra):
            self.seen.append([dict(m) for m in messages])
            self.offered.append([t['function']['name']
                                 for t in extra.get('tools') or []])
            call = self.replies.pop(0) if self.replies else None
            yield {'message': {'content': '', 'tool_calls': [{'function': {
                'name': call[0], 'arguments': call[1]}}]} if call
                else {'content': self.answer}, 'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer

        async def search(words, count=6):
            self.searched.append(words)
            if isinstance(self.hits, Exception):
                raise self.hits
            return self.hits

        async def source_for(url):
            self.opened.append(url)
            return {'url': url, **({'text': PAGES[url]} if url in PAGES
                                   else {'error': 'HTTP 403'})}

        async def no_pages(text):
            return []
        self.m.web_sources_for = no_pages
        for p in (patch.object(web_search, 'search', search),
                  patch.object(web_sources, 'source_for', source_for)):
            p.start()
            self.addCleanup(p.stop)
        self.allow(True)
        self.chat = self.c.post('/api/chats', json={}).json()['id']

    def allow(self, value):
        self.m.CONFIG.setdefault('development', {}).setdefault(
            'remote', {})['allow_web_search'] = value

    def ask(self, text, **extra):
        r = self.c.post('/api/chat', json={
            'chat_id': self.chat, 'text': text, 'mode': 'normal', **extra})
        self.assertIn('"type": "done"', r.text)
        return r.text

    def results(self):
        return [json.loads(m['content']) for m in self.seen[-1]
                if m['role'] == 'tool']

    def saved(self):
        return self.c.get(f'/api/chats/{self.chat}').json()[-1]['content']

    def test_off_until_allowed(self):
        self.allow(False)
        self.ask('卓上CNCの値段は？')
        self.assertNotIn('search_web', self.offered[-1])
        self.replies = [('search_web', {'query': '卓上CNC'})]
        self.ask('検索して')
        self.assertEqual(self.searched, [])

    def test_finds_reads_and_answers(self):
        self.replies = [('search_web', {'query': '卓上CNC 値段'})]
        shown = self.ask('卓上CNCの値段は？')
        self.assertIn('search_web', self.offered[0])
        text = self.results()[0]['text']
        self.assertIn('¥25,484', text)
        self.assertIn('閉じた店の説明（ページは読めなかった: HTTP 403）', text)
        # 開いたのに渡していないことがあるページは、探せると伝える。
        self.assertIn('字は search_material で探せる', text)
        self.assertIn('Webを検索: 卓上CNC 値段', shown)
        # 送った言葉と、回答に使ったページが会話に残る。
        self.assertIn('- 検索した言葉: 卓上CNC 値段', self.saved())
        self.assertIn('- 見たページ: ' + SHOP, self.saved())
        self.assertNotIn(SPEC, self.saved())

    def test_looks_through_every_opened_page(self):
        self.replies = [('search_web', {'query': '卓上CNC'}),
                        ('search_material', {'words': ['主軸の回転数']})]
        self.ask('卓上CNCは？')
        self.assertIn('毎分一万回転', self.results()[1]['text'])
        self.assertEqual(sorted(self.opened), sorted([SHOP, SPEC, SHUT]))

    def test_same_page_is_not_given_twice(self):
        self.replies = [('search_web', {'query': '卓上CNC'}),
                        ('search_web', {'query': '卓上CNC 店'})]
        self.ask('卓上CNCの値段は？')
        again = self.results()[1]['text']
        self.assertNotIn('¥25,484', again)
        self.assertIn('（前の検索で渡した）', again)
        self.assertEqual(self.opened.count(SHOP), 1)

    def test_follow_up_opens_only_what_was_found(self):
        made_up, sent = 'https://made-up.example/', 'https://sent.example/?a=b'
        self.answer = f'店は {SHOP} と {made_up}'
        self.replies = [('search_web', {'query': '卓上CNC ' + sent})]
        self.ask('卓上CNCの店は？')
        self.replies = [('read_material', {'material': SHOP}),
                        ('read_material', {'material': made_up}),
                        ('read_material', {'material': sent})]
        self.ask('加工範囲は？')
        found, *refused = self.results()[-3:]
        self.assertIn('300×180mm', found['text'])
        for result in refused:
            self.assertIn('その資料はありません', result['error'])
        # 記録の行は、モデルへの指示に足さない。足すと会話を読み直す。
        self.assertNotIn('検索した言葉', self.seen[-1][0]['content'])

    def test_refused_search_is_not_sent_again(self):
        self.hits = web_search.SearchRefused('検索サービスに断られました')
        self.replies = [('search_web', {'query': '卓上CNC'}),
                        ('search_web', {'query': 'CNC 値段'})]
        shown = self.ask('卓上CNCの値段は？')
        self.assertEqual(self.searched, ['卓上CNC'])
        for result in self.results():
            self.assertIn('確かめられなかったことを伝える', result['error'])
        self.assertIn('Webを検索できませんでした: 検索サービスに断られました',
                      shown)
        self.assertNotIn('見たページ', self.saved())

    def test_secret_words_are_not_sent(self):
        self.replies = [('search_web', {'query': 'token=abcd1234efgh5678'})]
        self.ask('これを調べて')
        self.assertEqual(self.searched, [])
        self.assertNotIn('abcd1234efgh5678', self.saved())

    def test_amount_not_on_any_page_is_pointed_out(self):
        self.answer = f'¥25,484 {SHOP} と、¥50,000〜 の物がある'
        self.replies = [('search_web', {'query': '卓上CNC'})]
        self.ask('卓上CNCの値段は？')
        self.assertIn('【確認】次の金額は、見たページに書かれていません: ¥50,000',
                      self.saved())
        # 本人が書いた金額と、検索していない回答には付けない。
        self.replies = [('search_web', {'query': '卓上CNC'})]
        self.ask('¥50,000 で買える？')
        self.assertNotIn('【確認】', self.saved())
        self.ask('ありがとう')
        self.assertNotIn('【確認】', self.saved())

    def test_page_that_takes_too_long_is_left_for_later(self):
        real = web_sources.source_for

        async def slow(url):
            if url == SPEC and self.opened.count(SPEC) == 0:
                self.opened.append(SPEC)
                await asyncio.sleep(5)
            return await real(url)
        self.replies = [('search_web', {'query': '卓上CNC'}),
                        ('read_material', {'material': SPEC})]
        with patch.object(web_sources, 'FETCH_TIMEOUT_SECONDS', .3), \
                patch.object(web_sources, 'source_for', slow):
            self.ask('卓上CNCは？')
        first, later = self.results()
        self.assertIn('仕様の説明（時間内に開けなかった）', first['text'])
        self.assertIn('卓上CNC の仕様', later['text'])

    def test_operation_switch_stops_it(self):
        for operation in ('external.web_search', 'external.web_read'):
            self.m.CONFIG['development']['capability_operations'] = {
                operation: False}
            self.ask('卓上CNCの値段は？')
            self.assertNotIn('search_web', self.offered[-1])


class TestSetting(AppCopyCase):
    def test_saved_from_the_screen(self):
        # 設定は、このPCからの接続だけが変えられる。
        near = TestClient(self.m.app, client=('127.0.0.1', 50000))
        near.headers.update(self.c.headers)
        remote = near.get('/api/v1/remote/settings').json()['remote']
        self.assertIs(remote['allow_web_search'], False)  # 既定は無効
        remote['allow_web_search'] = True
        r = near.put('/api/v1/remote/settings',
                     json={'confirm': True, 'remote': remote})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(web_search.allowed(self.m.CONFIG, []))


if __name__ == '__main__':
    unittest.main()
