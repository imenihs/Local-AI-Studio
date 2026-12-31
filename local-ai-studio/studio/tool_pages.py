# -*- coding: utf-8 -*-
"""チャットのツール結果を、モデルへ渡せる長さのページに切り直す（設計ID V-02・C-02）。

ツールは1回に最大24000字を返すが、チャットは8000字までしかモデルへ渡さない。
後ろを文字数で切ると、本文の残りと一緒に「続きの位置」まで消える。モデルは
全部読んだと思い、読んでいない部分を「書かれていない」と答えていた（§115）。

ここでは、渡せる分だけを残し、続きの位置をその場所に直す。読める範囲や
権限は変えない。MCP・REST の返事も変えない。
"""
import hashlib
import json

from .line_numbers import number_lines

RESULT_CHARS = 8000   # モデルへ渡すツール結果1件の長さ（JSON にした後）
ROOM = 300            # 続きの位置などを書き足す分
LONG_LINE = '…（この行は長いので途中まで。全%d文字）'


def text_version(text):
    """読んだファイルの版。続きを読む間に変わったかを、これで見分ける（V-02）。"""
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _left(result, key):
    """key の中身に使える長さ。"""
    return max(200, RESULT_CHARS - ROOM
               - _size({k: v for k, v in result.items() if k != key}))


def _fit_text(text, limit):
    """先頭から、JSON にして limit に収まる分。"""
    if _size(text) - 2 <= limit:
        return text
    low, high = 0, min(len(text), limit)
    while low < high:
        middle = (low + high + 1) // 2
        if _size(text[:middle]) - 2 <= limit:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def _fit_lines(text, limit):
    """先頭から、行の途中で切らずに収まる分。1行も入らなければ空。"""
    if _size(text) - 2 <= limit:
        return text
    part = _fit_text(text, limit)
    return part[:part.rfind('\n') + 1]


def _source(result):
    """行の範囲で読む道具。続きは next_start。"""
    text, start = result.get('text'), result.get('start')
    if not isinstance(text, str) or type(start) is not int:
        return result
    numbered = number_lines(text, start)
    limit = _left(result, 'text')
    shown = _fit_lines(numbered, limit)
    if shown == numbered:
        return {**result, 'text': numbered}
    if not shown:
        # 1行だけで長すぎる。同じ行を読み直しても進めないので、次の行へ送る。
        line = numbered.splitlines(keepends=True)[0]
        shown = _fit_text(line, limit - 40) + LONG_LINE % len(line) + '\n'
    end = start + len(shown.splitlines()) - 1
    total = result.get('total_lines')
    more = end + 1 if type(total) is not int or end < total else None
    return {**result, 'text': shown, 'end': end,
            'truncated': more is not None, 'next_start': more}


def _characters(result):
    """文字の位置で読む差分。続きは next_offset。"""
    text, offset = result.get('text'), result.get('offset')
    if not isinstance(text, str) or type(offset) is not int:
        return result
    shown = _fit_text(text, _left(result, 'text'))
    if shown == text:
        return result
    return {**result, 'text': shown, 'next_offset': offset + len(shown)}


def _list(result, key, cursor=None):
    """一覧。cursor は、最後に渡した項目から続きの位置を作る関数。"""
    items = result.get(key)
    if not isinstance(items, list):
        return result
    limit, used, shown = _left(result, key), 2, []
    for item in items:
        used += _size(item) + 2
        if used > limit and shown:
            break
        shown.append(item)
    if len(shown) == len(items):
        return result
    result = {**result, key: shown, 'truncated': True}
    if cursor is None:
        result['how_to_continue'] = \
            '%d件のうち%d件だけ。directory か contains で絞る' % (
                len(items), len(shown))
    else:
        result['next_cursor'] = cursor(shown[-1])
    return result


def around(lines, start, end, want=120):
    """頼まれた行の前後を、1回で渡せる分まで足した範囲（§120）。

    狭く読むと、条件を決めている行を見落とす。lines はファイルの全部の行。
    """
    limit = RESULT_CHARS - ROOM * 2
    end = min(end, len(lines))

    def size(number):
        return _size('%d│%s' % (number, lines[number - 1])) - 2

    used = sum(size(n) for n in range(start, end + 1))
    grown = True
    while grown and end - start + 1 < want:
        grown = False
        if start > 1 and used + size(start - 1) <= limit:
            start -= 1
            used += size(start)
            grown = True
        if end < len(lines) and end - start + 1 < want \
                and used + size(end + 1) <= limit:
            end += 1
            used += size(end)
            grown = True
    return start, end


