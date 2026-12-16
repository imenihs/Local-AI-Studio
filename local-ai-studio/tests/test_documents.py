# -*- coding: utf-8 -*-
"""添付抽出(studio/documents.py)の上限まわり: 巨大文書でメモリを圧迫しない。"""
import io
import unittest
import zipfile

from docx import Document

from openpyxl import Workbook

from studio.documents import (MAX_SHARED_STRINGS, MAX_TEXT,
                              MAX_ZIP_ENTRIES, extract)


class DocumentsBoundTest(unittest.TestCase):
    def test_docx_text_bounded_during_collect(self):
        doc = Document()
        for _ in range(40):
            doc.add_paragraph('あ' * 10000)
        buf = io.BytesIO()
        doc.save(buf)
        kind, text, _ = extract('big.docx', buf.getvalue())
        self.assertEqual(kind, 'text')
        self.assertLessEqual(len(text), MAX_TEXT)
        self.assertTrue(text.startswith('あ'))

    def test_docx_normal_still_extracts(self):
        doc = Document()
        doc.add_paragraph('こんにちは')
        buf = io.BytesIO()
        doc.save(buf)
        kind, text, _ = extract('a.docx', buf.getvalue())
        self.assertEqual(kind, 'text')
        self.assertIn('こんにちは', text)

    def test_xlsx_normal_still_extracts(self):
        wb = Workbook()
        wb.active.append(['こんにちは', 42])
        buf = io.BytesIO()
        wb.save(buf)
        kind, text, _ = extract('a.xlsx', buf.getvalue())
        self.assertEqual(kind, 'text')
        self.assertIn('こんにちは', text)

    def test_xlsx_shared_strings_capped(self):
        # openpyxl が全件載せる共有文字列だけが巨大な XLSX は開く前に弾く。
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('xl/sharedStrings.xml', 'x' * (MAX_SHARED_STRINGS + 1))
        with self.assertRaisesRegex(ValueError, '共有文字列'):
            extract('big.xlsx', buf.getvalue())

    def test_zip_entry_count_capped(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            for i in range(MAX_ZIP_ENTRIES + 1):
                z.writestr(f'f{i}.xml', '<x/>')
        with self.assertRaisesRegex(ValueError, 'エントリ数'):
            extract('many.docx', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
