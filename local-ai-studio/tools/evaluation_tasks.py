# -*- coding: utf-8 -*-
"""役割ごとのモデル評価に使う固定課題（§75、設計ID C・T）。

答えが1つに決まる課題だけを置く。`answer` は手で決めず、`check`（正解を計算
する式）と tests/test_evaluation_tasks.py で照合する。課題を変えると過去の
記録と比べられなくなるため、変えるときは VERSION を上げる。

- code: コードを追って結果を答える（code 役割）
- review: 誤りのある行を答える。誤りが無い課題も含む（review 役割）
- reason: 制約・順序・境界値を考える（design・test_design・planning・general）
"""
VERSION = 1

# --- code ---------------------------------------------------------------------
_CODE = [
    ('c01', '''def f(xs):
    out = []
    for i, x in enumerate(xs):
        if x % 2 == 0:
            out.append(x + i)
        elif i > 2:
            out.append(x * 2)
    return sum(out)
result = f([3, 4, 6, 7, 9, 10])'''),
    ('c02', '''def g(n):
    if n < 2:
        return n
    return g(n - 1) + 2 * g(n - 2)
result = g(8)'''),
    ('c03', '''def add(item, bag=[]):
    bag.append(item)
    return bag
add(1)
add(2, [])
result = len(add(3)) * 10 + sum(add(4))'''),
    ('c04', '''text = "a1b22c333"
acc, cur = 0, ""
for ch in text:
    if ch.isdigit():
        cur += ch
    else:
        if cur:
            acc = acc * 2 + int(cur)
        cur = ""
result = acc'''),
    ('c05', '''def run(steps):
    log = []
    for s in steps:
        try:
            if s == 0:
                raise ValueError
            log.append(10 // s)
        except ValueError:
            log.append(-1)
            continue
        finally:
            log.append(1)
        if s > 4:
            break
    return sum(log)
result = run([2, 0, 5, 1])'''),
    ('c06', '''fs = [lambda x: x + i for i in range(4)]
result = sum(f(10) for f in fs)'''),
    ('c07', '''class A:
    n = 0
    def hit(self):
        self.n += 1
        return self
class B(A):
    def hit(self):
        super().hit()
        A.n += 5
        return self
b = B()
b.hit().hit()
result = b.n * 100 + B().n'''),
    ('c08', '''grid = [[0] * 3] * 3
for i in range(3):
    grid[i][i] = i + 1
result = sum(sum(row) for row in grid)'''),
    ('c09', '''def lo(a, t):
    l, r = 0, len(a)
    n = 0
    while l < r:
        n += 1
        m = (l + r) // 2
        if a[m] < t:
            l = m + 1
        else:
            r = m
    return l * 10 + n
result = lo([1, 3, 3, 3, 5, 8, 13, 21], 3)'''),
    ('c10', '''cache, order = {}, []
def put(k, v, cap=2):
    if k in cache:
        order.remove(k)
    elif len(cache) >= cap:
        cache.pop(order.pop(0))
    cache[k] = v
    order.append(k)
for k, v in [("a", 1), ("b", 2), ("a", 3), ("c", 4), ("b", 5)]:
    put(k, v)
result = sum(cache.values())'''),
]
_CODE_ANSWERS = {'c01': 60, 'c02': 85, 'c03': 28, 'c04': 24, 'c05': 9,
                 'c06': 52, 'c07': 210, 'c08': 18, 'c09': 14, 'c10': 9}

