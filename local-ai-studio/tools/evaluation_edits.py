# -*- coding: utf-8 -*-
"""編集を作る力を比べる固定課題（§75、設計ID C）。

開発ジョブの code 役割と同じ指示文・同じ適用処理（studio/delegation.py）を使う。
適用した結果は、許可した構文だけでできていることを確かめてから、別プロセスで
確認式を実行する。モデルが書いたコードなので、読み書きや起動ができる構文を
含むものは実行せず、不正解とも正解ともせずに「未採点」として分ける。

課題を変えるときは VERSION を上げる。
"""
import ast
import json
import subprocess
import sys

VERSION = 1

_STORE = '''class Store:
    """名前つきの値を、登録した順に持つ。"""

    def __init__(self):
        self.items = {}
        self.changes = 0

    def add(self, name, value):
        if not name:
            raise ValueError("name")
        self.items[name] = value
        self.changes += 1
        return True

    def update(self, name, value):
        if not name:
            raise ValueError("name")
        if name not in self.items:
            return False
        self.items[name] = value
        self.changes += 1
        return True

    def remove(self, name):
        del self.items[name]
        self.changes += 1
        return True

    def names(self):
        return list(self.items)
'''

_LIMITS = '''def clean_name(text):
    text = text.strip()
    if not text:
        raise ValueError("empty")
    return text


def read_port(values, default=8080):
    value = values.get("port", default)
    value = int(value)
    if value < 0:
        raise ValueError("port")
    return value


def read_timeout(values, default=30):
    value = values.get("timeout", default)
    value = int(value)
    if value < 0:
        raise ValueError("timeout")
    return value


def read_all(values):
    return {"port": read_port(values), "timeout": read_timeout(values)}
'''

_BATCH = '''def run_batch(jobs, handler, limit=3):
    """jobs を順に処理し、結果の件数を返す。"""
    done = 0
    failed = 0
    for job in jobs:
        for attempt in range(limit):
            try:
                handler(job)
                done += 1
                break
            except ValueError:
                if attempt == limit:
                    failed += 1
    return {"done": done, "failed": failed}


def split(jobs, size):
    """jobs を size 件ずつに分ける。"""
    out = []
    for start in range(0, len(jobs) - size, size):
        out.append(jobs[start:start + size])
    return out


def clock(seconds):
    minutes, s = divmod(seconds, 60)
    hours, m = divmod(minutes, 60)
    return "%02d:%02d:%02d" % (hours, minutes, s)
'''

# 確認式で使う補助。課題のコードと同じ別プロセスの中で実行する。
_HELPERS = '''
def raises(kind, func, *args, **kw):
    try:
        func(*args, **kw)
    except kind:
        return True
    return False
def store(**kw):
    s = Store()
    for k, v in kw.items():
        s.add(k, v)
    return s
def fails_first(times):
    left = {}
    def handler(job):
        left[job] = left.get(job, times.get(job, 0)) - 1
        if left[job] >= 0:
            raise ValueError
    return handler
'''

