# -*- coding: utf-8 -*-
"""delegate_* のワークスペース引数と対象プロジェクト指示書の注入。

workspace 明示時は CLAUDE.md / AGENTS.md / Agents.md を収集して
プロンプトへ注入し、SHA-256 を結果に記録する。矛盾や読めない指示書が
あっても調査は止めず、未解決の点を添える（§84）。省略時は従来どおり注入なし。
"""
import asyncio
import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from studio.delegation import (classify_delegate_failure,
                               delegate_failure_message,
                               record_partial_answer)
from studio.project_instructions import collect_instructions, note_unresolved


class NoteUnresolvedTest(unittest.TestCase):
    def test_investigation_continues_with_the_open_points(self):
        # 調査は止めない。何が未解決かを、本文と結果の両方へ残す。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = note_unresolved(collect_instructions(root, []))
            self.assertEqual(result['state'], 'complete_none')
            self.assertIn('対象規約なし', result['text'])
            (root / 'CLAUDE.md').write_text('規約A\n', encoding='utf-8')
            (root / 'AGENTS.md').write_text('規約B\n', encoding='utf-8')
            result = note_unresolved(collect_instructions(root, []))
            self.assertEqual([u['kind'] for u in result['unresolved']],
                             ['different'])
            self.assertIn('内容の違う指示書', result['text'])
            self.assertIn('影響しない調査や回答は続ける', result['text'])
            # 内容が同一なら未解決の点は無い。
            (root / 'AGENTS.md').write_text('規約A\n', encoding='utf-8')
            result = note_unresolved(collect_instructions(root, []))
            self.assertEqual((result['state'], result['unresolved']),
                             ('complete_present', []))
            # 親子ディレクトリ間の相違は階層として許容し、近い順が分かる。
            (root / 'src').mkdir()
            (root / 'src' / 'AGENTS.md').write_text('src規約\n', encoding='utf-8')
            result = collect_instructions(root, ['src/a.py'])
            self.assertEqual([(f['path'], f['scope'], f['order'])
                              for f in result['files']],
                             [('CLAUDE.md', '.', 0), ('AGENTS.md', '.', 1),
                              ('src/AGENTS.md', 'src', 2)])
            self.assertEqual(result['unresolved'], [])
            # 全文を渡せていないことも、規約が無いこととは区別する。
            (root / 'CLAUDE.md').write_text('長' * 100, encoding='utf-8')
            result = note_unresolved(collect_instructions(
                root, [], max_total_chars=10))
            self.assertEqual(result['state'], 'incomplete')
            self.assertIn('先頭10文字だけ', result['text'])


class NestedWorkspaceInstructionTest(unittest.TestCase):
    def test_self_inside_project_inherits_parent_instructions(self):
        # self（アプリ本体）が project（ルート）の内側にある実配置では、
        # self指定でも親側CLAUDE.mdが注入されること。
        from studio.delegate_service import DelegateService
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / 'local-ai-studio'
            (base / 'studio').mkdir(parents=True)
            (root / 'CLAUDE.md').write_text('親規約\n', encoding='utf-8')
            config = {'development': {'workspaces': {
                'self': str(base), 'project': str(root)}}}
            service = DelegateService(config, base, ask=None, jobs=None)
            scope, paths = service._instruction_scope(
                base, [('studio/a.py', 1, None)])
            self.assertEqual(scope, root.resolve())
            self.assertEqual(paths, ['local-ai-studio/studio/a.py'])
            result = collect_instructions(scope, paths)
            self.assertEqual([f['path'] for f in result['files']],
                             ['CLAUDE.md'])

@unittest.skipUnless(importlib.util.find_spec('fastapi'),
                     'fastapi not installed in this environment')
