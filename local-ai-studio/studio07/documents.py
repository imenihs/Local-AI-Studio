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
TEXT_EXT={'.txt','.md','.csv','.json','.xml','.yaml','.yml','.log','.ini','.cfg','.c','.h','.cpp','.hpp','.cs','.py','.js','.ts','.html','.css','.sql','.php','.dbc','.net','.cir','.sp','.lib','.rst','.bat','.ps1','.sh','.toml','.svg'}

def extract(name,raw):
    ext=Path(name).suffix.lower()
    if ext in ('.png','.jpg','.jpeg','.webp'):
        with Image.open(io.BytesIO(raw)) as im:
            if im.width*im.height>25000000:raise ValueError('画像の画素数が上限を超えています')
            im.thumbnail((2048,2048)); b=io.BytesIO();im.convert('RGB').save(b,format='JPEG',quality=90)
        return 'image','',b.getvalue()
    if ext in TEXT_EXT:
        for enc in ('utf-8-sig','cp932','utf-16'):
            try: text=raw.decode(enc);break
            except UnicodeError:continue
        else:raise ValueError('文字コード非対応')
        if '\x00' in text:raise ValueError('バイナリ形式非対応')
    elif ext=='.pdf':
        reader=PdfReader(io.BytesIO(raw));text='\n'.join(f'【ページ {i+1}】\n'+(p.extract_text() or '') for i,p in enumerate(reader.pages[:200]))
        if not re.search(r'[^\s【】ページ0-9]',text):return 'pdf','',raw
    elif ext in ('.docx','.xlsx','.pptx'):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if sum(i.file_size for i in z.infolist())>100*1024*1024:raise ValueError('展開サイズ上限超過')
        if ext=='.docx':
            d=Document(io.BytesIO(raw));text='\n'.join(p.text for p in d.paragraphs)+'\n'+'\n'.join(' | '.join(c.text for c in row.cells) for t in d.tables for row in t.rows)
        elif ext=='.pptx':
            deck=Presentation(io.BytesIO(raw));parts=[]
            for i,slide in enumerate(deck.slides):
                parts.append(f'【スライド {i+1}】')
                for shape in slide.shapes:
                    if shape.has_text_frame:parts.append(shape.text)
                    if shape.has_table:parts.extend(' | '.join(c.text for c in row.cells) for row in shape.table.rows)
            text='\n'.join(parts)
        else:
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
    if not text.strip():raise ValueError('抽出できる文字がありません')
    return ('pdf' if ext=='.pdf' else 'text'),text[:MAX_TEXT],raw

