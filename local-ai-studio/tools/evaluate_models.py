# -*- coding: utf-8 -*-
"""モデルと思考の有無を、固定課題の正答率と時間で比べる（§75）。

稼働中の Studio の `/v1/chat/completions` を使う。Ollama を直接呼ばないので、
推論の順番と VRAM の管理は通常の利用と同じになる。設定は変えない。

    python tools/evaluate_models.py --combos gemma:off,gemma:on --groups review

結果は `runtime/evaluations/` の JSON に1件ずつ書く。中断しても、同じ
`--out` を渡すと残りから続ける。
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evaluation_edits  # noqa: E402
import evaluation_tasks  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.delegation import apply_edits, edit_prompt, parse_object  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
KEY = ROOT / 'runtime' / 'keys' / 'studio-local-api-key.txt'
_ANSWER = re.compile(r'答え\s*[:：]\s*\**\s*(-?\d+)')


def read_answer(text):
    """最後の「答え: 数」。書式どおりでなければ None（不正解として数える）。"""
    found = _ANSWER.findall(text or '')
    return int(found[-1]) if found else None


def ask(base, key, model, thinking, task, budget):
    # 思考と本文の合計を同じ上限にそろえる。上限に達した試行を大きな上限で
    # やり直すと、時間も正答率も条件が変わるため、作り直しはさせない。
    policy = {'thinking': thinking, 'temperature': 0, 'auto_retry': False,
              'thinking_budget': budget - 1024 if thinking else 0,
              'answer_budget': 1024 if thinking else budget}
    body = json.dumps({'model': model, 'localai': policy, 'messages': [
        {'role': 'user', 'content': task['prompt']}]}).encode()
    request = urllib.request.Request(
        base + '/v1/chat/completions', data=body, headers={
            'Authorization': 'Bearer ' + key,
            'Content-Type': 'application/json'})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=1800) as response:
            choice = json.load(response)['choices'][0]
        text, finish, error = (choice['message']['content'],
                               choice['finish_reason'], None)
    except urllib.error.HTTPError as e:
        text, finish = '', 'error'
        error = e.read().decode('utf-8', 'replace')[:500]
    seconds = round(time.monotonic() - started, 1)
    if task['group'] == 'edit':
        # 未採点（None）は正解に数えず、理由を残して人が確かめる。
        correct, reason = evaluation_edits.grade(
            text, task['source'], task['checks'], parse_object, apply_edits)
        return {'seconds': seconds, 'got': reason, 'expected': None,
                'correct': correct, 'finish': finish, 'error': error,
                'text': text[-4000:]}
    got = read_answer(text)
    return {'seconds': seconds, 'got': got,
            'expected': task['answer'], 'correct': got == task['answer'],
            'finish': finish, 'error': error, 'text': text[-600:]}


def summarize(rows):
    table = {}
    for row in rows:
        cell = table.setdefault((row['group'], row['combo']), [])
        cell.append(row)
    lines = []
    for (group, combo), cell in sorted(table.items()):
        seconds = sorted(r['seconds'] for r in cell)
        lines.append('%-7s %-11s 正解 %2d/%-2d 未採点 %d 途中終了 %d  '
                     '中央 %5.0f秒  最大 %5.0f秒' % (
                         group, combo, sum(r['correct'] is True for r in cell),
                         len(cell), sum(r['correct'] is None for r in cell),
                         sum(r['finish'] != 'stop' for r in cell),
                         seconds[len(seconds) // 2], seconds[-1]))
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--combos', required=True,
                        help='モデル:on|off をカンマ区切り（例 gemma:off）')
    parser.add_argument('--groups', default='code,review,reason,edit')
    parser.add_argument('--budget', type=int, default=8192,
                        help='思考と本文を合わせた出力上限（トークン）')
    parser.add_argument('--out', type=Path)
    parser.add_argument('--base', default='http://127.0.0.1:8765')
    args = parser.parse_args()
    key = KEY.read_text(encoding='utf-8').strip()
    out = args.out or ROOT / 'runtime' / 'evaluations' / (
        time.strftime('%Y%m%d-%H%M%S') + '.json')
    out.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(out.read_text(encoding='utf-8')) if out.exists() else {
        'tasks_version': evaluation_tasks.VERSION,
        'edits_version': evaluation_edits.VERSION, 'budget': args.budget,
        'rows': []}
    if (data['tasks_version'], data.get('edits_version', evaluation_edits.VERSION),
            data['budget']) != (evaluation_tasks.VERSION,
                                evaluation_edits.VERSION, args.budget):
        parser.error('--out の記録は課題の版か出力上限が違うため続けられません')
    done = {(r['combo'], r['id']) for r in data['rows']}
    groups = args.groups.split(',')
    for combo in args.combos.split(','):  # モデルの入れ替えを減らす順
        model, _, mode = combo.partition(':')
        for task in (evaluation_tasks.tasks()
                     + evaluation_edits.tasks(edit_prompt)):
            if task['group'] not in groups or (combo, task['id']) in done:
                continue
            row = {'combo': combo, 'id': task['id'], 'group': task['group'],
                   'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                   **ask(args.base, key, model, mode == 'on', task,
                         args.budget)}
            data['rows'].append(row)
            out.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                           encoding='utf-8')
            print(combo, task['id'], {True: '○', False: '×', None: '未採点'}[row['correct']],
                  row['got'], '%.0f秒' % row['seconds'], row['finish'],
                  flush=True)
    print(summarize(data['rows']))
    print(out)


if __name__ == '__main__':
    main()
