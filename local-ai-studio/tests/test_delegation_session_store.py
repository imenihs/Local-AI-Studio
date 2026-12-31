"""設計ID T: 委任セッションの保存・競合・破損からの復帰・取消の単体試験。"""
import tempfile
import unittest
from pathlib import Path

from studio.delegation_session import MEANING_JUDGMENT_INVENTORY, SessionStore


class SessionStoreTest(unittest.TestCase):
    def test_one_file_has_one_lock_even_before_its_folder_exists(self):
        # 別の書き方の同じファイルで錠が分かれ、中断の記録が進捗の保存で
        # 消えることがあった。
        with tempfile.TemporaryDirectory() as tmp:
            first = SessionStore(
                Path(tmp) / 'other' / '..' / 'runtime' / 'sessions.json')
            path = Path(tmp).resolve() / 'runtime' / 'sessions.json'
            path.parent.mkdir()
            self.assertIs(first._lock, SessionStore(path)._lock)

    def test_create_reject_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            rec = store.create({'role': 'review', 'status': 'complete'})
            sid = rec['session_id']
            rejected = store.add_rejection(sid, '根拠不足', '参照が無い')
            self.assertEqual(rejected['status'], 'rejected')
            again = SessionStore(Path(tmp) / 'sessions.json').get(sid)
            self.assertEqual(again['rejections'][0]['text'], '参照が無い')
            self.assertIsNone(store.get('unknown'))

    def test_list_summaries_newest_first_and_status_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            store.create({'role': 'review', 'status': 'complete',
                          'answer': 'abc', 'manifest': {'workspace': 'self'}})
            second = store.create({'role': 'code', 'status': 'running',
                                   'partial_answer': 'xy'})
            listed = store.list(limit=10)
            self.assertEqual(listed['total'], 2)
            self.assertEqual(listed['sessions'][0]['session_id'],
                             second['session_id'])
            self.assertEqual(listed['sessions'][0]['partial_answer_chars'], 2)
            self.assertNotIn('answer', listed['sessions'][0])
            only = store.list(status='complete')
            self.assertEqual([s['role'] for s in only['sessions']], ['review'])
            with self.assertRaises(ValueError):
                store.list(limit=0)


