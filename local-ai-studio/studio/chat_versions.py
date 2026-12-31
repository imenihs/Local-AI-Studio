# -*- coding: utf-8 -*-
"""送った質問を直したときの、直す前のやり取り（設計ID AD、§119）。

直す前の質問から後ろは消さず、別の名札（chat_id）に付け替えて脇へ置く。
会話を読む処理はどれも chat_id で選ぶので、文脈・要約・検索・書き出しに、
直す前のやり取りは混ざらない。番号（id）は変えないので、元の場所へ戻せる。
作業計画も同じやり取りの一部なので、一緒に付け替える。
"""
import time
import uuid

from .chat_records import MARK, MAX_RECORD_CHARS
from .retrieval import LAST

_ASIDE = 'version:'
_EDITING = 'editing:'


class VersionError(ValueError):
    """本人に見せる、直せない・戻せない理由。"""


def prepare(c):
    c.execute(
        'CREATE TABLE IF NOT EXISTS message_versions('
        ' id TEXT PRIMARY KEY, chat_id TEXT NOT NULL,'
        ' after_id INTEGER NOT NULL, summary TEXT, through_id INTEGER,'
        ' created REAL NOT NULL)')
    c.execute('CREATE INDEX IF NOT EXISTS message_versions_chat'
              ' ON message_versions(chat_id, after_id)')


def before(c, chat_id, message_id=None):
    """その発言の1つ前の番号。先頭なら 0。省略すると、最後の発言の番号。"""
    return c.execute('SELECT coalesce(max(id),0) FROM messages WHERE'
                     ' chat_id=? AND id<?', (
                         chat_id, LAST if message_id is None else message_id)
                     ).fetchone()[0]


def editing(chat_id):
    """質問を直した回答ができるまで、その計画を持つ名札。"""
    return _EDITING + chat_id


def start_plans(c, chat_id, message_id):
    """直す質問より前に書いた計画だけを写す。前の失敗の残りは消す。

    いつ書いたか分からない計画（前の版の分）は、直す前の側に数える。
    """
    c.execute('DELETE FROM chat_plans WHERE chat_id=?', (editing(chat_id),))
    c.execute('INSERT INTO chat_plans(chat_id,revision,steps,reason,model,'
              'created,base) SELECT ?,revision,steps,reason,model,created,base'
              ' FROM chat_plans WHERE chat_id=? AND base<?',
              (editing(chat_id), chat_id, before(c, chat_id, message_id)))


def finish_plans(c, chat_id):
    """直した質問の回答を残すとき、その計画を会話の計画にする。"""
    if c.execute('SELECT 1 FROM chat_plans WHERE chat_id=?',
                 (editing(chat_id),)).fetchone():
        c.execute('DELETE FROM chat_plans WHERE chat_id=?', (chat_id,))
        c.execute('UPDATE chat_plans SET chat_id=? WHERE chat_id=?',
                  (chat_id, editing(chat_id)))


def check(c, chat_id, message_id):
    """直せる質問か。今の会話にある、本人の発言だけ。"""
    row = c.execute('SELECT role FROM messages WHERE chat_id=? AND id=?',
                    (chat_id, message_id)).fetchone()
    if row is None or row[0] != 'user':
        raise VersionError('直す質問が、今の会話に見つかりません。'
                           'チャットを開き直してください。')


def put_aside(c, chat_id, message_id):
    """message_id から後ろを脇へ置く。呼び出し側のトランザクションで行う。"""
    ident = uuid.uuid4().hex
    after = before(c, chat_id, message_id)
    summary = c.execute('SELECT content,through_id FROM summaries WHERE'
                        ' chat_id=? AND through_id>=?',
                        (chat_id, message_id)).fetchone()
    c.execute('INSERT INTO message_versions VALUES (?,?,?,?,?,?)', (
        ident, chat_id, after,
        *(summary or (None, None)), time.time()))
    c.execute('UPDATE messages SET chat_id=? WHERE chat_id=? AND id>=?',
              (_ASIDE + ident, chat_id, message_id))
    c.execute('UPDATE chat_plans SET chat_id=? WHERE chat_id=? AND'
              ' (base IS NULL OR base>=?)', (_ASIDE + ident, chat_id, after))
    if summary:
        # 脇へ置いた発言を含む要約は使えない。続きの発言から作り直す。
        c.execute('DELETE FROM summaries WHERE chat_id=?', (chat_id,))
    return ident


