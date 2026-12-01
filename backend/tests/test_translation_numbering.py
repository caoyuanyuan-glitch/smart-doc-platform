import sys
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.oxml.ns import qn

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api import translation as tr  # noqa: E402
from app.api.translation import _do_translate  # noqa: E402
from app.services.translation_numbering import (  # noqa: E402
    enumeration_value,
    localize_chinese_enumeration,
)


class ChineseEnumerationLocalizationTest(unittest.TestCase):
    def test_plain_chinese_numbering_becomes_roman(self):
        self.assertEqual(
            localize_chinese_enumeration("一、目的", "一、Purpose", "en"),
            "I. Purpose",
        )
        self.assertEqual(
            localize_chinese_enumeration("二、范围", "2. Scope", "en"),
            "II. Scope",
        )
        self.assertEqual(
            localize_chinese_enumeration("十一、附录", "Appendix", "en"),
            "XI. Appendix",
        )

    def test_bracketed_and_multiline_numbering_are_localized(self):
        self.assertEqual(
            localize_chinese_enumeration("（一）目的", "（一）Purpose", "en"),
            "(I) Purpose",
        )
        self.assertEqual(
            localize_chinese_enumeration(
                "一、目的\n二、范围",
                "一、Purpose\n2. Scope",
                "en",
            ),
            "I. Purpose\nII. Scope",
        )

    def test_non_numbered_text_and_chinese_targets_are_unchanged(self):
        self.assertEqual(
            localize_chinese_enumeration("一个目的", "一个目的", "en"),
            "一个目的",
        )
        self.assertEqual(
            localize_chinese_enumeration("一、目的", "一、目的", "zh"),
            "一、目的",
        )
        self.assertEqual(
            localize_chinese_enumeration("1. 目的", "1. Purpose", "en"),
            "1. Purpose",
        )

    def test_marker_values_compare_chinese_arabic_and_roman(self):
        self.assertEqual(enumeration_value("一、"), ("number", 1))
        self.assertEqual(enumeration_value("1."), ("number", 1))
        self.assertEqual(enumeration_value("I."), ("number", 1))
        self.assertEqual(enumeration_value("II."), ("number", 2))
        self.assertEqual(enumeration_value("A."), ("literal", "a"))

    @patch("app.api.translation.translate_with_ai", return_value="一、Purpose")
    def test_translation_pipeline_applies_roman_numbering(self, _translate_with_ai):
        translated = _do_translate("一、目的", "ai", "deepseek", "zh", "en", None)
        self.assertEqual(translated, "I. Purpose")

    def test_docx_translation_output_uses_roman_numbering(self):
        def fake_translate(text, *args, **kwargs):
            return text.replace("目的", "Purpose").replace("范围", "Scope")

        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            document = Document()
            document.add_paragraph("一、目的")
            document.add_paragraph("二、范围")
            document.save(path)

            with patch.object(tr, "translate_with_ai", side_effect=fake_translate):
                content, _, _ = tr._translate_docx(path, "ai", "deepseek", "zh", "en", None)

            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                document_xml = archive.read("word/document.xml").decode("utf-8")
            self.assertIn("I. Purpose", document_xml)
            self.assertIn("II. Scope", document_xml)
        finally:
            os.unlink(path)

    def test_word_automatic_chinese_numbering_becomes_roman(self):
        def fake_translate(text, *args, **kwargs):
            return "Purpose" if text == "目的" else text

        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            document = Document()
            document.add_paragraph("目的", style="List Number")
            numbering = document.part.numbering_part.element
            for level in numbering.iter(qn("w:lvl")):
                number_format = level.find(qn("w:numFmt"))
                level_text = level.find(qn("w:lvlText"))
                if number_format is None:
                    continue
                if number_format.get(qn("w:val")) == "decimal":
                    number_format.set(qn("w:val"), "chineseCountingThousand")
                    if level_text is not None:
                        level_text.set(qn("w:val"), "%1、")
            document.save(path)

            with patch.object(tr, "translate_with_ai", side_effect=fake_translate):
                content, _, _ = tr._translate_docx(path, "ai", "deepseek", "zh", "en", None)

            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                numbering_xml = archive.read("word/numbering.xml").decode("utf-8")
            self.assertIn('w:numFmt w:val="upperRoman"', numbering_xml)
            self.assertNotIn('w:numFmt w:val="chineseCountingThousand"', numbering_xml)
            self.assertIn('w:numFmt w:val="bullet"', numbering_xml)
            self.assertIn('w:lvlText w:val="%1."', numbering_xml)
            self.assertNotIn('w:lvlText w:val="%1、"', numbering_xml)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
