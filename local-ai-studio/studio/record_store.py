# セッション記録の共通永続層（設計ID B/T/E、委任と調査の設計 §32）。
# 破損記録を空扱いで上書き消去せず、隔離して復旧入口を残す。
"""JSON record store with corruption quarantine for session records."""
import json, os, threading, time, uuid
from pathlib import Path


# 他のプログラム（ウイルス対策・バックアップ等）が記録ファイルを開いて
# いる間、Windows は読取や置換を一時的に断る。すぐ放されるのが普通なので、
# 合計1秒まで待つ。記録の保存はイベントループ上でも行うため、それ以上は
# 待たずにエラーにする。
SHARING_WAIT_SECONDS = 1.0


def _wait_sharing(action):
    deadline, pause = time.monotonic() + SHARING_WAIT_SECONDS, 0.005
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() + pause > deadline:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.1)


class JsonRecordStore:
    """runtime配下JSONの記録一覧を直列化して読み書きする共通層。

    読み取り→変更→保存は同一パス単位の再入ロックで直列化する
    （プロセス内ロック、単一サーバ運用が前提）。破損（JSON不正・
    リストでない・要素が記録でない）を検出したら、破損ファイルを
    時刻付き隔離ファイルへ退避してから空で再開し、破損の事実を
    record_health で読める形にする（§32）。ファイル不在は正常な
    空である。権限等で読めないときと、壊れた記録を退避できない
    ときは、空扱いにせずエラーにする。空として続けると、次の保存で
    既存の記録を全て失う。
    """

    _locks = {}
    _locks_guard = threading.Lock()

    def __init__(self, path, keep):
        self.path = Path(path)
        self._keep = keep
        self._corruptions = []
        # 起動時に読めなかったときの後始末待ち（mark_interrupted_at_start）。
        self._start_error = None
        # フォルダがまだ無くても正式な形にする。後から同じファイルを開いた側と
        # 錠が分かれると、重なった保存が相手の更新を消す。
        key = str(self.path.resolve())
        with JsonRecordStore._locks_guard:
            self._lock = JsonRecordStore._locks.setdefault(
                key, threading.RLock())

    def _quarantine(self, reason):
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime())
        target = self.path.parent / (
            '%s.corrupt-%s-%s.json' % (self.path.stem, stamp,
                                       uuid.uuid4().hex[:8]))
        try:
            _wait_sharing(lambda: os.replace(self.path, target))
        except FileNotFoundError:
            return None
        except OSError as error:
            # 空で続けると、次の保存で原文が消える。退避できるまで止める。
            raise OSError(
                '壊れた記録を退避できません（%s）。このファイルを使っている'
                'プログラムを閉じてから、やり直してください: %s'
                % (type(error).__name__, self.path.name)) from error
        try:
            # 経過日数は退避した日から数える。最後に書いた日のままだと、
            # 長く使っていない記録が、退避した直後に整理の候補になる。
            os.utime(target)
        except OSError:
            pass
        info = {'file': self.path.name, 'quarantined_to': target.name,
                'reason': reason, 'at': time.time()}
        self._corruptions.append(info)
        return info

    def _load(self):
        try:
            # 手で直したファイルの先頭に付く印（BOM）は、壊れたと扱わない。
            text = _wait_sharing(
                lambda: self.path.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return []
        except UnicodeDecodeError:
            self._quarantine('invalid_encoding')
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
        if self._start_error is not None:
            # 起動時に済ませられなかった後始末を、読めた時点で先に行う。
            pending, self._start_error = self._start_error, None
            try:
                self.mark_interrupted()
            except OSError:
                self._start_error = pending
                raise
            return self._load()
        return data

    def mark_interrupted_at_start(self):
        """起動時の mark_interrupted。読めなくても、起動は止めない。

        記録ファイルを他のプログラムが掴んでいるだけで Studio 全体が
        起動しないと、直す画面も開けない。後始末は次に読めたときへ延ばし、
        延ばしている事実は record_health に出す。
        """
        try:
            return self.mark_interrupted()
        except OSError as error:
            # health は外部のAIからも読める。PC内のフォルダ名を出さない。
            self._start_error = '%s: %s' % (
                type(error).__name__, error.strerror or error)
            print('[record_store] %s を起動時に読めません。読めた時点で処理します: %s'
                  % (self.path.name, self._start_error))
            return []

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
            _wait_sharing(lambda: os.replace(tmp, self.path))
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _finish_start(self):
        """起動時に延ばした後始末を、開けるようになっていれば済ませる。

        状態の表示を遅らせないよう、開けるかを一度だけ見て、待たない。
        """
        if self._start_error is None:
            return
        try:
            with open(self.path, 'rb'):
                pass
            with self._lock:
                self._load()
        except OSError:
            pass

    # 隔離ファイルの保持目安（日）。監査保持90日と揃える（§33）。
    QUARANTINE_RETENTION_DAYS = 90

    def record_health(self):
        """破損隔離の事実と運用入口を返す（§32/§33）。

        隔離ファイルは破損時点の原文であり自動削除しない。保持目安を
        過ぎたものの整理と、必要な記録の手作業復旧は人が判断する。
        """
        self._finish_start()
        details = []
        try:
            paths = sorted(self.path.parent.glob(
                self.path.stem + '.corrupt-*.json'))
        except OSError:
            paths = []
        now = time.time()
        for p in paths:
            try:
                stat = p.stat()
                age_days = round((now - stat.st_mtime) / 86400, 3)
                details.append({
                    'name': p.name, 'size_bytes': stat.st_size,
                    'quarantined_at': stat.st_mtime,
                    'age_days': age_days,
                    # 整理判断材料（§34）: 保持目安超過を明示する。
                    # 自動削除はせず、整理は人が判断する。
                    'retention_exceeded':
                        age_days > self.QUARANTINE_RETENTION_DAYS})
            except OSError:
                details.append({'name': p.name, 'size_bytes': None,
                                'quarantined_at': None, 'age_days': None,
                                'retention_exceeded': False})
        return {'file': self.path.name,
                'corrupt_quarantined': [d['name'] for d in details],
                'corrupt_quarantined_details': details,
                'quarantine_retention_days':
                    self.QUARANTINE_RETENTION_DAYS,
                'quarantine_cleanup_candidates': sum(
                    1 for d in details if d['retention_exceeded']),
                'quarantine_oldest_age_days': max(
                    (d['age_days'] for d in details
                     if d['age_days'] is not None), default=None),
                'quarantine_recovery': (
                    '隔離ファイルは破損時点の原文。内容を確認し必要な'
                    '記録だけ手作業で戻す。自動削除はせず、保持目安を'
                    '過ぎたものの整理は人が判断する'),
                'start_error': self._start_error,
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
