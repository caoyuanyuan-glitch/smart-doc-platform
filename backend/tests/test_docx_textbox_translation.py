"""DOCX text boxes (body, table cells, headers/footers) must be translated."""
import io
import unittest
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from lxml import etree

import app.api.translation as tr

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
V_NS = "urn:schemas-microsoft-com:vml"


def _vml_element(tag):
    return etree.Element("{%s}%s" % (V_NS, tag))


def _add_textbox(paragraph, text):
    run = paragraph.add_run()
    pict = OxmlElement("w:pict")
    shape = _vml_element("shape")
    textbox = _vml_element("textbox")
    txbx = OxmlElement("w:txbxContent")
    inner_p = OxmlElement("w:p")
    inner_r = OxmlElement("w:r")
    inner_t = OxmlElement("w:t")
    inner_t.text = text
    inner_r.append(inner_t)
    inner_p.append(inner_r)
    txbx.append(inner_p)
    textbox.append(txbx)
    shape.append(textbox)
    pict.append(shape)
    run._r.append(pict)


class DocxTextboxTranslationTest(unittest.TestCase):
    def setUp(self):
        self.original_translator = tr._translate_text_items
        tr._translate_text_items = lambda texts, *a, **kw: [f"EN:{t}" for t in texts]

    def tearDown(self):
        tr._translate_text_items = self.original_translator

    def _build_docx(self, path):
        doc = Document()
        doc.add_paragraph("正文段落")
        _add_textbox(doc.add_paragraph(), "正文文本框")
        table = doc.add_table(rows=1, cols=1)
        cell = table.cell(0, 0)
        cell.paragraphs[0].text = "表格正文"
        _add_textbox(cell.add_paragraph(), "表格文本框")
        header_p = doc.sections[0].header.paragraphs[0]
        header_p.text = "页眉文字"
        _add_textbox(doc.sections[0].header.add_paragraph(), "页眉文本框")
        doc.save(path)

    def test_body_and_table_textboxes_are_translated(self):
        import tempfile
        import os
        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            self._build_docx(path)
            content, originals, translated = tr._translate_docx(
                path, "mock", "mock", "zh-CN", "en-US", None
            )
            self.assertIn("正文文本框", originals)
            self.assertIn("表格文本框", originals)
            self.assertIn("页眉文本框", originals)
            self.assertIn("EN:正文文本框", translated)
            self.assertIn("EN:表格文本框", translated)
            self.assertIn("EN:页眉文本框", translated)

            with zipfile.ZipFile(io.BytesIO(content)) as z:
                document_xml = z.read("word/document.xml").decode("utf-8")
                header_xml = "".join(
                    z.read(n).decode("utf-8")
                    for n in z.namelist()
                    if n.startswith("word/header")
                )
            self.assertIn("EN:正文文本框", document_xml)
            self.assertIn("EN:表格文本框", document_xml)
            self.assertIn("EN:页眉文本框", header_xml)
        finally:
            os.unlink(path)

    def test_textbox_collector_skips_empty_and_page_numbers(self):
        import tempfile
        import os
        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            self._build_docx(path)
            doc = Document(path)
            entries = list(tr._docx_body_textbox_xml_paragraphs(doc))
            texts = [entry[3] for entry in entries]
            self.assertIn("正文文本框", texts)
            self.assertIn("表格文本框", texts)
            self.assertNotIn("", texts)
            for text in texts:
                self.assertNotRegex(text, r"^[0-9]+$")
        finally:
            os.unlink(path)

    def test_rebuilt_outputs_translate_headers_footers_and_textboxes(self):
        import os
        import tempfile
        from types import SimpleNamespace

        def build_document(path, body, header, footer, body_box, header_box, footer_box):
            doc = Document()
            doc.add_paragraph(body)
            _add_textbox(doc.add_paragraph(), body_box)
            doc.sections[0].header.paragraphs[0].text = header
            _add_textbox(doc.sections[0].header.add_paragraph(), header_box)
            doc.sections[0].footer.paragraphs[0].text = footer
            _add_textbox(doc.sections[0].footer.add_paragraph(), footer_box)
            doc.save(path)

        with tempfile.TemporaryDirectory() as tmp_dir:
            source_path = os.path.join(tmp_dir, "source.docx")
            translated_path = os.path.join(tmp_dir, "translated.docx")
            build_document(
                source_path, "正文", "页眉", "页脚", "正文框", "页眉框", "页脚框"
            )
            build_document(
                translated_path,
                "Body",
                "Header",
                "Footer",
                "Body box",
                "Header box",
                "Footer box",
            )

            doc = SimpleNamespace(
                filename="source.docx",
                translated_filename="translated.docx",
                source_lang="zh",
                target_lang="en",
            )
            monolingual = tr._build_monolingual_docx_from_source(
                source_path, [], translated_path
            )
            bilingual, filename = tr._build_bilingual_docx_from_source(
                doc, source_path, translated_path, []
            )

            self.assertEqual(filename, "translated_原文-译文.docx")
            for content in (monolingual, bilingual):
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    xml = "".join(
                        archive.read(name).decode("utf-8")
                        for name in archive.namelist()
                        if name.startswith("word/") and name.endswith(".xml")
                    )
                for text in ("Body", "Header", "Footer", "Body box", "Header box", "Footer box"):
                    self.assertIn(text, xml)


if __name__ == "__main__":
    unittest.main()
