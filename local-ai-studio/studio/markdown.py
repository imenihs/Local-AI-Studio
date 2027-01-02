# チャット本文のMarkdownを安全にHTML化する。数式はテキストとして温存し、描画は表示側に委ねる。
"""Safe Markdown rendering and math token preservation."""
import re
from urllib.parse import urlsplit
from markdown_it import MarkdownIt
from markdown_it.token import Token
from markdown_it.rules_inline import StateInline
from pygments import highlight
from pygments.lexers import get_lexer_by_name, TextLexer
from pygments.formatters import HtmlFormatter
from pygments.util import ClassNotFound
from .web_sources import find_urls


def _web_address(url):
    return url.lower().startswith(('http://', 'https://'))


def _links(state):
    """文の中に書かれたURLも押せるようにし、どのリンクにも行き先を付ける（§133）。

    行き先のサイト名を見せるのは、文字と違う所へ飛ぶリンクに気付けるようにするため。
    """
    for block in state.tokens:
        if block.type!='inline' or not block.children:continue
        out=[];opened=None;label=''
        for token in block.children:
            if token.type=='link_open':
                opened=token;label=''
                token.attrSet('target','_blank');token.attrSet('rel','noopener noreferrer')
                token.attrSet('title',str(token.attrGet('href')))
                out.append(token);continue
            if token.type=='link_close':
                out.append(token)
                host=urlsplit(str(opened.attrGet('href'))).hostname or ''
                if host and host not in label:
                    out.append(Token('text','',0,content='（'+host+'）'))
                opened=None;continue
            if opened is not None:label+=token.content
            if opened is not None or token.type!='text' or token.content.startswith(('$','\\')):
                out.append(token);continue
            at=0
            for start,url in find_urls(token.content):
                link=state.md.normalizeLink(url)
                out.append(Token('text','',0,content=token.content[at:start]))
                out.append(Token('link_open','a',1,attrs={'href':link,'target':'_blank','rel':'noopener noreferrer'}))
                out.append(Token('text','',0,content=url))
                out.append(Token('link_close','a',-1))
                at=start+len(url)
            out.append(token if not at else Token('text','',0,content=token.content[at:]))
        block.children=out


# 数式区切りを先にトークン化し、Markdownのエスケープ処理でTeXのバックスラッシュが壊れるのを防ぐ。
def render_markdown(p:dict):
    # Preserve math as text tokens so Markdown does not consume TeX backslashes.
    def math_rule(state:StateInline,silent:bool):
        pos=state.pos;src=state.src
        # エスケープされた \$ はリテラルのドル記号。バックスラッシュを落とすと
        # 表示側が $..$ のペアを数式と誤認するため、\$ のまま温存する
        # （表示側 convertInlineMath と MathJax の processEscapes が処理する）。
        if src.startswith('\\$',pos):
            if not silent:
                token=state.push('text','',0);token.content='\\$'
            state.pos=pos+2;return True
        for opening,closing in (('$$','$$'),('\\[','\\]'),('\\(','\\)'),('$','$')):
            if not src.startswith(opening,pos):continue
            end=src.find(closing,pos+len(opening))
            if end<0 or end==pos+len(opening):continue
            if opening=='$':
                # 単独$は通貨表記と衝突する。$5 から $10 のように開き・閉じの
                # 直後がどちらも数字なら金額の並びとみなし数式にしない。
                # 前後に空白がある・改行を含む場合も通常文として扱い、
                # 間のMarkdown（強調等）を数式トークンで潰さない。
                body=src[pos+1:end];after=src[end+1:end+2]
                if body[0].isspace() or body[-1].isspace() or '\n' in body:continue
                if body[0].isdigit() and after.isdigit():continue
            if not silent:
                token=state.push('text','',0);token.content=src[pos:end+len(closing)]
            state.pos=end+len(closing);return True
        return False
    # 未知の言語指定はプレーンテキスト扱いに落とし、ハイライト失敗で本文表示を止めない。
    def highlight_code(code,lang,attrs=''):
        try:lexer=get_lexer_by_name(lang) if lang else TextLexer()
        except ClassNotFound:lexer=TextLexer()
        return highlight(code,lexer,HtmlFormatter(nowrap=True))
    # 生HTMLと画像を無効化し、モデル出力経由のスクリプト注入や、開くだけで外へ通信する参照を塞ぐ。
    # リンクは http と https だけ。押したときだけ、別のタブで開く。
    # 入力長にも上限を掛け、巨大本文で描画処理を圧迫しない。
    # 表と打ち消し（~~..~~、モデル出力で頻出）は有効化する。
    md=MarkdownIt('commonmark',{'html':False,'linkify':False,'highlight':highlight_code}).enable(['table','strikethrough']).disable('image')
    md.validateLink=_web_address
    md.core.ruler.push('web_links',_links)
    md.inline.ruler.before('escape','local_math',math_rule)
    rendered=md.render(str(p.get('text',''))[:200000])
    # 本文見出しは画面の h1（画面名）・h2（モーダル等）の下に置くため
    # 2段下げる（h1→h3、h4以降→h6）。表示サイズはCSS側で従来どおり。
    # 生HTMLは無効化済みのため、ここで置換する見出しは変換結果だけ。
    demoted=re.sub(r'<(/?)h([1-6])>',
                   lambda m:f"<{m.group(1)}h{min(6,int(m.group(2))+2)}>",
                   rendered)
    # 表の見出しセルは列見出しであることを示し、読み上げで列と
    # 結び付けられるようにする（整列指定の style はそのまま残す）。
    demoted=re.sub(r'<th(?=[\s>])','<th scope="col"',demoted)
    return {'html':demoted}

