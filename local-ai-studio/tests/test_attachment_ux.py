# -*- coding: utf-8 -*-
"""担当AJ: 添付・文書処理UX（進捗・部分失敗・上限事前確認・切り捨て明示・エラー具体化）。"""
import io
import pathlib
import shutil
import subprocess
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
        self.assertIn("finally{uploading=false;$('scope').disabled=false;$('uploadStatus').textContent=''", self.handlers)

    def test_client_prechecks_size_and_empty_before_upload(self):
        self.assertIn("if(!file.size)throw Error('空のファイルです。')", self.handlers)
        self.assertIn("file.size>20*1024*1024", self.handlers)
        self.assertIn("上限20MBを超えています", self.handlers)

    def test_paste_and_drop_share_attachment_path(self):
        # ファイル選択・貼り付け・ドロップは同じ attachFiles 経路（チップ表示・削除・送信は既存のまま）。
        self.assertIn("attachFiles(files);", self.handlers)
        self.assertIn("attachFiles(files,{imagesOnly:true});", self.handlers)
        self.assertIn("if(files.length)attachFiles(files);", self.handlers)
        self.assertIn("attached.push(await r.json());done++;drawChips();", self.handlers)
        # テキストのみの貼り付けは preventDefault せず通常貼り付けのまま。
        paste = self.handlers.split("$('input').addEventListener('paste'", 1)[1].split("});", 1)[0]
        self.assertLess(paste.index("if(!files.length)return;"), paste.index("e.preventDefault();"))
        # ドロップ表示はファイルのドラッグ時だけ。テキスト選択ドラッグでは出さない・止めない。
        for event in ("dragenter", "dragover", "dragleave", "drop"):
            self.assertIn(f"chatMain.addEventListener('{event}'", self.handlers)
        self.assertGreaterEqual(self.handlers.count("if(!hasDraggedFiles(e.dataTransfer))return;"), 4)
        self.assertIn("pointer-events:none", self.handlers)
        self.assertIn("ここにドロップして添付（画像はPNG・JPEG・WebP、1ファイル20MBまで、最大8ファイル・画像2枚まで）", self.handlers)
        # 形式・上限のエラーは上限値と対応形式が分かる文言にする。
        self.assertIn("対応していない画像形式です", self.handlers)
        self.assertIn("添付できる画像はPNG・JPEG・WebPです", self.handlers)
        self.assertIn("画像は一度に2枚までです", self.handlers)
        self.assertIn("画像はチャット専用です", self.handlers)
        # 入力欄の案内にも貼り付け・ドロップを明示する。
        self.assertIn("画像はCtrl+V貼り付け／ドロップで添付", self.html)

    @unittest.skipUnless(shutil.which("node"), "node がない環境では純粋関数の実行確認を省略")
    def test_paste_drop_pure_functions_execute_in_node(self):
        segment = self.handlers.split("// paste-drop:start", 1)[1].split("// paste-drop:end", 1)[0]
        script = segment + r"""
const assert=require('assert');
if(typeof File==='undefined')process.exit(0);
const d=new Date(2026,11,17,2,30,5);
let files=clipboardImageFiles({items:[
 {kind:'string',type:'text/plain',getAsFile:()=>null},
 {kind:'file',type:'image/png',getAsFile:()=>new File(['x'],'image.png',{type:'image/png'})},
 {kind:'file',type:'image/jpeg',getAsFile:()=>new File(['y'],'image.jpg',{type:'image/jpeg'})},
 {kind:'file',type:'image/gif',getAsFile:()=>new File(['z'],'a.gif',{type:'image/gif'})},
]},d);
assert.deepStrictEqual(files.map(f=>f.name),
 ['貼り付け画像_20261217-023005.png','貼り付け画像_20261217-023005-2.jpg','貼り付け画像_20261217-023005-3.gif']);
assert.strictEqual(supportedImageExt(files[0]),'.png');
assert.strictEqual(supportedImageExt(files[2]),'');
assert.strictEqual(clipboardImageFiles({items:[{kind:'string',type:'text/plain',getAsFile:()=>null}],files:[]},d).length,0);
assert.strictEqual(hasDraggedFiles({types:['Files']}),true);
assert.strictEqual(hasDraggedFiles({types:['text/plain']}),false);
assert.strictEqual(droppedFiles({files:[files[0]]}).length,1);
console.log('paste-drop pure ok');
"""
        result = subprocess.run(
            [shutil.which("node"), "-e", script],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("paste-drop pure ok", result.stdout)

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