# (id, 要求, ファイル名, 元のコード, 確認式の一覧)
EDITS = [
    ('e01', 'Store.remove は、名前が無いときに KeyError を出さず False を返す。'
     'そのとき changes は増やさない。', 'store.py', _STORE,
     ['store().remove("x") is False', '(lambda s:(s.remove("x"),s.changes))(store())[1]==0',
      '(lambda s:(s.remove("a"),s.names(),s.changes))(store(a=1))==(True,[],2)']),
    ('e02', 'Store.names に引数 limit（既定は None）を加える。None なら全件、'
     '数なら登録順に先頭から limit 件を返す。0 なら空のリストを返す。',
     'store.py', _STORE,
     ['store(a=1,b=2,c=3).names()==["a","b","c"]',
      'store(a=1,b=2,c=3).names(limit=2)==["a","b"]',
      'store(a=1).names(limit=0)==[]']),
    ('e03', 'Store.update は、値が今と同じなら changes を増やさずに True を返す。'
     'add の動作は変えない。', 'store.py', _STORE,
     ['(lambda s:(s.update("a",1),s.changes))(store(a=1))==(True,1)',
      '(lambda s:(s.update("a",2),s.changes))(store(a=1))==(True,2)',
      '(lambda s:(s.add("a",1),s.changes))(store(a=1))==(True,2)',
      'store().update("x",1) is False']),
    ('e04', 'Store に rename(old, new) を加える。old が無い、または new が既に'
     'あるときは False を返して何も変えない。成功したら値を new へ移し、'
     'changes を1増やして True を返す。', 'store.py', _STORE,
     ['(lambda s:(s.rename("a","b"),s.items,s.changes))(store(a=1))==(True,{"b":1},2)',
      '(lambda s:(s.rename("a","b"),s.items,s.changes))(store(a=1,b=2))==(False,{"a":1,"b":2},2)',
      'store().rename("x","y") is False']),
    ('e05', 'read_timeout は 1 以上 600 以下だけを受け付け、外れたら '
     'ValueError("timeout") を出す。read_port は変えない。', 'limits.py', _LIMITS,
     ['read_timeout({"timeout":1})==1 and read_timeout({"timeout":600})==600',
      'raises(ValueError,read_timeout,{"timeout":0})',
      'raises(ValueError,read_timeout,{"timeout":601})',
      'read_port({"port":0})==0 and read_port({"port":8080})==8080']),
    ('e06', 'read_port と read_timeout の両方で、値が None のときは既定値を使う。',
     'limits.py', _LIMITS,
     ['read_port({"port":None})==8080', 'read_timeout({"timeout":None})==30',
      'read_all({"port":"1","timeout":"2"})=={"port":1,"timeout":2}',
      'read_port({"port":0})==0 and read_timeout({"timeout":0})==0']),
    ('e07', 'clean_name に引数 max_length（既定は 20）を加える。前後の空白を'
     '除いた長さが max_length を超えたら ValueError("long") を出す。',
     'limits.py', _LIMITS,
     ['clean_name(" "+"a"*20+" ")=="a"*20', 'raises(ValueError,clean_name,"a"*21)',
      'raises(ValueError,clean_name,"abc",max_length=2)', 'raises(ValueError,clean_name," ")']),
    ('e08', 'run_batch で、limit 回とも失敗した仕事が failed に数えられていない。'
     '最後の失敗を1件として数えるように直す。', 'batch.py', _BATCH,
     ['run_batch(["a","b"],fails_first({"a":9}))=={"done":1,"failed":1}',
      'run_batch(["a"],fails_first({"a":2}))=={"done":1,"failed":0}',
      'run_batch(["a"],fails_first({"a":1}),limit=1)=={"done":0,"failed":1}']),
    ('e09', 'split が最後のかたまりを落とす。端数も含めて全件を返すように直す。',
     'batch.py', _BATCH,
     ['split([1,2,3,4,5],2)==[[1,2],[3,4],[5]]', 'split([1,2,3,4],2)==[[1,2],[3,4]]',
      'split([],2)==[]', 'split([1],2)==[[1]]']),
    ('e10', 'clock の分の表示が 60 以上になることがある。時・分・秒を正しく'
     '表示するように直す。', 'batch.py', _BATCH,
     ['clock(3700)=="01:01:40"', 'clock(59)=="00:00:59"', 'clock(7325)=="02:02:05"']),
]

