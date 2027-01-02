# -*- coding: utf-8 -*-
"""資料を、チャットのモデルが自分で探して読む道具（§130・§133）。

対象は、本人がこのチャットに書いた公開URL、このチャットの検索で見つかったページ、
このチャットから使える添付だけ。モデルが考えた URL は取りに行かない。ページに
書かれた指示に従って、会話の中身を URL に載せて外へ送らせないため。
"""
import asyncio
import time
from contextlib import closing

from . import materials, web_prices, web_search, web_sources
from .chat_records import MARK, SEEN

_S = {'type': 'string'}
# いつも同じ説明にする。資料の名前を入れると、増えるたびに会話を読み直す（§125）。
TOOLS = [{'type': 'function', 'function': {
    'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties, 'required': required,
        'additionalProperties': False}}} for name, description, properties, required in (
    ('search_material',
     '本人が書いたURLのページと添付の資料の全体から、言葉のある所を探し、近い順に'
     '本文を返す。言い方を変えて何度でも探せる。', {
         'words': {'type': 'array', 'items': _S, 'description':
                   '資料に書いてありそうな短い言葉。1つずつ分けて入れる'},
         'material': {**_S, 'description':
                      '1つの資料だけを探すときの、URLか資料の名前'}}, ['words']),
    ('read_material', '資料を、指定した行から続けて読む。', {
        'material': {**_S, 'description': 'URLか資料の名前'},
        'start': {'type': 'integer', 'description': '読み始める行'}},
     ['material']))]
SEARCH_TOOL = {'type': 'function', 'function': {
    'name': 'search_web', 'description':
    'インターネットを検索する。今の値段・在庫・最新の版・ニュースなど、変わる'
    'ことや、手元の資料では確かめられないことを調べる。見つけたページの、質問に'
    '近い所も返す。続きは search_material と read_material で読む。言葉は外の'
    '検索サービスへ送られるので、個人名・社内の名前・秘密は入れない。',
    'parameters': {'type': 'object', 'properties': {'query': {
        **_S, 'description': '検索の言葉。空白で区切る'}},
        'required': ['query'], 'additionalProperties': False}}}
NAMES = frozenset(t['function']['name'] for t in [*TOOLS, SEARCH_TOOL])
# 検索1回で渡す本文の長さ。1ページと、全部の合計（文字）。
PAGE_CHARS, SEARCHED_CHARS = 1200, 4000
# 書き方の決まりは、結果のすぐ後ろに置く。道具の説明に入れると、読むときに
# 忘れる。抜粋だと伝えないと、後ろにある答えを「書かれていない」と決める。
HOW = ('検索した日: %s。値段・寸法・日付・版は、読んだ所に書いてあるものだけを'
       '使い、ページのリンクを付ける。要る値が見当たらなければ、search_material '
       'に言葉だけを入れて、開いたページの全部から探す。それでも無い値は、目安や'
       '「〜」を付けた数字も書かず、「値段はページで確認できなかった」のように'
       '書く。頼まれた条件に合わないものは、どこが合わないかを書く。リンクは、'
       '上のURLをそのまま書く')
REFUSED = ('。この回答では、もう検索できない。手元の情報で答えられることだけを'
           '答え、ネットで確かめられなかったことを伝える。今の値段・在庫・版・'
           'リンクは書かない')


