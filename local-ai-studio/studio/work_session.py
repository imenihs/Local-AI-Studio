# 共通作業セッション第一・第二スライス（設計ID B/T）。
# 既存の委任セッションを壊さず、作業の最小記録と親子リンクを足す層。
# 証拠は実操作結果の参照だけを登録し、モデルの生成文を証拠にしない。
"""Common work session minimal records (first slice)."""
import json, os, threading, time, uuid
from pathlib import Path

WORK_SESSION_KEEP = 200
# 状態は確定設計の語彙に寄せる。委任側の complete は completed へ写す。
STATUS_MAP = {'complete': 'completed', 'partial': 'partial',
              'budget_exceeded': 'budget_exhausted',
              'model_idle': 'interrupted', 'waiting_resource': 'waiting_resource',
              'format_error': 'failed', 'cancelled': 'cancelled',
              'failed': 'failed', 'running': 'running', 'rejected': 'partial',
              'interrupted': 'interrupted'}


def evidence_from_manifest(manifest_files):
    """供給ファイルの実取得参照だけを証拠として取り出す。

    本文やモデル生成文は含めない。パス・SHA・供給範囲・切り捨て有無だけ。
    """
    out = []
    for f in manifest_files or []:
        if not isinstance(f, dict) or not f.get('path'):
            continue
        out.append({'kind': 'file_read', 'path': f['path'],
                    'sha256': f.get('sha256'),
                    'range': f.get('supplied_range') or f.get('range'),
                    'truncated': bool(f.get('truncated')),
                    'supplied': bool(f.get('supplied')),
                    'via': f.get('via') or 'initial'})
    return out


