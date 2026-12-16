# -*- coding: utf-8 -*-
"""添付抽出(studio/documents.py)の上限まわり: 巨大文書でメモリを圧迫しない。"""
import io
import unittest
import zipfile

from docx import Document

from studio.documents import MAX_TEXT, MAX_ZIP_ENTRIES, extract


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

    def test_zip_entry_count_capped(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            for i in range(MAX_ZIP_ENTRIES + 1):
                z.writestr(f'f{i}.xml', '<x/>')
        with self.assertRaisesRegex(ValueError, 'エントリ数'):
            extract('many.docx', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
