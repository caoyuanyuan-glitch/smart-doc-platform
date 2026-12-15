import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api.translation import (  # noqa: E402
    _build_bilingual_pptx,
    _keeps_original_filename,
    _translate_docx,
    _translate_pptx_xml,
    _translate_xlsx,
    _write_translation_output,
)
from app.utils.document_parser import parse_file  # noqa: E402
from app.utils.office_convert import (  # noqa: E402
    LEGACY_OFFICE_TO_OOXML,
    legacy_bytes_to_ooxml,
    ooxml_bytes_to_legacy,
)


def _fake_translate(text, *_args, **_kwargs):
    return f"EN[{text}]"


def _soffice_available():
    from app.utils.office_convert import find_soffice

    return bool(find_soffice())


def _make_legacy(legacy_ext, ooxml_ext, work_dir):
    ooxml_path = os.path.join(work_dir, f"sample.{ooxml_ext}")
    if ooxml_ext == "docx":
        from docx import Document

        document = Document()
        document.add_paragraph("中文段落")
        document.save(ooxml_path)
    elif ooxml_ext == "pptx":
        from pptx import Presentation

        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        textbox = slide.shapes.add_textbox(0, 0, 3000000, 1000000)
        textbox.text_frame.text = "中文标题"
        presentation.save(ooxml_path)
    else:
        from openpyxl import Workbook

        workbook = Workbook()
        workbook.active["A1"] = "中文单元格"
        workbook.save(ooxml_path)
    with open(ooxml_path, "rb") as handle:
        ooxml_bytes = handle.read()
    return ooxml_bytes_to_legacy(ooxml_bytes, ooxml_ext, legacy_ext)


@unittest.skipUnless(_soffice_available(), "LibreOffice is required for legacy Office formats")
class LegacyOfficeTranslationTests(unittest.TestCase):
    def test_legacy_formats_are_accepted_and_keep_translated_filenames(self):
        for legacy_ext in LEGACY_OFFICE_TO_OOXML:
            self.assertFalse(_keeps_original_filename(legacy_ext), legacy_ext)

    def test_doc_is_translated_through_docx_and_written_back(self):
        self._assert_legacy_round_trip(".doc", "docx", _translate_docx, "中文段落")

    def test_ppt_is_translated_through_pptx_and_written_back(self):
        self._assert_legacy_round_trip(".ppt", "pptx", _translate_pptx_xml, "中文标题")

    def test_xls_is_translated_through_xlsx_and_written_back(self):
        self._assert_legacy_round_trip(".xls", "xlsx", _translate_xlsx, "中文单元格")

    def test_pptx_bilingual_keeps_source_and_orders_variants(self):
        from pptx import Presentation

        work_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(work_dir, ignore_errors=True))
        source_path = os.path.join(work_dir, "slides.pptx")
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        frame = slide.shapes.add_textbox(0, 0, 3000000, 1000000).text_frame
        frame.text = "第一段"
        frame.add_paragraph().text = "第二段"
        presentation.save(source_path)

        translation_map = {"第一段": "First paragraph", "第二段": "Second paragraph"}

        def paragraph_texts(content):
            output_path = os.path.join(work_dir, "variant.pptx")
            with open(output_path, "wb") as handle:
                handle.write(content)
            document = Presentation(output_path)
            return [
                paragraph.text
                for shape in document.slides[0].shapes
                if shape.has_text_frame
                for paragraph in shape.text_frame.paragraphs
            ]

        source_first = paragraph_texts(_build_bilingual_pptx(source_path, translation_map, "source"))
        self.assertEqual(
            source_first,
            ["第一段", "First paragraph", "第二段", "Second paragraph"],
        )
        target_first = paragraph_texts(_build_bilingual_pptx(source_path, translation_map, "target"))
        self.assertEqual(
            target_first,
            ["First paragraph", "第一段", "Second paragraph", "第二段"],
        )

    def _assert_legacy_round_trip(self, legacy_ext, ooxml_ext, translate_fn, expected_text):
        work_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(work_dir, ignore_errors=True))
        legacy_bytes = _make_legacy(legacy_ext, ooxml_ext, work_dir)
        source_path = os.path.join(work_dir, f"source{legacy_ext}")
        with open(source_path, "wb") as handle:
            handle.write(legacy_bytes)

        ooxml_bytes = legacy_bytes_to_ooxml(legacy_bytes, legacy_ext, ooxml_ext)
        ooxml_path = os.path.join(work_dir, f"source.{ooxml_ext}")
        with open(ooxml_path, "wb") as handle:
            handle.write(ooxml_bytes)

        with patch("app.api.translation._do_translate", side_effect=_fake_translate):
            translated_bytes, originals, translated = translate_fn(
                ooxml_path, "ai", "kimi", "zh", "en", None
            )
        self.assertTrue(any(expected_text in item for item in originals))
        self.assertTrue(any("EN[" in item for item in translated))

        output_path = os.path.join(work_dir, f"out{legacy_ext}")
        _write_translation_output(output_path, translated_bytes, f".{ooxml_ext}", legacy_ext)
        with open(output_path, "rb") as handle:
            written = handle.read()
        # Legacy OLE signature proves the delivery keeps the uploaded format.
        self.assertEqual(written[:4], bytes.fromhex("d0cf11e0"))

        round_trip = legacy_bytes_to_ooxml(written, legacy_ext, ooxml_ext)
        round_trip_path = os.path.join(work_dir, f"check.{ooxml_ext}")
        with open(round_trip_path, "wb") as handle:
            handle.write(round_trip)
        self.assertIn("EN[", parse_file(round_trip_path))


if __name__ == "__main__":
    unittest.main()
