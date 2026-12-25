# -*- coding: utf-8 -*-
"""変更を作るAIに、対象の指示書を先に見せる（自律作業設計 §4.2・§100、K-01）。

決定的パッチとコミットはモデルを通らないので、指示書を注入する場所が無い。
書いたAIが一度も見ないまま、対象の決まりに合わない変更が候補になる。

決まりに合うかを判断するのはAI。ここは、見せたことだけを確かめる。
見せていないときに「合っている」とも「違反した」とも言わない。
"""
import json
from pathlib import Path

from .project_instructions import collect_instructions, instruction_scope
from .textutil import estimate

# 1回のソース読取と同じ長さまで。超えた分は、続きの読み方を伝える。
MAX_CHARS = 24_000
NOTE = ('まだ実行していない。これから変更する対象の指示書を、先に渡す。'
        '変更がこの決まりに合うかを確かめ、合わない所を直してから、'
        '同じツールをもう一度呼ぶ。合っていれば、同じ内容のままでよい。')


def _workspace(config, base, root):
    """パスの起点になる登録名。続きを読むときの workspace に使う。"""
    registered = (config.get('development') or {}).get('workspaces')
    for name, value in (registered if isinstance(registered, dict)
                        else {}).items():
        if (Path(base) / value).resolve() == Path(root).resolve():
            return name
    return None


def _public(found, workspace):
    """対象の規約として返す要点。本文は入れない。"""
    return {'state': found['state'], 'workspace': workspace,
            'files': [{k: f[k] for k in ('path', 'sha256', 'scope',
                                         'truncated', 'error') if k in f}
                      for f in found['files']],
            'unresolved': [{k: u[k] for k in ('id', 'detail', 'blocking',
                                              'decidable')}
                           for u in found['unresolved']]}


def _paths(names):
    """探し始める場所に使うパス。書式の誤りは、この後の検証が断る。"""
    return [n for n in names if isinstance(n, str) and n
            and '..' not in n.replace('\\', '/').split('/')]


def _scope(config, base, root, paths, inside_only):
    return (root, _paths(paths)) if inside_only \
        else instruction_scope(config, base, root, _paths(paths))


def with_rules(result, jobs, args, inside_only):
    """外のAIへの投入の返事に、この変更に効く指示書の一覧を付ける。

    前に何を読んだかは確かめられないので、止めずに一覧だけを渡す。投入は
    済んでいるので、一覧を作れなくても失敗にしない。
    """
    try:
        scope = _scope(
            jobs.config, jobs.base,
            jobs.workspace_root(args.get('workspace', 'self')),
            [*(args.get('files') or []), *(args.get('deleted_files') or [])],
            inside_only)
        found = _public(collect_instructions(*scope),
                        _workspace(jobs.config, jobs.base, scope[0]))
    except (OSError, ValueError, TypeError):
        found = {'state': 'unknown'}
    return {**result, 'project_instructions': found}


def room(ceiling, plan, messages, calls):
    """今の会話に、あと何トークンの指示書を渡せるか。

    plan は直前の推論の予算。入力・回答・余白と、今回の呼び出しの分を引く。
    古いツールの結果は、足りなくなれば省かれる（make_room）ので空きに数える。
    多くても文脈の半分まで。残りに、変更とソースを置く。
    """
    if not plan:
        return ceiling // 2
    used = (plan['input_estimate'] + plan['margin']
            + plan['options']['num_predict']
            + estimate(json.dumps(calls, ensure_ascii=False, default=str)))
    old = sum(estimate(m.get('content') or '') for m in messages
              if m.get('role') == 'tool')
    return max(1, min(ceiling // 2, ceiling - used + old))


def _answer(found, workspace):
    note = NOTE
    cut = [f for f in found['files'] if f.get('truncated')]
    if cut:
        note += ('長いため途中までしか渡していない: ' + '、'.join(
            '%s（%d行目まで）' % (f['path'], f['lines_injected'])
            for f in cut)
            + '。関係しそうな続きを、read_workspace_source で読むこと'
            '（workspace は %s）。' % workspace)
    if any(u['blocking'] and u['decidable'] for u in found['unresolved']):
        note += ('unresolved の点は、どちらに従うかを決めて、'
                 'instruction_decisions に番号と理由を書く。')
    # 説明を先に置く。長い結果の後ろは、切られることがある。
    return {'status': 'instructions_required', 'note': note,
            **_public(found, workspace), 'instructions': found['text']}


def before_change(config, base, root, paths, shown, max_tokens=None,
                  inside_only=False):
    """まだ見せていない指示書があれば、変更の代わりに返すもの。無ければ None。

    shown は、この応答で見せた指示書（パスと内容のハッシュ）。中身が変われば
    もう一度見せる。max_tokens は、返すもの全体の長さの上限。
    inside_only は、対象の外側（親の登録）を見せない指定。
    """
    scope = _scope(config, base, root, paths, inside_only)
    found = collect_instructions(*scope, max_total_chars=MAX_CHARS)
    keys = {(f['path'], f['sha256']) for f in found['files']
            if 'sha256' in f}
    if keys <= shown:
        return None
    shown |= keys
    workspace = _workspace(config, base, scope[0])
    answer = _answer(found, workspace)
    while max_tokens:
        size = estimate(json.dumps(answer, ensure_ascii=False))
        chars = sum(f.get('chars_injected', 0) for f in found['files'])
        if size <= max_tokens or not chars:
            break
        # 説明や一覧の分は縮まないので、本文だけを減らして数え直す。
        text = estimate(found['text'])
        keep = max(0, text - (size - max_tokens)) / text
        found = collect_instructions(
            *scope, max_total_chars=int(chars * min(keep, 0.95)))
        answer = _answer(found, workspace)
    return answer