class WorkSessionStore:
    """作業セッションの永続記録。runtime配下JSON、直近200件。"""

    _locks = {}
    _locks_guard = threading.Lock()

    def __init__(self, path):
        self.path = Path(path)
        # 委任記録と同じく、読み取り→変更→保存を同一パス単位で
        # 直列化する（§31。プロセス内ロック、単一サーバ運用が前提）。
        key = str(self.path.resolve()) if self.path.parent.exists() else str(self.path)
        with WorkSessionStore._locks_guard:
            self._lock = WorkSessionStore._locks.setdefault(
                key, threading.RLock())

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, sessions):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / (
            '.%s.%d.%d.%s.tmp' % (self.path.name, os.getpid(),
                                   threading.get_ident(),
                                   uuid.uuid4().hex[:8]))
        try:
            tmp.write_text(json.dumps(sessions[-WORK_SESSION_KEEP:],
                                      ensure_ascii=False), encoding='utf-8')
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def create(self, record):
        with self._lock:
            record = dict(record)
            record.setdefault('work_session_id', uuid.uuid4().hex[:16])
            record.setdefault('created_at', time.time())
            record.setdefault('updated_at', record['created_at'])
            record.setdefault('status', 'running')
            record.setdefault('delegation_ids', [])
            record.setdefault('job_ids', [])
            record.setdefault('evidence_refs', [])
            record.setdefault('checkpoint', {})
            sessions = self._load()
            sessions.append(record)
            self._save(sessions)
            return record

    def get(self, work_session_id):
        for s in self._load():
            if s.get('work_session_id') == work_session_id:
                return s
        return None

    def descendants(self, work_session_id):
        """対象を根とする子孫作業セッションを親子リンクでたどる。"""
        sessions = self._load()
        by_parent = {}
        for s in sessions:
            by_parent.setdefault(s.get('parent_work_session_id'), []).append(s)
        out, seen, queue = [], {work_session_id}, [work_session_id]
        while queue:
            current = queue.pop(0)
            for child in by_parent.get(current, []):
                cid = child.get('work_session_id')
                if cid and cid not in seen:
                    seen.add(cid)
                    out.append(child)
                    queue.append(cid)
        return out

    def get_aggregated(self, work_session_id):
        """対象と子孫の実取得証拠参照を重複なく統合して返す。

        証拠は実取得ファイルの参照だけであり、モデルの生成文は含めない。
        同一参照（種別・パス・SHA・範囲・供給状態・取得経路）は1件に除く。
        """
        found = self.get(work_session_id)
        if found is None:
            return None
        children = self.descendants(work_session_id)
        aggregated, seen = [], set()
        for record in [found] + children:
            for ref in record.get('evidence_refs') or []:
                if not isinstance(ref, dict):
                    continue
                rng = ref.get('range')
                key = (ref.get('kind'), ref.get('path'), ref.get('sha256'),
                       tuple(rng) if isinstance(rng, list) else rng,
                       bool(ref.get('supplied')), bool(ref.get('truncated')),
                       ref.get('via'))
                if key not in seen:
                    seen.add(key)
                    aggregated.append(ref)
        result = dict(found)
        result['descendant_work_session_ids'] = [
            c.get('work_session_id') for c in children]
        result['aggregated_evidence_refs'] = aggregated
        result['aggregated_evidence_count'] = len(aggregated)
        # 専門委任の親子状態（B/T、DESIGN_RECORD §26）: 親が子の
        # 状態・到達点・証拠件数を一覧できる要約と状態別件数。
        # 子の生成文は含めず、記録済みの状態と参照件数だけを返す。
        summaries = []
        status_counts = {}
        for child in children:
            status = child.get('status')
            status_counts[status] = status_counts.get(status, 0) + 1
            checkpoint = child.get('checkpoint') or {}
            summaries.append({
                'work_session_id': child.get('work_session_id'),
                'parent_work_session_id': child.get('parent_work_session_id'),
                'status': status,
                'role': child.get('role'),
                'model': child.get('model'),
                'goal': child.get('goal'),
                'delegation_ids': child.get('delegation_ids') or [],
                'evidence_count': len(child.get('evidence_refs') or []),
                'unconfirmed_count': len(checkpoint.get('unconfirmed') or []),
                'delegation_link': child.get('delegation_link'),
                'created_at': child.get('created_at'),
                'updated_at': child.get('updated_at'),
            })
        result['child_summaries'] = summaries
        result['child_status_counts'] = status_counts
        return result

    def list(self, limit=20, status=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be an integer in 1..100')
        sessions = self._load()
        if status is not None:
            sessions = [s for s in sessions if s.get('status') == status]
        out = []
        for s in reversed(sessions[-limit:]):
            out.append({
                'work_session_id': s.get('work_session_id'),
                'status': s.get('status'), 'goal': s.get('goal'),
                'workspace': s.get('workspace'),
                'parent_work_session_id': s.get('parent_work_session_id'),
                'delegation_ids': s.get('delegation_ids') or [],
                'job_ids': s.get('job_ids') or [],
                'evidence_count': len(s.get('evidence_refs') or []),
                'created_at': s.get('created_at'),
                'updated_at': s.get('updated_at'),
            })
        return {'work_sessions': out, 'total': len(sessions)}

    def update(self, work_session_id, **fields):
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get('work_session_id') == work_session_id:
                    s.update(fields)
                    s['updated_at'] = time.time()
                    self._save(sessions)
                    return s
        return None

    def mark_interrupted(self):
        """起動時に running の作業記録を interrupted 化する（§31）。

        checkpoint の未達条件は保持し、継続入口を足す。最終状態は
        上書きしない。
        """
        changed = []
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get('status') != 'running':
                    continue
                checkpoint = dict(s.get('checkpoint') or {})
                checkpoint['continuation'] = {
                    'work_session_id': s.get('work_session_id'),
                    'how': 'continue_work_session で継続'}
                checkpoint['failure_code'] = 'restart_interrupted'
                link = dict(s.get('delegation_link') or {})
                if link:
                    link['state'] = 'interrupted'
                s.update(status='interrupted', checkpoint=checkpoint,
                         delegation_link=link)
                s['updated_at'] = time.time()
                changed.append(s.get('work_session_id'))
            if changed:
                self._save(sessions)
        return changed
