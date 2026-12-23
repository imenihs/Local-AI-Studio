"""設計IDを1つ指定すると、着手前に読むべき経緯をまとめて出す道具。

使い方（リポジトリのどこからでも実行できる）:
    python design_context.py T-15            # 1部目
    python design_context.py T-15 --part 2   # 続き
    python design_context.py --check         # 実装管理.md の参照と書式、文書にある
                                             # ファイル名が実在するかの検査

設計理由:
- 経緯が別の文書や長い行の後ろにあると、読まずに実装して、却下済みの案や
  決定に反する案を出してしまう（2026-12-19 の出力上限 8192 固定の案）。
  読む場所を人やAIの記憶に頼らず、IDから機械的に集める。
- 途中で切らない。端末の出力上限で黙って欠けないよう、長いときは部に分け、
  続きがあることを最初と最後の行に書く。
- 参照先が見つからないときは、黙って省かず、その旨を出して終了コード1にする。
"""
import argparse
import re
import sys
from pathlib import Path

STATUS_FILE = '管理/実装管理.md'
CHECK_FILE = '管理/動作確認.md'
REJECTED_FILE = '設計/却下設計.md'
DRAFT_FILE = '設計/ドラフト設計.md'
INDEX_FILE = 'INDEX.md'
COLUMNS = ['ID', '状態', '対象', '守る判断', '残り', '設計']
STATES = {'未実装', '進行中', '部分確認', '実装済み', '未照合', '確認済み'}
# 検索結果の1行で全部読める長さに抑える。長い理由は設計書の節に書く。
LIMITS = {'対象': 50, '守る判断': 160, '残り': 120}
# 端末ツールの出力上限（約3万字）より小さくし、欠けないようにする。
PART_CHARS = 20000

ID_RE = re.compile(r'^([A-Z]{1,2})(?:-(\d{2}))?$')
# 文書に書いた製品ファイルの名前。分割や改名の後に、古い名前が残るのを見つける。
FILE_RE = re.compile(r'`((?:local-ai-studio/)?(?:agent|static|studio|tests|tools)/'
                     r'[\w./-]+\.(?:bat|css|html|js|ps1|py|sh))`')
LINK_RE = re.compile(r'\[([^\]]+)\]\(([^)]+)\)([^\[]*)')


def read(docs, name):
    return (docs / name).read_text(encoding='utf-8')


def cells(line):
    return [c.strip() for c in line.strip().strip('|').split('|')]


def load_rows(docs):
    """実装管理.md の表を、列名つきの辞書にして返す。"""
    rows, header = [], None
    for number, line in enumerate(read(docs, STATUS_FILE).splitlines(), 1):
        if not line.startswith('|'):
            header = None
            continue
        values = cells(line)
        if header is None:
            header = values
        elif not set(''.join(values)) <= set('-: ') and header[0] == 'ID':
            rows.append({'line': number, 'width': len(values),
                         **dict(zip(header, values))})
    return rows


def headings(text):
    """コードブロックの外にある見出しを (行, 深さ, 文) で返す。"""
    found, fenced = [], False
    for index, line in enumerate(text.splitlines()):
        if line.startswith('```'):
            fenced = not fenced
        match = None if fenced else re.match(r'(#{1,6})\s+(.*)', line)
        if match:
            found.append((index, len(match[1]), match[2]))
    return found


def section(text, start, depth):
    """見出しから、同じ深さ以上の次の見出しの手前までを返す。"""
    lines = text.splitlines()
    end = next((i for i, d, _ in headings(text) if i > start and d <= depth),
               len(lines))
    return '\n'.join(lines[start:end]).strip()


def find_heading(text, locator):
    """節番号（§12.1）・見出し名（「…」）・設計ID（ID AG）から見出しを探す。"""
    kind, value = locator
    items = headings(text)
    if kind == 'number':
        # 「## 12. …」の形を優先し、無ければ見出しの中の「§72」を探す。
        head = re.compile(r'§?' + re.escape(value) + r'(?![\d.]*\d)')
        inside = re.compile(r'§' + re.escape(value) + r'(?![\d.]*\d)')
        return (next((h for h in items if head.match(h[2])), None)
                or next((h for h in items if inside.search(h[2])), None))
    if kind == 'title':
        return next((h for h in items if h[2].startswith(value)), None)
    for item in items:
        body = section(text, item[0], item[1])
        # 見出し直下の「設計ID」の行だけを見る。下位の節のIDは拾わない。
        first = next((s for s in body.splitlines()[1:] if s.strip()), '')
        if '設計ID' in first and value in re.findall(r'[A-Z]{1,2}', first):
            return item
    return None


