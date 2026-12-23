# -*- coding: utf-8 -*-
"""ユーザ管理ローカルCLI（設計ID R: user_auth.pyから機能分割）。

設置PC上で実行し、パスワードは対話入力のみ受ける。Web UI/MCPからは
到達できないローカル管理経路で、最後の管理者の復旧もここだけが行う。
"""
import argparse
import getpass
import sqlite3
from pathlib import Path

from .access_audit import LOCAL_CLI, WRITE_FAILED
from .user_auth import ROLES, UserAuthError, UserStore


def _cli(argv=None):
    """ローカル管理 CLI。設置PC上で実行し、パスワードは対話入力のみ受ける。"""
    parser = argparse.ArgumentParser(
        description='Local AI Studio ユーザ管理（ローカル実行専用）')
    parser.add_argument('--db', type=Path,
                        default=Path(__file__).resolve().parent.parent
                        / 'chats.sqlite3')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('add')
    add.add_argument('username')
    add.add_argument('--role', choices=ROLES, default='chat')
    sub.add_parser('list')
    role = sub.add_parser('set-role')
    role.add_argument('username')
    role.add_argument('role', choices=ROLES)
    for name in ('disable', 'enable', 'delete', 'reset-password'):
        cmd = sub.add_parser(name)
        cmd.add_argument('username')
    # データ所有者の引き継ぎ（ローカル管理のみ。自動割り当てはしない）。
    assign = sub.add_parser(
        'assign-owner',
        help='指定チャット/プロジェクトをユーザへ引き継ぐ'
             '（プロジェクト指定時は中のチャットも一緒に移る）')
    assign.add_argument('username')
    assign.add_argument('--chat', action='append', default=[],
                        help='チャットID（複数指定可）')
    assign.add_argument('--project', action='append', default=[],
                        help='プロジェクトID（複数指定可）')
    unowned = sub.add_parser(
        'assign-unowned',
        help='所有者なし（移行前の既存データ等）だけをユーザへ割り当てる')
    unowned.add_argument('username')
    unowned.add_argument('--chats', action='store_true')
    unowned.add_argument('--projects', action='store_true')
    args = parser.parse_args(argv)

    def factory():
        conn = sqlite3.connect(args.db, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    store = UserStore(factory)
    # 所有者列（chats/projects.owner_id）が無い旧 DB でも引き継げるよう、
    # チャット DB の冪等な移行を先に通す。
    from .storage import initialize_chat_db
    initialize_chat_db(factory)
    try:
        if args.command == 'add':
            password = getpass.getpass('パスワード: ')
            if password != getpass.getpass('パスワード（確認）: '):
                parser.error('パスワードが一致しません')
            print(store.create_user(args.username, password, args.role,
                                    by=LOCAL_CLI))
        elif args.command == 'list':
            for user in store.list_users():
                print(user)
        elif args.command == 'set-role':
            print(store.update_user(args.username, role=args.role,
                                    by=LOCAL_CLI))
        elif args.command == 'disable':
            print(store.update_user(args.username, disabled=True,
                                    by=LOCAL_CLI))
        elif args.command == 'enable':
            print(store.update_user(args.username, disabled=False,
                                    by=LOCAL_CLI))
        elif args.command == 'delete':
            print(store.delete_user(args.username, by=LOCAL_CLI))
        elif args.command in ('assign-owner', 'assign-unowned'):
            from .ownership import (OwnershipError, assign_owner,
                                    assign_unowned)
            try:
                if args.command == 'assign-owner':
                    print(assign_owner(factory, args.username,
                                       chat_ids=args.chat,
                                       project_ids=args.project,
                                       by=LOCAL_CLI))
                else:
                    print(assign_unowned(factory, args.username,
                                         chats=args.chats,
                                         projects=args.projects,
                                         by=LOCAL_CLI))
            except OwnershipError as e:
                parser.error(str(e))
        elif args.command == 'reset-password':
            password = getpass.getpass('新しいパスワード: ')
            if password != getpass.getpass('新しいパスワード（確認）: '):
                parser.error('パスワードが一致しません')
            print(store.update_user(args.username, password=password,
                                    by=LOCAL_CLI))
    except UserAuthError as e:
        parser.error(str(e))
    except sqlite3.Error as e:
        # 変更と記録は同じトランザクションなので、どちらも残っていない。
        parser.error(f'{WRITE_FAILED}（{e}）')
    return 0

