"""Safe Markdown rendering and math token preservation."""
from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from pygments import highlight
from pygments.lexers import get_lexer_by_name, TextLexer
from pygments.formatters import HtmlFormatter
from pygments.util import ClassNotFound
def render_markdown(p:dict):
    # Preserve math as text tokens so Markdown does not consume TeX backslashes.
    def math_rule(state:StateInline,silent:bool):
        pos=state.pos;src=state.src
        for opening,closing in (('$$','$$'),('\\[','\\]'),('\\(','\\)'),('$','$')):
            if not src.startswith(opening,pos):continue
            end=src.find(closing,pos+len(opening))
            if end<0 or end==pos+len(opening):continue
            if not silent:
                token=state.push('text','',0);token.content=src[pos:end+len(closing)]
            state.pos=end+len(closing);return True
        return False
    def highlight_code(code,lang,attrs=''):
        try:lexer=get_lexer_by_name(lang) if lang else TextLexer()
        except ClassNotFound:lexer=TextLexer()
        return highlight(code,lexer,HtmlFormatter(nowrap=True))
    md=MarkdownIt('commonmark',{'html':False,'linkify':False,'highlight':highlight_code}).enable('table').disable(['image','link','autolink'])
    md.inline.ruler.before('escape','local_math',math_rule)
    return {'html':md.render(str(p.get('text',''))[:200000])}

