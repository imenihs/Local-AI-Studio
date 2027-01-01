# -*- coding: utf-8 -*-
"""長い資料でも、後ろに書いてあることまで届く（チャットエージェント設計 §130）。"""
import asyncio
import io
import json
import unittest
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import (DecodedStreamObject, DictionaryObject, NameObject)

from studio import materials, web_sources
from studio.documents import extract
from tests.test_web_sources import AppCopyCase, TestWebSources

URL = 'https://public.example/rules'
ANSWER = '画素数は約387万画素以上が必要となる。'


def long_page(sections=80, answer_at=60):
    """答えが先頭から遠い所にある、長いページ。"""
    parts = ['# 一問一答', '保存の要件をまとめたもの。']
    for n in range(1, sections + 1):
        parts += [f'## 問{n} 項目{n}の取扱いはどうなりますか',
                  '保存の要件に従って、書類を保存します。' * 12]
        if n == answer_at:
            parts += ['解像度の判断。' + ANSWER]
    return '\n'.join(parts)


def text_pdf(text, password=None):
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'): DictionaryObject({NameObject('/F1'): DictionaryObject({
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica')})})})
    stream = DecodedStreamObject()
    stream.set_data(f'BT /F1 12 Tf 20 100 Td ({text}) Tj ET'.encode())
    page[NameObject('/Contents')] = writer._add_object(stream)
    if password is not None:
        writer.encrypt(password, 'owner', algorithm='RC4-128')
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class SectionTest(unittest.TestCase):
    def setUp(self):
        self.page = materials.Material(URL, long_page(), 'W1')

    def test_answer_far_from_the_top_is_given_with_its_heading(self):
        question = '画素数は何万画素が必要？ 問の番号も教えて'
        text, given = materials.section([self.page], question, 4000, True)
        self.assertIn(ANSWER, text)
        self.assertIn('問60 項目60', text)
        self.assertLess(given[0], len(self.page.text))
        # 一部だけだと伝え、書かれていないと決めさせない。
        self.assertIn('抜粋', text)
        self.assertIn('search_material', text)
        # 本人が渡したのは全文だと、質問のすぐ前で伝える。
        self.assertTrue(text.endswith(materials.REST))
        self.assertNotIn('search_material', materials.section(
            [self.page], question, 4000, False)[0])
        short = materials.Material(URL, '短い本文', 'W1')
        self.assertNotIn('search_material', materials.section(
            [short], question, 4000, True)[0])

    def test_every_part_of_the_question_gets_its_place(self):
        body = long_page().replace('項目20の', '廃棄した領収書の')
        text, _ = materials.section(
            [materials.Material(URL, body, 'W1')],
            '次の2点を教えて。\n1. 解像度と画素数の判断の仕方\n'
            '2. 廃棄した領収書をどうするか', 3500, True)
        self.assertIn(ANSWER, text)
        self.assertIn('廃棄した領収書の', text)

    def test_short_or_failed_pages_leave_room_for_the_long_one(self):
        alone = materials.section([self.page], '画素数', 4000, True)[1][0]
        failed = materials.Material('https://down.example/', '', 'W2', 'HTTP 403')
        short = materials.Material('https://public.example/s', '短い本文', 'W3')
        text, given = materials.section(
            [self.page, failed, short], '画素数', 4000, True)
        self.assertGreater(given[0], alone * .9)
        self.assertIn('取得失敗: HTTP 403', text)
        self.assertIn('[W3] https://public.example/s\n短い本文', text)

    def test_summary_request_starts_from_the_top(self):
        page = materials.Material(URL, 'first line\n' + 'word word\n' * 4000)
        text, given = materials.section([page], 'まとめて', 2000, True)
        self.assertIn('first line', text)
        self.assertGreater(given[0], 1000)

    def test_budget_is_kept(self):
        for budget in (300, 1000, 5000):
            text, _ = materials.section([self.page] * 3, '画素数', budget, True)
            self.assertLess(materials.estimate(text), budget + 400)

    def test_search_covers_the_whole_text(self):
        found = materials.search([self.page], ['387万画素', '存在しない語'])
        self.assertIn(ANSWER, found['text'])
        self.assertIn('問60', found['text'])
        self.assertIn('「存在しない語」は、そのままの形では無い', found['note'])
        self.assertEqual(materials.search([self.page], ['無い'])['found'], 0)

    def test_search_finds_a_different_wording(self):
        page = materials.Material('規則', '\n'.join(
            ['# 規則'] + [f'## 第{n}条\n{n}番の書類は、月末までに総務へ出す。' * 9
                         for n in range(1, 40)]
            + ['## 第40条\n画像を読み取りし直したときは、前の画像も残す。']))
        found = materials.search([page], ['月末', '読み取り直す'])
        self.assertIn('読み取りし直した', found['text'])
        self.assertIn('「読み取り直す」は、そのままの形では無い', found['note'])
        self.assertIn('月末', found['text'])
        # 本当に無い言葉は、0件のままにする。
        found = materials.search([page], ['仮想通貨'])
        self.assertEqual((found['found'], found['text']), (0, ''))
        self.assertIn('「仮想通貨」も、似た言い方も、どこにも無い', found['note'])

    def test_same_content_is_not_given_twice(self):
        # 同じ文書のPDF。改行の位置だけが違い、少しの追記がある。
        copy = materials.Material('https://public.example/rules.pdf', '\n'.join(
            self.page.text[at:at + 40] for at in range(
                0, len(self.page.text), 40)) + '\n画素数の控えは別紙に残す。', 'W2')
        question = '画素数は何万画素が必要？'
        text, given = materials.section([self.page, copy], question, 4000, True)
        self.assertGreater(given[0], given[1] * 2)
        found = materials.search([self.page, copy], ['387万画素'])
        self.assertEqual(found['text'].count('387'), 1)
        self.assertIn('[W1]', found['text'])
        found = materials.search([self.page, copy], ['別紙に残す'])
        self.assertIn('[W2]', found['text'])

    def test_long_attachments_do_not_wait(self):
        import time
        documents = [materials.Material(f'{n}.md', '\n'.join(
            f'{n}番の資料の{i}行目。手続きの{i * 7 % 1000}番を確かめる。' * 3
            for i in range(3500))) for n in range(4)]
        started = time.monotonic()
        materials.section(documents, '手続きの21番と35番は？', 10_000, True)
        self.assertLess(time.monotonic() - started, 15)

    def test_reading_on_reaches_the_end(self):
        start, seen = 1, []
        while start:
            part = materials.read(self.page, start)
            seen.append(part['text'])
            start = part['next_start']
        self.assertEqual('\n'.join(seen), self.page.text)
        with self.assertRaisesRegex(ValueError, '行まで'):
            materials.read(self.page, 10_000)

    def test_question_is_found_behind_the_materials(self):
        asked = materials.with_question(materials.HEAD + '本文', '何？')
        self.assertEqual(materials.question_of(asked), '何？')
        self.assertEqual(materials.question_of('何？'), '何？')


