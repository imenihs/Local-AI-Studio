"""SQLite永続化の土台と再起動復旧。

役割: 行の取得・dict化と、再起動後の状態復旧、attempts上限到達
ジョブの確定。実行済みか不明なジョブを無限に再貸出しないことが
安全上の要点であり、復旧・上限判定はここに集約する。
各メソッドは AgentServer のロック保持を前提とするものを含む。
"""
import json

from .protocol import _canonical


class StorageMixin:
    """AgentServer に組み込む永続化・復旧まわりのメソッド群。"""

    # -- 内部 ------------------------------------------------------------
    def _recover(self):
        """再起動後の状態復旧。結果記録済みは確定状態へ、期限切れleaseは再貸出可能へ。"""
        now = self._now()
        rows = self._db.execute(
            "SELECT job_id, operation, status, result_json, lease_expires_at,"
            " attempts FROM agent_jobs"
            " WHERE status IN ('leased','running','pending')").fetchall()
        for row in rows:
            if row['result_json']:
                result = json.loads(row['result_json'])
                status = 'done' if result.get('ok') else 'failed'
                self._db.execute(
                    'UPDATE agent_jobs SET status=?, lease_id=NULL,'
                    ' lease_expires_at=NULL, updated_at=? WHERE job_id=?',
                    (status, now, row['job_id']))
            elif row['attempts'] >= self.max_attempts and (
                    row['status'] == 'pending'
                    or (row['lease_expires_at'] or 0) <= now):
                # 上限到達済みは再起動後も再貸出せず、実行済みか不明として確定。
                self._fail_exhausted_locked(row, now)
            elif row['status'] in ('leased', 'running') and \
                    (row['lease_expires_at'] or 0) <= now:
                # 実行済みかどうかは不明。操作IDの冪等性（クライアント側の
                # 実行記録＋サーバー側の結果記録）で重複実行を防ぐ前提で
                # 再貸出可能に戻す。
                self._db.execute(
                    "UPDATE agent_jobs SET status='pending', lease_id=NULL,"
                    ' lease_expires_at=NULL, updated_at=? WHERE job_id=?',
                    (now, row['job_id']))
        self._db.commit()

    def _fail_exhausted_locked(self, row, now):
        """attempts上限到達ジョブを failed(unknown) で確定する（要ロック保持）。

        leaseが期限切れになるたび再貸出すると、実行済みか分からない操作を
        無限に繰り返す恐れがあるため、ここで打ち切る。結果が後から届く前に
        確定した場合はその結果は duplicate として扱われる。
        """
        result = {'operation': row['operation'], 'ok': False, 'data': {},
                  'error': {'kind': 'unknown',
                            'message': 'lease expired after %d attempt(s); '
                                       'whether the operation was executed '
                                       'is unknown; not re-leased'
                                       % self.max_attempts}}
        self._db.execute(
            "UPDATE agent_jobs SET status='failed', result_json=?,"
            ' lease_id=NULL, lease_expires_at=NULL, updated_at=?'
            ' WHERE job_id=? AND result_json IS NULL',
            (_canonical(result), now, row['job_id']))

    def _sweep_exhausted_locked(self, now, agent_id=None):
        """期限切れかつattempts上限到達のジョブを確定する（要ロック保持）。"""
        query = ("SELECT job_id, operation FROM agent_jobs"
                 " WHERE result_json IS NULL AND attempts>=?"
                 " AND (status='pending'"
                 "      OR (status IN ('leased','running')"
                 '          AND lease_expires_at<=?))')
        params = [self.max_attempts, now]
        if agent_id is not None:
            query += ' AND agent_id=?'
            params.append(agent_id)
        rows = self._db.execute(query, params).fetchall()
        for row in rows:
            self._fail_exhausted_locked(row, now)
        if rows:
            self._db.commit()
        return len(rows)

    def _agent_row(self, agent_id):
        return self._db.execute(
            'SELECT * FROM agents WHERE agent_id=?', (agent_id,)).fetchone()

    def _job_row(self, job_id):
        return self._db.execute(
            'SELECT * FROM agent_jobs WHERE job_id=?', (job_id,)).fetchone()

    @staticmethod
    def _job_dict(row, include_result=False):
        job = {
            'job_id': row['job_id'],
            'operation_id': row['operation_id'],
            'agent_id': row['agent_id'],
            'operation': row['operation'],
            'args': json.loads(row['args_json']),
            'status': row['status'],
            'attempts': row['attempts'],
            'cancel_requested': bool(row['cancel_requested']),
            'lease_id': row['lease_id'],
            'lease_expires_at': row['lease_expires_at'],
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
        }
        if include_result:
            job['result'] = json.loads(row['result_json']) if row['result_json'] else None
        return job