class SessionStoreConcurrencyTest(unittest.TestCase):
    # §31: 記録競合・起動時interrupted化・予約集計入口。
    def test_concurrent_updates_do_not_lose_records(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sessions.json'
            store = SessionStore(path)
            ids = [store.create({'role': 'review', 'status': 'running'})
                   ['session_id'] for _ in range(8)]
            errors = []
            def worker(sid, n):
                try:
                    for i in range(20):
                        # 別インスタンス経由でも同一パスは直列化される。
                        SessionStore(path).update(
                            sid, partial_answer='x' * (n + i))
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
            threads = [threading.Thread(target=worker, args=(sid, n))
                       for n, sid in enumerate(ids)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            listed = store.list(limit=100)
            self.assertEqual(listed['total'], 8)
            for sid in ids:
                self.assertIsNotNone(store.get(sid))

    def test_mark_interrupted_keeps_reach_and_continuation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            running = store.create({'role': 'review', 'status': 'running',
                                    'partial_answer': '途中',
                                    'work_session_id': 'w1'})
            done = store.create({'role': 'review', 'status': 'complete',
                                 'answer': '完了'})
            changed = store.mark_interrupted()
            self.assertEqual(changed, [running['session_id']])
            got = store.get(running['session_id'])
            self.assertEqual(got['status'], 'interrupted')
            self.assertEqual(got['failure_code'], 'restart_interrupted')
            self.assertEqual(got['partial_answer'], '途中')
            self.assertIn('session_id', got['continuation'])
            self.assertEqual(store.get(done['session_id'])['status'],
                             'complete')
            # 二度目は対象なし（最終状態を上書きしない）。
            self.assertEqual(store.mark_interrupted(), [])

    def test_list_includes_reserve_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            store.create({'role': 'review', 'status': 'complete',
                          'manifest': {'input_breakdown': {
                              'full_prompt_tokens': 1000}}})
            listed = store.list(limit=10)
            summary = listed['reserve_summary']
            self.assertEqual(summary['records'], 1)
            self.assertEqual(summary['decision'], 'insufficient_records')
            self.assertEqual(summary['min_records'], 10)


    def test_list_includes_budget_guidance(self):
        # §37: 一覧へ過去実績の予算目安を出す。自動判定はしない。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            for status, extended in (('complete', False),
                                     ('partial', True)):
                store.create({
                    'role': 'review', 'model': 'gemma', 'thinking': True,
                    'status': status, 'elapsed_seconds': 100.0,
                    'manifest': {'budget_class': 'quick'},
                    'progress_summary': {
                        'budget_used_percent': 100.0,
                        'budget_extended': extended,
                        'thinking_chars_per_minute': 1500.0}})
            store.create({'role': 'review', 'model': 'gemma',
                          'thinking': True, 'status': 'running',
                          'manifest': {'budget_class': 'quick'}})
            guidance = store.list(limit=10)['budget_guidance']
            self.assertEqual(guidance['records'], 2)
            quick = guidance['by_budget_class']['quick']
            self.assertEqual(quick['records'], 2)
            self.assertEqual(quick['complete_rate'], 0.5)
            self.assertEqual(quick['extended_rate'], 0.5)
            self.assertEqual(
                quick['avg_thinking_chars_per_minute'], 1500.0)
            # 一致しない組み合わせは件数0を明示する。
            none = store.budget_guidance(model='qwen', thinking=False)
            self.assertEqual(none['records'], 0)
            self.assertEqual(none['by_budget_class'], {})

    def test_budget_guidance_summary_points(self):
        # §44: 結果・受付向け要点は詳細集計を含まず、一覧は詳細を残す。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            store.create({
                'role': 'review', 'model': 'gemma', 'thinking': False,
                'status': 'complete', 'elapsed_seconds': 10.0,
                'manifest': {'budget_class': 'quick',
                             'input_breakdown': {
                                 'full_prompt_tokens': 500}},
                'progress_summary': {'budget_used_percent': 10.0,
                                     'budget_extended': False},
                'outcome': {'outcome': 'adopted'}})
            store.create({
                'role': 'review', 'model': 'gemma', 'thinking': False,
                'status': 'partial', 'elapsed_seconds': 100.0,
                'manifest': {'budget_class': 'quick'}})
            points = store.budget_guidance(
                model='gemma', thinking=False, detail='summary',
                budget_class='quick')
            self.assertEqual(points['detail'], 'summary')
            self.assertEqual(points['records'], 2)
            self.assertEqual(points['outcome']['recorded_rate'], 0.5)
            self.assertEqual(points['outcome']['usable_rate'], 1.0)
            self.assertEqual(
                points['outcome']['recent']['recorded_rate'], 0.5)
            self.assertEqual(
                points['selected_budget_class']['records'], 2)
            self.assertEqual(
                points['selected_budget_class']['complete_rate'], 0.5)
            self.assertIn('list_delegation_sessions',
                          points['detail_available'])
            for detailed in ('composition', 'by_request_band',
                             'by_budget_class', 'outcome_summary'):
                self.assertNotIn(detailed, points)
            # 一覧は従来どおり詳細（detail=full）を返す。
            full = store.list(limit=10)['budget_guidance']
            self.assertEqual(full['detail'], 'full')
            self.assertIn('composition', full)
            self.assertIn('by_model_role', full['outcome_summary'])
            # 対象0件では件数0と率nullを明示する。
            none = store.budget_guidance(
                model='qwen', thinking=False, detail='summary',
                budget_class='deep')
            self.assertEqual(none['records'], 0)
            self.assertIsNone(none['outcome']['recorded_rate'])
            self.assertEqual(
                none['selected_budget_class']['records'], 0)
            self.assertIsNone(
                none['selected_budget_class']['complete_rate'])

    def test_budget_guidance_request_bands_and_missing(self):
        # §38: 依頼量帯層別と欠測区別。欠測は分母から除く。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            # quick: 軽い依頼でcomplete、依頼量欠測でpartial（古い記録）。
            store.create({
                'role': 'review', 'model': 'gemma', 'thinking': False,
                'status': 'complete', 'elapsed_seconds': 10.0,
                'manifest': {'budget_class': 'quick',
                             'input_breakdown': {
                                 'full_prompt_tokens': 500}},
                'progress_summary': {'budget_used_percent': 10.0,
                                     'budget_extended': False,
                                     'thinking_chars_per_minute': 0.0}})
            store.create({
                'role': 'review', 'model': 'gemma', 'thinking': False,
                'status': 'partial', 'elapsed_seconds': 100.0,
                'manifest': {'budget_class': 'quick'}})
            # standard: 重い依頼でpartial、延長実測あり。
            store.create({
                'role': 'review', 'model': 'gemma', 'thinking': False,
                'status': 'partial', 'elapsed_seconds': 300.0,
                'manifest': {'budget_class': 'standard',
                             'input_breakdown': {
                                 'full_prompt_tokens': 7000}},
                'progress_summary': {'budget_used_percent': 100.0,
                                     'budget_extended': True,
                                     'thinking_chars_per_minute': 0.0}})
            guidance = store.list(limit=10)['budget_guidance']
            quick = guidance['by_budget_class']['quick']
            # 延長率は実測1件だけが分母で、欠測1件を明示する。
            self.assertEqual(quick['extended_rate'], 0.0)
            self.assertEqual(quick['extended_measured'], 1)
            self.assertEqual(quick['extended_missing'], 1)
            self.assertEqual(quick['avg_request_tokens'], 500.0)
            self.assertEqual(quick['request_tokens_missing'], 1)
            self.assertEqual(quick['budget_used_missing'], 1)
            standard = guidance['by_budget_class']['standard']
            self.assertEqual(standard['avg_request_tokens'], 7000.0)
            self.assertEqual(standard['extended_rate'], 1.0)
            bands = guidance['by_request_band']
            self.assertEqual(
                sum(b['records'] for b in bands.values()),
                guidance['records'])
            self.assertEqual(bands['lt_1000']['records'], 1)
            self.assertEqual(
                bands['lt_1000']['by_budget_class']['quick']
                ['complete_rate'], 1.0)
            self.assertEqual(bands['unknown']['records'], 1)
            self.assertEqual(
                bands['gte_6000']['by_budget_class']['standard']
                ['statuses'], {'partial': 1})

    def test_budget_guidance_coverage_and_composition(self):
        # §39: 全体内訳と実測カバレッジ要約。合計は対象件数と一致。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            store.create({
                'role': 'review', 'model': 'gemma', 'thinking': False,
                'status': 'complete', 'elapsed_seconds': 10.0,
                'manifest': {'budget_class': 'quick',
                             'input_breakdown': {
                                 'full_prompt_tokens': 500}},
                'progress_summary': {'budget_used_percent': 10.0,
                                     'budget_extended': False,
                                     'thinking_chars_per_minute': 0.0}})
            # thinking未指定・モデル未記録・実測なしの古い記録。
            store.create({'role': 'review', 'status': 'partial',
                          'manifest': {'budget_class': 'quick'}})
            store.create({
                'role': 'design', 'model': 'gemma', 'thinking': True,
                'status': 'partial', 'elapsed_seconds': 300.0,
                'manifest': {'budget_class': 'standard',
                             'input_breakdown': {
                                 'full_prompt_tokens': 7000}},
                'progress_summary': {'budget_used_percent': 100.0,
                                     'budget_extended': True,
                                     'thinking_chars_per_minute': 1500.0}})
            guidance = store.list(limit=10)['budget_guidance']
            self.assertEqual(list(guidance)[:8],
                             ['basis', 'detail', 'model', 'thinking',
                              'records',
                              'coverage', 'recent_coverage',
                              'composition'])
            coverage = guidance['coverage']
            self.assertEqual(coverage['records'], 3)
            self.assertEqual(coverage['request_tokens'],
                             {'measured': 2, 'missing': 1,
                              'coverage_rate': 0.667})
            self.assertEqual(coverage['extended']['measured'], 2)
            self.assertEqual(coverage['elapsed_seconds']['missing'], 1)
            composition = guidance['composition']
            total = sum(bucket['records']
                        for by_thinking in composition.values()
                        for bucket in by_thinking.values())
            self.assertEqual(total, guidance['records'])
            self.assertEqual(
                composition['gemma']['no_thinking']['complete_rate'],
                1.0)
            self.assertEqual(
                composition['gemma']['thinking']['statuses'],
                {'partial': 1})
            self.assertEqual(
                composition['unknown']['default']['records'], 1)
            # 対象0件では件数0とカバレッジ率nullを明示する。
            none = store.budget_guidance(model='qwen', thinking=False)
            self.assertEqual(none['coverage']['records'], 0)
            self.assertIsNone(
                none['coverage']['request_tokens']['coverage_rate'])
            self.assertEqual(none['composition'], {})

    def test_budget_guidance_recent_coverage(self):
        # §40: 直近20件の実測率を全体率と区別して読める。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            # 古い記録5件は実測なし（記録項目導入前を想定）。
            for i in range(5):
                store.create({
                    'role': 'review', 'model': 'gemma',
                    'thinking': False, 'status': 'partial',
                    'created_at': 1000.0 + i,
                    'manifest': {'budget_class': 'quick'}})
            # 直近20件は全項目実測あり。
            for i in range(20):
                store.create({
                    'role': 'review', 'model': 'gemma',
                    'thinking': False, 'status': 'complete',
                    'created_at': 2000.0 + i, 'elapsed_seconds': 10.0,
                    'manifest': {'budget_class': 'quick',
                                 'input_breakdown': {
                                     'full_prompt_tokens': 500}},
                    'progress_summary': {
                        'budget_used_percent': 10.0,
                        'budget_extended': False,
                        'thinking_chars_per_minute': 0.0}})
            guidance = store.list(limit=10)['budget_guidance']
            self.assertEqual(guidance['coverage']['records'], 25)
            self.assertEqual(
                guidance['coverage']['request_tokens']
                ['coverage_rate'], 0.8)
            recent = guidance['recent_coverage']
            self.assertEqual(
                recent['window'],
                'latest_20_finished_by_created_at')
            self.assertEqual(recent['records'], 20)
            self.assertEqual(
                recent['request_tokens']['coverage_rate'], 1.0)
            self.assertEqual(
                recent['extended']['coverage_rate'], 1.0)
            # 対象0件では件数0と率nullを明示する。
            none = store.budget_guidance(model='qwen', thinking=False)
            self.assertEqual(none['recent_coverage']['records'], 0)
            self.assertIsNone(none['recent_coverage']
                              ['request_tokens']['coverage_rate'])

    def test_outcome_record_and_summary(self):
        # §41: 採否記録で到達状態は変わらず、未記録は不採用と
        # 数えず、partial/rejected理由は却下記録へ同期する。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            a = store.create({'role': 'review', 'model': 'gemma',
                              'thinking': False, 'status': 'complete',
                              'manifest': {'budget_class': 'quick'}})
            b = store.create({'role': 'review', 'model': 'gemma',
                              'thinking': False, 'status': 'complete',
                              'manifest': {'budget_class': 'quick'}})
            c = store.create({'role': 'code', 'model': 'mellum',
                              'status': 'partial',
                              'manifest': {'budget_class': 'quick'}})
            store.record_outcome(a['session_id'], 'adopted')
            saved = store.record_outcome(
                b['session_id'], 'partial', '区切り明示だけ採用')
            self.assertEqual(saved['status'], 'complete')
            self.assertEqual(saved['outcome']['outcome'], 'partial')
            self.assertEqual(saved['rejections'][-1]['category'],
                             'outcome_partial')
            guidance = store.list(limit=10)['budget_guidance']
            summary = guidance['outcome_summary']
            self.assertEqual(summary['records'], 3)
            self.assertEqual(summary['recorded'], 2)
            self.assertEqual(summary['unrecorded'], 1)
            self.assertEqual(summary['usable_rate'], 1.0)
            self.assertEqual(summary['adopted_rate'], 0.5)
            bucket = summary['by_model_role']['gemma']['review']
            self.assertEqual(bucket['adopted'], 1)
            self.assertEqual(bucket['partial'], 1)
            self.assertEqual(
                summary['by_model_role']['mellum']['code']
                ['usable_rate'], None)
            listed = {s['session_id']: s
                      for s in store.list(limit=10)['sessions']}
            self.assertEqual(listed[a['session_id']]['outcome'],
                             'adopted')
            self.assertIsNone(listed[c['session_id']]['outcome'])
            # §42: 一覧は未記録の真偽だけを出し、記録済みはFalse。
            self.assertFalse(
                listed[a['session_id']]['outcome_unrecorded'])
            self.assertTrue(
                listed[c['session_id']]['outcome_unrecorded'])
            with self.assertRaises(ValueError):
                store.record_outcome(a['session_id'], 'unknown')

    def test_outcome_recent_recorded_rate(self):
        # §43: 直近20件の記録率を全体率と区別して読める。
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            # 古い記録5件は未記録（促し接点の導入前を想定）。
            for i in range(5):
                store.create({
                    'role': 'review', 'model': 'gemma',
                    'thinking': False, 'status': 'complete',
                    'created_at': 1000.0 + i,
                    'manifest': {'budget_class': 'quick'}})
            # 直近20件は15件記録済み・5件未記録。
            for i in range(20):
                rec = store.create({
                    'role': 'review', 'model': 'gemma',
                    'thinking': False, 'status': 'complete',
                    'created_at': 2000.0 + i,
                    'manifest': {'budget_class': 'quick'}})
                if i < 15:
                    store.record_outcome(rec['session_id'], 'adopted')
            summary = store.list(limit=10)['budget_guidance'][
                'outcome_summary']
            self.assertEqual(summary['records'], 25)
            self.assertEqual(summary['recorded'], 15)
            self.assertEqual(summary['recorded_rate'], 0.6)
            recent = summary['recent']
            self.assertEqual(
                recent['window'],
                'latest_20_finished_by_created_at')
            self.assertEqual(recent['records'], 20)
            self.assertEqual(recent['recorded'], 15)
            self.assertEqual(recent['unrecorded'], 5)
            self.assertEqual(recent['recorded_rate'], 0.75)
            self.assertEqual(recent['usable_rate'], 1.0)
            # 対象0件では件数0と率nullを明示する。
            none = store.budget_guidance(
                model='qwen', thinking=False)['outcome_summary']
            self.assertEqual(none['records'], 0)
            self.assertIsNone(none['recorded_rate'])
            self.assertEqual(none['recent']['records'], 0)
            self.assertIsNone(none['recent']['recorded_rate'])
            self.assertIsNone(none['recent']['usable_rate'])

    def test_outcome_prompt_only_unrecorded_finished(self):
        # §42: 案内は未記録の終了済みだけ。記録済み・実行中・
        # 集計対象外の状態では出さず、必須化もしない。
        from studio.budget_guidance import outcome_prompt
        prompt = outcome_prompt('sid1', 'complete', None)
        self.assertTrue(prompt['unrecorded'])
        self.assertIn('record_delegation_outcome', prompt['how'])
        self.assertIn('任意', prompt['how'])  # §45で案内文を短縮
        self.assertIsNone(outcome_prompt('sid1', 'complete', 'adopted'))
        self.assertIsNone(outcome_prompt('sid1', 'running', None))
        self.assertIsNone(outcome_prompt('sid1', 'cancelled', None))

    def test_manifest_summary_keeps_range_without_detail(self):
        # §45: 結果応答の要点は供給範囲と件数だけ。sha256等の
        # 詳細キーは回収応答側に残し、0件でも件数0を明示する。
        from studio.delegation_session import manifest_summary
        summary = manifest_summary({
            'context_token_budget': 1000,
            'context_ceiling_tokens': 16384,
            'files': [
                {'path': 'a.py', 'supplied': True, 'sha256': 'x',
                 'supplied_range': [1, 10], 'truncated': False,
                 'partial_range': True, 'next_start': None,
                 'outside_ranges': [[11, 20]]},
                {'path': 'b.py', 'supplied': False, 'truncated': True,
                 'supplied_range': None, 'next_start': 1,
                 'reason': '文脈予算超過のため未供給'},
            ]})
        self.assertEqual(summary['detail'], 'summary')
        self.assertEqual(summary['files_count'], 2)
        self.assertEqual(summary['truncated_count'], 1)
        self.assertEqual(summary['unsupplied_count'], 1)
        self.assertEqual(summary['files'][0]['supplied_range'], [1, 10])
        self.assertFalse(summary['files'][0]['scope_specified'])
        self.assertNotIn('sha256', summary['files'][0])
        self.assertNotIn('outside_ranges', summary['files'][0])
        self.assertNotIn('reason', summary['files'][1])
        self.assertIn('get_delegation_session', summary['detail_via'])
        empty = manifest_summary({})
        self.assertEqual(empty['files_count'], 0)
        self.assertEqual(empty['truncated_count'], 0)
        self.assertEqual(empty['unsupplied_count'], 0)

    def test_update_if_status_guards_final_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            rec = store.create({'role': 'review', 'status': 'cancelled'})
            self.assertIsNone(store.update_if_status(
                rec['session_id'], 'running', status='complete'))
            self.assertEqual(store.get(rec['session_id'])['status'],
                             'cancelled')