def locators(tail):
    """「§3.5・§25〜§27「見出し」ID AG」のような指定を、1つずつに分ける。"""
    found = []
    for match in re.finditer(
            r'§(\d+(?:\.\d+)*)(?:〜§(\d+))?|「([^」]+)」|ID ([A-Z]{1,2})', tail):
        number, last, title, ident = match.groups()
        if last:
            found += [('number', str(n))
                      for n in range(int(number), int(last) + 1)]
        elif number:
            found.append(('number', number))
        elif title:
            found.append(('title', title))
        else:
            found.append(('id', ident))
    return found


def resolve(docs, row):
    """行の「設計」欄が指す節の全文と、見つからない参照を返す。"""
    parts, problems = [], []
    base = (docs / STATUS_FILE).parent
    links = LINK_RE.findall(row.get('設計', ''))
    if not links:
        problems.append('設計の参照が無い')
    for name, target, tail in links:
        path = (base / target).resolve()
        wanted = locators(tail)
        if not path.is_file():
            problems.append(f'文書が無い: {target}')
            continue
        if not wanted:
            problems.append(f'節の指定が無い: {name}')
        text = path.read_text(encoding='utf-8')
        for locator in wanted:
            item = find_heading(text, locator)
            if item is None:
                problems.append(f'節が無い: {name} {locator[1]}')
            else:
                parts.append((name, item[0],
                              section(text, item[0], item[1])))
    return parts, problems


def rejected(docs, parent):
    """却下設計のうち、同じ親IDの案を全文で返す。"""
    text = read(docs, REJECTED_FILE)
    found = []
    for start, depth, _ in headings(text):
        body = section(text, start, depth)
        line = next((s for s in body.splitlines()[1:] if s.strip()), '')
        if '設計ID' in line and parent in re.findall(r'[A-Z]{1,2}', line):
            found.append((start, body))
    return found


def mentions(docs, ident, printed):
    """参照欄に無いが、IDが出てくる節の場所を挙げる（読み落としの防止）。"""
    found, pattern = [], re.compile(re.escape(ident) + r'(?!\d)')
    for path in sorted((docs / '設計').rglob('*.md')):
        text = path.read_text(encoding='utf-8')
        items = headings(text)
        for index, line in enumerate(text.splitlines()):
            if pattern.search(line) and not any(line in p for p in printed):
                title = next((h[2] for h in reversed(items)
                              if h[0] <= index), '冒頭')
                entry = f'- {path.stem}「{title}」'
                if entry not in found:
                    found.append(entry)
    return found


def build(docs, ident):
    """指定したIDの経緯を1つの文章にする。戻り値は (文章, 問題の一覧)。"""
    match = ID_RE.match(ident)
    if not match:
        raise ValueError(f'設計IDの形ではない: {ident}（例: T-15、AK）')
    parent = match[1]
    if not re.search(rf'(?m)^\| {parent} \|', read(docs, INDEX_FILE)):
        raise ValueError(f'INDEX.md の台帳に無いID: {ident}')
    rows = [r for r in load_rows(docs)
            if r['ID'] == ident or (match[2] is None
                                    and r['ID'].startswith(parent + '-'))]
    if match[2] and not rows:
        raise ValueError(f'実装管理.md に無いID: {ident}')
    out, problems = ['# 1. 実装管理（守る判断と残り）'], []
    for row in rows:
        out += [f"## {row['ID']} {row.get('対象', '')}（{row.get('状態', '')}）",
                f"- 守る判断: {row.get('守る判断', '')}",
                f"- 残り: {row.get('残り', '')}",
                f"- 設計: {row.get('設計', '')}"]
    if not rows:
        out.append('行なし（却下した案、または実装項目の無いID）')

    out.append('\n# 2. 却下した案（同じ案を出さない）')
    shown = rejected(docs, parent)
    out += [body for _, body in shown] or ['なし']

    out.append('\n# 3. ドラフト（未決）')
    draft = read(docs, DRAFT_FILE)
    out.append(draft.split('\n\n', 2)[-1].strip())

    out.append('\n# 4. 動作確認の残り')
    todo = [line for line in read(docs, CHECK_FILE).splitlines()
            if line.startswith('| ☐ |')
            and (re.split(r'[（(]', cells(line)[1])[0] in (ident, parent)
                 or (match[2] is None
                     and cells(line)[1].startswith(parent + '-')))]
    out += todo or ['なし']

    out.append('\n# 5. 設計（節の全文）')
    done, printed = {(REJECTED_FILE, s) for s, _ in shown}, []
    for row in rows:
        parts, missing = resolve(docs, row)
        problems += [f"{row['ID']}: {m}" for m in missing]
        for name, start, body in parts:
            key = (REJECTED_FILE if name == '却下設計' else name, start)
            # 親の節を出した後に、その中の節を重ねて出さない。
            if key in done or any(body in p for p in printed):
                continue
            done.add(key)
            printed.append(body)
            out.append(f'\n--- {name} ---\n{body}')
    others = mentions(docs, ident, printed + [b for _, b in shown])
    if others:
        out.append('\n# 6. ほかにこのIDが出てくる節（必要なら読む）')
        out += others
    if problems:
        out.append('\n# 見つからなかった参照（直してから着手する）')
        out += ['- ' + p for p in problems]
    return '\n'.join(out), problems


