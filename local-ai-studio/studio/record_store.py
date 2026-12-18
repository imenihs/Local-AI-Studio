# セッション記録の共通永続層（設計ID B/T/E、DESIGN_RECORD §32）。
# 破損記録を空扱いで上書き消去せず、隔離して復旧入口を残す。
"""JSON record store with corruption quarantine for session records."""
import json, os, threading, time, uuid
from pathlib import Path


class JsonRecordStore:
    """runtime配下JSONの記録一覧を直列化して読み書きする共通層。

    読み取り→変更→保存は同一パス単位の再入ロックで直列化する
    （プロセス内ロック、単一サーバ運用が前提）。破損（JSON不正・
    リストでない・要素が記録でない）を検出したら、破損ファイルを
    時刻付き隔離ファイルへ退避してから空で再開し、破損の事実を
    record_health で読める形にする（§32）。ファイル不在は正常な
    空であり、権限等のOSErrorでは退避できないものを消さないため
    隔離しない。
    """

    _locks = {}
    _locks_guard = threading.Lock()

    def __init__(self, path, keep):
        self.path = Path(path)
        self._keep = keep
        self._corruptions = []
        key = str(self.path.resolve()) if self.path.parent.exists() \
            else str(self.path)
        with JsonRecordStore._locks_guard:
            self._lock = JsonRecordStore._locks.setdefault(
                key, threading.RLock())

    def _quarantine(self, reason):
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime())
        target = self.path.parent / (
            '%s.corrupt-%s-%s.json' % (self.path.stem, stamp,
                                       uuid.uuid4().hex[:8]))
        try:
            os.replace(self.path, target)
        except OSError:
            return None
        info = {'file': self.path.name, 'quarantined_to': target.name,
                'reason': reason, 'at': time.time()}
        self._corruptions.append(info)
        return info

    def _load(self):
        try:
            text = self.path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return []
        except OSError:
            return []
        try:
            data = json.loads(text)
        except ValueError:
            self._quarantine('invalid_json')
            return []
        if not isinstance(data, list) or not all(
                isinstance(item, dict) for item in data):
            self._quarantine('invalid_shape')
            return []
        return data

    def _save(self, sessions):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / (
            '.%s.%d.%d.%s.tmp' % (self.path.name, os.getpid(),
                                   threading.get_ident(),
                                   uuid.uuid4().hex[:8]))
        try:
            tmp.write_text(json.dumps(sessions[-self._keep:],
                                      ensure_ascii=False),
                           encoding='utf-8')
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def record_health(self):
        """破損隔離の事実を返す。隔離ファイルは再起動後も辿れる。"""
        quarantined = []
        try:
            quarantined = sorted(
                p.name for p in self.path.parent.glob(
                    self.path.stem + '.corrupt-*.json'))
        except OSError:
            quarantined = []
        return {'file': self.path.name,
                'corrupt_quarantined': quarantined,
                'corruptions': list(self._corruptions)}

    def claim_continuation(self, record_id, id_field, running_statuses):
        """interrupted/cancelled記録への継続を一意にclaimする（§32）。

        同時継続の二重実行を防ぐ。claim済みで継続先が実行中、または
        継続先未確定のclaimが直近（120秒以内）の間は None を返す。
        継続先が終了していれば再claimできる。対象が継続claimの
        対象状態でなければ 'not_applicable' を返し、通常の継続を
        塞がない。成功時はclaimトークンを返す。
        """
        with self._lock:
            sessions = self._load()
            target = None
            for s in sessions:
                if s.get(id_field) == record_id:
                    target = s
                    break
            if target is None:
                return None
            if target.get('status') not in ('interrupted', 'cancelled'):
                return 'not_applicable'
            claimed_by = target.get('continuation_claimed_by')
            claimed_at = target.get('continuation_claimed_at') or 0
            if claimed_by:
                owner = next((s for s in sessions
                              if s.get(id_field) == claimed_by), None)
                if owner is not None and owner.get('status') in \
                        running_statuses:
                    return None
                if owner is None and time.time() - claimed_at < 120:
                    return None
            token = 'claim-' + uuid.uuid4().hex[:16]
            target['continuation_claimed_by'] = token
            target['continuation_claimed_at'] = time.time()
            target['updated_at'] = time.time()
            self._save(sessions)
            return token

    def bind_continuation_claim(self, record_id, id_field, token, owner_id):
        """claimを実際の継続先記録へ結び付ける。"""
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get(id_field) == record_id and \
                        s.get('continuation_claimed_by') == token:
                    s['continuation_claimed_by'] = owner_id
                    s['continuation_claimed_at'] = time.time()
                    s['updated_at'] = time.time()
                    self._save(sessions)
                    return True
        return False

    def release_continuation_claim(self, record_id, id_field, token):
        """継続が作られなかったclaimを外し、次回を塞がない。"""
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get(id_field) == record_id and \
                        s.get('continuation_claimed_by') == token:
                    s.pop('continuation_claimed_by', None)
                    s.pop('continuation_claimed_at', None)
                    s['updated_at'] = time.time()
                    self._save(sessions)
                    return True
        return False
