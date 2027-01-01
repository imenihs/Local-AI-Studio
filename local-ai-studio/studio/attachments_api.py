# -*- coding: utf-8 -*-
"""添付ファイル（アップロード・参照範囲の検証・PDF ページ画像化・ダウンロード）。

添付本文は DB に保持し、参照範囲は selected() / available() で毎回検証する。
ID を知っているだけでは他チャットの添付に触れない。所有者分離では、
所有チャット自体の所有確認に加え、プロジェクト共有添付も同一所有者の
チャットのものだけを参照範囲に入れる（他人のプロジェクト添付を混ぜない）。
ダウンロード／ページ画像も添付 ID 単独では引けず、所有チャット経由の
参照範囲チェックを必ず通る。
"""
import asyncio
import base64
import io
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import pypdfium2 as pdfium
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from .capability_registry import require_operation_switch
from .documents import MAX_TEXT, MAX_UPLOAD, PDF_LOCK, extract
from .materials import Material
from .ownership import request_scope
from .schemas import PdfPage


def install(S):
    # v0.4: attachments, source-aware retrieval and rolling conversation memory.
    with closing(S.db()) as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER NOT NULL,attachment_id TEXT NOT NULL,name TEXT NOT NULL,kind TEXT NOT NULL,PRIMARY KEY(message_id,attachment_id));
        CREATE TABLE IF NOT EXISTS attachments(id TEXT PRIMARY KEY,chat_id TEXT NOT NULL,name TEXT NOT NULL,kind TEXT NOT NULL,scope TEXT NOT NULL,body BLOB NOT NULL,extracted TEXT NOT NULL,created INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS attachment_chat ON attachments(chat_id);
        CREATE TABLE IF NOT EXISTS summaries(chat_id TEXT PRIMARY KEY,content TEXT NOT NULL,through_id INTEGER NOT NULL,updated INTEGER NOT NULL);''');c.commit()

    @S.app.get('/assets/tex-svg.js')
    def math_asset():return FileResponse(S.BASE/'static/tex-svg.js',media_type='application/javascript')
    # Markdown→HTML 変換はサーバ側で行う。生 HTML・リンク・画像を無効化した無害化済み HTML だけを UI へ渡す。
    @S.app.post('/api/render')
    def render_markdown(p:dict):
        from studio.markdown import render_markdown as render
        return render(p)

    # サイズ上限＋1 バイトまで読んで超過判定する（無制限読み込み防止）。ファイル名はパス成分を落とし、抽出失敗は 400。
    # アップロード中に所属が変わる場合に備え、保存直前にプロジェクト所属を再確認する。
    @S.app.post('/api/chats/{id}/attachments')
    async def upload_attachment(id:str,request:Request,file:UploadFile=File(...),scope:str=Form('chat')):
        require_operation_switch(S.CONFIG, 'data.document_write')
        owner_scope=request_scope(request)
        if scope not in ('chat','project'):raise HTTPException(400,'Invalid scope')
        with closing(S.db()) as c:
            chat=S.get_chat(c,id,owner_scope)
            if scope=='project' and not chat['project_id']:raise HTTPException(400,'プロジェクトが必要です')
        name=Path((file.filename or 'file').replace('\\','/')).name[:200]
        raw=await file.read(MAX_UPLOAD+1)
        if len(raw)>MAX_UPLOAD:raise HTTPException(413,f'上限20MBを超えています: {name}（分割するか圧縮してください）')
        try:kind,extracted,body=await asyncio.to_thread(extract,name,raw)
        except Exception as e:raise HTTPException(400,f'抽出失敗（{name}）: {e}')
        if scope=='project' and kind=='image':raise HTTPException(400,'画像はチャット専用です')
        aid=uuid.uuid4().hex
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            # 抽出中に引き継がれた場合も、保存直前の所有確認で止める。
            ch=S.get_chat(c,id,owner_scope)
            if scope=='project' and not ch['project_id']:raise HTTPException(409,'所属が変更されました')
            if c.execute('SELECT count(*) FROM attachments WHERE chat_id=?',(id,)).fetchone()[0]>=50:raise HTTPException(409,'チャットあたり50ファイルまで')
            c.execute('INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?)',(aid,id,name,kind,scope,body,extracted,int(time.time())));c.commit()
        return {'id':aid,'name':name,'kind':kind,'scope':scope,'indexed_chars':len(extracted),'possibly_truncated':len(extracted)>=MAX_TEXT}

    # 参照可能範囲は「自チャットの添付＋同一プロジェクト・同一所有者の
    # 共有分」。ID 指定だけでは他チャット・他人の添付に触れない。
    # owner_scope 省略は内部呼び出し専用で、HTTP ハンドラは必ず渡す。
    def available(c,chat_id,owner_scope=None):
        if not chat_id:return []
        ch=S.get_chat(c,chat_id,owner_scope)
        return c.execute(
            'SELECT a.id,a.chat_id,a.name,a.kind,a.scope,'
            'length(a.extracted) AS indexed_chars FROM attachments a'
            ' JOIN chats ch ON ch.id=a.chat_id'
            ' WHERE a.chat_id=? OR (a.scope=\'project\''
            ' AND ch.project_id=? AND ch.project_id IS NOT NULL'
            ' AND ch.owner_id IS ?)'
            ' ORDER BY a.created DESC',
            (chat_id,ch['project_id'],ch['owner_id'])).fetchall()
    @S.app.get('/api/chats/{id}/attachments')
    def list_attachments(id:str,request:Request):
        require_operation_switch(S.CONFIG, 'data.document_read')
        with closing(S.db()) as c:rows=[dict(x) for x in S.available(c,id,request_scope(request))]
        # アップロード応答と同じ切り捨て判定を一覧にも付け、UI表示を揃える。
        for r in rows:r['possibly_truncated']=r['indexed_chars']>=MAX_TEXT
        return rows

    # PDF 描画は PDF_LOCK で直列化しスレッドで実行する（イベントループを塞がない）。解像度上限で巨大画像化を防ぐ。
    @S.app.post('/api/chats/{id}/attachments/{aid}/page-image')
    async def pdf_page_image(id:str,aid:str,p:PdfPage,request:Request):
        require_operation_switch(S.CONFIG, 'data.document_write')
        owner_scope=request_scope(request)
        with closing(S.db()) as c:
            if aid not in {r['id'] for r in S.available(c,id,owner_scope)}:raise HTTPException(404,'添付なし')
            r=c.execute('SELECT name,kind,body FROM attachments WHERE id=?',(aid,)).fetchone()
            if r['kind']!='pdf':raise HTTPException(400,'PDFのみ対応')
            name=Path(r['name']).stem+f'_p{p.page}.jpg';raw=r['body']
        def render():
            with PDF_LOCK:
                doc=pdfium.PdfDocument(raw)
                try:
                    if p.page>len(doc):raise ValueError('ページ番号が範囲外')
                    page=doc[p.page-1]
                    try:
                        w,h=page.get_size();bitmap=page.render(scale=min(3,2048/max(w,h)))
                        try:
                            img=bitmap.to_pil().convert('RGB');b=io.BytesIO();img.save(b,format='JPEG',quality=90);return b.getvalue()
                        finally:bitmap.close()
                    finally:page.close()
                finally:doc.close()
        try:body=await asyncio.to_thread(render)
        except Exception as e:raise HTTPException(400,'PDFページ画像化失敗: '+str(e))
        new=uuid.uuid4().hex
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            S.get_chat(c,id,owner_scope)
            if aid not in {r['id'] for r in S.available(c,id,owner_scope)}:raise HTTPException(409,'資料の所属が変更されました')
            if c.execute('SELECT count(*) FROM attachments WHERE chat_id=?',(id,)).fetchone()[0]>=50:raise HTTPException(409,'チャットあたり50ファイルまで')
            c.execute('INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?)',(new,id,name,'image','chat',body,'',int(time.time())));c.commit()
        return {'id':new,'name':name,'kind':'image','scope':'chat','indexed_chars':0}
    # ダウンロード前に参照範囲を再確認する。ファイル名は RFC 5987 形式でエンコードし、ヘッダ注入を防ぐ。
    @S.app.get('/api/chats/{id}/attachments/{aid}/download')
    def download_attachment(id:str,aid:str,request:Request):
        require_operation_switch(S.CONFIG, 'data.document_read')
        with closing(S.db()) as c:
            if aid not in {r['id'] for r in S.available(c,id,request_scope(request))}:raise HTTPException(404,'添付なし')
            r=c.execute('SELECT name,kind,body FROM attachments WHERE id=?',(aid,)).fetchone()
            name=(Path(r['name']).stem+'.jpg') if r['kind']=='image' else r['name']
            return Response(r['body'],media_type='application/octet-stream',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name,safe='')})
    @S.app.delete('/api/chats/{id}/attachments/{aid}')
    def remove_attachment(id:str,aid:str,request:Request):
        require_operation_switch(S.CONFIG, 'data.document_delete')
        owner_scope=request_scope(request)
        # 所有確認を推論中チェックより先に行い、他人のチャットの存在や
        # 生成中であることを漏らさない。削除は所有チャットに束縛する
        # （プロジェクト共有添付でも、所有チャット経由でだけ消せる）。
        with closing(S.db()) as c:S.get_chat(c,id,owner_scope)
        if S.lock.locked():raise HTTPException(409,'推論中')
        with closing(S.db()) as c:
            S.get_chat(c,id,owner_scope)
            if not c.execute('DELETE FROM attachments WHERE id=? AND chat_id=?',(aid,id)).rowcount:raise HTTPException(404,'添付なし、または所有チャットではありません')
            c.commit()
        return {'ok':True}


    # 指定された添付が参照範囲内か検証する関所。範囲外 ID が混ざれば 400 で落とす。
    def selected(c,p,owner_scope=None):
        rows=S.available(c,p.chat_id,owner_scope)
        ids=set(p.attachment_ids)
        if not ids.issubset({r['id'] for r in rows}):raise HTTPException(400,'添付ファイルが参照範囲外です')
        return rows,ids

    # 画像は最大 2 枚まで base64 化してモデルへ渡す（文脈・VRAM の圧迫防止）。
    def image_inputs(p,owner_scope=None):
        with closing(S.db()) as c:
            rows,ids=S.selected(c,p,owner_scope)
            images=[r for r in rows if r['id'] in ids and r['kind']=='image']
            if len(images)>2:raise ValueError('画像は一度に2枚まで')
            return [base64.b64encode(c.execute('SELECT body FROM attachments WHERE id=?',(r['id'],)).fetchone()[0]).decode() for r in images]

    def chosen_files(p,owner_scope=None):
        """この質問に付けた文書（画像は除く）を、付けた順の資料にする。"""
        if not p.attachment_ids:return []
        with closing(S.db()) as c:
            rows,_=S.selected(c,p,owner_scope);names={r['id']:r['name'] for r in rows if r['kind'] in ('text','pdf')}
            return [Material(names[i],c.execute('SELECT extracted FROM attachments WHERE id=?',(i,)).fetchone()[0],f'F{n}')
                    for n,i in enumerate((i for i in dict.fromkeys(p.attachment_ids) if i in names),1)]

    S.chosen_files = chosen_files
    S.math_asset = math_asset
    S.render_markdown = render_markdown
    S.upload_attachment = upload_attachment
    S.available = available
    S.list_attachments = list_attachments
    S.pdf_page_image = pdf_page_image
    S.download_attachment = download_attachment
    S.remove_attachment = remove_attachment
    S.selected = selected
    S.image_inputs = image_inputs
