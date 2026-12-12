# SQLite接続の共通生成と、チャットDBの初期化・軽微な移行。
"""Shared SQLite connection factory."""
import sqlite3
# 行を辞書風に読めるRow形式で返し、ロック競合時は短時間待ってから失敗させる。
def open_db(base):
    c=sqlite3.connect(base/'chats.sqlite3',timeout=10);c.row_factory=sqlite3.Row;return c

from contextlib import closing
# 空白を畳んで表示用タイトルを整え、空なら既定名に落とす。
def normalize_chat_title(text, max_length=None):
    title=' '.join((text or '').split())
    if max_length is not None:title=title[:max_length].rstrip()
    return title or '新規チャット'

# テーブル・索引は無ければ作る冪等な初期化。既存DBには不足列だけを追加する。
# 既存タイトルの正規化もここで済ませ、表示側で毎回整形しなくてよいようにする。
def initialize_chat_db(db):
    with closing(db()) as c:
        c.executescript('CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY,title TEXT,updated TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,chat_id TEXT,role TEXT,content TEXT);'); c.commit()
        c.execute('CREATE INDEX IF NOT EXISTS messages_chat_id_id ON messages(chat_id,id)')
        c.executescript("CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT NOT NULL,rules TEXT NOT NULL DEFAULT ''); CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS links(target TEXT,source TEXT,PRIMARY KEY(target,source));")
        if 'project_id' not in [r['name'] for r in c.execute('PRAGMA table_info(chats)')]:c.execute('ALTER TABLE chats ADD COLUMN project_id TEXT')
        for row in c.execute('SELECT id,title FROM chats').fetchall():
            title=normalize_chat_title(row['title'])
            if title!=row['title']:c.execute('UPDATE chats SET title=? WHERE id=?',(title,row['id']))
        c.commit()
