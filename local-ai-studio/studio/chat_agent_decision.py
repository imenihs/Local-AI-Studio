# -*- coding: utf-8 -*-
"""チャットエージェントの候補承認・却下。

差分・検証要約の提示、確認後の正式反映（既存 promotion へ委譲）と
却下記録を持つ mixin。auto_promote 経路は通らず、検証失敗候補や
却下記録のある候補は反映しない（分割前と同一）。
"""


class CandidateDecisionMixin:
    """候補の承認・却下判断。単体では使わず本体へ合成する。"""

    # --- 承認・却下 ---
    def _record_event(self, job_id, kind, **payload):
        store = getattr(self.jobs, 'events_store', None)
        if store is None or not job_id:
            return
        try:
            store.add(job_id, kind, **payload)
        except Exception:
            pass  # 記録失敗で操作自体を落とさない（結果は戻り値が正）

    def _candidate_for_decision(self, job_id):
        row = self.jobs.get(job_id)
        if row.get('status') != 'needs_review':
            raise ValueError(
                '承認・却下は needs_review の候補だけに行えます。'
                '現在の状態: %s' % row.get('status'))
        result = row.get('result') or {}
        if not result.get('diff_hash'):
            raise ValueError('候補の差分ハッシュが記録されていません')
        return row, result

    @staticmethod
    def _diff_stats(result):
        # 承認判断の材料として、差分プレビューからファイル数と
        # 追加/削除行数を集計する。プレビューが差分全体より短い
        # 場合は部分集計であることを明示し、全体の行数と誤認させない。
        preview = result.get('diff_preview') or ''
        added = sum(1 for line in preview.splitlines()
                    if line.startswith('+')
                    and not line.startswith('+++'))
        deleted = sum(1 for line in preview.splitlines()
                      if line.startswith('-')
                      and not line.startswith('---'))
        total = result.get('diff_chars')
        partial = isinstance(total, int) and total > len(preview)
        file_count = len(result.get('files') or [])
        text = '%dファイル、追加%d行 / 削除%d行' % (
            file_count, added, deleted)
        if partial:
            text += ('（差分全体%d文字のうち先頭%d文字からの集計で、'
                     '全体の行数ではありません）' % (total, len(preview)))
        return {'file_count': file_count, 'added_lines': added,
                'deleted_lines': deleted, 'partial': partial,
                'text': text}

    def _decision_summary(self, row, result):
        verification = self._verification_summary(
            result.get('verification')) or {}
        regressions = verification.get('regressions') or {}
        preview = result.get('diff_preview') or ''
        stats = self._diff_stats(result)
        return {
            'id': row.get('id'),
            'goal': (row.get('request') or {}).get('goal'),
            'workspace': (row.get('request') or {}).get('workspace', 'self'),
            'changed_files': result.get('files') or [],
            'diff_chars': result.get('diff_chars'),
            'diff_stats': stats,
            'diff_summary_text': stats['text'],
            'diff_preview_truncated': len(preview) > 4000,
            'diff_hash': result.get('diff_hash'),
            'verification_status': verification.get('status'),
            'regressions_status': regressions.get('status'),
            'regressions_test_count': regressions.get('test_count'),
            'promotion': row.get('promotion'),
            'diff_preview': preview[:4000],
        }

    @staticmethod
    def _verification_failed(result):
        verification = result.get('verification') or {}
        if verification.get('status') == 'fail':
            return True
        regressions = verification.get('regressions') or {}
        return regressions.get('status') in ('fail', 'error', 'timeout')

    def _is_rejected(self, job_id, diff_hash):
        if self._rejected.get(job_id) == diff_hash:
            return True
        # 再起動後もイベント記録から却下を引く（候補削除はしない）。
        store = getattr(self.jobs, 'events_store', None)
        if store is None:
            return False
        try:
            page = store.page(job_id, 0, 200)
        except Exception:
            return False
        events = page.get('events') if isinstance(page, dict) else page
        for event in events or []:
            if not isinstance(event, dict):
                continue
            payload = event.get('payload') or event
            if event.get('kind') == 'candidate_rejected' and isinstance(
                    payload, dict) \
                    and payload.get('diff_hash') == diff_hash:
                return True
        return False

    def _approve(self, scope, level, args, turn=None):
        # admin のみ（allowed_tool_names で operator/chat には出ない）。
        # ここでも明示判定し、定義漏れで開かないようにする。
        if level != 'admin':
            raise ValueError('正式反映は admin のみ実行できます')
        row, result = self._candidate_for_decision(args['id'])
        self._require_job_resource('release.apply', args['id'])
        summary = self._decision_summary(row, result)
        if args.get('diff_hash') \
                and args['diff_hash'] != result['diff_hash']:
            raise ValueError(
                '差分が確認時点から変わっています。差分を再確認してください')
        if (row.get('promotion') or {}).get('status') == 'promoted':
            return {'id': args['id'], 'status': 'already_promoted',
                    'summary': summary,
                    'note': 'この候補は既に正式反映済みです。'}
        if self._is_rejected(args['id'], result['diff_hash']):
            raise ValueError(
                'この候補は却下記録があります。修正指示で再候補を'
                '作ってください')
        if self._verification_failed(result):
            raise ValueError(
                '検証に失敗した候補は正式反映できません。検証結果を'
                '確認し、修正指示で再候補を作ってください')
        if args.get('confirm') is not True:
            return self._confirmation_required(
                scope, turn,
                self._confirmation_key(
                    'approve_candidate_job',
                    {'id': args['id'],
                     'diff_hash': result['diff_hash']}), summary,
                '差分要約（summary.diff_summary_text をそのまま含める）・'
                '検証要約（未実行の検証があればその旨も）を'
                'ユーザーへ提示し、明示的な承認を得た後の応答でのみ '
                'confirm=true と diff_hash で再実行すること。')
        if not isinstance(turn, dict) or not turn.get('turn_id'):
            raise ValueError(
                '正式反映にはチャット内での確認提示とユーザーの'
                '明示承認が必要です')
        self._require_confirmation(
            scope, turn,
            self._confirmation_key(
                'approve_candidate_job',
                {'id': args['id'], 'diff_hash': result['diff_hash']}),
            ('承認', '正式反映', '反映して', '適用して', 'approve'))
        if self.promote is None:
            raise ValueError('正式反映の実行経路が接続されていません')
        # 既存 promotion（diff_hash 一致・release_guard）へ委譲する。
        # auto_promote 経路は通らないため無承認反映にはならない。
        promoted = self.promote(args['id'], result['diff_hash'])
        return {'id': args['id'], 'status': 'promoted',
                'summary': summary, **(promoted or {}),
                'note': '正式反映した。稼働中プロセスは旧コードのまま'
                        'なので、反映を有効にするには再起動が必要。'}

    def _reject(self, scope, level, args, turn=None):
        self._require_own_job(scope, level, args['id'])
        self._require_job_resource('task.reject', args['id'])
        row, result = self._candidate_for_decision(args['id'])
        summary = {**self._decision_summary(row, result),
                   'reason': args.get('reason')}
        if args.get('confirm') is not True:
            return self._confirmation_required(
                scope, turn,
                self._confirmation_key(
                    'reject_candidate_job',
                    {'id': args['id'],
                     'diff_hash': result['diff_hash'],
                     'reason': args.get('reason')}), summary,
                '差分要約（summary.diff_summary_text をそのまま含める）・'
                '検証要約をユーザーへ提示し、明示的な却下・'
                '差し戻し指示を得た後の応答でのみ confirm=true で'
                '再実行すること。')
        if not isinstance(turn, dict) or not turn.get('turn_id'):
            raise ValueError(
                '却下にはチャット内での確認提示とユーザーの明示指示が'
                '必要です')
        self._require_confirmation(
            scope, turn,
            self._confirmation_key(
                'reject_candidate_job',
                {'id': args['id'], 'diff_hash': result['diff_hash'],
                 'reason': args.get('reason')}),
            ('却下', '差し戻し', '差し戻して', 'reject'))
        self._rejected[args['id']] = result['diff_hash']
        self._record_event(args['id'], 'candidate_rejected',
                           diff_hash=result['diff_hash'],
                           reason=str(args.get('reason') or '')[:500])
        return {'id': args['id'], 'status': 'rejected', 'summary': summary,
                'note': '却下を記録した（候補は削除していない）。修正指示は '
                        'parent_job_id 付きの再投入で新しい候補を作れる。'}
