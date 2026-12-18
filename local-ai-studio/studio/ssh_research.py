"""廃止（設計ID T-12、2026-12-18）。

正規表現による質問分類・固定資料選択・Blade直接回答は意味判断代行として
撤去した。SSH調査はモデルが通常のツール経路で行う（DESIGN_RECORD §22）。
本モジュールは互換のため残すが、engineからは参照しない。新規利用禁止。
"""
import re


# 質問文から調査用の検索語を抽出する（旧固定経路、T-12で本経路からは撤去）。
def investigation_terms(text):
    if not re.search(r'調べ|調査|表示条件|なぜ|どうして|なにゆえ|いいの|出るの|出て|表示され|原因|確認', text):
        return []
    if re.search(r'修正して|実装して|変更して|直して|削除して|list_files|read_files|ssh_operation', text):
        return []
    labels = re.findall(r'[「『"“]([^」』"”\n]{2,48})[」』"”]', text)
    labels += re.findall(r'([一-龥ァ-ヶA-Za-z0-9ー]{2,24}(?:を[一-龥]{2,8})?)(?:ボタン|リンク|メニュー|欄)', text)
    if not labels:
        return []
    terms = []
    for label in labels:
        label = label.strip()
        if label.endswith(('ボタン','リンク','メニュー')):
            label = re.sub(r'(ボタン|リンク|メニュー)$', '', label)
        compact = label.replace('を', '')
        for item in (label, compact, compact[:2]+'を'+compact[2:] if len(compact)==4 else ''):
            if 2 <= len(item) <= 64 and item.isprintable() and item not in terms:
                terms.append(item)
    return terms[:4]


# 検索結果から資料候補を選ぶ（旧固定経路）。
def select_sources(data):
    if data.get('literal_search') is not True:
        raise ValueError('接続先が文字列検索に対応していません。')
    paths = list(dict.fromkeys(data['files']))
    def rank(path):
        return (path not in data.get('controls', []), not any(x in path.lower() for x in ('views/', 'templates/', 'components/', '.vue', '.tsx')),
                '/test' in '/'+path.lower(), len(path))
    docs = [p for p in paths if p.lower().endswith('.md')]
    sources = sorted((p for p in paths if p not in docs), key=rank)
    if not sources:
        raise ValueError('対象ソースが検索範囲内に見つかりません。表示名を確認してください。')
    return sources[:6] + sorted(docs, key=lambda p: ('spec' not in p, len(p)))[:1]


# Blade表示条件の報告を組み立てる（旧固定経路）。
def blade_report(data, paths, terms):
    """Report direct Blade guards only for simple, unambiguous standalone controls."""
    results = []
    for item in data['files']:
        path = item['path']
        if path not in paths or not path.endswith('.blade.php') or not item.get('exists') or item.get('truncated'):
            continue
        body = re.sub(r'{{--.*?--}}', lambda m: '\n'*m.group().count('\n'), item['content'], flags=re.S)
        lines = body.splitlines()
        stack = []
        for line_no, line in enumerate(lines, 1):
            for token in re.finditer(r'@(if|elseif|else|endif|unless|endunless|can|endcan|isset|endisset|auth|endauth|switch|endswitch)\b', line):
                kind = token.group(1)
                if kind.startswith('end'):
                    if not stack or stack[-1][0] != kind[3:]:
                        return ''
                    stack.pop()
                elif kind in ('else','elseif'):
                    if not stack:
                        return ''
                    stack[-1] = (stack[-1][0], line_no, '')
                else:
                    stack.append((kind, line_no, line.strip()))
            control = re.fullmatch(r'<(a|button)\s+.*?>([^<>]+)</\1>', line.strip())
            if not control or control[2].strip() not in terms or len(stack)!=1:
                continue
            kind, start, guard = stack[0]
            match = re.fullmatch(r'@if\s*\(\s*(\$\w+)\s*\)', guard)
            if kind!='if' or not match:
                continue
            var = match[1]
            definitions = [(n,s.strip()) for n,s in enumerate(lines[:start-1],1)
                           if re.match(re.escape(var)+r'\s*=(?!=)', s.strip())]
            if len(definitions)!=1:
                continue
            n, definition = definitions[0]
            if not re.fullmatch(re.escape(var)+r'\s*=\s*auth\(\)->user\(\)\?->\w+\(\)\s*\?\?\s*false;', definition):
                continue
            results.append((path, control[2], line_no, start, guard, n, definition))
    if not results:
        return ''
    out = ['調査した画面では、次のボタンはログインユーザーの権限判定が真のときに表示されます。'
           'この表示条件には、個々のレコードの紐づきの有無を調べる判定がありません。']
    for path,label,line_no,start,guard,n,definition in results:
        out.append(f'「{label}」 {path} の{line_no}行目\n'
                   f'表示条件（{start}行目） {guard}\n判定の定義（{n}行目） {definition}')
    out.append('確認したのは画面の表示条件です。リンク先で実際に登録できるか、意図した仕様かは未確認です。')
    return '\n\n'.join(out)


def excerpts(data, paths, terms):
    blocks = []
    for entry in data['files']:
        path = entry['path']
        if path not in paths or not entry.get('exists') or entry.get('truncated'):
            continue
        lines = entry['content'].splitlines()
        hits = [i for i, line in enumerate(lines) if any(t in line for t in terms)]
        if not hits:
            continue
        def priority(i):
            return (not re.search(r'</?(?:a|button)\b|href=|onClick|@click', lines[i]), i)
        i = min(hits, key=priority)
        indices = set(range(max(0, i-14), min(len(lines), i+4)))
        # Include nearby guard definitions even when declared above a loop.
        names = set(re.findall(r'\$\w+', ' '.join(lines[j] for j in sorted(indices) if '@if' in lines[j])))
        indices.update(j for j in range(i) if any(re.search(re.escape(n)+r'\s*=(?!=)', lines[j]) for n in names))
        block = '\n'.join(f'{j+1}: {lines[j].strip()[:220]}' for j in sorted(indices) if lines[j].strip())
        blocks.append((priority(i)[0], path.endswith('.md'), path, block[-2300:]))
    if not any(not b[1] for b in blocks):
        raise ValueError('検索後の本文に一致箇所がありません。表示条件は未確認です。')
    return '\n\n'.join(path+'\n'+body for _, _, path, body in sorted(blocks))[:9500]
