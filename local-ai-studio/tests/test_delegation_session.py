# -*- coding: utf-8 -*-
"""設計ID T第1段階: 委任セッション・予算・文脈・訂正ループの単体試験。"""
import tempfile
import unittest
from pathlib import Path

from studio.delegation_session import (
    BUDGET_CLASSES, MEANING_JUDGMENT_INVENTORY, SessionStore,
    build_file_context, compact_fetched_sections, continuation_slice,
    coverage_declarations,
    coverage_table, derive_coverage,
    evidence_ranges, evidence_refs, fetch_share,
    normalize_carried_answer,
    normalize_evidence_ref, parse_evidence_ref, resource_wait_limit,
    summarize_fetched_section, summarize_input_breakdowns,
    parse_fetch_requests,
    parse_file_spec, progress_extension, resolve_budget,
    validate_answer,
    validate_coverage)


class CarriedAnswerTest(unittest.TestCase):
    def test_coverage_declaration_stripped_on_carry(self):
        # 前回の申告は今回の供給には無効なので引継ぎ時に除去する（§26）。
        answer = ('[カバレッジ: 実パス=追加取得済] 結論です。'
                  '[根拠: studio/a.py]')
        carried = normalize_carried_answer(answer)
        self.assertNotIn('カバレッジ', carried)
        self.assertIn('結論です', carried)
        self.assertIn('[根拠: studio/a.py]', carried)


class BudgetTest(unittest.TestCase):
    def test_budget_classes_and_custom(self):
        self.assertEqual(resolve_budget(), (300, 'standard'))
        self.assertEqual(resolve_budget('quick'), (120, 'quick'))
        self.assertEqual(resolve_budget('deep'), (600, 'deep'))
        self.assertEqual(resolve_budget(budget_seconds=42), (42, 'custom'))
        self.assertEqual(BUDGET_CLASSES,
                         {'quick': 120, 'standard': 300, 'deep': 600})

    def test_fetch_share_keeps_continuation_usable(self):
        # 2回目の取得でも数行だけにならない配分であること。
        self.assertGreater(fetch_share(16384, 5500, 2900, 1), 4000)
        self.assertEqual(fetch_share(8192, 7000, 3000, 1), 600)

    def test_progress_extension_only_when_remaining_is_low(self):
        self.assertEqual(progress_extension(120, 118, False), 60.0)
        self.assertEqual(progress_extension(120, 10, False), 0.0)
        self.assertEqual(progress_extension(120, 118, True), 0.0)

    def test_resource_wait_limit_is_bounded(self):
        # 資源待ちは生成予算に数えないが無制限にしない（§29）。
        self.assertEqual(resource_wait_limit(120), 120.0)
        self.assertEqual(resource_wait_limit(300), 300.0)
        self.assertEqual(resource_wait_limit(30), 120.0)

    def test_compact_counts_summary_and_omission_separately(self):
        # 単一取得分の切り詰めは要約置換ではなく本文省略と数える。
        big = '--- studio/a.py (1-400行) ---\n' + 'x = 1\n' * 4000
        sections, summarized, omitted = compact_fetched_sections(
            [big], base_tokens=3000, ceiling_tokens=16384)
        self.assertEqual(summarized, 0)
        self.assertEqual(omitted, 1)
        self.assertEqual(len(sections), 1)
        # 複数取得分では古い分が要約へ置換される。
        old = ('--- studio/a.py (1-100行) ---\ndef alpha():\n'
               + '    pass\n' * 2000)
        new = '--- studio/b.py (1-100行) ---\n' + 'y = 2\n' * 2000
        sections, summarized, omitted = compact_fetched_sections(
            [old, new], base_tokens=3000, ceiling_tokens=16384)
        self.assertGreaterEqual(summarized + omitted, 1)
        self.assertTrue(any('要約（原文ではない）' in s or 'studio/b.py' in s
                            for s in sections))

    def test_reserve_review_needs_measured_records(self):
        # 実測記録が判定基準未満では予約を変えない（§29）。
        rec = {'input_breakdown': {'full_prompt_tokens': 3500},
               'context_summarization': {'summarized': 1, 'omitted': 0}}
        out = summarize_input_breakdowns([rec] * 3)
        self.assertEqual(out['decision'], 'insufficient_records')
        self.assertEqual(out['records'], 3)
        out = summarize_input_breakdowns([rec] * 10)
        self.assertEqual(out['decision'], 'reviewable')
        self.assertEqual(out['summarized_rate'], 1.0)
        self.assertEqual(out['fetch_reserve_tokens'], 2500)

    def test_unknown_budget_is_explicit_error(self):
        with self.assertRaises(ValueError):
            resolve_budget('huge')
        with self.assertRaises(ValueError):
            resolve_budget(budget_seconds=601)


