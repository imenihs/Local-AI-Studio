# -*- coding: utf-8 -*-
"""ユーザー別ローカル開発資源割当の基盤（実行権限とは別）。

登録済みの資源IDと実体パスを両方束縛する。名前の付け替え、
親子ディレクトリ・別名による別ユーザーの資源共有を禁止する。
解除はアクセス許可の失効のみ。資源の帰属履歴を消さず、別所有者へ
再割当しない。既存ファイルの整理を伴う安全な移管は別工程とする。
このモジュールは割当と読取認可の基盤であり、OSサンドボックスではない。
"""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import secrets
import time
import uuid

from studio.os_identity import (
    OsIdentityError, composite_identity, identity_path)


class ResourceGrantError(ValueError):
    """割当・予約の拒否。codeは公開分類で、内部状態やパスを含めない。"""

    def __init__(self, message, code='GRANT_CONFLICT'):
        super().__init__(message)
        self.code = code


def _overlap(a, b):
    # 複合識別（パス+OS実体digest）のパス部分で重なりを判定する。
    a, b = Path(identity_path(a)), Path(identity_path(b))
    return a == b or a in b.parents or b in a.parents


class WorkspaceGrants:
    def __init__(self, db, base, config):
        self.db, self.base, self.config = db, Path(base).resolve(), config
        with closing(db()) as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute("""CREATE TABLE IF NOT EXISTS dev_workspace_grants(
                workspace TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                root_identity TEXT NOT NULL
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS dev_workspace_grants_owner "
                      "ON dev_workspace_grants(owner_id)")
            # 旧候補の履歴は同一名・パスの複数所有者を保持できなかった。
            # 既存履歴を保全して主キーを移行し、競合を上書きしない。
            info = c.execute("PRAGMA table_info(dev_workspace_claim_history)").fetchall()
            migrate = bool(info) and not any(row[1] == 'owner_id' and row[5] for row in info)
            if migrate:
                c.execute("ALTER TABLE dev_workspace_claim_history RENAME TO dev_workspace_claim_history_old")
            c.execute("""CREATE TABLE IF NOT EXISTS dev_workspace_claim_history(
                workspace TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                root_identity TEXT NOT NULL,
                PRIMARY KEY(workspace, owner_id, root_identity)
            )""")
            if migrate:
                c.execute("""INSERT INTO dev_workspace_claim_history
                    SELECT workspace, owner_id, root_identity FROM dev_workspace_claim_history_old""")
                c.execute("DROP TABLE dev_workspace_claim_history_old")
            c.execute("CREATE INDEX IF NOT EXISTS dev_workspace_claim_owner "
                      "ON dev_workspace_claim_history(owner_id)")
            # 第2段階基盤: revision・監査・予約を割当と同じDB境界に置く。
            # 実行入口は開かず、予約は隔離fixtureでの検証用内部基盤とする。
            c.execute("""CREATE TABLE IF NOT EXISTS dev_grant_revisions(
                owner_id TEXT PRIMARY KEY, revision INTEGER NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS dev_grant_audit(
                id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
                actor_id TEXT, owner_id TEXT, operation TEXT NOT NULL,
                result_code TEXT NOT NULL, correlation_id TEXT)""")
            c.execute("""CREATE TABLE IF NOT EXISTS dev_resource_reservations(
                reservation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                workspace TEXT NOT NULL, root_identity TEXT NOT NULL,
                grant_revision INTEGER NOT NULL, operation_id TEXT NOT NULL,
                state TEXT NOT NULL, generation INTEGER NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL,
                UNIQUE(owner_id, operation_id, workspace))""")
            c.execute("CREATE INDEX IF NOT EXISTS dev_reservation_state "
                      "ON dev_resource_reservations(state)")
            # 予約と実ジョブの所有者付き束縛。ジョブ投入と同一txで確定する。
            c.execute("""CREATE TABLE IF NOT EXISTS dev_reservation_jobs(
                reservation_id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE,
                owner_id TEXT NOT NULL, created REAL NOT NULL)""")
            # 初回帰属確認: 短命確認IDのハッシュだけを保存する。
            c.execute("""CREATE TABLE IF NOT EXISTS dev_grant_confirmations(
                id_hash TEXT PRIMARY KEY, actor_id TEXT NOT NULL,
                owner_id TEXT NOT NULL, workspace TEXT NOT NULL,
                root_identity TEXT NOT NULL, config_generation TEXT NOT NULL,
                revision INTEGER NOT NULL, expires REAL NOT NULL,
                confirmed_at REAL)""")
            # 初回移行のみ有効割当を履歴へ保全する。通常起動時は不整合を隠さない。
            if not info or migrate:
                c.execute("""INSERT OR IGNORE INTO dev_workspace_claim_history
                    (workspace, owner_id, root_identity)
                    SELECT workspace, owner_id, root_identity FROM dev_workspace_grants""")
            c.commit()

    def _root(self, name):
        roots = self.config.get('development', {}).get('workspaces', {})
        if not isinstance(name, str) or not isinstance(roots, dict) or name not in roots:
            raise ResourceGrantError('ワークスペースが登録されていません')
        if name in ('self', 'project'):
            raise ResourceGrantError('Studio本体は監督専用です')
        value = roots[name]
        if not isinstance(value, str) or not value:
            raise ResourceGrantError('ワークスペースのパスが不正です')
        try:
            p = Path(value)
            root = (p if p.is_absolute() else self.base / p).resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ResourceGrantError('ワークスペースを確定できません') from exc
        if not root.is_dir() or _overlap(root, self.base.parent):
            raise ResourceGrantError('Studio本体・親子領域は割当できません')
        # OS実体識別（volume+FileId・祖先・Git共通領域）を束縛する。
        # 識別不能・junction等のリンク越境はfail closedで拒否する。
        # 旧形式（パスだけ）の帰属履歴とは一致せず再確認が必要になる。
        try:
            return composite_identity(root)
        except OsIdentityError as exc:
            raise ResourceGrantError(
                'OS実体を識別できないため割当できません') from exc

    def available(self):
        """管理面の登録済み資源一覧。秘密や実体パスを返さない。"""
        roots = self.config.get('development', {}).get('workspaces', {})
        names = []
        for name in sorted(roots) if isinstance(roots, dict) else ():
            try:
                self._root(name)
            except ResourceGrantError:
                continue
            names.append(name)
        return names

    @staticmethod
    def _claims(c):
        return c.execute(
            "SELECT workspace,owner_id,root_identity FROM dev_workspace_claim_history "
            "UNION SELECT workspace,owner_id,root_identity FROM dev_workspace_grants"
        ).fetchall()

    @staticmethod
    def _conflicts(claims, owner, name, root):
        return any(other != owner and (name == existing or _overlap(root, identity))
                   for existing, other, identity in claims)

    def _state(self, c, owner, name, identity, claims):
        if not c.execute(
                "SELECT 1 FROM dev_workspace_claim_history WHERE workspace=? AND owner_id=? AND root_identity=?",
                (name, owner, identity)).fetchone():
            return 'history_missing'
        if self._conflicts(claims, owner, name, identity):
            return 'ownership_conflict'
        try:
            if self._root(name) != identity:
                return 'root_changed'
        except ResourceGrantError:
            return 'root_unavailable'
        return 'active'

    def diagnostics(self):
        """管理面専用。呼出側で認可し、資源名と状態だけを返す。"""
        with closing(self.db()) as c:
            c.execute('BEGIN')
            claims = self._claims(c)
            rows = c.execute("SELECT workspace,owner_id,root_identity FROM dev_workspace_grants ORDER BY workspace").fetchall()
            result = {name: self._state(c, owner, name, identity, claims)
                      for name, owner, identity in rows}
            active_names = set(result)
            for name, owner, identity in claims:
                if name not in active_names and self._conflicts(claims, owner, name, identity):
                    result[name] = 'ownership_conflict'
            return [{'workspace': name, 'state': result[name]} for name in sorted(result)]

    @staticmethod
    def _require_transaction(c):
        # 呼出側が開始したトランザクションを必須とする。
        # 書込時の BEGIN IMMEDIATE は呼出側の責任（in_transactionでは
        # ロック種別まで判別できない）。内部処理では確定・解放しない。
        if not c.in_transaction:
            raise ResourceGrantError('呼出側のトランザクションが必要です')

    def _list_in_tx(self, c, owner_id):
        self._require_transaction(c)
        if not isinstance(owner_id, str) or not owner_id:
            return []
        claims = self._claims(c)
        rows = c.execute(
            "SELECT workspace,root_identity FROM dev_workspace_grants "
            "WHERE owner_id=? ORDER BY workspace", (owner_id,)).fetchall()
        return [name for name, identity in rows
                if self._state(c, owner_id, name, identity, claims) == 'active']

    def list_for(self, owner_id):
        if not isinstance(owner_id, str) or not owner_id:
            return []
        with closing(self.db()) as c:
            c.execute('BEGIN')
            return self._list_in_tx(c, owner_id)

    def require(self, owner_id, name):
        """不整合・未割当・実体変更は同じ拒否。OS隔離の代替ではない。"""
        if not isinstance(owner_id, str) or not owner_id or not isinstance(name, str):
            raise ResourceGrantError('ワークスペースの利用許可がありません')
        with closing(self.db()) as c:
            c.execute('BEGIN')
            return self._require_in_tx(c, owner_id, name)

    def _require_in_tx(self, c, owner_id, name):
        self._require_transaction(c)
        if not isinstance(owner_id, str) or not owner_id or not isinstance(name, str):
            raise ResourceGrantError('ワークスペースの利用許可がありません')
        row = c.execute(
            "SELECT owner_id,root_identity FROM dev_workspace_grants "
            "WHERE workspace=?", (name,)).fetchone()
        if (row is None or row[0] != owner_id
                or self._state(c, owner_id, name, row[1], self._claims(c)) != 'active'):
            raise ResourceGrantError('ワークスペースの利用許可がありません')
        return Path(identity_path(row[1]))

    def replace(self, owner_id, names):
        """管理者から検証済みの不変IDを受け、割当全体を原子的に更新する。

        認証・利用者の存在確認・実行中の失効処理は呼出側で実施する。
        解除しても帰属履歴を残す。別所有者への移管や既存内容の消去は行わない。
        """
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                result = self._replace_in_tx(c, owner_id, names)
                c.commit()
                return result
            except BaseException:
                c.rollback()
                raise

    def _replace_in_tx(self, c, owner_id, names, require_claim=False):
        """呼出側のBEGIN IMMEDIATE内で置換する。例外時は呼出側が全体をrollback。

        接続を開かず、commit/rollback/closeもしない。応答用一覧は
        同じ接続から取得し、呼出側はcommit成功後にのみ返すこと。
        """
        self._require_transaction(c)
        if not isinstance(owner_id, str) or not owner_id:
            raise ResourceGrantError('ユーザーIDが不正です')
        if (not isinstance(names, list) or len(names) > 100
                or any(not isinstance(n, str) for n in names)
                or len(set(names)) != len(names)):
            raise ResourceGrantError('重複のないワークスペース一覧が必要です')
        wanted = {name: self._root(name) for name in names}
        claims = self._claims(c)
        current = dict(c.execute(
            "SELECT workspace,root_identity FROM dev_workspace_grants WHERE owner_id=?",
            (owner_id,)).fetchall())
        # 同名だけでなく、不整合割当の旧実体と現在の登録先の両方を
        # 検査する。別名・親子パスへの付け替えで解除確認を迂回させない。
        invalid = []
        for existing, previous in current.items():
            if self._state(c, owner_id, existing, previous, claims) == 'active':
                continue
            try:
                registered = self._root(existing)
            except ResourceGrantError:
                registered = None
            invalid.append((existing, previous, registered))
        for name, identity in wanted.items():
            if self._conflicts(claims, owner_id, name, identity):
                raise ResourceGrantError('別ユーザーの帰属履歴と重複します')
            if any(name == existing or _overlap(identity, previous)
                   or (registered is not None and _overlap(identity, registered))
                   for existing, previous, registered in invalid):
                raise ResourceGrantError('有効割当の帰属が不整合です。解除して確認してください')
        if require_claim:
            # 管理API経由の新規付与は、初回帰属確認済みのclaim必須。
            # PUT内で自動確認しない（設計§6.3）。
            for name, identity in wanted.items():
                if name in current:
                    continue
                if not c.execute(
                        'SELECT 1 FROM dev_workspace_claim_history '
                        'WHERE workspace=? AND owner_id=? AND root_identity=?',
                        (name, owner_id, identity)).fetchone():
                    raise ResourceGrantError(
                        '初回帰属確認が必要です', 'GRANT_CONFLICT')
        # 解除は許可するが、現在の帰属も保存し、競合履歴を消さない。
        c.executemany("""INSERT OR IGNORE INTO dev_workspace_claim_history
            (workspace, owner_id, root_identity) VALUES (?,?,?)""",
            [(name, owner_id, identity) for name, identity in current.items()]
            + [(name, owner_id, identity) for name, identity in wanted.items()])
        c.execute("DELETE FROM dev_workspace_grants WHERE owner_id=?",
                  (owner_id,))
        c.executemany("INSERT INTO dev_workspace_grants VALUES (?,?,?)",
                      [(name, owner_id, identity)
                       for name, identity in wanted.items()])
        return self._list_in_tx(c, owner_id)

    # --- 第2段階: revision・監査・予約の内部基盤（実行入口は開かない） ---
    @staticmethod
    def _revision_in_tx(c, owner_id):
        row = c.execute("SELECT revision FROM dev_grant_revisions WHERE owner_id=?",
                        (owner_id,)).fetchone()
        return row[0] if row else 0

    def revision_for(self, owner_id):
        with closing(self.db()) as c:
            c.execute('BEGIN')
            return self._revision_in_tx(c, owner_id)

    @staticmethod
    def _audit_in_tx(c, actor_id, owner_id, operation, result_code,
                     correlation_id=None):
        # 成功監査は業務tx内。秘密・パス・内容は記録しない。
        c.execute("INSERT INTO dev_grant_audit"
                  "(at,actor_id,owner_id,operation,result_code,correlation_id)"
                  " VALUES (?,?,?,?,?,?)",
                  (time.time(), actor_id, owner_id, operation, result_code,
                   correlation_id))

    def record_denial_audit(self, actor_id, owner_id, operation, result_code,
                            correlation_id=None):
        """拒否監査は業務rollback後の独立tx。失敗しても拒否自体は維持する。"""
        try:
            with closing(self.db()) as c:
                c.execute('BEGIN IMMEDIATE')
                self._audit_in_tx(c, actor_id, owner_id, operation,
                                  result_code, correlation_id)
                c.commit()
            return True
        except Exception:
            return False

    def _active_reservations_in_tx(self, c):
        return c.execute(
            "SELECT reservation_id,owner_id,workspace,root_identity,state "
            "FROM dev_resource_reservations WHERE state!='released'").fetchall()

    def replace_with_revision(self, owner_id, names, expected_revision,
                              actor_id=None, correlation_id=None,
                              require_claim=False):
        """期待revision付き全置換。予約中の解除は409相当で全体を拒否する。

        同一集合で正常なら変更なし（revision不変）。成功時のみrevision+1と
        成功監査を同一txで確定する。初回帰属確認APIは未接続のため、
        この内部関数は管理API公開の前提条件を満たさない。
        """
        if not isinstance(expected_revision, int) or expected_revision < 0:
            raise ResourceGrantError('revisionが不正です', 'REVISION_CONFLICT')
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                current_revision = self._revision_in_tx(c, owner_id)
                if current_revision != expected_revision:
                    raise ResourceGrantError('revisionが競合しています',
                                             'REVISION_CONFLICT')
                current = set(self._list_in_tx(c, owner_id))
                # 不整合割当を含む同一集合は成功扱いしない（解除のみ許可）。
                raw = {row[0] for row in c.execute(
                    "SELECT workspace FROM dev_workspace_grants WHERE owner_id=?",
                    (owner_id,)).fetchall()}
                if isinstance(names, list) and set(names) == current == raw:
                    c.rollback()
                    return {'workspaces': sorted(current),
                            'revision': current_revision, 'changed': False}
                removed = raw - set(names) if isinstance(names, list) else set()
                if removed:
                    busy = [row for row in self._active_reservations_in_tx(c)
                            if row[1] == owner_id and row[2] in removed]
                    if busy:
                        raise ResourceGrantError('利用予約中の資源は解除できません',
                                                 'RESOURCE_BUSY')
                result = self._replace_in_tx(c, owner_id, names,
                                             require_claim=require_claim)
                new_revision = current_revision + 1
                c.execute("INSERT INTO dev_grant_revisions VALUES (?,?) "
                          "ON CONFLICT(owner_id) DO UPDATE SET revision=excluded.revision",
                          (owner_id, new_revision))
                self._audit_in_tx(c, actor_id, owner_id, 'replace', 'OK',
                                  correlation_id)
                c.commit()
                return {'workspaces': result, 'revision': new_revision,
                        'changed': True}
            except BaseException:
                c.rollback()
                raise

    def _config_generation(self):
        roots = self.config.get('development', {}).get('workspaces', {})
        raw = json.dumps(roots, sort_keys=True, ensure_ascii=False,
                         default=str)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def issue_confirmation(self, actor_id, owner_id, name, ttl=300):
        """初回帰属確認IDを発行する。確認自体は割当しない。"""
        if not actor_id or not owner_id or not isinstance(name, str):
            raise ResourceGrantError('確認対象が不正です', 'GRANT_CONFLICT')
        identity = self._root(name)
        confirmation_id = secrets.token_urlsafe(32)
        expires = time.time() + max(30, min(int(ttl), 900))
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                claims = self._claims(c)
                if self._conflicts(claims, owner_id, name, identity):
                    raise ResourceGrantError(
                        '別ユーザーの帰属履歴と重複します', 'GRANT_CONFLICT')
                if c.execute(
                        'SELECT 1 FROM dev_workspace_claim_history '
                        'WHERE workspace=? AND owner_id=? AND root_identity=?',
                        (name, owner_id, identity)).fetchone():
                    raise ResourceGrantError(
                        '既に帰属確認済みです', 'GRANT_CONFLICT')
                revision = self._revision_in_tx(c, owner_id)
                c.execute(
                    'INSERT INTO dev_grant_confirmations VALUES '
                    '(?,?,?,?,?,?,?,?,NULL)',
                    (hashlib.sha256(confirmation_id.encode()).hexdigest(),
                     actor_id, owner_id, name, identity,
                     self._config_generation(), revision, expires))
                self._audit_in_tx(c, actor_id, owner_id,
                                  'issue_confirmation', 'OK')
                c.commit()
            except BaseException:
                c.rollback()
                raise
        return {'confirmation_id': confirmation_id, 'workspace': name,
                'owner_id': owner_id, 'revision': revision,
                'expires_at': expires}

    def confirm_confirmation(self, actor_id, confirmation_id):
        """明示確定。claim・成功監査・revision+1を同一txで確定する。"""
        if not actor_id or not isinstance(confirmation_id, str) \
                or not confirmation_id:
            raise ResourceGrantError('確認IDが不正です', 'GRANT_CONFLICT')
        id_hash = hashlib.sha256(confirmation_id.encode()).hexdigest()
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                row = c.execute(
                    'SELECT actor_id,owner_id,workspace,root_identity,'
                    'config_generation,revision,expires,confirmed_at '
                    'FROM dev_grant_confirmations WHERE id_hash=?',
                    (id_hash,)).fetchone()
                if row is None or row[0] != actor_id or row[7] is not None \
                        or row[6] < time.time():
                    raise ResourceGrantError(
                        '確認IDが無効か期限切れです', 'GRANT_CONFLICT')
                owner_id, name, identity = row[1], row[2], row[3]
                if self._root(name) != identity \
                        or self._config_generation() != row[4] \
                        or self._revision_in_tx(c, owner_id) != row[5]:
                    raise ResourceGrantError(
                        '確認後に状態が変わっています', 'REVISION_CONFLICT')
                if self._conflicts(self._claims(c), owner_id, name, identity):
                    raise ResourceGrantError(
                        '別ユーザーの帰属履歴と重複します', 'GRANT_CONFLICT')
                c.execute(
                    'INSERT OR IGNORE INTO dev_workspace_claim_history '
                    'VALUES (?,?,?)', (name, owner_id, identity))
                c.execute(
                    'UPDATE dev_grant_confirmations SET confirmed_at=? '
                    'WHERE id_hash=?', (time.time(), id_hash))
                new_revision = row[5] + 1
                c.execute(
                    'INSERT INTO dev_grant_revisions VALUES (?,?) '
                    'ON CONFLICT(owner_id) DO UPDATE '
                    'SET revision=excluded.revision',
                    (owner_id, new_revision))
                self._audit_in_tx(c, actor_id, owner_id,
                                  'confirm_confirmation', 'OK')
                c.commit()
            except BaseException:
                c.rollback()
                raise
        return {'workspace': name, 'owner_id': owner_id,
                'revision': new_revision, 'confirmed': True}

    def reserve(self, owner_id, names, operation_id):
        """held予約を排他的に確保する。実行開始の許可ではない。"""
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                made = self._reserve_in_tx(c, owner_id, names, operation_id)
                c.commit()
                return made
            except BaseException:
                c.rollback()
                raise

    def _reserve_in_tx(self, c, owner_id, names, operation_id):
        """呼び出し側tx内で予約する。commit/rollbackは呼び出し側の責任。

        ジョブ行・冪等キー・束縛と同一txで確定させるための内部口。
        同一owner・同一operation_idの再送は既存予約を返し、二重確保しない。
        別owner・別名・親子を含む実体重なりは全体を拒否する。
        """
        self._require_transaction(c)
        if not isinstance(operation_id, str) or not operation_id:
            raise ResourceGrantError('操作IDが不正です', 'GRANT_CONFLICT')
        if (not isinstance(names, list) or not names
                or any(not isinstance(n, str) for n in names)
                or len(set(names)) != len(names)):
            raise ResourceGrantError('重複のない資源一覧が必要です',
                                     'GRANT_CONFLICT')
        existing = c.execute(
            "SELECT reservation_id,workspace,state FROM "
            "dev_resource_reservations WHERE owner_id=? AND operation_id=?",
            (owner_id, operation_id)).fetchall()
        if existing:
            if {row[1] for row in existing} != set(names):
                raise ResourceGrantError(
                    '同じ操作IDで異なる要求です', 'GRANT_CONFLICT')
            return [{'reservation_id': r[0], 'workspace': r[1],
                     'state': r[2]} for r in existing]
        roots = {}
        for name in names:
            self._require_in_tx(c, owner_id, name)
            roots[name] = self._root(name)
        for _rid, _owner, _ws, identity, _state in \
                self._active_reservations_in_tx(c):
            if any(_overlap(root, identity) for root in roots.values()):
                raise ResourceGrantError('資源は利用予約中です',
                                         'RESOURCE_BUSY')
        revision = self._revision_in_tx(c, owner_id)
        now = time.time()
        made = []
        for name in names:
            rid = uuid.uuid4().hex
            c.execute("INSERT INTO dev_resource_reservations VALUES "
                      "(?,?,?,?,?,?,?,?,?,?)",
                      (rid, owner_id, name, roots[name], revision,
                       operation_id, 'held', 1, now, now))
            made.append({'reservation_id': rid, 'workspace': name,
                         'state': 'held'})
        self._audit_in_tx(c, owner_id, owner_id, 'reserve', 'OK',
                          operation_id)
        return made

    def bind_job_in_tx(self, c, owner_id, reservations, job_id):
        """予約とジョブを所有者付きで束縛する（呼び出し側tx内）。"""
        self._require_transaction(c)
        if not owner_id or not job_id or not reservations:
            raise ResourceGrantError('束縛条件が不正です', 'GRANT_CONFLICT')
        for item in reservations:
            row = c.execute(
                "SELECT owner_id,state FROM dev_resource_reservations "
                "WHERE reservation_id=?", (item['reservation_id'],)).fetchone()
            if row is None or row[0] != owner_id or row[1] != 'held':
                raise ResourceGrantError('予約を束縛できません',
                                         'RESOURCE_BUSY')
            c.execute("INSERT INTO dev_reservation_jobs VALUES (?,?,?,?)",
                      (item['reservation_id'], job_id, owner_id, time.time()))
        self._audit_in_tx(c, owner_id, owner_id, 'bind_job', 'OK', job_id)

    def reservation_for_job(self, job_id):
        with closing(self.db()) as c:
            rows = c.execute(
                "SELECT r.reservation_id,r.owner_id,r.workspace,r.state,"
                "r.generation FROM dev_reservation_jobs b "
                "JOIN dev_resource_reservations r "
                "ON r.reservation_id=b.reservation_id WHERE b.job_id=?",
                (job_id,)).fetchall()
        return [{'reservation_id': r[0], 'owner_id': r[1],
                 'workspace': r[2], 'state': r[3], 'generation': r[4]}
                for r in rows]

    def _claim_job_in_tx(self, c, job_id):
        """ジョブclaimと同時に束縛予約をheld→runningへ進める。

        束縛が無ければ何もしない（共有監督経路）。束縛があるのに
        heldでなければ例外とし、呼び出し側txごとrollbackさせる。
        現行割当も再照合し、解除済み資源では実行開始させない。
        """
        self._require_transaction(c)
        rows = c.execute(
            "SELECT r.reservation_id,r.owner_id,r.workspace,r.state "
            "FROM dev_reservation_jobs b JOIN dev_resource_reservations r "
            "ON r.reservation_id=b.reservation_id WHERE b.job_id=?",
            (job_id,)).fetchall()
        for rid, owner_id, workspace, state in rows:
            if state != 'held':
                raise ResourceGrantError('予約状態が一致しません',
                                         'RESOURCE_BUSY')
            self._require_in_tx(c, owner_id, workspace)
            cur = c.execute(
                "UPDATE dev_resource_reservations SET state='running',"
                "updated=? WHERE reservation_id=? AND state='held'",
                (time.time(), rid))
            if cur.rowcount != 1:
                raise ResourceGrantError('予約状態が一致しません',
                                         'RESOURCE_BUSY')
            self._audit_in_tx(c, owner_id, owner_id, 'dispatch', 'OK', job_id)
        return len(rows)

    def _job_terminal_in_tx(self, c, job_id):
        """ジョブ終端時に束縛予約を後始末状態へ進める（解放はしない）。

        heldはclaimとdispatchが原子的なため未起動が確定しており解放できる。
        runningは終了証拠が別途揃うまでdrainingで保持する。
        """
        self._require_transaction(c)
        rows = c.execute(
            "SELECT r.reservation_id,r.owner_id,r.state "
            "FROM dev_reservation_jobs b JOIN dev_resource_reservations r "
            "ON r.reservation_id=b.reservation_id WHERE b.job_id=?",
            (job_id,)).fetchall()
        for rid, owner_id, state in rows:
            if state == 'held':
                target, operation = 'released', 'expire_held'
            elif state == 'running':
                target, operation = 'draining', 'drain'
            else:
                continue
            c.execute(
                "UPDATE dev_resource_reservations SET state=?,updated=? "
                "WHERE reservation_id=? AND state=?",
                (target, time.time(), rid, state))
            self._audit_in_tx(c, owner_id, owner_id, operation, 'OK', job_id)

    def reconcile_restart(self):
        """再起動時の終了照合。勝手に再開・解放しない。

        queued/runningジョブはinterruptedへ明示する。束縛予約は
        queued+held（未起動確定）のみ解放し、running系は終了証拠が
        揃うまでdrainingで保持する。束縛のないrunning予約も
        終了を照合できないためdrainingへ倒す。held単独は保持する。
        """
        summary = {'interrupted_jobs': 0, 'released_held': 0,
                   'draining': 0, 'held_kept': 0}
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                tables = {r[0] for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if 'dev_resource_reservations' not in tables:
                    # 接続ごとに消える一時DB等では照合対象自体がない。
                    c.rollback()
                    return summary
                if 'dev_jobs' in tables and \
                        'dev_reservation_jobs' in tables:
                    bound = c.execute(
                        "SELECT b.reservation_id,b.owner_id,b.job_id,"
                        "r.state,j.status FROM dev_reservation_jobs b "
                        "JOIN dev_resource_reservations r "
                        "ON r.reservation_id=b.reservation_id "
                        "JOIN dev_jobs j ON j.id=b.job_id "
                        "WHERE j.status IN ('queued','running')").fetchall()
                    cur = c.execute(
                        "UPDATE dev_jobs SET status='interrupted',"
                        "stage='interrupted',"
                        "error='Server restarted before completion',updated=? "
                        "WHERE status IN ('queued','running')",
                        (time.time(),))
                    summary['interrupted_jobs'] = cur.rowcount
                    if 'agent_steps' in tables:
                        c.execute(
                            "UPDATE agent_steps SET status='interrupted',"
                            "elapsed=max(0,?-created) WHERE status='running'",
                            (time.time(),))
                    for rid, owner_id, job_id, state, job_status in bound:
                        if job_status == 'queued' and state == 'held':
                            target, operation = 'released', 'expire_held'
                            summary['released_held'] += 1
                        elif state in ('held', 'running'):
                            target, operation = 'draining', 'drain'
                            summary['draining'] += 1
                        else:
                            continue
                        c.execute(
                            "UPDATE dev_resource_reservations SET state=?,"
                            "updated=? WHERE reservation_id=? AND state=?",
                            (target, time.time(), rid, state))
                        self._audit_in_tx(c, owner_id, owner_id, operation,
                                          'OK', job_id)
                orphans = c.execute(
                    "SELECT reservation_id,owner_id FROM "
                    "dev_resource_reservations WHERE state='running' AND "
                    "reservation_id NOT IN "
                    "(SELECT reservation_id FROM dev_reservation_jobs)"
                ).fetchall()
                for rid, owner_id in orphans:
                    c.execute(
                        "UPDATE dev_resource_reservations SET "
                        "state='draining',updated=? WHERE reservation_id=? "
                        "AND state='running'", (time.time(), rid))
                    self._audit_in_tx(c, owner_id, owner_id, 'drain', 'OK',
                                      rid)
                    summary['draining'] += 1
                summary['held_kept'] = c.execute(
                    "SELECT count(*) FROM dev_resource_reservations "
                    "WHERE state='held'").fetchone()[0]
                c.commit()
                return summary
            except BaseException:
                c.rollback()
                raise

    def _transition(self, reservation_id, generation, from_states, to_state,
                    operation):
        # 世代一致のCAS。旧世代・遅延通知では状態を進められない。
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                marks = ','.join('?' * len(from_states))
                cur = c.execute(
                    f"UPDATE dev_resource_reservations SET state=?,updated=? "
                    f"WHERE reservation_id=? AND generation=? AND state IN ({marks})",
                    (to_state, time.time(), reservation_id, generation,
                     *from_states))
                if cur.rowcount != 1:
                    raise ResourceGrantError('予約状態が一致しません',
                                             'RESOURCE_BUSY')
                row = c.execute("SELECT owner_id,operation_id FROM "
                                "dev_resource_reservations WHERE reservation_id=?",
                                (reservation_id,)).fetchone()
                self._audit_in_tx(c, row[0], row[0], operation, 'OK', row[1])
                c.commit()
                return {'reservation_id': reservation_id, 'state': to_state}
            except BaseException:
                c.rollback()
                raise

    def dispatch(self, reservation_id, generation=1):
        """held→running。現行割当が有効な場合のみ（隔離成立の代替ではない）。"""
        with closing(self.db()) as c:
            c.execute('BEGIN')
            row = c.execute("SELECT owner_id,workspace FROM "
                            "dev_resource_reservations WHERE reservation_id=?",
                            (reservation_id,)).fetchone()
            if row is None:
                raise ResourceGrantError('予約がありません', 'RESOURCE_BUSY')
            self._require_in_tx(c, row[0], row[1])
        return self._transition(reservation_id, generation, ('held',),
                                'running', 'dispatch')

    def begin_drain(self, reservation_id, generation=1):
        return self._transition(reservation_id, generation,
                                ('held', 'running'), 'draining', 'drain')

    def release(self, reservation_id, generation=1, *, evidence=None):
        """終了証拠が揃った場合のみ解放する。

        evidenceは信頼監督（ProcessTreeGuard.evidence等）が返す辞書で、
        complete=True（所属・子孫包含・全終了照会・結果回収）必須。
        PID・完了通知・期限切れ・真偽値だけでは解放しない。
        """
        if not isinstance(evidence, dict) \
                or evidence.get('complete') is not True \
                or evidence.get('result_collected') is not True:
            raise ResourceGrantError('終了証拠がありません', 'RESOURCE_BUSY')
        return self._transition(
            reservation_id, generation, ('held', 'running', 'draining'),
            'released', 'release')

    def expire_held(self, reservation_id, generation=1, *,
                    not_dispatched=False):
        """未起動を確認できたheldだけを解放する。runningは対象外。"""
        if not_dispatched is not True:
            raise ResourceGrantError('未起動が確認できません', 'RESOURCE_BUSY')
        return self._transition(reservation_id, generation, ('held',),
                                'released', 'expire_held')
