# -*- coding: utf-8 -*-
"""担当AJ: 添付・文書処理UX（進捗・部分失敗・上限事前確認・切り捨て明示・エラー具体化）。"""
import io
import pathlib
import unittest

from openpyxl import Workbook

from studio.documents import MAX_PDF_PAGES, extract

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AttachmentUxTest(unittest.TestCase):
    def setUp(self):
        self.handlers = (ROOT / "static" / "index-handlers.js").read_text(encoding="utf-8")
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.api = (ROOT / "studio" / "attachments_api.py").read_text(encoding="utf-8")
        self.documents = (ROOT / "studio" / "documents.py").read_text(encoding="utf-8")

    def test_upload_progress_and_partial_failure_continues(self):
        # 進捗は aria-live の uploadStatus に n/総数: ファイル名 で出す。
        self.assertIn('id="uploadStatus" role="status" aria-live="polite"', self.html)
        self.assertIn("'添付中 '+(i+1)+'/'+files.length+': '+file.name", self.handlers)
        # 失敗は集めて残りを続け、成功件数と失敗理由一覧を最後に知らせる。
        self.assertIn("failures.push(file.name+': '+e.message)", self.handlers)
        self.assertIn("添付できなかったファイル:", self.handlers)
        self.assertIn("done+'ファイルを添付しました。", self.handlers)
        # 終了時は必ず進捗表示を消す（finally）。
        self.assertIn("finally{uploading=false;$('uploadStatus').textContent=''", self.handlers)

    def test_client_prechecks_size_and_empty_before_upload(self):
        self.assertIn("if(!file.size)throw Error('空のファイルです。')", self.handlers)
        self.assertIn("file.size>20*1024*1024", self.handlers)
        self.assertIn("上限20MBを超えています", self.handlers)

    def test_truncation_is_visible_in_chip_and_file_list(self):
        self.assertIn("f.possibly_truncated?'（先頭のみ抽出）':''", self.handlers)
        self.assertIn("f.possibly_truncated?' / 先頭のみ抽出':''", self.handlers)
        # 一覧APIも possibly_truncated を返す（アップロード直後と表示を揃える）。
        self.assertIn("r['possibly_truncated']=r['indexed_chars']>=MAX_TEXT", self.api)

    def test_server_errors_name_the_file(self):
        self.assertIn("上限20MBを超えています: {name}", self.api)
        self.assertIn("抽出失敗（{name}）", self.api)

    def test_extract_rejects_empty_and_names_unsupported_extension(self):
        with self.assertRaisesRegex(ValueError, "空のファイル"):
            extract("a.txt", b"")
        with self.assertRaisesRegex(ValueError, r"未対応のファイル形式（\.zip）"):
            extract("a.zip", b"x")

    def test_pdf_page_cap_is_named_and_noted(self):
        self.assertEqual(MAX_PDF_PAGES, 200)
        self.assertIn("PDFは先頭{MAX_PDF_PAGES}ページのみ抽出", self.documents)

    def test_xlsx_row_cap_adds_notice_to_extracted_text(self):
        wb = Workbook()
        ws = wb.active
        for i in range(5001):
            ws.append([f"行{i}"])
        buf = io.BytesIO()
        wb.save(buf)
        kind, text, _ = extract("big.xlsx", buf.getvalue())
        self.assertEqual(kind, "text")
        self.assertIn("Excelは各シート先頭5000行・100列まで抽出", text)


if __name__ == "__main__":
    unittest.main()
