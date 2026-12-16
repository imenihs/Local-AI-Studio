# -*- coding: utf-8 -*-
"""チャット単体のエクスポート／インポート形式（担当AR, 2026-12-17）。

全体バックアップ（studio/backup.py）は DB・設定ごと保全する管理者向けで、
チャット1件を別環境へ移したり Markdown で残したりする口が無かった。
ここは形式の生成・検証だけを担う純粋ロジックで、所有者判定と DB 書込みは
studio/chats_api.py 側の関所を通す。

形式（version 1）:
  {"format": "local-ai-studio/chat", "version": 1, "exported_at": ...,
   "app_version": ..., "chat": {"title": ..., "project_name": ...|null},
   "messages": [{"role": "user"|"assistant", "content": ...,
                 "attachments": [{"name": ..., "kind": ...}]}]}

- 添付の実体は含めない（名前と種別だけ）。読み込み時は復元されなかった
  ことを warnings で明示し、完全復元と誤認させない。
- プロジェクトは ID ではなく名前だけを記録する。別環境で ID は意味を
  持たず、他人のプロジェクト ID を持ち込む経路にもしないため。読み込み
  先のプロジェクト割当は、実行者が所有確認できる project_id を
  リクエスト側で明示した場合だけ行う。
- 未対応 version は黙って読まず明示エラーにする（将来形式を誤読して
  部分的に取り込むより安全側）。
"""
import re

EXPORT_FORMAT = 'local-ai-studio/chat'
EXPORT_VERSION = 1
MAX_MESSAGES = 2000
MAX_CONTENT_CHARS = 200000
MAX_TOTAL_CHARS = 4000000
MAX_TITLE_CHARS = 200
_ROLES = ('user', 'assistant')
# ファイル名に使えない文字と制御文字。ヘッダ注入（改行）もここで落とす。
_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


class TransferError(ValueError):
    """形式不正の明示エラー（API が 400 の detail としてそのまま出す）。"""


def build_export(title, project_name, messages, exported_at, app_version):
    """保存済みチャットから version 1 形式の dict を作る。"""
    return {
        'format': EXPORT_FORMAT,
        'version': EXPORT_VERSION,
        'exported_at': exported_at,
        'app_version': app_version,
        'chat': {'title': title or '新規チャット',
                 'project_name': project_name or None},
        'messages': [
            {'role': m['role'], 'content': m['content'] or '',
             'attachments': [{'name': a['name'], 'kind': a['kind']}
                             for a in m.get('attachments') or []]}
            for m in messages],
    }


def render_markdown(payload):
    """エクスポート dict を人が読める Markdown にする。

    本文はそのまま出す（書き出し先で読むための文書であり、再取り込み
    形式ではない。再取り込みは JSON 側だけが担う）。
    """
    chat = payload['chat']
    lines = ['# ' + ' '.join((chat['title'] or '新規チャット').split()), '']
    meta = ['書き出し: ' + str(payload.get('exported_at') or '')]
    if chat.get('project_name'):
        meta.append('プロジェクト: ' + chat['project_name'])
    meta.append('添付ファイルの実体は含まれていません（名前のみ記録）。')
    lines += ['> ' + ' / '.join(meta), '']
    for m in payload['messages']:
        lines.append('## ' + ('あなた' if m['role'] == 'user' else 'AI'))
        lines.append('')
        lines.append(m['content'] or '')
        for a in m.get('attachments') or []:
            lines.append('')
            lines.append('添付: ' + str(a.get('name') or ''))
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def export_filename(title, fmt):
    """タイトルから安全なダウンロードファイル名を作る。"""
    name = _UNSAFE_FILENAME.sub('_', ' '.join((title or '').split()))
    name = name.strip(' .')[:60].rstrip(' .') or 'chat'
    return name + ('.md' if fmt == 'markdown' else '.json')


def parse_import(payload):
    """インポート JSON を検証し、取り込み内容と警告を返す。

    不正は TransferError。検証を通った分だけを返し、呼び出し側は
    単一トランザクションで書くため部分取り込みは起きない。
    """
    if not isinstance(payload, dict):
        raise TransferError('チャットのJSONオブジェクトを指定してください')
    if payload.get('format') != EXPORT_FORMAT:
        raise TransferError(
            '対応していない形式です（Local AI Studioのチャット書き出し'
            'JSONを選んでください）')
    version = payload.get('version')
    if version != EXPORT_VERSION:
        raise TransferError(
            f'未対応の書き出しバージョンです: {version!r}'
            f'（この版が読めるのは version {EXPORT_VERSION} のみ）')
    chat = payload.get('chat')
    if chat is not None and not isinstance(chat, dict):
        raise TransferError('chat はオブジェクトで指定してください')
    chat = chat or {}
    title = chat.get('title')
    if title is not None and not isinstance(title, str):
        raise TransferError('chat.title は文字列で指定してください')
    project_id = payload.get('project_id')
    if project_id is not None and (
            not isinstance(project_id, str) or len(project_id) > 200):
        raise TransferError('project_id は文字列で指定してください')
    raw = payload.get('messages')
    if not isinstance(raw, list):
        raise TransferError('messages は配列で指定してください')
    if len(raw) > MAX_MESSAGES:
        raise TransferError(
            f'発言が多すぎます（{len(raw)}件、上限{MAX_MESSAGES}件）')
    messages, total, attachment_count = [], 0, 0
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise TransferError(f'{i}件目の発言がオブジェクトではありません')
        role = item.get('role')
        if role not in _ROLES:
            raise TransferError(
                f'{i}件目の発言の role が不正です: {role!r}'
                '（user / assistant のみ）')
        content = item.get('content')
        if not isinstance(content, str):
            raise TransferError(f'{i}件目の発言の content は文字列です')
        if len(content) > MAX_CONTENT_CHARS:
            raise TransferError(
                f'{i}件目の発言が長すぎます'
                f'（{len(content)}文字、上限{MAX_CONTENT_CHARS}文字）')
        total += len(content)
        if total > MAX_TOTAL_CHARS:
            raise TransferError(
                f'本文の合計が大きすぎます（上限{MAX_TOTAL_CHARS}文字）')
        attachments = item.get('attachments') or []
        if not isinstance(attachments, list):
            raise TransferError(f'{i}件目の attachments は配列です')
        attachment_count += len(attachments)
        messages.append({'role': role, 'content': content})
    warnings = []
    if attachment_count:
        warnings.append(
            f'添付ファイル{attachment_count}件は実体を含まないため'
            '復元されませんでした（本文と添付名の記録のみ）')
    project_name = chat.get('project_name')
    if project_name and not project_id:
        warnings.append(
            f'プロジェクト「{project_name}」への割当は復元されず、'
            '未分類で読み込みました')
    return {'title': title, 'project_id': project_id or None,
            'messages': messages, 'warnings': warnings}