def split_parts(text, size=PART_CHARS):
    """行の途中で切らずに分ける。1行が上限より長いときだけ、その行を分ける。"""
    parts, current = [], ''
    for line in text.splitlines():
        while len(line) > size:
            if current:
                parts.append(current)
                current = ''
            parts.append(line[:size])
            line = line[size:]
        if current and len(current) + len(line) + 1 > size:
            parts.append(current)
            current = ''
        current += ('\n' if current else '') + line
    return parts + [current] if current else parts


def check(docs):
    """実装管理.md の書式と参照を検査し、問題の一覧を返す。"""
    problems, seen = [], set()
    index = read(docs, INDEX_FILE)
    rows = load_rows(docs)
    if not rows:
        return ['実装管理.md に「ID」で始まる表が無い']
    for row in rows:
        ident = row['ID']
        missing = [c for c in COLUMNS if not row.get(c)]
        if missing or row['width'] != len(COLUMNS):
            problems.append(f'{ident}: 空の列か、列数の違いがある {missing}')
        if ident in seen:
            problems.append(f'{ident}: 同じIDの行が2つある')
        seen.add(ident)
        match = ID_RE.match(ident)
        if not match or not match[2]:
            problems.append(f'{ident}: IDの形が違う')
        elif not re.search(rf'(?m)^\| {match[1]} \|', index):
            problems.append(f'{ident}: INDEX.md の台帳に無い')
        if row.get('状態') not in STATES:
            problems.append(f"{ident}: 状態の値が違う {row.get('状態')}")
        for column, limit in LIMITS.items():
            length = len(row.get(column, ''))
            if length > limit:
                problems.append(f'{ident}: {column}が{length}字（上限{limit}字）')
        problems += [f'{ident}: {m}' for m in resolve(docs, row)[1]]
    return problems


def check_files(docs, app):
    """文書にある製品ファイルの名前のうち、実在しないものを返す。"""
    problems = []
    for path in sorted(docs.rglob('*.md')):
        text = path.read_text(encoding='utf-8')
        for number, line in enumerate(text.splitlines(), 1):
            for name in FILE_RE.findall(line):
                if not (app / name.removeprefix('local-ai-studio/')).is_file():
                    problems.append(f'{path.relative_to(docs).as_posix()}:'
                                    f'{number}: {name} が無い')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description='設計IDの経緯をまとめて出す')
    parser.add_argument('ident', nargs='?', help='設計ID（例: T-15、AK）')
    parser.add_argument('--part', type=int, default=1, help='何部目を出すか')
    parser.add_argument('--check', action='store_true', help='書式と参照の検査')
    parser.add_argument('--docs', type=Path, help='docs フォルダ（省略時は自動）')
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    docs = args.docs or Path(__file__).resolve().parents[2] / 'docs'
    try:
        if args.check:
            problems = check(docs) + check_files(
                docs, Path(__file__).resolve().parents[1])
            print('\n'.join(problems) or '問題なし')
            return 1 if problems else 0
        if not args.ident:
            parser.error('設計IDを指定する')
        text, problems = build(docs, args.ident)
    except (OSError, ValueError) as error:
        print(f'エラー: {error}', file=sys.stderr)
        return 2
    parts = split_parts(text)
    if not 1 <= args.part <= len(parts):
        print(f'エラー: --part は 1〜{len(parts)}', file=sys.stderr)
        return 2
    note = f'【{args.ident} 全{len(parts)}部のうち{args.part}部】'
    more = (f' 続きがある: --part {args.part + 1}'
            if args.part < len(parts) else ' ここまでで全部')
    print(note + more)
    print(parts[args.part - 1])
    print(note + more)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