class ManifestTest(unittest.TestCase):
    def test_files_supplied_with_truncation_explicit(self):
        # 予算は推定トークン。ASCII 100字は約38トークンなので、
        # 予算50では1件目が全供給され2件目が切り捨てになる。
        data = {'a.py': 'x' * 100, 'b.py': 'y' * 100}
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': data[p], 'total_lines': 1,
                                           'start': start, 'end': 1},
            ['a.py', 'b.py', 'missing.py'], 50)
        self.assertIn('x' * 100, section)
        self.assertFalse(manifest[0]['truncated'])
        self.assertTrue(manifest[1]['truncated'])
        self.assertLess(manifest[1]['chars_supplied'], 100)
        self.assertIn('how_to_get', manifest[1])
        self.assertFalse(manifest[2]['supplied'])
        self.assertTrue(all('sha256' in m for m in manifest[:2]))

    def test_truncated_file_carries_outline_with_line_numbers(self):
        # 大きなファイルの切り捨てでは、対象定義の行番号が索引で分かり
        # 追加取得の範囲を特定できること（先頭だけでは対象が落ちる）。
        lines = ['def head():', '    pass'] + ['# filler'] * 300 \
            + ['def target_function(arg):', '    return arg']
        text = '\n'.join(lines)
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': len(lines),
                                           'start': start,
                                           'end': len(lines)},
            ['big.py'], 300)
        self.assertTrue(manifest[0]['truncated'])
        self.assertIn('303: def target_function(arg):', section)
        self.assertIn('追加取得要求で範囲を指定', section)

    def test_continuation_slice_advances_past_supplied(self):
        supplied = [{'path': 'a.py', 'range': [1, 100]},
                    {'path': 'a.py', 'range': [101, 150]},
                    {'path': 'b.py', 'range': [1, 400]}]
        # 同じ範囲の再要求は未供給の続きへ変換される。
        self.assertEqual(
            continuation_slice('a.py', 1, 400, supplied), (151, 400, True))
        self.assertEqual(
            continuation_slice('a.py', 200, 300, supplied), (200, 300, False))
        self.assertIsNone(continuation_slice('a.py', 1, 150, supplied))
        self.assertEqual(
            continuation_slice('c.py', 1, 10, supplied), (1, 10, False))

    def test_truncated_manifest_has_next_start(self):
        lines = ['line %d' % i for i in range(1, 301)]
        text = '\n'.join(lines) + '\n'
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': len(lines),
                                           'start': start,
                                           'end': len(lines)},
            ['big.py'], 300)
        entry = manifest[0]
        self.assertTrue(entry['truncated'])
        self.assertEqual(entry['next_start'],
                         entry['supplied_range'][1] + 1)
        self.assertIn('続きは%s行から' % entry['next_start'],
                      coverage_table(manifest))

    def test_range_supply_is_partial_with_outside_ranges(self):
        # 範囲指定供給は切り捨てではないが範囲外未供給として明示され、
        # 範囲外の不存在を断定させない申告対象になること。
        lines = ['line %d' % i for i in range(1, 101)]
        text = '\n'.join(lines[0:40]) + '\n'
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': 100,
                                           'start': start, 'end': 40},
            ['a.py:1-40'], 100000)
        entry = manifest[0]
        self.assertFalse(entry['truncated'])
        self.assertTrue(entry['partial_range'])
        self.assertEqual(entry['outside_ranges'], [[41, 100]])
        table = coverage_table(manifest)
        self.assertTrue(entry['scope_specified'])
        self.assertIn('範囲指定供給（監督指定・範囲内のみ、範囲外未供給）', table)
        self.assertIn('範囲外 41-100行', table)
        missing, unconf = validate_coverage(
            'updateは存在しません', 'prose', ['a.py'],
            incomplete_paths={'a.py'})
        self.assertEqual(missing, ['a.py'])
        missing, unconf = validate_coverage(
            '[カバレッジ: a.py=範囲内のみ] 範囲内では未確認', 'prose',
            ['a.py'], incomplete_paths={'a.py'})
        self.assertEqual(missing, [])
        self.assertEqual(unconf, [])

    def test_file_spec_range_parsing(self):
        self.assertEqual(parse_file_spec('a/b.py'), ('a/b.py', 1, None))
        self.assertEqual(parse_file_spec('a/b.py:10-40'), ('a/b.py', 10, 40))
        self.assertEqual(parse_file_spec('a/b.py:10-'), ('a/b.py', 10, None))
        with self.assertRaises(ValueError):
            parse_file_spec('a/b.py:40-10')


