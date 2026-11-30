"""Word/Excel translation must produce bilingual + monolingual variants."""
import io
import os
import tempfile
import unittest
import zipfile

from docx import Document

import app.api.translation as tr


class BilingualVariantBuildTest(unittest.TestCase):
    def setUp(self):
        self.saved_text_items = tr._translate_text_items
        self.saved_do_translate = tr._do_translate
        tr._translate_text_items = lambda texts, *a, **kw: [f"EN:{t}" for t in texts]
        tr._do_translate = lambda t, *a, **kw: f"EN:{t}"

    def tearDown(self):
        tr._translate_text_items = self.saved_text_items
        tr._do_translate = self.saved_do_translate

    def _docx_path(self):
        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        doc = Document()
        doc.add_paragraph("正文一")
        doc.add_paragraph("正文二")
        doc.save(path)
        return path

    def test_build_bilingual_docx_inserts_translation_below_original(self):
        path = self._docx_path()
        try:
            content = tr._build_bilingual_docx(path, {"正文一": "EN:正文一", "正文二": "EN:正文二"})
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                xml = z.read("word/document.xml").decode("utf-8")
            self.assertIn("正文一", xml)
            self.assertIn("EN:正文一", xml)
            self.assertLess(xml.index("正文一"), xml.index("EN:正文一"))
        finally:
            os.unlink(path)

    def test_build_bilingual_xlsx_uses_newline_inside_cell(self):
        from openpyxl import Workbook, load_workbook
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        try:
            wb = Workbook()
            ws = wb.active
            ws.cell(1, 1, "标题")
            wb.save(path)
            content = tr._build_bilingual_xlsx(path, {"标题": "EN:标题"})
            out = load_workbook(io.BytesIO(content))
            self.assertEqual(out.active.cell(1, 1).value, "标题\nEN:标题")
            self.assertTrue(out.active.cell(1, 1).alignment.wrap_text)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
