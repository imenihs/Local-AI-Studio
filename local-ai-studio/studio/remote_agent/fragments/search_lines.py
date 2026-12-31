"""言葉が書かれた行を、関係の深い順に探す（設計 §120）。

この PC の検索（studio/jobs/workspace.py）と、対象PC側エージェントの検索
（read_ops.py の search_text）が、同じ関数を使う。対象PCへは SEARCH_LINES を
連結して送るので、この関数の中では標準の組み込みだけを使う。
"""
import inspect


def search_lines(files, terms, offset, limit, mask):
    """(見せる分, 全部の件数)。files は (名前, 行の並び) を順に返すもの。

    名前の順に返すと、よくある言葉では先頭のファイルだけで一杯になり、
    目当ての行が出てこない。次の順に並べる。
    1. その行にある言葉の重さの合計。少ししか出ない言葉ほど重い
    2. 1つのファイルからは1行ずつ（どのファイルにあるかが先に分かる）
    3. そのファイルにある言葉の重さの合計
    """
    hits, lines_with = [], dict.fromkeys(terms, 0)
    for name, lines in files:
        for number, line in enumerate(lines, 1):
            here = [t for t in lines_with if t in line]
            if here:
                hits.append((name, number, here, line))
                for t in here:
                    lines_with[t] += 1
    in_file = {}
    for name, _, here, _ in hits:
        in_file.setdefault(name, set()).update(here)

    def weight(found):
        return round(sum(1 / lines_with[t] for t in found), 9)

    ranked, order = [], {}
    for name, number, here, line in hits:
        value = weight(here)
        nth = order[name, value] = order.get((name, value), -1) + 1
        ranked.append((-value, nth, -weight(in_file[name]), name, number,
                       here, line))
    ranked.sort(key=lambda r: r[:5])
    shown = []
    for *_, name, number, here, line in ranked[offset:offset + limit]:
        # 行の途中で切ってから伏せると、鍵の前半が欠けて見分けられない。
        # 行全体を伏せてから、長い行は言葉のある所を切り出す。
        line = mask(line)
        at = [line.find(t) for t in here if t in line]
        start = max(0, min(at) - 60) if at else 0
        shown.append({"path": name, "line": number,
                      "excerpt": line[start:start + 200].strip()})
    return shown, len(ranked)


SEARCH_LINES = "\n" + inspect.getsource(search_lines) + "\n"
