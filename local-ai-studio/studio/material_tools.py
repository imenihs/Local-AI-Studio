# -*- coding: utf-8 -*-
"""渡し切れなかった資料を、チャットのモデルが自分で探して読む道具（§130）。

対象は、本人がこのチャットに書いた公開URLと、このチャットから使える添付だけ。
モデルが考えた URL は取りに行かない。ページに書かれた指示に従って、会話の中身を
URL に載せて外へ送らせないため。
"""
from contextlib import closing

from . import materials, web_sources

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
NAMES = frozenset(t['function']['name'] for t in TOOLS)


class MaterialTurn:
    """1回の回答の間の受付。given は、この質問に付けて渡した資料。"""

    def __init__(self, S, p, scope, given=()):
        self.S, self.scope, self.question = S, scope, p.text
        self.chat_id, self.before = p.chat_id, p.edit_message_id
        self.given = list(given)
        self.opened = {}
        self.urls = self._urls(p.text)

    def _urls(self, text):
        """本人がこのチャットに書いた URL。新しい順。"""
        if not self.S.CONFIG.get('web_fetch', {}).get('enabled', True):
            return []
        with closing(self.S.db()) as c:
            said = [r[0] for r in c.execute(
                "SELECT content FROM messages WHERE chat_id=? AND role='user'"
                ' AND (? IS NULL OR id<?) ORDER BY id DESC',
                (self.chat_id, self.before, self.before))]
        return list(dict.fromkeys(
            url for t in [text, *said] for url in web_sources.message_urls(t)))

    def _files(self):
        """このチャットから使える添付。{名前: 番号}。同じ名前なら新しい方。"""
        with closing(self.S.db()) as c:
            return {r['name']: r['id'] for r in reversed(
                self.S.available(c, self.chat_id, self.scope))
                if r['kind'] in ('text', 'pdf')}

    def definitions(self):
        return TOOLS if self.urls or self._files() else []

    def _names(self, args):
        """探す資料の名前。指定が無ければ、渡した資料か、新しい資料。"""
        name = str(args.get('material') or '').strip().strip('[]')
        files = self._files()
        if not name:
            return [m.name for m in self.given if not m.error] or [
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

    def to_fetch(self, args):
        """先に取りに行くページ。推論の順番を譲ってから fetch を呼ぶ。"""
        try:
            return [n for n in self._names(args)
                    if n in self.urls and not self._have(n)]
        except ValueError:
            return []

    async def fetch(self, urls):
        for url in urls:
            got = await web_sources.source_for(url)
            self.opened[url] = materials.Material(
                url, got.get('text') or '', error=got.get('error') or '')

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
            names = self._names(args)
            if name == 'read_material':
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
                result = materials.search([self._open(n) for n in names], words)
        except (ValueError, KeyError) as e:
            return {'error': str(e)}
        # 長い資料と結果の後ろでは、頼まれた形（引用・番号など）を忘れる。
        return {**result, 'question': '次の質問に、頼まれた形で答える: '
                + self.question[:800]}


def said(name, args, result):
    """画面の経過に出す文。"""
    if result.get('error'):
        return '資料を開けませんでした: ' + result['error']
    if name == 'read_material':
        return '資料を読んでいます: %s（%s行目から）' % (
            result['file'], args.get('start', 1))
    words = args.get('words')
    return '資料を検索: %s（%dか所）' % ('・'.join(
        map(str, words if isinstance(words, list) else [words])), result['found'])