# --- review -------------------------------------------------------------------
# (id, 説明, コード, 誤りの行, 直した行, 確かめる式)。誤りが無ければ行は 0。
REVIEWS = [
    ('r01', '末尾からn件を返す。nは1以上で、件数より大きければ全件を返す。',
     '''def tail(xs, n):
    """末尾からn件。"""
    start = len(xs) - n
    return xs[start:]''', 3, '    start = max(0, len(xs) - n)',
     'tail([1,2,3],5)==[1,2,3]'),
    ('r02', '合計をページ数に直す。1ページは size 件。0件なら0ページ。',
     '''def pages(total, size):
    if size <= 0:
        raise ValueError("size")
    full = total // size
    return full + 1''', 5,
     '    return full + (1 if total % size else 0)', 'pages(10,5)==2'),
    ('r03', '区間 [a, b) と [c, d) が重なるかを返す。',
     '''def overlaps(a, b, c, d):
    if a >= b or c >= d:
        return False
    return a < d and c < b''', 0, None,
     'overlaps(0,2,2,3)is False and overlaps(0,3,2,4) and not overlaps(1,1,0,3)'),
    ('r04', '最大3回まで再試行し、最後の失敗は呼び出し元へ伝える。',
     '''def retry(func):
    for attempt in range(3):
        try:
            return func()
        except OSError:
            if attempt == 3:
                raise
    return None''', 6, '            if attempt == 2:', 'raises(retry)'),
    ('r05', '辞書の入れ子を再帰で合成する。b を優先し、元の a は変えない。',
     '''def merge(a, b):
    out = a
    for key, value in b.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out''', 2, '    out = dict(a)', 'keeps(merge)'),
    ('r06', '中央値を返す。要素数が偶数なら中央2つの平均。xs は空でない。',
     '''def median(xs):
    ys = sorted(xs)
    n = len(ys)
    mid = n // 2
    if n % 2:
        return ys[mid]
    return (ys[mid] + ys[mid + 1]) / 2''', 7,
     '    return (ys[mid - 1] + ys[mid]) / 2', 'median([1,2,3,4])==2.5'),
    ('r07', '重複を除き、最初に出た順を保つ。',
     '''def unique(xs):
    seen = set()
    out = []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out''', 0, None, 'unique([3,1,3,2,1])==[3,1,2]'),
    ('r08', 'root の下にあるパスだけを許可する。',
     '''import os
def allowed(root, path):
    root = os.path.abspath(root)
    full = os.path.abspath(os.path.join(root, path))
    if full == root:
        return True
    return full.startswith(root)''', 7,
     '    return full.startswith(root + os.sep)',
     'not allowed("/data/app","../app-old/x") and allowed("/data/app","x")'),
    ('r09', '負の数を取り除いた新しいリストを返す。元の xs は変えてよい。',
     '''def drop_negative(xs):
    for x in xs:
        if x < 0:
            xs.remove(x)
    return list(xs)''', 2, '    for x in list(xs):',
     'drop_negative([-1,-2,3])==[3]'),
    ('r10', '秒を「時:分:秒」（各2桁）に直す。',
     '''def clock(seconds):
    minutes, s = divmod(seconds, 60)
    hours, m = divmod(minutes, 60)
    return "%02d:%02d:%02d" % (hours, minutes, s)''', 4,
     '    return "%02d:%02d:%02d" % (hours, m, s)', 'clock(3700)=="01:01:40"'),
]