def fit_matches(result):
    """検索の結果。関係の深い順なので、続きは「何件目から」で示す。"""
    offset = result.get('offset')
    if type(offset) is not int:
        # 対象PCに固定で置いたスクリプトが前の版だと、続きは「名前:位置」。
        return _list(result, 'matches', lambda m: '%s:%d' % (
            m['path'], m['byte_offset']))
    cut = _list(result, 'matches', lambda m: None)
    if cut is result:
        return result
    return {**cut, 'next_cursor': str(offset + len(cut['matches']))}


def _command(result):
    """調査コマンドの出力。続きを読む道具は無いので、絞り込みを促す。"""
    text = result.get('stdout')
    if not isinstance(text, str) or _size(result) <= RESULT_CHARS:
        return result
    note = '出力が長いため先頭だけを返した。命令側で絞り込む'
    if note not in str(result.get('note', '')):
        result = {'note': '。'.join(filter(None, [
            result.get('note'), note])), **{
                k: v for k, v in result.items() if k != 'note'}}
    error = result.get('stderr')
    if isinstance(error, str):
        result = {**result, 'stderr': _fit_text(error, RESULT_CHARS // 8)}
        if result['stderr'] != error:
            result['stderr_truncated'] = True
    shown = _fit_lines(text, _left(result, 'stdout')) \
        or _fit_text(text, _left(result, 'stdout'))
    return {**result, 'stdout': shown,
            'stdout_truncated': result.get('stdout_truncated', False)
            or shown != text}


def _remote_page(data):
    """SSH のページ読み。続きはバイトの位置で、行の頭から始まるようにする。"""
    text, offset = data.get('content'), data.get('offset_bytes')
    if not isinstance(text, str) or type(offset) is not int:
        return data
    first = data.get('start_line')
    if first is None and offset == 0:
        first = 1
    more = data.get('next_offset') is not None
    kept = text
    if more and not text.endswith('\n') and '\n' in text:
        kept = text[:text.rfind('\n') + 1]
    limit = _left(data, 'content')
    numbered = number_lines(kept, first)
    shown = _fit_lines(numbered, limit)
    if shown != numbered:
        count = len(shown.splitlines())
        kept = ''.join(kept.splitlines(keepends=True)[:count]) if count \
            else _fit_text(kept, limit - 20)
        shown = number_lines(kept, first)
    data = {**data, 'content': shown}
    if kept == text:
        return data
    end = offset + len(kept.encode('utf-8'))
    data.pop('range_sha256', None)   # 渡した範囲のハッシュではなくなる
    return {**data, 'end_offset': end, 'next_offset': end, 'eof': False,
            'how_to_continue': 'offset_bytes=%d で続きを取得' % end}


def _remote_files(data):
    """SSH でまとめて読む。長いファイルは、ページ読みの続きの位置を示す。"""
    files = data.get('files')
    if not isinstance(files, list):
        return data
    left = _left(data, 'files')
    shown = []
    for index, item in enumerate(files):
        share = left // (len(files) - index)
        text = item.get('content') if isinstance(item, dict) else None
        if isinstance(text, str):
            numbered = number_lines(text, 1)
            room = max(100, share - ROOM // 2 - _size(
                {k: v for k, v in item.items() if k != 'content'}))
            part = _fit_lines(numbered, room)
            item = {**item, 'content': part}
            if part != numbered:
                kept = ''.join(text.splitlines(keepends=True)[
                    :len(part.splitlines())])
                item.update(truncated=True, how_to_continue=(
                    '続きは read_file_page の offset_bytes=%d'
                    % len(kept.encode('utf-8'))))
        shown.append(item)
        left -= _size(item) + 2
    return {**data, 'files': shown}


def _remote(result, operation):
    data = result.get('data')
    if not isinstance(data, dict):
        return result
    # data の外側（記録や対象の名前）の分も、先に引いておく。
    outside = _size({k: v for k, v in result.items() if k != 'data'})
    pad = {'_outside': 'x' * outside}
    if operation == 'read_file_page':
        data = _remote_page({**pad, **data})
    elif operation == 'read_files':
        data = _remote_files({**pad, **data})
    elif operation == 'search_text':
        data = fit_matches({**pad, **data})
    elif operation == 'list_files':
        data = _list({**pad, **data}, 'files')
    return {**result, 'data': {
        k: v for k, v in data.items() if k != '_outside'}}


def fit(name, args, result):
    """成功した結果だけを切り直す。失敗と承認待ちには触らない。"""
    if not isinstance(result, dict) or result.get('error'):
        return result
    if name in ('read_workspace_source', 'read_candidate_source'):
        return _source(result)
    if name in ('get_development_diff', 'git_diff'):
        return _characters(result)
    if name == 'list_workspace_files':
        return _list(result, 'files', lambda item: item)
    if name == 'search_workspace_text':
        return fit_matches(result)
    if name == 'run_isolated_command':
        return _command(result)
    if name == 'ssh_operation':
        return _remote(result, args.get('operation'))
    return result