# 実行してよい構文。属性は、値の操作に使うものだけを名前で許す。
_NODES = (
    ast.Module, ast.FunctionDef, ast.ClassDef, ast.arguments, ast.arg, ast.Return,
    ast.Assign, ast.AugAssign, ast.AnnAssign, ast.For, ast.While, ast.If, ast.Try,
    ast.ExceptHandler, ast.Raise, ast.Pass, ast.Break, ast.Continue, ast.Expr,
    ast.Delete, ast.Call, ast.keyword, ast.Name, ast.Attribute, ast.Subscript,
    ast.Slice, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.BinOp,
    ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.ListComp, ast.DictComp,
    ast.SetComp, ast.GeneratorExp, ast.comprehension, ast.JoinedStr,
    ast.FormattedValue, ast.Starred, ast.operator, ast.unaryop, ast.boolop,
    ast.cmpop, ast.expr_context)
_ATTRIBUTES = {
    'items', 'changes', 'add', 'update', 'remove', 'names', 'rename', 'keys',
    'values', 'get', 'pop', 'append', 'extend', 'strip', 'copy', 'insert',
    'index', 'setdefault', '__init__'}
_BUILTINS = {
    'len', 'range', 'int', 'str', 'float', 'bool', 'list', 'dict', 'tuple', 'set',
    'min', 'max', 'sum', 'enumerate', 'zip', 'sorted', 'reversed', 'any', 'all',
    'divmod', 'isinstance', 'ValueError', 'KeyError', 'TypeError', 'Exception',
    'None', 'True', 'False'}


def refused(source):
    """実行しない理由。実行してよければ None。構文の誤りは SyntaxError のまま。"""
    tree = ast.parse(source)
    known = set(_BUILTINS)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            known.add(node.name)
        elif isinstance(node, ast.arg):
            known.add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            known.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            known.add(node.name)
    for node in ast.walk(tree):
        if not isinstance(node, _NODES):
            return '許可していない構文: ' + type(node).__name__
        if isinstance(node, ast.Attribute) and node.attr not in _ATTRIBUTES:
            return '許可していない属性: ' + node.attr
        if isinstance(node, ast.Name) and (node.id not in known or
                                           node.id.startswith('__')):
            return '許可していない名前: ' + node.id
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and \
                node.decorator_list:
            return '許可していない構文: デコレータ'
    return None


def check(source, checks):
    """適用後のコードを確かめる。(正解か, 理由)。None は未採点。"""
    try:
        reason = refused(source)
    except SyntaxError as e:
        return False, '構文の誤り: ' + str(e)[:120]
    if reason:
        return None, reason
    program = (source + _HELPERS + '\nimport json,sys\n'
               'print(json.dumps([bool(eval(c)) for c in json.loads(%r)]))'
               % json.dumps(checks))
    try:
        done = subprocess.run([sys.executable, '-I', '-'], input=program,
                              capture_output=True, text=True, encoding='utf-8',
                              timeout=10)
    except subprocess.TimeoutExpired:
        return False, '10秒以内に終わらない'
    if done.returncode:
        return False, (done.stderr.strip().split('\n') or [''])[-1][:200]
    results = json.loads(done.stdout.strip().split('\n')[-1])
    if all(results):
        return True, None
    return False, '確認式 %s が不成立' % [
        i + 1 for i, ok in enumerate(results) if not ok]


def grade(text, source, checks, parse_object, apply_edits):
    """モデルの回答を、本番と同じ順で解析・適用してから確かめる。"""
    # 本番は出力を JSON に固定する。評価の経路では固定できないので、前後に
    # 付いた説明文は取り除き、JSON の中身だけを比べる。
    start, end = text.find('{'), text.rfind('}')
    try:
        edits = parse_object(text[start:end + 1]).get('edits')
        changed = apply_edits(source, edits)
    except (ValueError, TypeError) as e:
        return False, '適用できない: ' + str(e)[:200]
    if changed == source:
        return False, '変更が無い'
    return check(changed, checks)


def tasks(edit_prompt):
    return [{'id': task_id, 'group': 'edit', 'source': source, 'checks': checks,
             'prompt': edit_prompt(goal, '対象の関数だけを直す', goal, '', name,
                                   '', source)}
            for task_id, goal, name, source, checks in EDITS]