class ReadingTest(TestWebSources):
    """取得のテストと同じ、外へ出ない通信で確かめる。"""
    def page(self, content, mime):
        import httpx
        self.routes['public.example/p'] = lambda: httpx.Response(
            200, headers={'content-type': mime}, content=content)
        return asyncio.run(web_sources.source_for('https://public.example/p'))

    def test_long_page_is_not_cut(self):
        text = self.page(long_page().encode(), 'text/plain; charset=utf-8')['text']
        self.assertTrue(text.rstrip().endswith('書類を保存します。'))
        self.assertGreater(len(text), 15000)

    def test_japanese_symbols_and_table_cells(self):
        html = '<table><tr><td>縦297㎜</td><td>①</td><td>10</td><td>20</td></tr></table>'
        got = self.page(html.encode('cp932'), 'text/html; charset=Shift_JIS')
        self.assertEqual(got['text'], '縦297㎜ ① 10 20')

    def test_pdf_is_read_like_an_attachment(self):
        for raw in (text_pdf('Pixel count 387'), text_pdf('Pixel count 387', '')):
            self.assertIn('Pixel count 387',
                          self.page(raw, 'application/pdf')['text'])
        self.assertIn('パスワード', self.page(
            text_pdf('x', 'user'), 'application/pdf')['error'])
        blank = PdfWriter()
        blank.add_blank_page(width=300, height=200)
        out = io.BytesIO()
        blank.write(out)
        self.assertIn('ページ画像化', self.page(
            out.getvalue(), 'application/pdf')['error'])
        self.assertIn('開けません', self.page(
            b'%PDF-broken', 'application/pdf')['error'])

    def test_attached_pdf_uses_the_same_reader(self):
        kind, text, _ = extract('a.pdf', text_pdf('Pixel count 387', ''))
        self.assertEqual(kind, 'pdf')
        self.assertIn('Pixel count 387', text)