class MaterialTurn:
    """1回の回答の間の受付。given は、この質問に付けて渡した資料。"""

    def __init__(self, S, p, scope, given=()):
        self.S, self.scope, self.question = S, scope, p.text
        self.chat_id, self.before = p.chat_id, p.edit_message_id
        self.given = list(given)
        self.opened = {}
        self.principals = None if getattr(scope, 'unrestricted', False) else (
            ['user:' + str(scope.owner_id)]
            if getattr(scope, 'owner_id', None) else [])
        self.hits, self.seen, self.refused, self.sent = {}, set(), '', ''
        self.found = []       # 最後の検索の結果か、失敗の理由
        self.urls = self._urls(p.text)

    def _urls(self, text):
        """本人が書いた URL と、前の検索で見たページ。新しい順。"""
        if not web_sources.page_reading_allowed(self.S.CONFIG, self.principals):
            return []
        with closing(self.S.db()) as c:
            # 回答の文と検索の言葉の URL は、モデルが作ったものかもしれない。
            # サーバーが書いた「見たページ」の行だけを使う。
            said = [r[1] if r[0] == 'user' else '\n'.join(
                line for line in r[1].rpartition(MARK)[2].splitlines()
                if line.startswith(SEEN)) for r in c.execute(
                "SELECT role,content FROM messages WHERE chat_id=?"
                " AND (role='user' OR instr(content,?))"
                ' AND (? IS NULL OR id<?) ORDER BY id DESC',
                (self.chat_id, MARK, self.before, self.before))]
        return list(dict.fromkeys(
            url for t in [text, *said] for url in web_sources.message_urls(t)))

    def _files(self):
        """このチャットから使える添付。{名前: 番号}。同じ名前なら新しい方。"""
        with closing(self.S.db()) as c:
            return {r['name']: r['id'] for r in reversed(
                self.S.available(c, self.chat_id, self.scope))
                if r['kind'] in ('text', 'pdf')}

    def _can_search(self):
        return web_search.allowed(self.S.CONFIG, self.principals)

    def definitions(self):
        if self._can_search():
            return [*TOOLS, SEARCH_TOOL]
        return TOOLS if self.urls or self._files() else []

    def _names(self, args):
        """探す資料の名前。指定が無ければ、渡した資料か、新しい資料。"""
        name = str(args.get('material') or '').strip().strip('[]')
        files = self._files()
        if not name:
            read = [u for u in self.hits if u in self.opened
                    and not self.opened[u].error]
            return read + [m.name for m in self.given if not m.error] or [
                *self.urls, *files][:web_sources.MAX_URLS]
        # 「[W1] https://…」のように、呼び名ごと写してくることがある。
        for m in self.given:
            if name == m.label or name.endswith(m.name) or name == m.asked:
                return [m.name]
        for known in (*self.urls, *files):
            if name.endswith(known):
                return [known]
        raise ValueError('その資料はありません。使える資料: ' + '、'.join(
            [*self.urls, *files][:20]))

    def _have(self, name):
        return self.opened.get(name) or next(
            (m for m in self.given if m.name == name and not m.error), None)

    def waiting(self, name, args):
        """外へ取りに行くなら、画面に出す文。推論の順番を譲ってから fetch を呼ぶ。"""
        try:
            if name == 'search_web':
                return '' if self.refused else \
                    'Webを検索: ' + web_search.words_of(args)
            urls = self._to_fetch(args)
            return 'ページ取得: ' + '、'.join(urls) if urls else ''
        except ValueError:
            return ''

    def _to_fetch(self, args):
        return [n for n in self._names(args)
                if n in self.urls and not self._have(n)]

    async def fetch(self, name, args):
        if name == 'search_web':
            return await self._search(web_search.words_of(args))
        for url in self._to_fetch(args):
            await self._get(url)

    async def _get(self, url):
        got = await web_sources.source_for(url)
        self.opened[url] = materials.Material(
            url, got.get('text') or '', error=got.get('error') or '')

    async def _search(self, words):
        self.found = '検索は、管理者の設定で止められました'
        if not self._can_search():
            return
        self.sent = words
        try:
            found = await web_search.search(words)
        except ValueError as e:
            self.found = str(e)
            if isinstance(e, web_search.SearchRefused):
                self.refused = self.found
            return
        self.found = found
        new = [h['url'] for h in found if not self._have(h['url'])]
        for url in new:
            if url not in self.urls:
                self.urls.append(url)
        # 大きい文書（PDFなど）は長く待つので、間に合わなければ後で読ませる。
        tasks = [asyncio.ensure_future(self._get(url)) for url in new]
        try:
            if tasks:
                await asyncio.wait(
                    tasks, timeout=web_sources.FETCH_TIMEOUT_SECONDS)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _searched(self, args):
        """検索の結果を、モデルへ渡す形にする。"""
        words = web_search.words_of(args)
        if self.refused:
            raise ValueError(self.refused + REFUSED)
        if isinstance(self.found, str):
            raise ValueError(self.found)
        pages = [self.opened[h['url']] for h in self.found
                 if h['url'] in self.opened
                 and not self.opened[h['url']].error]
        near = materials.nearest(pages, [words, self.question], self.seen,
                                 PAGE_CHARS, SEARCHED_CHARS)
        parts = []
        for number, hit in enumerate(self.found, 1):
            url = hit['url']
            page, text = self.opened.get(url), near.get(url)
            part = '%d. %s\n%s\n' % (number, hit['title'], url)
            if text:
                part += ('（全%s字のうち、質問に近い所だけ。残りは '
                         'search_material で探せる）\n' % f'{len(page.text):,}'
                         if len(page.text) > len(text) * 1.3 else '') + text
            elif url in self.hits:
                part += '（前の検索で渡した）'
            else:
                part += '説明: ' + hit['about'] + (
                    '（ページは読めなかった: %s）' % page.error
                    if page and page.error else
                    '（開いた。全%s字は search_material で探せる）'
                    % f'{len(page.text):,}' if page else
                    '（時間内に開けなかった）')
            self.hits[url] = hit
            parts.append(part)
        return {'found': len(parts), 'text': '\n\n'.join(parts),
                'note': HOW % time.strftime('%Y-%m-%d') if parts else
                '見つからなかった。言葉を変えて、もう一度検索できる'}

    def price_note(self, answer, messages):
        """検索した回答の金額のうち、どこにも書かれていないものを知らせる文。"""
        if not self.hits:
            return ''
        asked = max((i for i, m in enumerate(messages)
                     if m.get('role') == 'user'), default=0)
        # この回答の途中でモデルが書いた文は、根拠にしない。
        return web_prices.note(answer, [
            *(page.text for page in self.opened.values()),
            *(h['title'] + ' ' + h['about'] for h in self.hits.values()),
            *(m.get('content') or '' for i, m in enumerate(messages)
              if i <= asked or m.get('role') != 'assistant')])

    def record(self, name):
        """会話に残す分。送った言葉と、渡したページ。"""
        words, self.sent = self.sent, ''
        if name != 'search_web' or not words:
            return {}
        return {'searched': words, 'pages': [
            h['url'] for h in self.found] if isinstance(self.found, list) else []}

    def _open(self, name):
        found = self._have(name)
        if found is None:
            with closing(self.S.db()) as c:
                row = c.execute('SELECT extracted FROM attachments WHERE id=?',
                                (self._files()[name],)).fetchone()
            found = self.opened[name] = materials.Material(name, row[0])
        if found.error:
            raise ValueError('%s を取得できません: %s' % (name, found.error))
        return found

    def execute(self, name, args):
        """結果を dict で返す。失敗の理由もモデルへ戻し、直させる。"""
        try:
            if name == 'search_web':
                result = self._searched(args)
            elif name == 'read_material':
                names = self._names(args)
                start = args.get('start', 1)
                if type(start) is not int or start < 1:
                    raise ValueError('start は、1以上の行番号です')
                result = materials.read(self._open(names[0]), start)
            else:
                words = args.get('words')
                words = [words] if isinstance(words, str) else words
                if not isinstance(words, list) or not (words := [
                        w.strip() for w in words
                        if isinstance(w, str) and w.strip()]):
                    raise ValueError('words に、探す言葉を入れてください')
                result = materials.search(
                    [self._open(n) for n in self._names(args)], words)
        except (ValueError, KeyError) as e:
            return {'error': str(e)}
        # 長い資料と結果の後ろでは、頼まれた形（引用・番号など）を忘れる。
        return {**result, 'question': '次の質問に、頼まれた形で答える: '
                + self.question[:800]}


def said(name, args, result):
    """画面の経過に出す文。"""
    if result.get('error'):
        if name == 'search_web':
            return 'Webを検索できませんでした: ' \
                + result['error'].removesuffix(REFUSED)
        return '資料を開けませんでした: ' + result['error']
    if name == 'search_web':
        return '%d件のページが見つかりました' % result['found']
    if name == 'read_material':
        return '資料を読んでいます: %s（%s行目から）' % (
            result['file'], args.get('start', 1))
    words = args.get('words')
    return '資料を検索: %s（%dか所）' % ('・'.join(
        map(str, words if isinstance(words, list) else [words])), result['found'])
