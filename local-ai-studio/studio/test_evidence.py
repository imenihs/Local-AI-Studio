# -*- coding: utf-8 -*-
"""テストの結果を、終了コードだけで合格にしないための部品（実行能力設計 §101、Y-02）。

- AIが選んだテストの名前を、候補の中にある unittest のテストだけに限る。
  命令の文字列は受け取らない。
- unittest_report.py が書いた1件ずつの結果を数え、合否を決める。
- どのテストを、どの中身の候補で、いつ動かしたかを、候補の記録に残す。
"""
import difflib
import json
import logging
import platform
import re
import time
from pathlib import Path

LOG = logging.getLogger('uvicorn.error')
EVENT = 'candidate_tests_finished'
REPORTER = Path(__file__).with_name('unittest_report.py')
MAX_NAMES = 50      # 1回に選べる名前。超えるなら関係回帰か full を使う
SHOWN = 20          # 結果に名前を並べる数。件数は全部数える
_NAME = re.compile(r'tests(\.\w+)+')
_RANK = {None: 0, 'passed': 1, 'skipped': 2, 'error': 3, 'failed': 4}


def _module(candidate, parts):
    """名前の先頭から、候補にあるテストのファイルを探す。"""
    path = Path(candidate) / 'tests'
    for index, part in enumerate(parts[1:], 1):
        if part.startswith('test') and (path / (part + '.py')).is_file():
            return '.'.join(parts[:index + 1])
        path = path / part
    return None


def chosen_names(candidate, tests):
    """AIが選んだ名前を確かめ、重なりを除いて返す。無い名前は断る。"""
    if not isinstance(tests, list) or not tests \
            or any(not isinstance(t, str) for t in tests):
        raise ValueError('tests は、テストの名前の配列で指定してください'
                         '（例: ["tests.test_x", "tests.test_x.T.test_y"]）')
    if len(tests) > MAX_NAMES:
        raise ValueError('tests は%d個までです。広く確かめるときは、クラスか'
                         'ファイルの名前で指定してください' % MAX_NAMES)
    names, unknown = [], []
    for raw in tests:
        # ファイルのパスで書かれることが多いので、名前に直す。
        name = re.sub(r'\.py$', '', raw.strip()).replace(
            '\\', '/').replace('/', '.').replace('.py.', '.')
        if name.startswith('test_'):
            name = 'tests.' + name
        if not _NAME.fullmatch(name) \
                or not _module(candidate, name.split('.')):
            unknown.append(raw[:200])
        elif name not in names:
            names.append(name)
    if unknown:
        folder = Path(candidate) / 'tests'
        have = ['tests.' + '.'.join(p.relative_to(folder).with_suffix(
            '').parts) for p in folder.rglob('test*.py')]
        near = sorted({n for u in unknown for n in difflib.get_close_matches(
            u.replace('/', '.'), have, 3, 0.5)})
        raise ValueError(
            '候補に無いテスト: ' + ', '.join(unknown[:5])
            + ('。似た名前: ' + ', '.join(near[:5]) if near else '')
            + '。何も動かしていない')
    return names


def modules_of(candidate, names):
    """選んだ名前が入っている、テストのファイルの数。時間の上限に使う。"""
    return len({_module(candidate, name.split('.')) for name in names})


def read_report(path):
    """1件ずつの結果を数える。ファイルが無い・空なら None。"""
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except OSError:
        return None
    ran, loose, names, current, ended = [], [], [], None, False
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue        # 止められたときの、書きかけの行
        if 'ended' in row:
            ended = True
        elif 'name' in row:
            names.append(row)
        elif row.get('outcome') == 'started':
            current = {'test': row['test'], 'outcome': None}
            ran.append(current)
        elif current and current['test'] == row.get('test'):
            # subTest は1件の中で何度も失敗する。いちばん悪い結果を残す。
            if _RANK[row['outcome']] > _RANK[current['outcome']]:
                current.update(row)
        else:
            loose.append(row)       # setUpClass など、テストの外の失敗
    if not (ran or loose or names or ended):
        return None
    done = [r for r in ran if r['outcome']] + loose
    counts = {key: sum(r['outcome'] == key for r in done)
              for key in ('passed', 'failed', 'error', 'skipped')}
    problems = [r for r in done if r['outcome'] in ('failed', 'error')]
    skips = [r for r in done if r['outcome'] == 'skipped']
    found = {'run': len(ran), **counts, 'ended': ended,
             'problems': problems[:SHOWN], 'skips': skips[:SHOWN]}
    if names:
        found['not_found'] = [
            {'name': n['name'], 'reason': n.get('reason') or 'テストが0件'}
            for n in names if not n['count']]
    unfinished = [r['test'] for r in ran if not r['outcome']]
    if unfinished:
        found['unfinished'] = unfinished[-1]
    return found


