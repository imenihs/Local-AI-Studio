# 委任・作業セッションの参照・継続・取消・却下（設計ID B/T/E、
# 委任と調査の設計 §32で機能分割）。新しい許可は発明せず、既存の
# 回収・取消経路の範囲に限る。
"""Delegation/work session queries, continuation, cancel and rejection."""
import asyncio
import json
import time

from .budget_guidance import outcome_prompt
from .capability_principals import current_owner_scope
from .delegation import ROLES as DELEGATION_ROLES
from .delegation_session import evidence_ref_checks
from .work_session import evidence_from_manifest


class DelegateQueriesMixin:
    """セッション一覧・取得・継続入口・取消入口・却下記録。

    どの入口も、現在の主体が触れてよい記録だけを対象にする（§76）。
    他人の記録は、存在することも知らせず「無い」と返す。
    """

    @staticmethod
    def _owned(record):
        if record is None or not current_owner_scope().can_access(
                record.get('owner_id')):
            return None
        return record

    def _own_delegation(self, session_id):
        found = self._owned(self._sessions.get(session_id))
        if found is None:
            raise ValueError('Unknown delegation session: ' + str(session_id))
        return found

    def _own_work(self, work_session_id):
        # 証拠を統合する前に、対象そのものの所有者を確かめる。
        if self._owned(self._work_sessions.get(work_session_id)) is None:
            raise ValueError('Unknown work session: ' + str(work_session_id))
        return self._work_sessions.get_aggregated(work_session_id)

    def list_delegation_sessions(self, limit=20, status=None, hidden=None):
        if status is not None and (not isinstance(status, str)
                                   or len(status) > 40):
            raise ValueError('status must be a string of at most 40 characters')
        return self._sessions.list(
            limit=limit, status=status, visible=self._visible(
                hidden, lambda s: (s.get('manifest') or {}).get('workspace')))

    def list_work_sessions(self, limit=20, status=None, hidden=None):
        if status is not None and (not isinstance(status, str)
                                   or len(status) > 40):
            raise ValueError('status must be a string of at most 40 characters')
        return self._work_sessions.list(
            limit=limit, status=status, visible=self._visible(
                hidden, lambda s: s.get('workspace')))

    def _visible(self, hidden, workspace_of):
        """一覧に出す記録だけを通す。止めた作業フォルダーは除く（§86）。"""
        def visible(record):
            name = workspace_of(record)
            if hidden and name and hidden(['workspace:' + str(name)]):
                return None
            return self._owned(record)
        return visible

    def delegation_overview(self, limit=10, hidden=None):
        """画面の一覧。目的を書かない依頼は、頼んだ文の先頭を題名にする。"""
        found = self.list_delegation_sessions(limit=limit, hidden=hidden)
        prompts = {s.get('session_id'): s.get('prompt')
                   for s in self._sessions.snapshot()}
        keys = ('session_id', 'status', 'phase', 'role', 'model', 'workspace',
                'created_at', 'updated_at', 'elapsed_seconds',
                'cancel_requested', 'stale', 'partial_answer_chars')
        return {'total': found['total'], 'sessions': [
            {**{key: row.get(key) for key in keys},
             'title': str(row.get('purpose')
                          or prompts.get(row['session_id']) or '')[:200]}
            for row in found['sessions']]}

    def delegation_detail(self, session_id):
        """画面の詳細。終わり方の理由と未確認は、作業の記録にある。"""
        found = self._own_delegation(session_id)
        manifest = found.get('manifest') or {}
        work = self._owned(self._work_sessions.get(
            found.get('work_session_id'))) or {}
        checkpoint = work.get('checkpoint') or {}
        done = found.get('status') != 'running'
        return {
            **{key: found.get(key) for key in (
                'session_id', 'status', 'phase', 'role', 'model',
                'created_at', 'updated_at', 'elapsed_seconds', 'answer',
                'partial_answer', 'error', 'work_session_id',
                'http_request_id')},
            'workspace': manifest.get('workspace'),
            'goal': str(manifest.get('purpose') or found.get('prompt')
                        or '')[:2000],
            # 続きを頼むと、目的（purpose）は元のまま。その回に頼んだ文も出す。
            'prompt': (str(found.get('prompt') or '')[:2000]
                       if manifest.get('purpose') else None),
            'acceptance': work.get('acceptance'),
            # 採否は、頼んだ人が決めたこと。状態（status）とは別に出す（§41）。
            'outcomes': [{key: row.get(key) for key in (
                'outcome', 'reason', 'at')}
                for row in (found.get('outcomes') or [])[-5:]],
            # 命令と終わり方だけを出す。出力は記録に残していない（§104）。
            'commands': [{key: a.get(key) for key in (
                'name', 'command', 'status', 'exit_code', 'detail')}
                for a in found.get('attempts') or []
                if a.get('kind') == 'command'],
            'files': [{key: f.get(key) for key in (
                'path', 'range', 'supplied', 'truncated')}
                for f in evidence_from_manifest(manifest.get('files'))],
            'failure_code': found.get('failure_code')
            or checkpoint.get('failure_code'),
            # 動いている間は、始めた時の見込みしか無いので出さない。
            'unconfirmed': (checkpoint.get('unconfirmed') or [])
            if done else []}

    def recorded_workspaces(self, session_id=None, work_session_id=None):
        """番号で指した記録が扱う作業フォルダーの一覧（§86）。

        作業の記録は、続きの作業の内容もまとめて返すので、子孫の分も
        含める。無い記録と他人の記録は空にし、「無い」と返す今の経路に
        任せる。
        """
        names = []
        if session_id is not None:
            found = self._owned(self._sessions.get(session_id))
            names.append(((found or {}).get('manifest') or {}).get(
                'workspace'))
        if work_session_id is not None:
            found = self._owned(self._work_sessions.get(work_session_id))
            if found is not None:
                names += [record.get('workspace') for record in [
                    found, *self._work_sessions.descendants(work_session_id)]]
        return sorted({str(name) for name in names if name})

    def record(self, session_id):
        """委任の記録そのもの。所有者は、呼ぶ側の作業（works.py）で確かめる。"""
        found = self._sessions.get(session_id)
        if found is None:
            raise KeyError(session_id)
        return found

    def last_delegation(self, work_session_id):
        """続きの元になる委任の番号。無い記録と他人の記録は None。"""
        found = self._owned(self._work_sessions.get(work_session_id)) or {}
        return (found.get('delegation_ids') or [None])[-1]

    def get_work_session(self, work_session_id):
        # 対象と子孫の実取得証拠を重複なく統合して返す（第二スライス）。
        return self._own_work(work_session_id)

    async def continue_work_session(self, work_session_id, prompt, role=None,
                                    workspace=None, files=None, model=None,
                                    thinking=None, budget_class=None,
                                    budget_seconds=None, output_format='prose',
                                    previous_outcome=None,
                                    previous_outcome_reason=None,
                                    async_mode=False, may_run=False):
        """checkpointから作業を継続する入口（第二スライス）。

        元の目標・受入条件・checkpointの未達条件・統合証拠参照を
        引き継いで次の委任を開始する。続きの記録は元の所有者を
        引き継ぐ（§76）。
        """
        work = self._own_work(work_session_id)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError('prompt is required for continuation')
        # 継続時の前回採否同時記録（§42）。任意であり、指定なしでも
        # 継続できる。記録先が無い指定は黙って捨てず明示エラーにする。
        if previous_outcome is not None:
            if previous_outcome not in ('adopted', 'partial', 'rejected'):
                raise ValueError(
                    'previous_outcome must be adopted, partial or rejected')
            if previous_outcome_reason is not None and (
                    not isinstance(previous_outcome_reason, str)
                    or len(previous_outcome_reason) > 4000):
                raise ValueError(
                    'previous_outcome_reason must be a string up to '
                    '4000 chars')
            if not (work.get('delegation_ids') or []):
                raise ValueError(
                    'previous_outcome requires a previous delegation')
        role = role or work.get('role') or 'review'
        if role not in DELEGATION_ROLES:
            raise ValueError('Unknown role: ' + str(role))
        workspace = workspace if workspace is not None else work.get('workspace')
        if files is None:
            # 統合証拠のうち実供給されたファイルだけを既定の文脈にする。
            files, seen = [], set()
            for ref in work.get('aggregated_evidence_refs') or []:
                path = ref.get('path')
                if ref.get('supplied') and path and path not in seen:
                    seen.add(path)
                    files.append(path)
            files = files[:10]
        checkpoint = work.get('checkpoint') or {}
        evidence_lines = []
        for ref in (work.get('aggregated_evidence_refs') or [])[:20]:
            evidence_lines.append('- %s 範囲%s 供給%s' % (
                ref.get('path'), ref.get('range'), bool(ref.get('supplied'))))
        context = ('継続元作業: ' + str(work.get('goal') or '')
                   + '\n未達条件: '
                   + json.dumps(checkpoint.get('unconfirmed') or [],
                                ensure_ascii=False)
                   + '\n前回状態: ' + str(work.get('status'))
                   + ('\n統合証拠参照（実取得ファイルのみ）:\n'
                      + '\n'.join(evidence_lines) if evidence_lines else ''))
        # interrupted/cancelled作業への同時継続の二重開始防止（§32）。
        claim_token = self._work_sessions.claim_continuation(
            work_session_id, 'work_session_id', ('running',))
        if claim_token is None:
            raise ValueError(
                'Continuation already in progress for work session: '
                + str(work_session_id))
        if claim_token == 'not_applicable':
            claim_token = None
        delegation_ids = work.get('delegation_ids') or []
        previous_recorded = None
        # claimの結び付けと、実行が始まった後の解放は specialist 側が行う。
        # 呼び出し側が切れても実行は背景で続くため、ここでは外せない（T-24）。
        extra = ({} if claim_token is None
                 else {'_work_claim': (work_session_id, claim_token)})
        try:
            if previous_outcome is not None:
                # 到達状態は変えず採否だけを残す（§41・§42）。
                previous_recorded = self.record_delegation_outcome(
                    delegation_ids[-1], previous_outcome,
                    previous_outcome_reason)
            result = await self.specialist(
                role, prompt, workspace=workspace, files=files, model=model,
                thinking=thinking, budget_class=budget_class,
                budget_seconds=budget_seconds, purpose=work.get('goal'),
                acceptance=work.get('acceptance'),
                output_format=output_format,
                session_id=delegation_ids[-1] if delegation_ids else None,
                parent_work_session_id=work_session_id,
                continuation_context=context, async_mode=async_mode,
                may_run=may_run, **extra)
        except Exception:
            if claim_token is not None:
                self._work_sessions.release_continuation_claim(
                    work_session_id, 'work_session_id', claim_token)
            raise
        if previous_recorded is not None and isinstance(result, dict):
            result['previous_outcome_recorded'] = previous_recorded
        return result

    def get_delegation_session(self, session_id):
        found = self._own_delegation(session_id)
        # 回収応答へ未記録案内を付ける（§42）。記録自体は変えない。
        result = dict(found)
        result['outcome_prompt'] = outcome_prompt(
            session_id, found.get('status'),
            (found.get('outcome') or {}).get('outcome'))
        # 回収応答でも引用ごとの根拠種別を辿れる形にする（§48）。
        # manifest詳細は記録のまま残す。
        manifest = found.get('manifest') or {}
        result['evidence_ref_checks'] = evidence_ref_checks(
            found.get('answer') or found.get('partial_answer') or '',
            manifest.get('files') or [],
            manifest.get('instruction_files') or [])
        return result

    async def cancel_delegation_session(self, session_id,
                                        wait_seconds=10):
        """実行中委任の取消入口（§31）。

        実行タスクがあれば取消し、到達点の記録（cancelled）まで
        待って返す。最終状態の委任は上書きせず現状態を返す。
        タスクが無い running 記録（再起動残留等）は取消として
        記録できる。新しい許可は発明せず、既存の委任回収経路の
        範囲に限る。
        """
        if not isinstance(session_id, str) or not session_id:
            raise ValueError('session_id is required')
        found = self._own_delegation(session_id)
        if found.get('status') != 'running':
            return {'session_id': session_id, 'status': found.get('status'),
                    'cancelled': False,
                    'cancel_requested': bool(
                        found.get('cancel_requested_at')),
                    'cancel_requested_at': found.get('cancel_requested_at'),
                    'phase': found.get('phase'),
                    'continuation': found.get('continuation')}
        active = self._active.get(session_id) or {}
        task = active.get('task')
        if task is not None and not task.done():
            task.cancel()
            # 取消が届く前に生成が終わることがある。要求した事実は、結果に
            # かかわらず先に残す（§33）。残せなくても取消は続ける。
            try:
                self._sessions.update_if_status(
                    session_id, 'running', cancel_requested_at=time.time())
            except OSError:
                pass
            timed_out = False
            try:
                await asyncio.wait_for(asyncio.shield(task),
                                       timeout=wait_seconds)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                timed_out = not task.done()
            except Exception:
                pass
            current = self._sessions.get(session_id) or {}
            if timed_out and current.get('status') == 'running':
                # 取消待ち超過（§32）: 取消要求中であることを記録して
                # 返す。最終状態が後から確定しても要求の記録は残る。
                saved = self._sessions.update_if_status(
                    session_id, 'running', phase='cancel_requested',
                    cancel_requested_at=(current.get('cancel_requested_at')
                                         or time.time()))
                current = saved or current
            return {'session_id': session_id,
                    'status': current.get('status'),
                    'cancelled': current.get('status') == 'cancelled',
                    'cancel_requested': bool(
                        current.get('cancel_requested_at')),
                    'phase': current.get('phase'),
                    'partial_answer_chars': len(
                        current.get('partial_answer') or ''),
                    'continuation': current.get('continuation')}
        wid = found.get('work_session_id')
        saved = self._sessions.update_if_status(
            session_id, 'running', status='cancelled', phase='done',
            failure_code='cancelled_by_caller',
            cancel_requested_at=time.time(),
            continuation={'session_id': session_id,
                          'work_session_id': wid,
                          'how': 'delegate_* に session_id を指定して継続'})
        if saved is not None and wid:
            self._work_sessions.update(
                wid, status='cancelled',
                checkpoint={'unconfirmed': [],
                            'failure_code': 'cancelled_by_caller',
                            'continuation': {
                                'work_session_id': wid,
                                'how': 'continue_work_session で継続'}})
        current = saved or self._sessions.get(session_id) or {}
        return {'session_id': session_id, 'status': current.get('status'),
                'cancelled': current.get('status') == 'cancelled',
                'partial_answer_chars': len(
                    current.get('partial_answer') or ''),
                'continuation': current.get('continuation')}

    def record_delegation_outcome(self, session_id, outcome,
                                  reason=None):
        # 委任成果の採否記録（§41）。到達状態は変えず、未記録を
        # 不採用と数えない。理由は任意だが、partial/rejected では
        # 継続文脈へ返る改善材料になる。
        if outcome not in ('adopted', 'partial', 'rejected'):
            raise ValueError(
                'outcome must be adopted, partial or rejected')
        if reason is not None and (not isinstance(reason, str)
                                   or len(reason) > 4000):
            raise ValueError('reason must be a string up to 4000 chars')
        self._own_delegation(session_id)
        found = self._sessions.record_outcome(
            session_id, outcome, reason or None)
        if found is None:
            raise ValueError(
                'Unknown delegation session: ' + str(session_id))
        return {'session_id': session_id,
                'status': found.get('status'),
                'outcome': found.get('outcome'),
                'outcomes': found.get('outcomes', []),
                'rejections': found.get('rejections', [])}

    def reject_delegation_session(self, session_id, category, text):
        if not isinstance(category, str) or not category or len(category) > 100:
            raise ValueError('category is required (up to 100 characters)')
        if not isinstance(text, str) or not text or len(text) > 4000:
            raise ValueError('text is required (up to 4000 characters)')
        self._own_delegation(session_id)
        found = self._sessions.add_rejection(session_id, category, text)
        if found is None:
            raise ValueError('Unknown delegation session: ' + str(session_id))
        return {'session_id': session_id, 'status': 'rejected',
                'rejections': found.get('rejections', [])}

