# -*- coding: utf-8 -*-
"""SQLite 接続の共通生成と、チャット DB の初期化・冪等な移行。"""
import sqlite3
from contextlib import closing

from . import chat_versions


def open_db(base):
    # 行を辞書風に読める Row 形式で返し、ロック競合時は短時間待ってから
    # 失敗させる（中継プロセスも同じ DB の auth_* を読むため）。
    conn = sqlite3.connect(base / 'chats.sqlite3', timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_chat_title(text, max_length=None):
    # 空白を畳んで表示用タイトルを整え、空なら既定名に落とす。
    title = ' '.join((text or '').split())
    if max_length is not None:
        title = title[:max_length].rstrip()
    return title or '新規チャット'


def _ensure_column(c, table, column, declaration):
    # 既存 DB への列追加。既にあれば何もしない（冪等）。
    columns = [r['name'] for r in c.execute(f'PRAGMA table_info({table})')]
    if columns and column not in columns:
        c.execute(f'ALTER TABLE {table} ADD COLUMN {column} {declaration}')


def initialize_chat_db(db):
    """テーブル・索引は無ければ作る冪等な初期化。既存 DB には不足列だけ足す。

    owner_id は所有者分離（studio/ownership.py）用の不変ユーザ ID。
    既存行は NULL（所有者なし）のまま残し、勝手に誰かへ割り当てない。
    所有者なしデータは admin／共有資格だけが見られる。
    """
    with closing(db()) as c:
        c.executescript(
            'CREATE TABLE IF NOT EXISTS chats('
            ' id TEXT PRIMARY KEY, title TEXT,'
            ' updated TEXT DEFAULT CURRENT_TIMESTAMP,'
            ' project_id TEXT, owner_id TEXT);'
            'CREATE TABLE IF NOT EXISTS messages('
            ' id INTEGER PRIMARY KEY, chat_id TEXT, role TEXT, content TEXT);'
            'CREATE TABLE IF NOT EXISTS projects('
            ' id TEXT PRIMARY KEY, name TEXT NOT NULL,'
            " rules TEXT NOT NULL DEFAULT '', owner_id TEXT);"
            'CREATE TABLE IF NOT EXISTS settings('
            ' key TEXT PRIMARY KEY, value TEXT NOT NULL);'
            'CREATE TABLE IF NOT EXISTS links('
            ' target TEXT, source TEXT, PRIMARY KEY(target, source));')
        _ensure_column(c, 'chats', 'project_id', 'TEXT')
        _ensure_column(c, 'chats', 'owner_id', 'TEXT')
        _ensure_column(c, 'projects', 'owner_id', 'TEXT')
        c.execute('CREATE INDEX IF NOT EXISTS messages_chat_id_id'
                  ' ON messages(chat_id, id)')
        chat_versions.prepare(c)
        c.execute('CREATE INDEX IF NOT EXISTS chats_owner_id'
                  ' ON chats(owner_id)')
        c.execute('CREATE INDEX IF NOT EXISTS projects_owner_id'
                  ' ON projects(owner_id)')
        # 既存タイトルの正規化もここで済ませ、表示側で毎回整形しなくて
        # よいようにする。
        for row in c.execute('SELECT id, title FROM chats').fetchall():
            title = normalize_chat_title(row['title'])
            if title != row['title']:
                c.execute('UPDATE chats SET title=? WHERE id=?',
                          (title, row['id']))
        c.commit()
