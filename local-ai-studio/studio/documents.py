# 添付ファイルからテキスト（または縮小画像）を抽出する。DBやAPIには依存しない純粋な変換層。
# 形式ごとに画素数・展開サイズ・抽出文字数の上限を掛け、巨大ファイルでメモリを圧迫しない。
"""Bounded attachment extraction; no database or API dependency."""
import io,re,zipfile
from pathlib import Path
from PIL import Image
from pypdf import PdfReader
from docx import Document
from pptx import Presentation
from openpyxl import load_workbook
MAX_UPLOAD=20*1024*1024
MAX_TEXT=300000
# Office(ZIP)のエントリ数上限。展開サイズが上限内でも、数万エントリの
# ZIPはパーサ側でメモリ・時間を食うため、開く前に数で弾く。
MAX_ZIP_ENTRIES=2000
# XLSXの共有文字列(sharedStrings.xml)はopenpyxlが全件をメモリへ載せるため、
# 展開合計上限(100MB)内でも単体で圧迫し得る。抽出上限30万文字に対して
# 十分大きい16MiBで、開く前に弾く。
MAX_SHARED_STRINGS=16*1024*1024

# 抽出テキストは上限で切り捨てる前提だが、切り捨て前に全文をjoinすると
# 巨大文書(展開100MB級)でメモリを圧迫する。集める段階で上限到達したら止める。
def _collect(parts):
    out=[];size=0
    for part in parts:
        out.append(part);size+=len(part)+1
        if size>=MAX_TEXT:break
    return '\n'.join(out)
TEXT_EXT={'.txt','.md','.csv','.json','.xml','.yaml','.yml','.log','.ini','.cfg','.c','.h','.cpp','.hpp','.cs','.py','.js','.ts','.html','.css','.sql','.php','.dbc','.net','.cir','.sp','.lib','.rst','.bat','.ps1','.sh','.toml','.svg'}

# 拡張子で処理を分ける。未対応形式や抽出不能はValueErrorで呼び出し側に理由を返す。
def extract(name,raw):
    ext=Path(name).suffix.lower()
    # 画像は画素数の上限を確認してから縮小し、JPEGへ統一してモデル入力サイズを抑える。
    if ext in ('.png','.jpg','.jpeg','.webp'):
        with Image.open(io.BytesIO(raw)) as im:
            if im.width*im.height>25000000:raise ValueError('画像の画素数が上限を超えています')
            im.thumbnail((2048,2048)); b=io.BytesIO();im.convert('RGB').save(b,format='JPEG',quality=90)
        return 'image','',b.getvalue()
    # 日本語環境のテキストはcp932やUTF-16もあり得るため順に試し、NUL混入はバイナリとして拒否する。
    if ext in TEXT_EXT:
        for enc in ('utf-8-sig','cp932','utf-16'):
            try: text=raw.decode(enc);break
            except UnicodeError:continue
        else:raise ValueError('文字コード非対応')
        if '\x00' in text:raise ValueError('バイナリ形式非対応')
    # テキストが取れないPDF（スキャン画像等）は生データを返し、画像として扱う判断を呼び出し側に委ねる。
    elif ext=='.pdf':
        reader=PdfReader(io.BytesIO(raw));text=_collect(f'【ページ {i+1}】\n'+(p.extract_text() or '') for i,p in enumerate(reader.pages[:200]))
        if not re.search(r'[^\s【】ページ0-9]',text):return 'pdf','',raw
    # Office形式はZIPなので、展開前に合計展開サイズを確認してZIP爆弾を防ぐ。
    elif ext in ('.docx','.xlsx','.pptx'):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=z.infolist()
            if len(infos)>MAX_ZIP_ENTRIES:raise ValueError('ZIPエントリ数上限超過')
            if sum(i.file_size for i in infos)>100*1024*1024:raise ValueError('展開サイズ上限超過')
            if ext=='.xlsx' and any(i.filename.replace('\\','/').lower().endswith('xl/sharedstrings.xml') and i.file_size>MAX_SHARED_STRINGS for i in infos):raise ValueError('共有文字列サイズ上限超過')
        if ext=='.docx':
            d=Document(io.BytesIO(raw))
            def docx_parts():
                yield from (p.text for p in d.paragraphs)
                yield from (' | '.join(c.text for c in row.cells) for t in d.tables for row in t.rows)
            text=_collect(docx_parts())
        elif ext=='.pptx':
            deck=Presentation(io.BytesIO(raw))
            def pptx_parts():
                for i,slide in enumerate(deck.slides):
                    yield f'【スライド {i+1}】'
                    for shape in slide.shapes:
                        if shape.has_text_frame:yield shape.text
                        if shape.has_table:yield from (' | '.join(c.text for c in row.cells) for row in shape.table.rows)
            text=_collect(pptx_parts())
        else:
            # Excelは読み取り専用・計算済み値のみで開き、行数・列数・総文字数に上限を掛ける。
            w=load_workbook(io.BytesIO(raw),read_only=True,data_only=True);parts=[];size=0
            try:
                for sh in w:
                    parts.append('【シート '+sh.title+'】')
                    for row in sh.iter_rows(max_row=min(sh.max_row or 5000,5000),max_col=min(sh.max_column or 100,100),values_only=True):
                        line=' | '.join('' if v is None else str(v) for v in row);parts.append(line);size+=len(line)
                        if size>MAX_TEXT:break
                    if size>MAX_TEXT:break
            finally:w.close()
            text='\n'.join(parts)
    else:raise ValueError('未対応のファイル形式')
    # 空の抽出結果を成功として渡すとモデルが内容を捏造しやすいため、ここで失敗にする。
    if not text.strip():raise ValueError('抽出できる文字がありません')
    return ('pdf' if ext=='.pdf' else 'text'),text[:MAX_TEXT],raw