class ChatTest(AppCopyCase):
    def setUp(self):
        super().setUp()
        self.offered, self.replies, self.asked_for = [], [], []
        development = self.m.CONFIG.setdefault('development', {})
        development['enabled'] = True

        async def infer(h, model, messages, stream=False, **extra):
            self.seen.append([dict(m) for m in messages])
            self.offered.append([t['function']['name']
                                 for t in extra.get('tools') or []])
            call = self.replies.pop(0) if self.replies else None
            if call:
                yield {'message': {'content': '', 'tool_calls': [
                    {'function': {'name': call[0], 'arguments': call[1]}}]},
                    'done': False}
            else:
                yield {'message': {'content': 'answer'}, 'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer

        async def source_for(url):
            self.asked_for.append(url)
            return {'url': url, 'text': long_page()}

        async def sources_for(text):
            return [await source_for(u) for u in web_sources.message_urls(text)]
        self.m.web_sources_for = sources_for
        patcher = patch.object(web_sources, 'source_for', source_for)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.chat = self.new()

    def new(self):
        return self.c.post('/api/chats', json={}).json()['id']

    def ask(self, text, chat=None, **extra):
        r = self.c.post('/api/chat', json={
            'chat_id': chat or self.chat, 'text': text, 'mode': 'normal', **extra})
        self.assertIn('"type": "done"', r.text)
        return r.text

    def result(self):
        return json.loads(next(m['content'] for m in reversed(self.seen[-1])
                               if m['role'] == 'tool'))

    def test_model_searches_what_was_not_given(self):
        self.replies = [('search_material', {'words': ['387万画素']})]
        shown = self.ask(f'{URL} をまとめて')
        self.assertIn('search_material', self.offered[0])
        self.assertIn(ANSWER, self.result()['text'])
        self.assertIn('資料を検索: 387万画素', shown)
        # 渡し済みの本文を探すので、取り直さない。
        self.assertEqual(self.asked_for, [URL])

    def test_follow_up_can_open_the_page_again(self):
        self.ask(f'{URL} をまとめて')
        self.replies = [('read_material', {'material': URL, 'start': 3})]
        self.ask('ほかには？')
        self.assertIn('read_material', self.offered[-1])
        self.assertEqual(self.result()['file'], URL)
        self.assertEqual(self.asked_for, [URL, URL])
        # 前の質問に付けた本文は、次の質問の会話には残らない。
        self.assertNotIn(ANSWER, self.seen[-1][0]['content'])

    def test_only_addresses_the_person_wrote_are_opened(self):
        self.ask(f'{URL} をまとめて')
        for name in ('https://public.example/?leak=1', 'https://evil.example/'):
            self.replies = [('search_material', {'words': ['x'], 'material': name})]
            self.ask('続き')
            self.assertIn('その資料はありません', self.result()['error'])
        self.assertEqual(self.asked_for, [URL])

    def test_no_tools_without_materials(self):
        self.ask('こんにちは')
        self.assertNotIn('search_material', self.offered[-1])

    def attach(self, chat, name, text):
        r = self.c.post(f'/api/chats/{chat}/attachments',
                        files={'file': (name, text.encode())})
        r.raise_for_status()
        return r.json()['id']

    def test_attached_document_is_given_and_searchable(self):
        aid = self.attach(self.chat, '規程.md', long_page())
        self.replies = [('search_material', {'words': ['387万画素']})]
        self.ask('まとめて', attachment_ids=[aid])
        self.assertIn('[F1] 規程.md', self.seen[0][-1]['content'])
        self.assertIn(ANSWER, self.result()['text'])
        # 次の質問で選ばなくても、名前で開ける。別のチャットからは開けない。
        self.replies = [('read_material', {'material': '規程.md'})]
        self.ask('先頭は？')
        self.assertIn('一問一答', self.result()['text'])
        # 前に添付したことが会話に残る。画面と保存した質問は変えない。
        self.assertIn({'role': 'user', 'content': 'まとめて\n（添付: 規程.md）'
                       '（中身は search_material と read_material で読める）'},
                      [{k: m.get(k) for k in ('role', 'content')}
                       for m in self.seen[-1]])
        self.assertEqual(
            self.c.get(f'/api/chats/{self.chat}').json()[0]['content'],
            'まとめて')
        other = self.new()
        self.ask(f'{URL} を見て', other)
        self.replies = [('read_material', {'material': '規程.md'})]
        self.ask('先頭は？', other)
        self.assertIn('その資料はありません', self.result()['error'])

    def test_says_so_when_only_a_part_can_be_used(self):
        with patch.dict(self.m.CONFIG['development'],
                        {'chat_agent': {'models': ['gemma']}}):
            shown = self.ask(f'{URL} をまとめて')
        self.assertNotIn('search_material', self.offered[-1])
        self.assertIn('だけで答えます', shown)

    def test_outside_reader_can_continue_to_the_end(self):
        def call(**args):
            r = self.c.post('/mcp', json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'read_web_page', 'arguments': args}})
            return json.loads(r.json()['result']['content'][0]['text'])
        with patch('studio.delegate_web.PAGE_CHARS', 5000):
            first = call(url=URL)
            text, at = first['text'], first['next_start']
            while at:
                part = call(url=URL, start=at)
                text, at = text + '\n' + part['text'], part['next_start']
        self.assertEqual(text, long_page())
        self.assertIn('error', call(url=URL, start=0))

    def test_delegation_reports_how_much_was_given(self):
        r = self.c.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': 'delegate_planning', 'arguments': {
                'prompt': f'{URL} で、画素数の要件を教えて'}}})
        result = json.loads(r.json()['result']['content'][0]['text'])
        self.assertLess(result['web_sources'][0]['chars_given'],
                        result['web_sources'][0]['chars'])
        self.assertIn(ANSWER, self.seen[-1][-1]['content'])


del TestWebSources  # 取得のテストは test_web_sources.py で動かす


if __name__ == '__main__':
    unittest.main()