class InventoryTest(unittest.TestCase):
    def test_inventory_covers_delegate_path(self):
        places = ' '.join(x['place'] for x in MEANING_JUDGMENT_INVENTORY)
        for key in ('deadline', 'files', 'temperature', 'parse_object',
                    'instruction_conflicts'):
            self.assertIn(key, places)
        self.assertTrue(all(x['class'] in ('残す', '撤去', '置換')
                            for x in MEANING_JUDGMENT_INVENTORY))


class RecordRecoveryTest(unittest.TestCase):
    """§32: 破損隔離・継続claim。"""

    def test_corrupt_record_quarantined_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sessions.json'
            path.write_text('{broken json', encoding='utf-8')
            store = SessionStore(path)
            self.assertEqual(store.list()['total'], 0)
            health = store.record_health()
            self.assertEqual(len(health['corrupt_quarantined']), 1)
            quarantined = Path(tmp) / health['corrupt_quarantined'][0]
            self.assertEqual(quarantined.read_text(encoding='utf-8'),
                             '{broken json')
            rec = store.create({'role': 'review', 'status': 'running'})
            self.assertEqual(store.get(rec['session_id'])['status'],
                             'running')
            self.assertTrue(quarantined.exists())

    def test_invalid_shape_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sessions.json'
            path.write_text('{"not": "a list"}', encoding='utf-8')
            store = SessionStore(path)
            self.assertEqual(store.list()['total'], 0)
            self.assertEqual(
                len(store.record_health()['corrupt_quarantined']), 1)

    def test_missing_file_is_normal_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            self.assertEqual(store.list()['total'], 0)
            self.assertEqual(
                store.record_health()['corrupt_quarantined'], [])

    def test_continuation_claim_blocks_double_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            rec = store.create({'role': 'review',
                                'status': 'interrupted'})
            token = store.claim_continuation(
                rec['session_id'], 'session_id', ('running',))
            self.assertTrue(token and token != 'not_applicable')
            self.assertIsNone(store.claim_continuation(
                rec['session_id'], 'session_id', ('running',)))
            child = store.create({'role': 'review', 'status': 'running'})
            self.assertTrue(store.bind_continuation_claim(
                rec['session_id'], 'session_id', token,
                child['session_id']))
            self.assertIsNone(store.claim_continuation(
                rec['session_id'], 'session_id', ('running',)))
            store.update(child['session_id'], status='complete')
            token2 = store.claim_continuation(
                rec['session_id'], 'session_id', ('running',))
            self.assertTrue(token2 and token2 != 'not_applicable')
            self.assertTrue(store.release_continuation_claim(
                rec['session_id'], 'session_id', token2))

    def test_continuation_claim_not_applicable_for_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            rec = store.create({'role': 'review', 'status': 'complete'})
            self.assertEqual(store.claim_continuation(
                rec['session_id'], 'session_id', ('running',)),
                'not_applicable')


