"""結果受領・キャンセル・参照。

役割: 最初の結果を正とする冪等な結果記録、キャンセル要求の伝達、
ジョブ参照。失効済みエージェントでも既存leaseの結果だけは終端化
するために受け付ける（実行済みか不明なジョブを残さないため）。
参照時にも期限切れ・上限到達分を確定し、非終端のまま残さない。
"""
import json
import time

from .protocol import (JOB_STATUSES, MAX_RESULT_BYTES, AgentError, _canonical,
                       normalize_result)
from .queue import READING, READING_DAYS


class ResultsMixin:
    """AgentServer に組み込む結果・参照まわりのメソッド群。"""

    # -- 結果受領・キャンセル -------------------------------------------------
    def _owned_job(self, agent_id, job_id, lease_id=None):
        row = self._job_row(job_id)
        if row is None or row['agent_id'] != agent_id:
            raise AgentError('not_found', 'unknown job: ' + str(job_id))
        if lease_id is not None and row['lease_id'] is not None \
                and row['lease_id'] != lease_id \
                and row['status'] in ('leased', 'running') \
                and (row['lease_expires_at'] or 0) > self._now():
            raise AgentError('conflict', 'stale lease')
        return row

    def report_result(self, agent_id, job_id, result, lease_id=None):
        """結果を受領する。最初の結果が正となり、再報告は既存結果を返す（冪等）。

        失効済みエージェントでも、既にlease済み（leased/running）ジョブの
        結果記録だけは受け付けて終端化する。失効を理由に結果を捨てると
        実行済みか不明なジョブが非終端のまま残るためである。未leaseの
        ジョブへの報告は従来どおり拒否し、新規貸出・投入・heartbeatの
        失効拒否も維持する。
        """
        with self._cond:
            agent = self._agent_row(agent_id)
            if agent is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            revoked = agent['revoked_at'] is not None
            row = self._owned_job(agent_id, job_id, lease_id)
            if revoked and not row['result_json'] \
                    and row['status'] not in ('leased', 'running'):
                raise AgentError('rejected', 'agent is revoked')
            if row['result_json']:
                job = self._job_dict(row, include_result=True)
                job['duplicate'] = True
                return job
            normalized = normalize_result(row['operation'], result)
            if len(_canonical(normalized).encode('utf-8')) > MAX_RESULT_BYTES:
                raise AgentError('rejected', 'result too large')
            now = self._now()
            if normalized['ok']:
                status = 'done'
            elif normalized['error']['kind'] == 'cancelled':
                status = 'cancelled'
            else:
                status = 'failed'
            self._db.execute(
                'UPDATE agent_jobs SET status=?, result_json=?, lease_id=NULL,'
                ' lease_expires_at=NULL, updated_at=? WHERE job_id=?',
                (status, _canonical(normalized), now, job_id))
            if not revoked:
                # 失効後の結果記録は生存確認として扱わない。
                self._db.execute(
                    'UPDATE agents SET last_seen_at=? WHERE agent_id=?',
                    (now, agent_id))
            self._db.commit()
            self._cond.notify_all()
            job = self._job_dict(self._job_row(job_id), include_result=True)
            job['duplicate'] = False
            return job

    def job_agent_id(self, job_id):
        """§65: job_idの所有agent_id。未知ジョブはNone。"""
        with self._lock:
            row = self._job_row(job_id)
        return row['agent_id'] if row is not None else None

    def request_cancel(self, job_id):
        """キャンセル要求。pending は即時 cancelled、実行中はフラグで伝達する。"""
        now = self._now()
        with self._cond:
            row = self._job_row(job_id)
            if row is None:
                raise AgentError('not_found', 'unknown job: ' + str(job_id))
            if row['status'] == 'pending':
                result = {'operation': row['operation'], 'ok': False, 'data': {},
                          'error': {'kind': 'cancelled',
                                    'message': 'cancelled before delivery'}}
                self._db.execute(
                    "UPDATE agent_jobs SET status='cancelled', cancel_requested=1,"
                    ' result_json=?, updated_at=? WHERE job_id=?',
                    (_canonical(result), now, job_id))
            elif row['status'] in ('leased', 'running'):
                self._db.execute(
                    'UPDATE agent_jobs SET cancel_requested=1, updated_at=?'
                    ' WHERE job_id=?', (now, job_id))
            self._db.commit()
            self._cond.notify_all()
            return self._job_dict(self._job_row(job_id), include_result=True)

    # -- 参照 -----------------------------------------------------------------
    def get_job(self, job_id):
        with self._lock:
            # 参照時にも期限切れ上限到達分を確定し、非終端のまま残さない。
            self._expire_locked(self._now())
            self._sweep_exhausted_locked(self._now())
            row = self._job_row(job_id)
            if row is None:
                raise AgentError('not_found', 'unknown job: ' + str(job_id))
            return self._job_dict(row, include_result=True)

    def get_result(self, operation_id):
        """操作IDによる冪等性参照。結果があれば返し、なければ None。"""
        with self._lock:
            row = self._db.execute(
                'SELECT result_json FROM agent_jobs WHERE operation_id=?',
                (str(operation_id),)).fetchone()
        if row is None or not row['result_json']:
            return None
        return json.loads(row['result_json'])

    def wait_result(self, job_id, seconds):
        """結果が出るか、時間が来るまで待つ。時間が来たら途中の状態を返す。"""
        deadline = time.monotonic() + seconds
        with self._cond:
            while True:
                job = self.get_job(job_id)
                remaining = deadline - time.monotonic()
                if job['status'] in ('done', 'failed', 'cancelled') \
                        or remaining <= 0:
                    return job
                self._cond.wait(timeout=min(1, remaining))

    def forget_reading(self, job_id):
        """受け取った読取の中身を消す。読んだソースの写しを溜めない（§131）。

        時間切れの後に届いた分も消す。ほかのチャットがまだ受け取っていない
        結果に触れないよう、10分たったものだけにする。
        """
        like = READING + '%'
        empty = _canonical({'ok': True, 'data': {}, 'error': None})
        with self._lock:
            self._db.execute(
                "UPDATE agent_jobs SET result_json=?, args_json='{}'"
                ' WHERE operation_id LIKE ? AND (job_id=? OR updated_at<?)'
                ' AND result_json IS NOT NULL AND result_json!=?',
                (empty, like, job_id, self._now() - 600, empty))
            self._db.execute(
                'DELETE FROM agent_jobs WHERE operation_id LIKE ?'
                ' AND result_json IS NOT NULL AND updated_at<?',
                (like, self._now() - READING_DAYS * 86400))
            self._db.commit()

    def busy(self, agent_id):
        """対象PCが、ほかの操作を動かしているか。"""
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM agent_jobs WHERE agent_id=? AND status='running'"
                ' AND operation_id NOT LIKE ? LIMIT 1',
                (agent_id, READING + '%')).fetchone() is not None

    def list_jobs(self, agent_id=None, status=None, limit=100):
        query = 'SELECT * FROM agent_jobs WHERE operation_id NOT LIKE ?'
        params = [READING + '%']
        if agent_id:
            query += ' AND agent_id=?'
            params.append(agent_id)
        if status:
            if status not in JOB_STATUSES:
                raise AgentError('rejected', 'unknown status: ' + str(status))
            query += ' AND status=?'
            params.append(status)
        query += ' ORDER BY created_at DESC LIMIT ?'
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            self._expire_locked(self._now())
            self._sweep_exhausted_locked(self._now())
            rows = self._db.execute(query, params).fetchall()
        return [self._job_dict(row, include_result=True) for row in rows]