class CorrectionTest(unittest.TestCase):
    def test_json_and_evidence_validation(self):
        self.assertIsNone(validate_answer('{"a":1}', 'json', set()))
        self.assertIsNotNone(validate_answer('not json', 'json', set()))
        self.assertIsNone(validate_answer('散文 [根拠: a.py]', 'prose', {'a.py'}))
        problem = validate_answer('散文 [根拠: z.py]', 'prose', {'a.py'})
        self.assertIn('z.py', problem[0])
        # 訂正指示には引用可能パスを明示し、モデルが推測で直さないようにする。
        self.assertIn('a.py', problem[1])
        self.assertIsNone(validate_answer('散文 [根拠: CLAUDE.md]', 'prose',
                                          {'CLAUDE.md'}))
        self.assertEqual(evidence_refs('[根拠: a.py] と [根拠: b.py]'),
                         ['a.py', 'b.py'])
        # 行範囲付き根拠参照はパス部分で照合され、未知参照にならない。
        self.assertIsNone(validate_answer(
            '本文 [根拠: a.py (128-136)]', 'prose', {'a.py'}))
        # 表記揺れ（§27）: 空白・コロン・全角・括弧・L・#・装飾を吸収し、
        # 形式の揺れだけで訂正予算を使わない。未知パスは差し戻しのまま。
        for ref in ('a.py 128-136', 'a.py:128-136', 'a.py：128',
                    'a.py (128-136行)', 'a.py L128-L136', 'a.py#128',
                    '`a.py`', './a.py'):
            self.assertIsNone(
                validate_answer(f'本文 [根拠: {ref}]', 'prose', {'a.py'}),
                ref)
        self.assertIsNone(validate_answer(
            '本文 [根拠：a.py 128-136]', 'prose', {'a.py'}))
        self.assertEqual(
            normalize_evidence_ref('studio / a.py 1-9', {'studio/a.py'}),
            'studio/a.py')
        self.assertIsNone(validate_answer(
            '本文 [根拠: a.py (41-105行) および追加取得結果]',
            'prose', {'a.py'}))
        self.assertIsNotNone(validate_answer(
            '本文 [根拠: z.py 1-9]', 'prose', {'a.py'}))

    def test_evidence_line_range_checked_against_supplied_union(self):
        # 根拠引用の行範囲照合（§47）: 供給・追加取得・索引・指示書の
        # 和集合内だけ可。範囲外・部分重なりは供給範囲明示で訂正対象。
        ranges = evidence_ranges(
            [{'path': 'a.py', 'supplied_range': [446, 485]},
             {'path': 'a.py', 'supplied_range': [500, 520],
              'via': 'fetch_request'},
             {'path': 'b.py', 'supplied_range': [1, 40],
              'outline_lines': [303]}],
            [{'path': 'CLAUDE.md', 'supplied_range': [1, 80]}])
        paths = {'a.py', 'b.py', 'CLAUDE.md'}
        for ref in ('a.py:446-485', 'a.py (500-520行)', 'a.py',
                    'b.py:303', 'CLAUDE.md:10-20', 'a.py:480-485'):
            self.assertIsNone(validate_answer(
                f'本文 [根拠: {ref}]', 'prose', paths,
                supplied_ranges=ranges), ref)
        for ref in ('a.py:1-9', 'a.py:480-490', 'b.py:300-310',
                    'CLAUDE.md:81', 'a.py:486-499'):
            problem = validate_answer(
                f'本文 [根拠: {ref}]', 'prose', paths,
                supplied_ranges=ranges)
            self.assertIsNotNone(problem, ref)
            self.assertIn('供給範囲', problem[1])
        self.assertIn('446-485行', validate_answer(
            '本文 [根拠: a.py:1-9]', 'prose', paths,
            supplied_ranges=ranges)[1])
        # 索引だけ供給されたファイルも索引行の引用対象になる。
        index_only = evidence_ranges(
            [{'path': 'c.py', 'supplied_range': None,
              'outline_lines': [12]}])
        self.assertIsNone(validate_answer(
            '本文 [根拠: c.py:12]', 'prose', set(),
            supplied_ranges=index_only))
        self.assertEqual(parse_evidence_ref('a.py L446-L485', paths),
                         ('a.py', (446, 485)))
        self.assertEqual(parse_evidence_ref('a.py', paths),
                         ('a.py', None))

    def test_multi_range_evidence_and_ref_checks(self):
        # 複数範囲引用の全照合と根拠種別の提示（§48）。
        from studio.delegation_session import (
            evidence_ref_checks, manifest_summary,
            parse_evidence_ref_ranges)
        manifest_files = [
            {'path': 'a.py', 'supplied': True,
             'supplied_range': [446, 485]},
            {'path': 'b.py', 'supplied': True,
             'supplied_range': [1, 40], 'outline_lines': [303, 410]},
            {'path': 'docs/INVENTORY_20261218.md', 'supplied': True,
             'supplied_range': [1, 10]}]
        instruction_files = [{'path': 'CLAUDE.md',
                              'supplied_range': [1, 80]}]
        ranges = evidence_ranges(manifest_files, instruction_files)
        paths = {'a.py', 'b.py', 'CLAUDE.md',
                 'docs/INVENTORY_20261218.md'}
        self.assertEqual(
            parse_evidence_ref_ranges('a.py (446-460行, 470-485行)',
                                      paths),
            ('a.py', [(446, 460), (470, 485)]))
        # ファイル名中の数字を範囲と誤認しない。
        self.assertEqual(
            parse_evidence_ref_ranges(
                'docs/INVENTORY_20261218.md:5-9', paths),
            ('docs/INVENTORY_20261218.md', [(5, 9)]))
        # 全範囲が和集合内なら通り、後続範囲が範囲外なら訂正対象。
        self.assertIsNone(validate_answer(
            '本文 [根拠: a.py (446-460行, 470-485行)]', 'prose', paths,
            supplied_ranges=ranges))
        self.assertIsNotNone(validate_answer(
            '本文 [根拠: a.py (446-460行, 900-910行)]', 'prose', paths,
            supplied_ranges=ranges))
        checks = evidence_ref_checks(
            '本文 [根拠: a.py:446-460] [根拠: b.py:303] '
            '[根拠: CLAUDE.md:10-20] [根拠: a.py] '
            '[根拠: b.py (35-40行, 303行)]',
            manifest_files, instruction_files)
        self.assertEqual([c['basis'] for c in checks],
                         ['supplied', 'outline', 'instruction',
                          'path_only', 'multiple'])
        self.assertEqual(checks[4]['ranges'][1]['basis'], 'outline')
        # manifest要点に索引行の件数・スパンと指示書注入範囲が出る。
        summary = manifest_summary({
            'files': manifest_files,
            'instruction_files': instruction_files})
        self.assertEqual(summary['files'][1]['outline_lines_count'], 2)
        self.assertEqual(summary['files'][1]['outline_lines_span'],
                         [303, 410])
        self.assertEqual(summary['files'][0]['outline_lines_count'], 0)
        self.assertIsNone(summary['files'][0]['outline_lines_span'])
        self.assertEqual(summary['instruction_files_count'], 1)
        self.assertEqual(
            summary['instruction_files'][0]['supplied_range'], [1, 80])
        self.assertIn('存在確認のみ', summary['outline_note'])

    def test_informal_citation_unchecked_and_receipt_material(self):
        # 形式外引用の未照合提示と投入時判断材料（§49）。
        from studio.delegation_session import (
            evidence_ref_checks, manifest_summary)
        manifest_files = [
            {'path': 'a.py', 'supplied': True,
             'supplied_range': [446, 485], 'truncated': True,
             'next_start': 486},
            {'path': 'docs/DESIGN_RECORD.md', 'supplied': True,
             'supplied_range': [1, 68], 'truncated': True,
             'outline_lines': [631, 640]}]
        answer = ('結論 [根拠: a.py:446-460]。補足として a.py:446-460 と '
                  'docs/DESIGN_RECORD.md 631-647行 と a.py (470-485行) '
                  'と docs/DESIGN_RECORD.md §48 を参照。a.py の説明。')
        checks = evidence_ref_checks(answer, manifest_files, [])
        formal = [c for c in checks if c['format'] == 'formal']
        informal = [c for c in checks if c['format'] == 'informal']
        self.assertEqual([c['basis'] for c in formal], ['supplied'])
        # 正式引用と同一パス・同一範囲は重複提示せず、行範囲なし
        # 言及（§48・パス単独）は対象にしない。
        self.assertEqual(
            [(c['path'], [r['range'] for r in c['ranges']])
             for c in informal],
            [('docs/DESIGN_RECORD.md', [[631, 647]]),
             ('a.py', [[470, 485]])])
        self.assertTrue(all(c['basis'] == 'unchecked'
                            and all(r['basis'] == 'unchecked'
                                    for r in c['ranges'])
                            for c in informal))
        # 形式外表記は訂正対象にならない（到達状態を変えない）。
        self.assertIsNone(validate_answer(
            answer, 'prose', {'a.py', 'docs/DESIGN_RECORD.md'},
            supplied_ranges=evidence_ranges(manifest_files, [])))
        # manifest要点に依頼量・予算クラスが出て、欠測はnull。
        summary = manifest_summary({
            'files': manifest_files, 'instruction_files': [],
            'budget_class': 'quick', 'budget_seconds': 120,
            'input_breakdown': {'full_prompt_tokens': 7942}})
        self.assertEqual(summary['full_prompt_tokens'], 7942)
        self.assertEqual(summary['budget_class'], 'quick')
        self.assertEqual(summary['budget_seconds'], 120)
        self.assertEqual(summary['truncated_count'], 2)
        missing = manifest_summary({'files': [], 'instruction_files': []})
        self.assertIsNone(missing['full_prompt_tokens'])
        self.assertIsNone(missing['budget_class'])

    def test_outline_lines_recorded_in_manifest(self):
        # 切り捨て時の索引行がmanifestへ記録され照合対象になる（§47）。
        lines = ['def head():', '    pass'] + ['# filler'] * 300 \
            + ['def target_function(arg):', '    return arg']
        text = '\n'.join(lines)
        manifest, _section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': len(lines),
                                           'start': start,
                                           'end': len(lines)},
            ['big.py'], 300)
        self.assertIn(303, manifest[0]['outline_lines'])

    def test_instruction_injected_range_recorded(self):
        # 指示書の注入行範囲が記録され引用照合に入る（§47）。
        from studio.project_instructions import collect_instructions
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'CLAUDE.md').write_text(
                'one\ntwo\nthree\n', encoding='utf-8')
            result = collect_instructions(tmp, [])
        entry = result['files'][0]
        self.assertEqual(entry['lines_injected'], 3)
        self.assertEqual(entry['supplied_range'], [1, 3])

    def test_fetched_section_summary_is_extractive(self):
        # 要約は原文と偽らず、対象・範囲・索引・再取得方法を残す（§27）。
        section = ('--- studio/a.py (10-40行) ---\n'
                   'def alpha():\n    return 1\n' + 'x = 1\n' * 200)
        summary = summarize_fetched_section(section, token_budget=200)
        self.assertIn('要約（原文ではない）', summary)
        self.assertIn('studio/a.py (10-40行)', summary)
        self.assertIn('alpha', summary)
        self.assertIn('再取得', summary)
        self.assertLess(len(summary), len(section))

    def test_fetch_requests_parsed(self):
        reqs = parse_fetch_requests(
            '{"fetch_requests":[{"path":"a.py","start":1,"end":10,'
            '"reason":"必要"}]}')
        self.assertEqual(reqs[0]['path'], 'a.py')
        self.assertEqual(parse_fetch_requests('通常の回答'), [])
        # 理由文に括弧が混ざってもJSONとして拾えること。
        reqs = parse_fetch_requests(
            '不足です {"fetch_requests":[{"path":"b.py","start":5,'
            '"end":9,"reason":"対象[関数]が未供給"}]}')
        self.assertEqual(reqs[0]['path'], 'b.py')


