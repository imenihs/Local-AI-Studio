# -*- coding: utf-8 -*-
"""監査ログの読み出し元をまとめる（マルチユーザー設計 §83、設計ID M-03）。

記録の置き場は、操作の性質に合わせて4つに分かれている。

- remote: 他PCの固定操作（runtime/remote-audit*.jsonl）
- settings: 設定の変更（runtime/remote-settings-audit*.jsonl）
- access: ログインと利用者の変更（DB の auth_audit）
- grants: 開発資源の割当と予約（DB の dev_grant_audit）

ここでは同じ項目名へそろえ、新しい順に1つの一覧として検索できるようにする。
読み取り専用で、どの記録も書き換えない。画面に出す日本語名もここで決め、
その言葉でも検索できるようにする。
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime

from .remote_ops import AuditLog, mask_secrets

SOURCES = {'access': 'ログイン・利用者', 'settings': '設定の変更',
           'grants': '資源の割当', 'remote': '他PCの操作'}
_LABELS = {
    'access': {
        'login': 'ログイン', 'logout': 'ログアウト',
        # 発行はもうできない（§123）。前の記録を読むために残す。
        'login_code_issued': 'ログインコードの発行',
        'ide_config_issued': 'VS Code の接続設定の受け取り',
        'connector_approved': '外部アプリの接続の許可',
        'connector_revoked': '外部アプリの接続の切断',
        'user_created': '利用者の追加', 'user_updated': '利用者の変更',
        'user_deleted': '利用者の削除',
        'primary_admin_changed': '消せない管理者の交代',
        'invitation_created': '招待の作成',
        'invitation_revoked': '招待の取り消し',
        'invitation_used': '招待の使用',
        'owner_assigned': 'データの引き継ぎ',
        'refusals_omitted': '拒否の記録の省略'},
    'settings': {
        'settings_saved': '共通設定の保存',
        'capabilities_saved': '操作の許可の保存',
        'backup_settings_saved': 'バックアップ設定の保存',
        'agent_registered': '他PCの登録', 'agent_revoked': '他PCの登録解除',
        'agent_renamed': '他PCの名前の変更',
        'guard_copied': '独立ガードの写しの更新'},
    'grants': {
        'replace': '割当の保存', 'issue_confirmation': '帰属確認の発行',
        'confirm_confirmation': '帰属の確認', 'reserve': 'ジョブの予約',
        'bind_job': '予約とジョブの結び付け', 'dispatch': 'ジョブの開始',
        'drain': '予約の終了待ち', 'release': '予約の解放',
        'expire_held': '未開始の予約の取り消し',
        'transfer': '持ち主の変更',
        'transfer_from': '持ち主の変更（渡した人）',
        'transfer_to': '持ち主の変更（受け取った人）'},
    'remote': {},
}


def _local(at):
    return datetime.fromtimestamp(at).astimezone().strftime(
        '%Y-%m-%dT%H:%M:%S%z')


def _entry(source, operation, **values):
    return {'source': source, 'operation': operation,
            'label': _LABELS[source].get(operation), **values}


def _remote(path, days):
    entries, corrupt, truncated = AuditLog(
        path, retention_days=days)._search_source()
    return [{**e, 'source': 'remote', 'label': None}
            for e in entries], corrupt, truncated


def _settings(path, days):
    entries, corrupt, truncated = AuditLog(
        path, retention_days=days)._search_source()
    rows = []
    for e in entries:
        summary = e.get('summary')
        detail = summary if isinstance(summary, str) or summary is None \
            else json.dumps(summary, ensure_ascii=False)
        rows.append(_entry(
            'settings', str(e.get('action')), ts=e.get('ts'),
            event='finished', status='succeeded', client=e.get('client'),
            # 検索にも使うので、比べる前に伏せる。
            detail=mask_secrets(detail)[:500] if detail else None))
    return rows, corrupt, truncated


def _access(audit, limit):
    found = audit.rows(limit + 1)
    rows = [_entry(
        'access', r['event'], ts=_local(r['at']),
        event='refused' if r['status'] == 'refused' else 'finished',
        status=r['status'], target=r['target'], actor=r['actor'],
        client=' '.join(x for x in (r['via'], r['client']) if x) or None,
        detail=r['detail']) for r in reversed(found[:limit])]
    return rows, 0, len(found) > limit


def _grants(db_factory, limit):
    with closing(db_factory()) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                         " AND name='dev_grant_audit'").fetchone():
            return [], 0, False
        names = dict(tuple(r) for r in c.execute(
            'SELECT user_id,username FROM auth_users'))
        found = [tuple(r) for r in c.execute(
            'SELECT at,actor_id,owner_id,operation,result_code,'
            'correlation_id FROM dev_grant_audit ORDER BY id DESC LIMIT ?',
            (limit + 1,))]

    def name(user_id):
        # 削除済みの利用者は、IDの先頭だけで見分けられるようにする。
        return names.get(user_id) or (
            '削除済み（%s）' % str(user_id)[:8] if user_id else None)

    rows = [_entry(
        'grants', op, ts=_local(at),
        event='finished' if code == 'OK' else 'refused',
        status='succeeded' if code == 'OK' else 'refused',
        target=name(owner), actor=name(actor), job_id=ref,
        detail=None if code == 'OK' else code)
        for at, actor, owner, op, code, ref in reversed(found[:limit])]
    return rows, 0, len(found) > limit


def _when(entry):
    """並べ替え用の時刻。読めない時刻は、最も古い扱いにする。"""
    text = str(entry.get('ts') or '')
    for form in ('%Y-%m-%dT%H:%M:%S%z', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(text, form).timestamp()
        except (ValueError, OverflowError, OSError):
            continue
    return 0.0


def collect(runtime, days, store=None, source=None):
    """選んだ種類の記録を、古い順の1つの AuditLog にまとめて返す。

    戻り値は (AuditLog, 壊れ行数, 古い記録を省いたか)。DBを読めないときは
    sqlite3.Error をそのまま上げる。読めない種類を黙って抜くと、記録が
    無いように見えるため。
    """
    limit = AuditLog.MAX_SEARCH_SCAN
    readers = {
        'remote': lambda: _remote(runtime / 'remote-audit.jsonl', days),
        'settings': lambda: _settings(
            runtime / 'remote-settings-audit.jsonl', days)}
    if store is not None:
        readers['access'] = lambda: _access(store.audit, limit)
        readers['grants'] = lambda: _grants(store.db_factory, limit)
    if source and source not in readers:
        raise sqlite3.OperationalError('no user store')
    merged, corrupt, truncated = [], 0, False
    for name in ([source] if source else readers):
        rows, bad, cut = readers[name]()
        merged += rows
        corrupt += bad
        truncated = truncated or cut
    merged.sort(key=_when)
    log = AuditLog(retention_days=days)
    log.entries = merged
    return log, corrupt, truncated