def choose(c, chat_id, ident):
    """脇に置いたやり取りを会話へ戻し、今のやり取りを脇へ置く。"""
    row = c.execute('SELECT after_id,summary,through_id FROM message_versions'
                    ' WHERE id=? AND chat_id=?', (ident, chat_id)).fetchone()
    if row is None or (row[0] and c.execute(
            'SELECT 1 FROM messages WHERE chat_id=? AND id=?',
            (chat_id, row[0])).fetchone() is None):
        raise VersionError('切り替える先が、今の会話に見つかりません。'
                           'チャットを開き直してください。')
    current = c.execute('SELECT min(id) FROM messages WHERE chat_id=?'
                        ' AND id>?', (chat_id, row[0])).fetchone()[0]
    if current is not None:
        put_aside(c, chat_id, current)
    c.execute('UPDATE messages SET chat_id=? WHERE chat_id=?',
              (chat_id, _ASIDE + ident))
    c.execute('UPDATE chat_plans SET chat_id=? WHERE chat_id=?',
              (chat_id, _ASIDE + ident))
    if row[1] is not None:
        c.execute('INSERT OR REPLACE INTO summaries VALUES (?,?,?,?)',
                  (chat_id, row[1], row[2], int(time.time())))
    c.execute('DELETE FROM message_versions WHERE id=?', (ident,))
    return row[0]


def choices(c, chat_id, items):
    """直したことのある質問に、何番目か・前後の番号を付ける。"""
    aside = {}
    for ident, after, first in c.execute(
            'SELECT v.id,v.after_id,(SELECT min(id) FROM messages WHERE'
            " chat_id='" + _ASIDE + "'||v.id) FROM message_versions v"
            ' WHERE v.chat_id=?', (chat_id,)):
        if first is not None:
            aside.setdefault(after, []).append((first, ident))
    for item in items if aside else ():
        others = aside.get(before(c, chat_id, item['id']))
        if others:
            order = sorted(others + [(item['id'], None)])
            at = order.index((item['id'], None))
            item['versions'] = {
                'index': at + 1, 'count': len(order),
                'previous': order[at - 1][1] if at else None,
                'next': order[at + 1][1] if at + 1 < len(order) else None}


def records(c, chat_id, edited=None):
    """会話から外したやり取りで始めた操作。質問を直しても取り消されない。

    edited は、今直している質問の番号。そこから後ろも外す分に数える。
    番号や変更の付いた行だけを、新しい順に入る分だけ渡す（読取は省く）。
    """
    lines, size = [], 0
    for row in c.execute(
            'SELECT content FROM messages WHERE chat_id IN (SELECT'
            " '" + _ASIDE + "'||id FROM message_versions WHERE chat_id=?)"
            " AND role='assistant' OR chat_id=? AND id>=? AND"
            " role='assistant' ORDER BY id DESC",
            (chat_id, chat_id, LAST if edited is None else edited)):
        for line in reversed(row[0].rpartition(MARK)[2].splitlines()
                             if MARK in row[0] else []):
            if not line.startswith('- ') or '（' not in line:
                continue
            size += len(line)
            if size > MAX_RECORD_CHARS and lines:
                break
            lines.insert(0, line)
    return ('\n【本人が質問を直したため、会話から外したやり取り】そこで始めた'
            '操作は、取り消されていない。古い順。\n' + '\n'.join(lines)
            ) if lines else ''


def delete(c, chat_id):
    """チャットを消すとき、脇に置いた分も会話の名札へ戻して一緒に消させる。"""
    c.execute('UPDATE messages SET chat_id=? WHERE chat_id IN (SELECT'
              " '" + _ASIDE + "'||id FROM message_versions WHERE chat_id=?)",
              (chat_id, chat_id))
    c.execute('DELETE FROM chat_plans WHERE chat_id=? OR chat_id IN (SELECT'
              " '" + _ASIDE + "'||id FROM message_versions WHERE chat_id=?)",
              (editing(chat_id), chat_id))
    c.execute('DELETE FROM message_versions WHERE chat_id=?', (chat_id,))
