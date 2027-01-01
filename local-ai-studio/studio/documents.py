# 添付ファイルからテキスト（または縮小画像）を抽出する。DBやAPIには依存しない純粋な変換層。
# 形式ごとに画素数・展開サイズ・抽出文字数の上限を掛け、巨大ファイルでメモリを圧迫しない。
"""Bounded attachment extraction; no database or API dependency."""
import io,re,zipfile
from threading import Lock
from pathlib import Path
from PIL import Image
import pypdfium2 as pdfium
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
# PDF/XLSXの抽出範囲上限。超過分は黙って落とさず、抽出テキスト末尾の注意書きで明示する。
MAX_PDF_PAGES=200
MAX_XLSX_ROWS=5000
MAX_XLSX_COLS=100
# PDF の部品（pdfium）はスレッドセーフでないため、読み取りと描画を直列化する。
PDF_LOCK=Lock()

# 保護（暗号化）付きでも、開くのにパスワードが要らないPDFは読める。
def _pdf_text(raw):
    with PDF_LOCK:
        try:doc=pdfium.PdfDocument(raw)
        except pdfium.PdfiumError as e:
            raise ValueError('開くのにパスワードが必要なPDFです。パスワードを外したものを使ってください' if 'password' in str(e).lower() else 'PDFとして開けません。壊れていないか確かめてください') from None
        try:
            pages=len(doc)
            def parts():
                for i in range(min(pages,MAX_PDF_PAGES)):
                    page=doc[i]
                    try:
                        text=page.get_textpage()
                        try:yield f'【ページ {i+1}】\n'+text.get_text_range().replace('\r\n','\n')
                        finally:text.close()
                    finally:page.close()
            return _collect(parts()),pages
        finally:doc.close()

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
    if not raw:raise ValueError('空のファイルです')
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
        text,pages=_pdf_text(raw)
        if not re.search(r'[^\s【】ページ0-9]',text):return 'pdf','',raw
        if pages>MAX_PDF_PAGES:text+=f'\n【注意: PDFは先頭{MAX_PDF_PAGES}ページのみ抽出（全{pages}ページ）】'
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
            w=load_workbook(io.BytesIO(raw),read_only=True,data_only=True);parts=[];size=0;capped=False
            try:
                for sh in w:
                    if (sh.max_row or 0)>MAX_XLSX_ROWS or (sh.max_column or 0)>MAX_XLSX_COLS:capped=True
                    parts.append('【シート '+sh.title+'】')
                    for row in sh.iter_rows(max_row=min(sh.max_row or MAX_XLSX_ROWS,MAX_XLSX_ROWS),max_col=min(sh.max_column or MAX_XLSX_COLS,MAX_XLSX_COLS),values_only=True):
                        line=' | '.join('' if v is None else str(v) for v in row);parts.append(line);size+=len(line)
                        if size>MAX_TEXT:break
                    if size>MAX_TEXT:break
            finally:w.close()
            if capped:parts.append(f'【注意: Excelは各シート先頭{MAX_XLSX_ROWS}行・{MAX_XLSX_COLS}列まで抽出】')
            text='\n'.join(parts)
    else:raise ValueError(f'未対応のファイル形式（{ext or "拡張子なし"}）。対応: 画像/PDF/DOCX/XLSX/PPTX/テキスト系')
    # 空の抽出結果を成功として渡すとモデルが内容を捏造しやすいため、ここで失敗にする。
    if not text.strip():raise ValueError('抽出できる文字がありません')
    return ('pdf' if ext=='.pdf' else 'text'),text[:MAX_TEXT],raw