class CancelWaitTimeoutTest(unittest.TestCase):
    """§32: 取消待ち超過時は取消要求中を記録して返す。"""

    def test_cancel_wait_timeout_records_cancel_requested(self):
        import asyncio
        from studio.delegate_service import DelegateService
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'local-ai-studio'
            base.mkdir()
            service = DelegateService({}, base, ask=None, jobs=None)
            rec = service._sessions.create(
                {'role': 'review', 'status': 'running'})

            async def stubborn():
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    await asyncio.sleep(30)
                    raise

            async def run():
                task = asyncio.ensure_future(stubborn())
                await asyncio.sleep(0.05)
                service._active[rec['session_id']] = {'task': task}
                try:
                    return await service.cancel_delegation_session(
                        rec['session_id'], wait_seconds=0.2)
                finally:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

            result = asyncio.run(run())
            self.assertFalse(result['cancelled'])
            self.assertTrue(result['cancel_requested'])
            got = service.get_delegation_session(rec['session_id'])
            self.assertEqual(got['phase'], 'cancel_requested')
            self.assertTrue(got['cancel_requested_at'])


class Draft7Test(unittest.TestCase):
    """§33: loading区別・claim解放・隔離運用・取消後完了表示。"""

    def _service(self, tmp, ask=None):
        from studio.delegate_service import DelegateService
        base = Path(tmp) / 'local-ai-studio'
        base.mkdir()

        class _Clean:
            def clean(self, text):
                return text or ''

        class _Jobs:
            events_store = _Clean()

        config = {'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}}
        return DelegateService(config, base, ask=ask, jobs=_Jobs())

    def test_quarantine_health_has_details_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sessions.json'
            path.write_text('{broken', encoding='utf-8')
            store = SessionStore(path)
            store.list()
            health = store.record_health()
            self.assertEqual(health['quarantine_retention_days'], 90)
            self.assertIn('自動削除はせず', health['quarantine_recovery'])
            detail = health['corrupt_quarantined_details'][0]
            self.assertEqual(detail['name'],
                             health['corrupt_quarantined'][0])
            self.assertGreater(detail['size_bytes'], 0)
            self.assertIsNotNone(detail['age_days'])

    def test_claim_released_when_context_build_fails(self):
        import asyncio
        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp)
            rec = service._sessions.create(
                {'role': 'review', 'status': 'cancelled'})

            def boom(**kwargs):
                raise RuntimeError('context failed')

            service._build_delegate_context = boom
            with self.assertRaises(RuntimeError):
                asyncio.run(service.specialist(
                    'review', '続けて', fetch_urls=False,
                    session_id=rec['session_id']))
            # 解放済みなので次回継続claimが即座に成立する。
            token = service._sessions.claim_continuation(
                rec['session_id'], 'session_id', ('running',))
            self.assertTrue(token and token != 'not_applicable')

    def test_initial_phase_is_not_owned_by_runtime(self):
        import asyncio
        seen = {}

        async def ask(role, prompt, partial_sink=None, phase_sink=None, **_):
            seen['phase'] = (phase_sink or {}).get('phase')
            return '回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask=ask)
            result = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False,
                budget_class='quick'))
            # §35: 予算実行層はloadingへ進めない。ロック待ちは
            # エンジン層、loadingは推論層が所有する。
            self.assertIsNone(seen['phase'])
            self.assertEqual(result['status'], 'complete')
            self.assertFalse(result['cancel_requested'])

    def test_cancel_requested_after_completion_is_shown(self):
        import asyncio
        holder = {}

        async def ask(role, prompt, partial_sink=None, phase_sink=None, **_):
            service = holder['service']
            listed = service.list_delegation_sessions(limit=5)
            sid = listed['sessions'][0]['session_id']
            import time as _time
            service._sessions.update(
                sid, phase='cancel_requested',
                cancel_requested_at=_time.time())
            return '完了した回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask=ask)
            holder['service'] = service
            result = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False,
                budget_class='quick'))
            # 回答は捨てず、取消要求の事実を併記する。
            self.assertEqual(result['status'], 'complete')
            self.assertEqual(result['answer'], '完了した回答')
            self.assertTrue(result['cancel_requested'])
            listed = service.list_delegation_sessions(limit=5)
            self.assertTrue(listed['sessions'][0]['cancel_requested'])

    def test_thinking_progress_and_phase_history(self):
        # §34: thinking本文は保存せず文字数だけを進展として出し、
        # phase遷移履歴が時刻付きで辿れること。
        import asyncio
        from studio.delegation import record_phase, record_thinking

        async def ask(role, prompt, partial_sink=None, phase_sink=None, **_):
            # 実エンジン経路を模す: ロック取得後にloading、thinking、
            # generatingへ所有層が遷移させる（§35）。
            record_phase(phase_sink, 'waiting_resource')
            record_phase(phase_sink, 'loading')
            record_thinking(phase_sink, 120)
            record_thinking(phase_sink, 80)
            record_phase(phase_sink, 'generating')
            return '回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask=ask)
            result = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False,
                budget_class='quick'))
            self.assertEqual(result['status'], 'complete')
            self.assertEqual(result['thinking_chars'], 200)
            phases = result['phase_history']  # §45: 結果はphase名列
            # 同一試行内で二重遷移がないこと（§35）。
            self.assertEqual(phases, ['waiting_resource', 'loading',
                                      'thinking', 'generating', 'done'])
            summary = result['progress_summary']
            self.assertEqual(summary['thinking_chars'], 200)
            self.assertEqual(summary['budget_seconds'], 120)
            self.assertLessEqual(summary['budget_remaining_seconds'], 120)
            self.assertIsNotNone(summary['budget_used_percent'])
            retrieved = service.get_delegation_session(
                result['session_id'])
            self.assertTrue(all('at' in h
                                for h in retrieved['phase_history']))
            listed = service.list_delegation_sessions(limit=5)
            self.assertEqual(listed['sessions'][0]['thinking_chars'], 200)
            self.assertTrue(listed['sessions'][0]['phase_history'])
            self.assertEqual(
                listed['sessions'][0]['progress_summary']['thinking_chars'],
                200)

    def test_progress_summary_materials(self):
        # §35: 待つべきかの自動判定はせず、思考量と予算残量の材料だけ。
        from studio.delegation import progress_summary
        sink = {'phase': 'thinking', 'thinking_chars': 600,
                'budget_limit_seconds': 300.0,
                'budget_counted_seconds': 60.0, 'budget_extended': False}
        summary = progress_summary(sink, partial_chars=10,
                                   elapsed_seconds=120.0)
        self.assertEqual(summary['budget_remaining_seconds'], 240.0)
        self.assertEqual(summary['budget_used_percent'], 20.0)
        self.assertEqual(summary['thinking_chars_per_minute'], 300.0)
        short = progress_summary(sink, elapsed_seconds=0.5)
        self.assertIsNone(short['thinking_chars_per_minute'])

    def test_thinking_progress_extends_budget_once(self):
        # §36: thinkingのみ進展して本文未到達でも進展として1回延長し、
        # 延長理由がprogress_summaryで読めること。進展なしは延長しない。
        import asyncio
        from studio.delegation import (new_partial_sink, progress_summary,
                                       record_thinking)

        async def thinking_ask(role, prompt, partial_sink=None,
                               phase_sink=None, **_kw):
            record_thinking(phase_sink, 500)
            await asyncio.sleep(0.25)
            return '延長後に到達した回答'

        async def stalled_ask(role, prompt, partial_sink=None,
                              phase_sink=None, **_kw):
            await asyncio.sleep(30)
            return '到達しない'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask=thinking_ask)
            phase = {}
            answer, counted, extended = asyncio.run(service._run_budgeted(
                'review', '答えて', None, True, 0.2,
                new_partial_sink(), phase))
            self.assertEqual(answer, '延長後に到達した回答')
            self.assertTrue(extended)
            self.assertEqual(phase.get('budget_extension_reason'),
                             'thinking')
            summary = progress_summary(phase, elapsed_seconds=counted)
            self.assertTrue(summary['budget_extended'])
            self.assertEqual(summary['budget_extension_reason'],
                             'thinking')
            # 追加取得などで延長が済んでいれば、もう延ばさない。
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(service._run_budgeted(
                    'review', '答えて', None, True, 0.1,
                    new_partial_sink(), {}, extended=True))
        with tempfile.TemporaryDirectory() as tmp2:
            service2 = self._service(tmp2, ask=stalled_ask)
            phase2 = {}
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(service2._run_budgeted(
                    'review', '答えて', None, True, 0.2,
                    new_partial_sink(), phase2))
            self.assertFalse(phase2.get('budget_extended'))
            self.assertIsNone(phase2.get('budget_extension_reason'))

    def test_quarantine_retention_exceeded_is_explicit(self):
        # §34: 保持目安超過が整理判断材料として明示されること。
        import os as _os
        import time as _time
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sessions.json'
            path.write_text('{broken', encoding='utf-8')
            store = SessionStore(path)
            store.list()
            health = store.record_health()
            self.assertEqual(health['quarantine_cleanup_candidates'], 0)
            self.assertFalse(
                health['corrupt_quarantined_details'][0]
                ['retention_exceeded'])
            quarantined = Path(tmp) / health['corrupt_quarantined'][0]
            old = _time.time() - 100 * 86400
            _os.utime(quarantined, (old, old))
            health = store.record_health()
            self.assertEqual(health['quarantine_cleanup_candidates'], 1)
            self.assertTrue(
                health['corrupt_quarantined_details'][0]
                ['retention_exceeded'])
            self.assertGreater(health['quarantine_oldest_age_days'], 90)


if __name__ == '__main__':
    unittest.main()
