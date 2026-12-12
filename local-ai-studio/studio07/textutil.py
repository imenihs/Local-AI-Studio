# トークン量の概算と語彙抽出の純粋関数群。予算計算と検索の共通土台。
"""Pure text budgeting and lexical retrieval primitives."""
import re,unicodedata
from collections import Counter
# 非ASCIIは1文字≒1トークン、ASCIIは約0.38として数える粗い見積もり。安全側に倒すための近似。
def estimate(text):
    return sum(1.0 if ord(ch)>127 else 0.38 for ch in text).__ceil__()
# 予算内に収まる最大の接頭辞を二分探索で求め、抜粋であることを末尾に明示する。
def fit_text(text,budget):
    if budget<=0:return ''
    if estimate(text)<=budget:return text
    lo,hi=0,len(text)
    while lo<hi:
        mid=(lo+hi+1)//2
        if estimate(text[:mid])<=max(0,budget-8):lo=mid
        else:hi=mid-1
    return text[:lo]+'…(抜粋)' if lo else ''


# NFKC正規化と小文字化で表記ゆれを寄せ、日本語は2文字単位の断片にして部分一致検索を可能にする。
def terms(text):
    text=unicodedata.normalize('NFKC',text).lower();result=[]
    for word in re.findall(r'[a-z0-9_]+|[\u3040-\u30ff\u3400-\u9fff]+',text):
        if ord(word[0])<128:result.append(word)
        else:result.extend(word[i:i+2] for i in range(max(1,len(word)-1)))
    return Counter(result)