class CoverageTest(unittest.TestCase):
    def test_coverage_declaration_required_for_truncated(self):
        # 切り捨てファイルへの申告が無ければ未申告として差し戻し対象。
        missing, unconf = validate_coverage(
            '部分棚卸しです', 'prose', ['b.py', 'c.py'])
        self.assertEqual(missing, ['b.py', 'c.py'])
        self.assertEqual(unconf, [])
        missing, unconf = validate_coverage(
            '[カバレッジ: b.py=未確認] [カバレッジ: c.py=追加取得済] 本文',
            'prose', ['b.py', 'c.py'])
        self.assertEqual(missing, [])
        self.assertEqual(unconf, ['b.py'])
        self.assertEqual(
            coverage_declarations('{"coverage":{"b.py":"未確認"}}', 'json'),
            {'b.py': '未確認'})

    def test_coverage_table_shows_state(self):
        table = coverage_table([
            {'path': 'a.py', 'supplied': True, 'truncated': False,
             'range': [1, 10], 'total_lines': 10},
            {'path': 'b.py', 'supplied': False, 'truncated': True,
             'range': [1, 99], 'total_lines': 99}])
        self.assertIn('a.py: 供給済', table)
        self.assertIn('b.py: 未供給', table)

    def test_placeholder_declaration_normalized_for_single_path(self):
        # 例示プレースホルダ写しは対象1件のときだけ実パスへ正規化する。
        missing, unconf = validate_coverage(
            '[カバレッジ: 実パス=範囲内のみ] 本文', 'prose', ['a.py'],
            incomplete_paths={'a.py'})
        self.assertEqual(missing, [])
        missing, unconf = validate_coverage(
            '[カバレッジ: 実パス=範囲内のみ] 本文', 'prose',
            ['a.py', 'b.py'], incomplete_paths={'a.py', 'b.py'})
        self.assertEqual(missing, ['a.py', 'b.py'])

    def test_incomplete_fetch_cannot_declare_complete(self):
        missing, unconf = validate_coverage(
            '[カバレッジ: b.py=追加取得済] 本文', 'prose', ['b.py'],
            incomplete_paths={'b.py'})
        self.assertEqual(missing, ['b.py'])
        missing, unconf = validate_coverage(
            '[カバレッジ: b.py=未確認] 本文', 'prose', ['b.py'],
            incomplete_paths={'b.py'})
        self.assertEqual(missing, [])
        self.assertEqual(unconf, ['b.py'])

    def test_derive_coverage_mechanical(self):
        # 申告漏れ・誤申告は訂正対象にせず未確認として残す（§28）。
        cov, unconf = derive_coverage('本文', 'prose', ['b.py'],
                                      supplied_paths=['a.py'])
        self.assertEqual(cov, {'a.py': '供給済', 'b.py': '未確認'})
        self.assertEqual(unconf, ['b.py'])
        cov, unconf = derive_coverage(
            '[カバレッジ: b.py=追加取得済] 本文', 'prose', ['b.py'])
        self.assertEqual(cov['b.py'], '未確認')
        cov, unconf = derive_coverage(
            '[カバレッジ: b.py=範囲内のみ] 本文', 'prose', ['b.py'],
            fetched_paths=['c.py'])
        self.assertEqual(cov['b.py'], '範囲内のみ')
        self.assertEqual(cov['c.py'], '追加取得済')
        self.assertEqual(unconf, [])

    def test_derive_coverage_supervisor_scope(self):
        # §46: 監督指定の範囲限定は申告なしでも範囲内のみ。
        # 未確認申告は指定より優先し、指定なしは従来どおり未確認。
        cov, unconf = derive_coverage(
            '本文', 'prose', ['b.py'], scoped_paths=['b.py'])
        self.assertEqual(cov['b.py'], '範囲内のみ')
        self.assertEqual(unconf, [])
        cov, unconf = derive_coverage(
            '[カバレッジ: b.py=未確認] 本文', 'prose', ['b.py'],
            scoped_paths=['b.py'])
        self.assertEqual(cov['b.py'], '未確認')
        self.assertEqual(unconf, ['b.py'])
        cov, unconf = derive_coverage('本文', 'prose', ['b.py'])
        self.assertEqual(cov['b.py'], '未確認')
        self.assertEqual(unconf, ['b.py'])

    def test_build_file_context_records_scope_specified(self):
        # §46: 明示範囲指定と全体指定をmanifestで区別する。
        text = '\n'.join('line%d' % i for i in range(1, 21)) + '\n'
        def reader(path, start=1, end=None):
            lines = text.splitlines(True)
            end = end or len(lines)
            return {'text': ''.join(lines[start - 1:end]),
                    'total_lines': len(lines), 'start': start, 'end': end}
        manifest, _section = build_file_context(
            reader, ['a.py:5-10', 'a.py'], 100000)
        self.assertTrue(manifest[0]['scope_specified'])
        self.assertEqual(manifest[0]['requested_range'], [5, 10])
        self.assertTrue(manifest[0]['partial_range'])
        self.assertFalse(manifest[1]['scope_specified'])
        self.assertFalse(manifest[1]['partial_range'])

    def test_fair_allocation_keeps_later_files(self):
        # 先頭の大きなファイルが予算を使い切らず、後方にも本文が残る。
        data = {'big.py': 'x' * 4000, 'later.py': 'y' * 400}
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': data[p], 'total_lines': 1,
                                           'start': start, 'end': 1},
            ['big.py', 'later.py'], 600)
        self.assertTrue(manifest[0]['truncated'])
        self.assertGreater(manifest[1]['chars_supplied'], 0)


class SessionStoreTest(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()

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