class DelegateWorkspaceTest(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from studio.integration import install
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        base = root / 'local-ai-studio'
        (base / 'static').mkdir(parents=True)
        project = root / 'project'
        (project / 'src').mkdir(parents=True)
        (project / 'CLAUDE.md').write_text(
            'プロジェクト規約: 日本語コメント必須\n', encoding='utf-8')
        (project / 'src' / 'AGENTS.md').write_text(
            'src規約: strict_types\n', encoding='utf-8')
        empty = root / 'empty'
        empty.mkdir()
        conflict = root / 'conflict'
        conflict.mkdir()
        (conflict / 'CLAUDE.md').write_text('規約A\n', encoding='utf-8')
        (conflict / 'Agents.md').write_text('規約B\n', encoding='utf-8')
        self.project = project
        config = {'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}, 'thinking_models': ['qwen', 'gemma'], 'development': {
            'enabled': True, 'allow_source_read': True, 'step_timeout_seconds': {'planning': 5},
            'workspaces': {'self': str(base), 'project': str(project),
                           'empty': str(empty), 'conflict': str(conflict)}}}
        (base / 'config.json').write_text(json.dumps(config), encoding='utf-8')

        def db():
            conn = sqlite3.connect(base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn
        self.seen = []
        self.ask_mode = 'ok'

        async def ask(role, prompt, model=None, thinking=None,
                      partial_sink=None):
            self.seen.append((role, prompt, model, thinking))
            if self.ask_mode == 'slow':
                await asyncio.sleep(30)
            if self.ask_mode == 'partial_slow':
                record_partial_answer(partial_sink, '途中までの計画')
                await asyncio.sleep(30)
            if self.ask_mode == 'stubborn':
                # 取消を受けてもすぐには終わらない生成（§32取消待ち超過）。
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    await asyncio.sleep(30)
                    raise
            if self.ask_mode == 'partial_idle':
                record_partial_answer(partial_sink, '途中までのレビュー')
                raise RuntimeError(
                    'Ollama stream idle timeout: no frame for 90 seconds')
            if self.ask_mode == 'idle':
                raise RuntimeError(
                    'Ollama stream idle timeout: no frame for 90 seconds')
            return 'answer'
        app = FastAPI()
        install(app, db, base, config, ask=ask, url='http://127.0.0.1:11434')
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def call(self, name, arguments):
        r = self.client.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments}})
        self.assertEqual(r.status_code, 200, r.text)
        result = r.json()['result']
        return json.loads(result['content'][0]['text']), result['isError']

    def test_tools_list_exposes_workspace_and_files(self):
        r = self.client.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        tools = {t['name']: t for t in r.json()['result']['tools']}
        for role in ('planning', 'code', 'design', 'review', 'test_design'):
            props = tools['delegate_' + role]['inputSchema']['properties']
            self.assertIn('workspace', props, role)
            self.assertIn('files', props, role)

    def test_workspace_injects_instructions_and_records_sha(self):
        result, error = self.call('delegate_code', {
            'prompt': '実装方針を考えて', 'workspace': 'project',
            'files': ['src/Foo.php']})
        self.assertFalse(error, result)
        self.assertEqual(result['workspace'], 'project')
        self.assertFalse(result['project_instructions_missing'])
        paths = [f['path'] for f in result['project_instructions']]
        self.assertEqual(paths, ['CLAUDE.md', 'src/AGENTS.md'])
        expected = hashlib.sha256(
            (self.project / 'CLAUDE.md').read_bytes()).hexdigest()
        self.assertEqual(result['project_instructions'][0]['sha256'], expected)
        role, prompt = self.seen[-1][:2]
        self.assertEqual(role, 'code')
        self.assertIn('日本語コメント必須', prompt)
        self.assertIn('strict_types', prompt)
        self.assertIn('影響する変更の提案を保留', prompt)
        # 規約が依頼より前に来る。
        self.assertLess(prompt.index('日本語コメント必須'),
                        prompt.index('実装方針を考えて'))

    def test_without_workspace_keeps_legacy_behaviour(self):
        result, error = self.call('delegate_planning',
                                  {'prompt': '計画を立てて'})
        self.assertFalse(error, result)
        self.assertNotIn('project_instructions', result)
        self.assertEqual(self.seen[-1][1], '計画を立てて')

    def test_unresolved_instructions_do_not_stop_the_investigation(self):
        # G/K: 規約なし(empty)も、未解決の点(conflict)も続行し、未登録だけが
        # 停止する（§84）。
        result, error = self.call('delegate_review', {
            'prompt': 'レビューして', 'workspace': 'empty'})
        self.assertFalse(error, result)
        self.assertEqual(result['project_instruction_state'], 'complete_none')
        result, error = self.call('delegate_review', {
            'prompt': 'レビューして', 'workspace': 'conflict'})
        self.assertFalse(error, result)
        self.assertEqual(result['project_instruction_state'],
                         'conflict_candidate')
        self.assertEqual(result['project_instruction_unresolved'][0]['kind'],
                         'different')
        self.assertIn('内容の違う指示書', self.seen[-1][1])
        self.seen.clear()
        result, error = self.call('delegate_review', {
            'prompt': 'レビューして', 'workspace': 'unregistered'})
        self.assertTrue(error, result)
        self.assertIn('error', result)
        self.assertEqual(self.seen, [])

    def test_files_validation(self):
        for arguments in ({'prompt': 'x', 'files': ['src/a.py']},
                          {'prompt': 'x', 'workspace': 'project',
                           'files': ['../outside.py']},
                          {'prompt': 'x', 'workspace': 'project',
                           'files': ['/abs.py']},
                          {'prompt': 'x', 'workspace': 'project',
                           'files': 'src/a.py'}):
            result, error = self.call('delegate_design', arguments)
            self.assertTrue(error, arguments)
        self.assertEqual(self.seen, [])

    def test_rest_delegate_accepts_workspace(self):
        r = self.client.post('/api/v1/delegate', json={
            'role': 'planning', 'prompt': '計画', 'workspace': 'project'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['workspace'], 'project')
        self.assertIn('日本語コメント必須', self.seen[-1][1])
        # G/K: 規約なしでも委任できる。
        r = self.client.post('/api/v1/delegate', json={
            'role': 'planning', 'prompt': '計画', 'workspace': 'empty'})
        self.assertEqual(r.status_code, 200, r.text)


    def test_model_thinking_override(self):
        # 上書き指定がaskへ渡り、結果にも記録される。
        result, error = self.call('delegate_code', {
            'prompt': 'x', 'model': 'qwen', 'thinking': False})
        self.assertFalse(error, result)
        self.assertEqual(result['model'], 'qwen')
        self.assertEqual(result['thinking'], False)
        self.assertEqual(self.seen[-1][2:], ('qwen', False))
        # 既定は役割固定モデルと、その組の思考の既定（§75）。
        result, error = self.call('delegate_code', {'prompt': 'x'})
        self.assertFalse(error, result)
        self.assertEqual(result['model'], 'qwen')
        self.assertIs(result['thinking'], False)
        self.assertEqual(self.seen[-1][2:], (None, False))
        # 未知モデル・thinking非対応へのthinking=trueはモデル未呼び出しでエラー。
        before = len(self.seen)
        for arguments in ({'prompt': 'x', 'model': 'unknown'},
                          {'prompt': 'x', 'model': 'mellum', 'thinking': True},
                          {'prompt': 'x', 'thinking': 'yes'}):
            result, error = self.call('delegate_code', arguments)
            self.assertTrue(error, arguments)
        self.assertEqual(len(self.seen), before)
        # スキーマにmodel/thinkingが露出する。
        r = self.client.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        tools = {t['name']: t for t in r.json()['result']['tools']}
        for name in ('delegate_code', 'submit_development_job'):
            props = tools[name]['inputSchema']['properties']
            self.assertIn('model', props, name)
            self.assertIn('thinking', props, name)

    def test_success_records_elapsed_deadline_prompt_chars(self):
        result, error = self.call('delegate_planning',
                                  {'prompt': '計画を立てて', 'thinking': False})
        self.assertFalse(error, result)
        self.assertEqual(result['deadline_seconds'], 300)
        self.assertEqual(result['budget_class'], 'standard')
        self.assertEqual(result['status'], 'complete')
        self.assertIn('session_id', result)
        self.assertIn('context_manifest', result)
        self.assertEqual(result['prompt_chars'], len('計画を立てて'))
        self.assertGreaterEqual(result['elapsed_seconds'], 0)

    def test_deadline_error_distinguishes_cause_and_retry(self):
        self.ask_mode = 'slow'
        result, error = self.call('delegate_planning',
                                  {'prompt': 'x' * 9000, 'budget_seconds': 5})
        self.assertFalse(error, result)
        self.assertEqual(result['status'], 'budget_exceeded')
        self.assertEqual(result['failure_code'], 'deadline_exceeded')
        self.assertEqual(result['budget_seconds'], 5)
        self.assertIsNotNone(result['continuation'])
        self.assertIn('本文未到達', result['unconfirmed'])

    def test_deadline_error_returns_partial_answer(self):
        self.ask_mode = 'partial_slow'
        result, error = self.call('delegate_planning',
                                  {'prompt': '計画', 'thinking': False,
                                   'budget_seconds': 5})
        self.assertFalse(error, result)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['failure_code'], 'deadline_exceeded')
        self.assertEqual(result['partial_answer'], '途中までの計画')
        self.assertTrue(result['partial_answer_retained'])
        self.assertIsNotNone(result['continuation'])

    def test_files_body_supplied_and_session_rejection(self):
        (self.project / 'src' / 'a.py').write_text(
            'def marker():\n    return 42\n', encoding='utf-8')
        result, error = self.call('delegate_review', {
            'prompt': '確認して', 'workspace': 'project',
            'files': ['src/a.py'], 'thinking': False})
        self.assertFalse(error, result)
        self.assertIn('return 42', self.seen[-1][1])
        self.assertTrue(result['context_manifest']['files'][0]['supplied'])
        sid = result['session_id']
        rejected, error = self.call('reject_delegation_session', {
            'session_id': sid, 'category': '根拠不足', 'text': '参照が無い'})
        self.assertFalse(error, rejected)
        cont, error = self.call('delegate_review', {
            'prompt': '直して', 'thinking': False, 'session_id': sid})
        self.assertFalse(error, cont)
        self.assertIn('参照が無い', self.seen[-1][1])

    def test_model_idle_error_returns_partial_answer(self):
        self.ask_mode = 'partial_idle'
        result, error = self.call('delegate_review',
                                  {'prompt': 'レビュー', 'thinking': False})
        self.assertFalse(error, result)
        self.assertEqual(result['status'], 'model_idle')
        self.assertEqual(result['failure_code'], 'model_idle')
        self.assertEqual(result['partial_answer'], '途中までのレビュー')
        self.assertTrue(result['partial_answer_retained'])

    def test_model_idle_error_is_classified_not_deadline(self):
        self.ask_mode = 'idle'
        result, error = self.call('delegate_review',
                                  {'prompt': 'レビュー', 'thinking': False})
        self.assertFalse(error, result)
        self.assertEqual(result['status'], 'model_idle')
        self.assertNotEqual(result['failure_code'], 'deadline_exceeded')
        self.assertFalse(result['partial_answer_retained'])



    def test_async_mode_receipt_and_retrieval(self):
        # §30: 非同期投入は生成完了を待たず受付を返し、結果は
        # セッション取得で回収できる。
        # TestClientを文脈として開き、実サーバと同じくイベントループを
        # リクエスト跨ぎで維持する（背景生成が継続する前提）。
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))
        self.ask_mode = 'slow'
        result, error = self.call('delegate_planning', {
            'prompt': 'plan', 'async_mode': True,
            'budget_seconds': 5})
        self.assertFalse(error, result)
        self.assertEqual(result['status'], 'running')
        # 受付時点で文脈manifest要点と依頼量・予算が読める（§49）。
        receipt_manifest = result['context_manifest']
        self.assertEqual(receipt_manifest['detail'], 'summary')
        self.assertIn('truncated_count', receipt_manifest)
        self.assertIn('full_prompt_tokens', receipt_manifest)
        self.assertEqual(receipt_manifest['budget_seconds'], 5)
        sid = result['session_id']
        self.assertTrue(sid)
        self.ask_mode = 'ok'
        # 背景生成（30秒sleep）は待たず、受付時点で running 記録がある。
        got, error = self.call('get_delegation_session',
                               {'session_id': sid})
        self.assertFalse(error, got)
        self.assertEqual(got['status'], 'running')
        listed, error = self.call('list_delegation_sessions',
                                  {'status': 'running'})
        self.assertFalse(error, listed)
        self.assertIn(sid, [s['session_id'] for s in listed['sessions']])

    def test_cancel_running_delegation_keeps_partial(self):
        # §31: 取消入口で実行中委任が cancelled になり、到達点
        # （partial）と継続入口が残る。完了済みは上書きされない。
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))
        self.ask_mode = 'partial_slow'
        result, error = self.call('delegate_planning', {
            'prompt': 'plan', 'async_mode': True, 'budget_seconds': 60})
        self.assertFalse(error, result)
        sid = result['session_id']
        # partial の定期保存が届くまで待つ（保存間隔2秒）。
        import time as _time
        deadline = _time.time() + 10
        got = {}
        while _time.time() < deadline:
            got, error = self.call('get_delegation_session',
                                   {'session_id': sid})
            if got.get('partial_answer'):
                break
            _time.sleep(0.2)
        self.assertEqual(got.get('status'), 'running')
        self.assertIn('途中までの計画', got.get('partial_answer') or '')
        cancelled, error = self.call('cancel_delegation_session',
                                     {'session_id': sid})
        self.assertFalse(error, cancelled)
        self.assertTrue(cancelled['cancelled'])
        self.assertEqual(cancelled['status'], 'cancelled')
        got, error = self.call('get_delegation_session',
                               {'session_id': sid})
        self.assertEqual(got['status'], 'cancelled')
        self.assertIn('途中までの計画', got['partial_answer'])
        self.assertIn('session_id', got['continuation'])
        # 二度目の取消は最終状態を上書きしない。
        again, error = self.call('cancel_delegation_session',
                                 {'session_id': sid})
        self.assertFalse(error, again)
        self.assertFalse(again['cancelled'])
        self.assertEqual(again['status'], 'cancelled')
        # 一覧に予約集計が含まれる。
        listed, error = self.call('list_delegation_sessions', {})
        self.assertFalse(error, listed)
        self.assertIn('reserve_summary', listed)
        self.assertEqual(listed['reserve_summary']['decision'],
                         'insufficient_records')

    def test_restart_marks_running_interrupted(self):
        # §31: 再起動相当（DelegateService再生成）で running 記録が
        # interrupted になり、継続入口が付く。
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))
        self.ask_mode = 'slow'
        result, error = self.call('delegate_planning', {
            'prompt': 'plan', 'async_mode': True, 'budget_seconds': 60})
        self.assertFalse(error, result)
        sid = result['session_id']
        # 実サーバ再起動では旧プロセスのタスクは消える。ここでは
        # 記録だけを残してサービスを再生成し、起動時処理を見る。
        from studio.delegate_service import DelegateService
        import pathlib as _pl
        # runtime は base の親配下。既存記録の場所から逆算する。
        listed, error = self.call('list_delegation_sessions', {})
        self.assertFalse(error, listed)
        # base はテスト用一時ディレクトリ配下 local-ai-studio。
        # DelegateService の生成自体が起動時interrupted化を行うため、
        # 同じ runtime を指す base を探す代わりに、記録ファイルへ
        # 直接 SessionStore 経由で再起動相当処理を適用する。
        from studio.delegation_session import SessionStore
        candidates = list(_pl.Path(self.project.parent).rglob(
            'delegation-sessions.json'))
        self.assertTrue(candidates)
        store = SessionStore(candidates[0])
        changed = store.mark_interrupted()
        self.assertIn(sid, changed)
        got, error = self.call('get_delegation_session',
                               {'session_id': sid})
        self.assertFalse(error, got)
        self.assertEqual(got['status'], 'interrupted')
        self.assertEqual(got['failure_code'], 'restart_interrupted')
        self.assertIn('session_id', got['continuation'])
        self.ask_mode = 'ok'

    def test_double_continuation_of_interrupted_is_rejected(self):
        # §32: interrupted記録への同時継続は1件だけ成立する。
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))
        self.ask_mode = 'slow'
        result, error = self.call('delegate_planning', {
            'prompt': 'plan', 'async_mode': True, 'budget_seconds': 60})
        self.assertFalse(error, result)
        sid = result['session_id']
        cancelled, error = self.call('cancel_delegation_session',
                                     {'session_id': sid})
        self.assertFalse(error, cancelled)
        self.assertEqual(cancelled['status'], 'cancelled')
        first, error = self.call('delegate_planning', {
            'prompt': 'continue', 'async_mode': True,
            'budget_seconds': 60, 'session_id': sid})
        self.assertFalse(error, first)
        self.assertEqual(first['status'], 'running')
        second, error = self.call('delegate_planning', {
            'prompt': 'continue again', 'async_mode': True,
            'budget_seconds': 60, 'session_id': sid})
        self.assertTrue(error, second)
        self.assertIn('Continuation already in progress',
                      json.dumps(second, ensure_ascii=False))
        self.ask_mode = 'ok'

    def test_async_mode_validation_error_is_immediate(self):
        # セッション作成前の検証失敗は受付にせずその場でエラーにする。
        result, error = self.call('delegate_planning', {
            'prompt': 'plan', 'async_mode': True,
            'workspace': 'unregistered'})
        self.assertTrue(error, result)

class DelegateFailureMessageTest(unittest.TestCase):
    def test_classification(self):
        cases = [
            (RuntimeError('specialist: generation/context limit reached'),
             'output_limit'),
            (RuntimeError('specialist: empty response'), 'empty_response'),
            (RuntimeError('specialist: upstream stream ended without done'),
             'upstream_ended'),
            (RuntimeError('boom'), 'model_error'),
        ]
        for error, code in cases:
            self.assertEqual(classify_delegate_failure(error)[0], code)

    def test_failure_message_records_partial_chars(self):
        text = delegate_failure_message(
            'planning', 'qwen', False, 120, 100, 120.0, partial_chars=42)
        self.assertIn('partial_answer_retained=true', text)
        self.assertIn('partial_chars=42', text)
        self.assertIn('partial_answerに途中までの回答', text)

    def test_deadline_message_without_hints_when_thinking_false(self):
        text = delegate_failure_message(
            'code', 'mellum', False, 360, 100, 360.04)
        self.assertIn('thinking=false', text)
        self.assertNotIn('thinking=falseで再試行', text)
        self.assertNotIn('8000字超', text)


if __name__ == '__main__':
    unittest.main()
