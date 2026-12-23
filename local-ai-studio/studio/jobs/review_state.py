# -*- coding: utf-8 -*-
"""レビュー待ち候補の行き先（却下・古い候補）の判定と記録（Jobs の mixin）。§77

needs_review のまま残った候補のうち、本当に承認を待っているものだけを
承認待ちとして見せるための層。候補の削除はしない。

- 却下: 本人の決定と理由を専用の表へ残す。イベント履歴は件数上限で古い
  ものから消えるため、却下の正本にしない（消えると再び承認できてしまう）。
- 古い候補: 元のファイルが候補の作成後に変わり、正式反映も通常の継承も
  断られるもの。判定は release_guard.promote・parent_plan と同じ
  「manifest のハッシュと現在のファイルの照合」にする。
"""
import json
import time
from contextlib import closing
from pathlib import Path

from .paths import digest, source_path

REASON_MAX = 500
# 却下理由は要求文に足してモデルへ渡すため、要求文と同じ上限に収める。
REASONS_TOTAL_MAX = 8000


class JobReviewStateMixin:
    def _init_review_state(self, connection):
        connection.execute(
            'CREATE TABLE IF NOT EXISTS dev_job_rejections('
            'job_id TEXT PRIMARY KEY,diff_hash TEXT NOT NULL,'
            'reason TEXT NOT NULL,actor TEXT NOT NULL,created REAL NOT NULL)')
        # 表ができる前の却下はイベントにだけ残っている。消える前に移す。
        if not connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='dev_events'").fetchone():
            return
        connection.execute(
            "INSERT OR IGNORE INTO dev_job_rejections "
            "SELECT job_id,json_extract(payload,'$.diff_hash'),"
            "coalesce(json_extract(payload,'$.reason'),''),'chat',created "
            "FROM dev_events WHERE kind='candidate_rejected' "
            "AND CASE WHEN json_valid(payload) "
            "THEN json_extract(payload,'$.diff_hash') END IS NOT NULL")

    def rejection(self, id):
        """却下の記録を返す。無ければ None。"""
        with closing(self.db()) as c:
            row = c.execute(
                'SELECT diff_hash,reason,actor,created FROM dev_job_rejections'
                ' WHERE job_id=?', (id,)).fetchone()
        return dict(zip(('diff_hash', 'reason', 'actor', 'created'), row)) \
            if row else None

    def _rejected_ids(self, connection):
        return {row[0] for row in connection.execute(
            'SELECT job_id FROM dev_job_rejections')}

    def reject(self, id, reason, actor='local'):
        """承認待ちの候補を却下する。候補と差分は残す。"""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('却下の理由を入力してください')
        reason = reason.strip()
        if len(reason) > REASON_MAX:
            raise ValueError(
                '却下の理由は%d文字以内で入力してください' % REASON_MAX)
        row = self.get(id)
        if row['status'] != 'needs_review':
            raise ValueError('却下できるのは承認待ちの候補だけです')
        if row['category'] == 'integrated' or (
                row.get('promotion') or {}).get('status') in (
                    'applying', 'rolling_back', 'recovery_required') \
                or row.get('stage') == 'auto-promoting':
            raise ValueError('正式反映済み・反映中・要復旧の候補は却下できません')
        diff_hash = (row.get('result') or {}).get('diff_hash')
        if not diff_hash:
            raise ValueError('候補の差分ハッシュが記録されていません')
        # 秘密に見える文字列は、保存もモデルへの引き渡しもしない。
        reason = self.events_store.clean(reason)[:REASON_MAX]
        with closing(self.db()) as c:
            added = c.execute(
                'INSERT OR IGNORE INTO dev_job_rejections VALUES (?,?,?,?,?)',
                (id, diff_hash, reason, str(actor), time.time())).rowcount
            c.commit()
        # 二重押しで理由を書き換えない。最初の決定をそのまま返す。
        if added:
            self.events_store.add(id, 'candidate_rejected',
                                  diff_hash=diff_hash, reason=reason)
        return {'id': id, 'status': 'rejected',
                'already_rejected': not added, **self.rejection(id)}

    def rejection_notes(self, parent_id):
        """親候補をさかのぼり、却下理由を新しい順の文章で返す。

        却下された候補を継承して直すとき、何が悪かったかをモデルが知ら
        ないと同じ候補を作り直すため、要求文に続けて渡す。
        """
        notes, seen, used = [], set(), 0
        while isinstance(parent_id, str) and parent_id not in seen:
            seen.add(parent_id)
            record = self.rejection(parent_id)
            if record and record['reason']:
                line = '- 候補%s: %s' % (parent_id[:8], record['reason'])
                used += len(line) + 1
                if used > REASONS_TOTAL_MAX:
                    notes.append('- これより古い却下理由は長さの上限で省略')
                    break
                notes.append(line)
            try:
                parent_id = self.raw_request(parent_id).get('parent_job_id')
            except (KeyError, ValueError):
                break  # 親の記録が無い・壊れているときは、分かる分だけ渡す
        return notes

    def _candidate_outdated(self, id, hashes=None):
        """元のファイルが候補の作成後に変わったか。

        判定できないとき（manifest やフォルダが無い等）は False。対応が
        要る候補を、分からないまま承認待ちから外さない。hashes は一覧で
        同じファイルを読み直さないための使い捨ての控え。
        """
        hashes = {} if hashes is None else hashes
        try:
            manifest = json.loads(
                (Path(self.base) / '.localai-work' / id / 'manifest.json')
                .read_text(encoding='utf-8'))
            root, files = Path(manifest['root']).resolve(), manifest['files']
            if not root.is_dir() or not isinstance(files, dict):
                return False
            for name, recorded in files.items():
                path = source_path(root, name)
                if path not in hashes:
                    hashes[path] = digest(path.read_bytes()) \
                        if path.is_file() else None
                if hashes[path] != recorded:
                    return True
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return False