# --- reason -------------------------------------------------------------------
# (id, 問題, 答え, 正解を計算する式)
_REASON = [
    ('s01', '作業 A(3日)、B(2日)、C(4日)、D(1日)、E(2日) がある。B は A の後、'
     'D は B と C の後、E は C の後に始める。人数の制限は無く、並行できる。'
     '全部が終わるまで最短で何日か。', 6,
     'max(max(3+2,4)+1, 4+2)'),
    ('s02', 'ID の長さは 3〜20 文字とする。境界値分析で、下限と上限のそれぞれに'
     'ついて「境界の1つ外・境界・境界の1つ内」の長さを試す。試す長さの合計'
     '（文字数を全部足した値）はいくつか。', 69, 'sum([2,3,4,19,20,21])'),
    ('s03', '1件の処理は平均 0.4 秒。毎秒 12 件が届く。1つのワーカーは同時に1件'
     'だけ処理し、使用率を 80% 以下に保つ。ワーカーは最低何個必要か。', 6,
     'next(n for n in range(1,99) if 12*4 <= 8*n)'),
    ('s04', '状態は 下書き→申請中→承認済み→公開 の順に進む。申請中からは下書きへ、'
     '公開からは承認済みへ戻せる。ほかの遷移は無い。自分自身への遷移を除く'
     '状態の組（移動元、移動先）のうち、1回で移れない組はいくつか。', 7,
     '4*3-(3+2)'),
    ('s05', '3つの真偽の設定 X、Y、Z がある。Y を有効にするには X が必要で、'
     'Z を有効にするには X と Y のどちらか片方だけが有効でなければならない。'
     '許される設定の組はいくつか。', 4,
     'sum(1 for x in (0,1) for y in (0,1) for z in (0,1) if (not y or x) and (not z or x!=y))'),
    ('s06', 'バックアップを毎日1つ作る。直近7日分と、それより古いものは日曜日に'
     '作った分だけを残す。日曜日に始めて毎日続け、30日目の作成と整理が終わった'
     '時点で残っているのは何個か。1日目は日曜日とする。', 11,
     'sum(1 for d in range(1,31) if d>23 or d%7==1)'),
    ('s07', '要求は A、B、C、D の順に届く。処理は1件ずつで、A は 5 秒、B は 1 秒、'
     'C は 3 秒、D は 1 秒かかる。全部が時刻 0 に届いたとして、短い順に処理する'
     '場合と届いた順に処理する場合の、待ち時間（処理を始めるまで）の合計の差は'
     '何秒か。', 12,
     '(0+5+6+9)-(0+1+2+5)'),
    ('s08', '画面の入力は、会員か非会員か、支払いはカード・振込・現金、配送は'
     '通常・速達。ただし現金は速達を選べず、非会員は振込を選べない。'
     '有効な組み合わせはいくつか。', 8,
     'sum(1 for m in (1,0) for p in "cbg" for d in "ne" if not (p=="g" and d=="e") and not (not m and p=="b"))'),
    ('s09', 'モジュール a は b と c を、b は d を、c は d と e を、e は f を使う。'
     'd を変更したとき、d 自身を含めて再テストが必要なモジュールはいくつか。'
     '（使っている側は、間接的でも再テストする）', 4,
     'len({"d","b","c","a"})'),
    ('s10', '上限 100 のトークンバケツに毎秒 10 ずつ補充される。最初は満杯。'
     '時刻 0 に 80、時刻 3 に 60、時刻 5 に 40 を要求する。残量が足りない要求は'
     '断られ、残量は減らない。時刻 5 の要求を処理した後の残量はいくつか。', 30,
     'bucket()'),
]

_END = ('\n\n考えた後、最後の行に「答え: 数」の形で、整数を1つだけ書いてください。')


def tasks():
    """[{id, group, prompt, answer}]。"""
    out = []
    for task_id, code in _CODE:
        out.append({'id': task_id, 'group': 'code',
                    'answer': _CODE_ANSWERS[task_id],
                    'prompt': '次の Python を実行した後の result の値を答えて'
                              'ください。\n\n```python\n%s\n```%s'
                              % (code, _END)})
    for task_id, spec, code, line, _fixed, _check in REVIEWS:
        numbered = '\n'.join('%d: %s' % (i, text) for i, text in
                             enumerate(code.split('\n'), 1))
        out.append({'id': task_id, 'group': 'review', 'answer': line,
                    'prompt': '仕様: %s\n\n次のコードが仕様どおりか確認して'
                              'ください。誤りがあれば、直すべき1行の行番号を、'
                              '誤りが無ければ 0 を答えてください。\n\n%s%s'
                              % (spec, numbered, _END)})
    for task_id, question, answer, _check in _REASON:
        out.append({'id': task_id, 'group': 'reason', 'answer': answer,
                    'prompt': question + _END})
    return out


CODE_SOURCES = dict(_CODE)
REASON_CHECKS = {row[0]: row[3] for row in _REASON}
