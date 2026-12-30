# -*- coding: utf-8 -*-
"""モデルへ渡す本文に行番号を付け、写して返ってきた番号を外す（設計ID V-02・T-38）。

番号を付けずに渡すと、モデルは自分で行を数える。長い範囲では必ずと言って
よいほど間違え、章の番号を行番号として答えることもあった（§115）。

番号は、モデルに見せる直前にだけ付ける。保存・ハッシュ・差分は元の本文で扱う。
"""
import re

# 本文の行頭にまず現れない文字で区切る。「:」では、本文の「12: 」と区別できない。
MARK = '│'
GUIDE = ('各行の頭の「番号' + MARK + '」は行番号で、本文には含まれない。'
         '行番号を答えるときは、数えずにこの番号を写す')
_NUMBER = re.compile(r'[ \t]*(\d{1,7})' + MARK)


def number_lines(text, start=1):
    """各行の頭に「番号│」を付ける。改行はそのまま残す。"""
    if not text or type(start) is not int:
        return text
    return ''.join('%d%s%s' % (start + i, MARK, line)
                   for i, line in enumerate(_lines(text)))


def _lines(text):
    # splitlines() は \x0c や U+2028 でも分ける。読取側（splitlines）と
    # 数え方をそろえるため、同じ規則を使う。
    return text.splitlines(keepends=True)


def _numbered(text):
    """行番号が付いた行の位置。続き番号でなければ、写した番号とは見なさない。"""
    found = {}
    first = None
    for i, line in enumerate(_lines(text)):
        match = _NUMBER.match(line)
        if not match:
            continue
        offset = int(match.group(1)) - i
        if first is None:
            first = offset
        elif offset != first:
            return {}
        found[i] = match.end()
    return found


def _without(text, found):
    return ''.join(line[found.get(i, 0):]
                   for i, line in enumerate(_lines(text)))


def plain_lines(text):
    """番号の付いた行だけ番号を外す。自分で付けた本文から索引を作るときに使う。"""
    return _without(text, {i: m.end() for i, line in enumerate(_lines(text))
                           if (m := _NUMBER.match(line))})


def strip_edit(old, new):
    """編集の old に番号が写っていれば、old と new の両方から外す。

    new は行が増減するので、続き番号かどうかは問わない。old に番号が無い
    編集には触らない（本文に同じ形の文字がある場合を壊さない）。
    """
    if not isinstance(old, str) or not isinstance(new, str):
        return old, new
    found = _numbered(old)
    if not found:
        return old, new
    return _without(old, found), plain_lines(new)


def strip_content(text):
    """ファイル全体の中身。2行以上あり、全部の行に続き番号があるときだけ外す。"""
    if not isinstance(text, str):
        return text
    found = _numbered(text)
    if len(found) < 2 or len(found) != len(_lines(text)):
        return text
    return _without(text, found)


def clean_arguments(name, args):
    """チャットの編集ツールの引数から、写した行番号を外す。元の辞書は変えない。"""
    if name == 'submit_candidate_patch' and isinstance(
            args.get('patches'), dict):
        patches = {}
        for path, item in args['patches'].items():
            if isinstance(item, dict):
                item = dict(item)
                if isinstance(item.get('edits'), list):
                    item['edits'] = [_clean_edit(e) for e in item['edits']]
                if 'content' in item:
                    item['content'] = strip_content(item['content'])
            patches[path] = item
        return {**args, 'patches': patches}
    if name == 'ssh_operation' and isinstance(args.get('files'), list):
        return {**args, 'files': [
            {**f, 'content': strip_content(f['content'])}
            if isinstance(f, dict) and 'content' in f else f
            for f in args['files']]}
    return args


def _clean_edit(edit):
    if not isinstance(edit, dict) or 'old' not in edit or 'new' not in edit:
        return edit
    old, new = strip_edit(edit['old'], edit['new'])
    return {**edit, 'old': old, 'new': new}
