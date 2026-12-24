# -*- coding: utf-8 -*-
"""資源割当の確認・予約・再起動照合（R-02機能分割）。

割当そのものと読取認可は resource_grants.WorkspaceGrants が持ち、
ここは確認発行から予約の確定・失効・再起動時の照合までを
mixinとして提供する。状態は WorkspaceGrants 側が所有する。
"""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import secrets
import sqlite3
import time
import uuid

from studio.job_work import booted_at, process_gone, process_tag
from studio.os_identity import identity_path


# 割当では奪えない。行き止まりにしないため、使う操作の名前を入れる。
TAKEN = ('ほかの人に割り当てたことのある資源です。'
         '「持ち主を変える」で渡してください')


class ResourceGrantError(ValueError):
    """割当・予約の拒否。codeは公開分類で、内部状態やパスを含めない。"""

    def __init__(self, message, code='GRANT_CONFLICT'):
        super().__init__(message)
        self.code = code


def _overlap(a, b):
    # 複合識別（パス+OS実体digest）のパス部分で重なりを判定する。
    a, b = Path(identity_path(a)), Path(identity_path(b))
    return a == b or a in b.parents or b in a.parents


class WorkspaceGrantsReservationMixin:
    """WorkspaceGrantsへ組み込む確認・予約系メソッド群（状態は持たない）。"""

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
                        TAKEN, 'GRANT_CONFLICT')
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
                        TAKEN, 'GRANT_CONFLICT')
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

    @staticmethod
    def _init_runs(c):
        # どの Studio が動かしたか。contained は、その Studio が落ちたときに
        # プロセスも必ず一緒に終わる形（Job Object）だったか。
        c.execute('CREATE TABLE IF NOT EXISTS dev_reservation_runs('
                  'reservation_id TEXT PRIMARY KEY, runner TEXT NOT NULL,'
                  ' contained INTEGER NOT NULL)')

    def mark_uncontained(self, job_id):
        """Studio が落ちても残り得るプロセスを始める前に、記録しておく。"""
        with closing(self.db()) as c:
            c.execute('UPDATE dev_reservation_runs SET contained=0 WHERE '
                      'reservation_id IN (SELECT reservation_id FROM '
                      'dev_reservation_jobs WHERE job_id=?)', (job_id,))
            c.commit()

    def finish_job(self, job_id):
        """処理が全部終わったジョブの予約を解放する（§94）。

        呼ぶのは JobWork だけ。書けなければ終了待ちのまま残り、次に
        Studio を起動したときに照合する。
        """
        try:
            with closing(self.db()) as c:
                c.execute('BEGIN IMMEDIATE')
                for rid, owner in c.execute(
                        'SELECT r.reservation_id,r.owner_id FROM '
                        'dev_reservation_jobs b JOIN dev_resource_reservations'
                        ' r ON r.reservation_id=b.reservation_id JOIN dev_jobs'
                        " j ON j.id=b.job_id WHERE b.job_id=? AND r.state IN"
                        " ('running','draining') AND j.status NOT IN"
                        " ('queued','running')", (job_id,)).fetchall():
                    self._release_in_tx(c, rid, owner, job_id)
                c.commit()
        except sqlite3.Error:
            return

    def _release_in_tx(self, c, rid, owner, correlation_id):
        c.execute("UPDATE dev_resource_reservations SET state='released',"
                  'updated=? WHERE reservation_id=?', (time.time(), rid))
        self._audit_in_tx(c, owner, owner, 'release', 'OK', correlation_id)

    def _release_ended_in_tx(self, c):
        """前の Studio が残した予約のうち、終わったと確かめられるものを解放する。

        動かした Studio が終わっていて、プロセスも一緒に終わる形だったか、
        その後にPCが起動し直されていること。どちらも言えなければ残す。
        """
        boot = None
        for rid, owner, created, runner, contained, job in c.execute(
                'SELECT r.reservation_id,r.owner_id,r.created,n.runner,'
                'n.contained,b.job_id FROM dev_resource_reservations r LEFT '
                'JOIN dev_reservation_runs n ON n.reservation_id='
                'r.reservation_id LEFT JOIN dev_reservation_jobs b ON '
                'b.reservation_id=r.reservation_id WHERE '
                "r.state='draining'").fetchall():
            if runner is not None and not process_gone(runner):
                continue
            if not contained:
                boot = booted_at() if boot is None else boot
                # 時計のずれで、起動の前後を取り違えないだけの間を取る。
                if boot is None or created > boot - 60:
                    continue
            self._release_in_tx(c, rid, owner, job)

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
        self._release_ended_in_tx(c)
        roots = {}
        for name in names:
            self._require_in_tx(c, owner_id, name)
            roots[name] = self._root(name)
        for _rid, _owner, _ws, identity, _state in \
                self._active_reservations_in_tx(c):
            if any(_overlap(root, identity) for root in roots.values()):
                raise ResourceGrantError('この対象では、別のジョブが終わっていません。終わってから、もう一度行ってください',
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
            c.execute('INSERT OR REPLACE INTO dev_reservation_runs'
                      '(reservation_id,runner,contained) VALUES (?,?,1)',
                      (rid, process_tag()))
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
        揃うまでdrainingで保持し、最後に証拠を照合する。束縛のないrunning予約も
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
                self._release_ended_in_tx(c)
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
