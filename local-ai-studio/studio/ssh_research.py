"""Bounded SSH investigation. The model never chooses operations or paths here."""
import re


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


def select_sources(data):
    if data.get('literal_search') is not True:
        raise ValueError('接続先が文字列検索に対応していません。')
    paths = list(dict.fromkeys(data['files']))
    def rank(path):
        return (not any(x in path.lower() for x in ('views/', 'templates/', 'components/', '.vue', '.tsx')),
                '/test' in '/'+path.lower(), len(path))
    docs = [p for p in paths if p.lower().endswith('.md')]
    sources = sorted((p for p in paths if p not in docs), key=rank)
    if not sources:
        raise ValueError('対象ソースが検索範囲内に見つかりません。表示名を確認してください。')
    return sources[:6] + sorted(docs, key=lambda p: ('spec' not in p, len(p)))[:1]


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