def settle(state, found, chosen):
    """終わり方と1件ずつの結果から、合否を決める。戻り値は (状態, 理由)。

    - 失敗が1件でもあれば fail。
    - 1件も合格していなければ、合格にしない。
    - AIが選んだときは、選んだものが全部動いて合格したときだけ pass。
    """
    if found is None or state not in ('pass', 'fail'):
        return state, None
    missing = found.get('not_found') or []
    if found['failed'] or found['error']:
        return 'fail', None
    if not found['ended']:
        return 'error', 'テストの途中で終わった: %s' % (
            found.get('unfinished') or '最初の1件より前')
    if state == 'fail':
        return 'fail', None
    if not found['passed']:
        if found['skipped']:
            return 'skipped', '全部スキップされた。何も確かめていない（合格ではない）'
        if chosen:
            return 'not_run', '選んだ名前に、動かせるテストが無い（合格ではない）'
        return state, None
    if chosen and (missing or found['skipped']):
        parts = ['見つからない名前 %d' % len(missing)] if missing else []
        if found['skipped']:
            parts.append('スキップ %d件' % found['skipped'])
        return 'partial', '動いた分は合格。確かめていないもの: ' \
            + '、'.join(parts)
    return state, None


def environment():
    """どこで動かしたか。同じ候補でも、環境が違えば結果は変わる。"""
    return {'python': platform.python_version(),
            'os': platform.system() + ' ' + platform.release()}


def record(jobs, job_id, run_id, result, diff_hash, tests, profile, started):
    """候補の記録に、動かしたテストと結果を残す。残せたかを返す。"""
    store = getattr(jobs, 'events_store', None)
    if store is None or not job_id:
        return False
    cases = result.get('cases') or {}
    try:
        store.add(job_id, EVENT, test_run_id=run_id,
                  status=result.get('status'), test_scope=result.get(
                      'test_scope'), tests=tests, test_profile=profile,
                  test_count=result.get('test_count'),
                  counts={key: cases[key] for key in (
                      'passed', 'failed', 'error', 'skipped')
                      if key in cases} or None,
                  detail=(result.get('detail') or None),
                  diff_hash=diff_hash, elapsed=round(
                      time.time() - started, 1),
                  environment=environment())
    except Exception as error:
        LOG.warning('候補 %s のテストの記録を残せません: %s: %s', job_id,
                    type(error).__name__, error)
        return False
    return True


def history(jobs, job_id):
    """契約に付ける、新しい順のテストの記録。読めないときは None。"""
    try:
        rows = jobs.events_store.recent(job_id, EVENT, 10)
    except Exception as error:
        LOG.warning('候補 %s のテストの記録を読めません: %s: %s', job_id,
                    type(error).__name__, error)
        return None
    return [{key: row.get(key) for key in (
        'at', 'status', 'test_scope', 'tests', 'test_profile', 'test_count',
        'counts', 'detail', 'diff_hash', 'environment')} for row in rows]


_WORDS = {'pass': '合格', 'partial': '一部だけ確認', 'fail': '不合格',
          'skipped': '全部スキップ', 'not_run': '未実行',
          'timeout': '時間切れ', 'error': 'エラー',
          'not_applicable': '対象のテストなし'}


def latest_text(jobs, job_id):
    """承認カードに出す、いちばん新しい結果。動かしていなければ None。"""
    rows = history(jobs, job_id)
    if rows is None:
        return '記録を読めません'
    if not rows:
        return None
    row = rows[0]
    text = _WORDS.get(row['status'], '結果不明')
    if row['test_count'] is not None:
        text += '（%d件）' % row['test_count']
    return text + (' ' + ', '.join(row['tests'][:3]) if row['tests'] else '')
