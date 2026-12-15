import json
import os
import re
import sys
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api import translation  # noqa: E402
from app.api.auth import create_access_token  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.models.translation_doc import TranslationDoc  # noqa: E402
from app.models.user import User  # noqa: E402


WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _body_blocks(document):
    """Return body paragraphs/tables, excluding the trailing section properties."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    blocks = []
    for child in document.element.body:
        if child.tag == f"{WORD_NS}p":
            blocks.append(Paragraph(child, document))
        elif child.tag == f"{WORD_NS}tbl":
            blocks.append(Table(child, document))
    return blocks


def _block_text(block):
    if hasattr(block, "rows"):
        return "".join(cell.text for row in block.rows for cell in row.cells)
    return "".join(node.text or "" for node in block._p.iter(f"{WORD_NS}t"))


class TranslationBilingualExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        cls.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=cls.engine)
        Base.metadata.create_all(bind=cls.engine)

        app = FastAPI()
        app.include_router(translation.router, prefix="/api/translation")

        def override_get_db():
            db = cls.SessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app)

    def setUp(self):
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self.user_id = self._create_user("writer_user", "writer")

    def _create_user(self, username: str, role: str) -> int:
        db = self.SessionLocal()
        try:
            user = User(username=username, password_hash="test-hash", display_name=username, role=role, status="active")
            db.add(user)
            db.commit()
            db.refresh(user)
            return user.id
        finally:
            db.close()

    def _auth_headers(self, username: str = "writer_user") -> dict:
        token = create_access_token({"sub": username})
        return {"Authorization": f"Bearer {token}"}

    def _create_doc(self, **overrides) -> int:
        db = self.SessionLocal()
        try:
            payload = {
                "filename": "manual.docx",
                "file_type": "docx",
                "source_lang": "zh",
                "target_lang": "en",
                "translated_filename": "manual_en.docx",
                "original_content": "第一段",
                "translated_content": "First paragraph",
                "bilingual_pairs": json.dumps([{"source": "第一段", "target": "First paragraph"}], ensure_ascii=False),
                "user_id": self.user_id,
            }
            payload.update(overrides)
            doc = TranslationDoc(**payload)
            db.add(doc)
            db.commit()
            db.refresh(doc)
            return doc.id
        finally:
            db.close()

    def test_export_document_bilingual_docx(self):
        doc_id = self._create_doc()
        response = self.client.get(
            f"/api/translation/docs/{doc_id}/export/bilingual",
            headers=self._auth_headers(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["content-type"],
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        disposition = response.headers["content-disposition"]
        self.assertIn("attachment", disposition)
        self.assertIn("filename*=UTF-8''", disposition)
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            self.assertIn("word/document.xml", archive.namelist())
            document_xml = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("First paragraph", document_xml)
        self.assertIn("第一段", document_xml)

    def test_apply_repaired_pairs_rebuilds_monolingual_and_bilingual_docx(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            upload_dir = os.path.join(tmp_dir, "uploads")
            output_dir = os.path.join(tmp_dir, "outputs")
            os.makedirs(upload_dir)
            os.makedirs(output_dir)
            source_path = os.path.join(upload_dir, "manual.docx")
            source_doc = Document()
            source_doc.add_paragraph("第一段")
            source_doc.save(source_path)
            initial_output = os.path.join(output_dir, "manual_en.docx")
            Document(source_path).save(initial_output)

            db = self.SessionLocal()
            try:
                doc = TranslationDoc(
                    filename="manual.docx",
                    file_type="docx",
                    source_lang="zh",
                    target_lang="en",
                    translated_filename="manual_en.docx",
                    bilingual_filename="manual_双语.docx",
                    user_id=self.user_id,
                )
                db.add(doc)
                db.commit()
                db.refresh(doc)
                with (
                    patch.object(translation, "UPLOAD_DIR", upload_dir),
                    patch.object(translation, "TRANSLATION_OUTPUT_DIR", output_dir),
                ):
                    translation._apply_repaired_pairs(
                        doc,
                        [{"source": "第一段", "target": "Updated paragraph"}],
                    )
                    self.assertEqual(doc.bilingual_filename, "manual_en_原文-译文.docx")
                    self.assertTrue(
                        os.path.exists(os.path.join(output_dir, "manual_en_译文-原文.docx"))
                    )
            finally:
                db.close()

            monolingual = Document(os.path.join(output_dir, "manual_en.docx"))
            self.assertEqual(monolingual.paragraphs[0].text, "Updated paragraph")
            bilingual = Document(os.path.join(output_dir, "manual_en_原文-译文.docx"))
            self.assertEqual(
                [paragraph.text for paragraph in bilingual.paragraphs],
                ["第一段", "Updated paragraph"],
            )

    def test_export_document_requires_access(self):
        doc_id = self._create_doc(user_id=None)
        response = self.client.get(
            f"/api/translation/docs/{doc_id}/export/bilingual",
            headers=self._auth_headers(),
        )
        self.assertEqual(response.status_code, 404)

    def test_list_docs_exposes_bilingual_availability(self):
        doc_id = self._create_doc()
        response = self.client.get(
            "/api/translation/docs",
            headers=self._auth_headers(),
        )
        self.assertEqual(response.status_code, 200)
        doc = next(item for item in response.json() if item["id"] == doc_id)
        self.assertTrue(doc["bilingual_available"])

    def test_list_docs_hides_bilingual_for_unsupported_types(self):
        doc_id = self._create_doc(filename="notes.txt", file_type="txt")
        response = self.client.get(
            "/api/translation/docs",
            headers=self._auth_headers(),
        )
        self.assertEqual(response.status_code, 200)
        doc = next(item for item in response.json() if item["id"] == doc_id)
        self.assertFalse(doc["bilingual_available"])

    def test_list_docs_exposes_usage_counts_and_memory_matches(self):
        memory_matches = [
            {
                "source_text": "第一段",
                "candidate_text": "第一段内容",
                "translated_text": "First paragraph",
                "match_rate": 91.5,
                "reason": "similarity_ranked",
                "source_spans": [],
                "candidate_spans": [],
                "leftover_fragments": [],
            }
        ]
        doc_id = self._create_doc(
            source_word_count=12,
            ai_word_count=10,
            memory_word_count=2,
            memory_matches=json.dumps(memory_matches, ensure_ascii=False),
        )
        response = self.client.get(
            "/api/translation/docs",
            headers=self._auth_headers(),
        )

        self.assertEqual(response.status_code, 200)
        doc = next(item for item in response.json() if item["id"] == doc_id)
        self.assertEqual(doc["source_word_count"], 12)
        self.assertEqual(doc["ai_word_count"], 10)
        self.assertEqual(doc["memory_word_count"], 2)
        self.assertEqual(json.loads(doc["memory_matches"])[0]["match_rate"], 91.5)

    def test_translate_status_exposes_memory_matches(self):
        memory_matches = [
            {
                "source_text": "第一段",
                "candidate_text": "第一段内容",
                "translated_text": "First paragraph",
                "match_rate": 91.5,
                "reason": "similarity_ranked",
                "source_spans": [],
                "candidate_spans": [],
                "leftover_fragments": ["第一段"],
            }
        ]
        doc_id = self._create_doc(
            memory_matches=json.dumps(memory_matches, ensure_ascii=False),
        )
        response = self.client.get(
            f"/api/translation/translate/file/{doc_id}/status",
            headers=self._auth_headers(),
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["memory_matches"][0]["match_rate"], 91.5)
        self.assertEqual(payload["memory_matches"][0]["leftover_fragments"], ["第一段"])

    def test_export_text_bilingual_docx(self):
        response = self.client.post(
            "/api/translation/export/bilingual",
            headers=self._auth_headers(),
            json={
                "source_text": "你好",
                "translated_text": "Hello",
                "source_lang": "zh",
                "target_lang": "en",
                "filename": "text",
            },
        )

        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            document_xml = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("Hello", document_xml)
        self.assertIn("你好", document_xml)

    def test_export_text_rejects_empty_payload(self):
        response = self.client.post(
            "/api/translation/export/bilingual",
            headers=self._auth_headers(),
            json={"source_text": "", "translated_text": ""},
        )
        self.assertEqual(response.status_code, 400)

    def test_pairs_fall_back_to_paragraph_split(self):
        doc = SimpleNamespace(
            bilingual_pairs="",
            original_content="A\n\nB",
            translated_content="X\n\nY",
        )
        self.assertEqual(
            translation._load_bilingual_pairs(doc),
            [{"source": "A", "target": "X"}, {"source": "B", "target": "Y"}],
        )

    def test_dump_pairs_skips_blank_rows(self):
        payload = translation._dump_bilingual_pairs([("原文", "target"), ("", "  "), ("", "Tail")])
        self.assertEqual(
            json.loads(payload),
            [{"source": "原文", "target": "target"}, {"source": "", "target": "Tail"}],
        )

    def test_source_formatting_is_preserved_in_docx_export(self):
        source_path = Path(tempfile.mkdtemp()) / "source.docx"
        translated_path = source_path.with_name("translated.docx")

        source = Document()
        source.add_heading("1 产品概述", level=1)
        paragraph = source.add_paragraph()
        bold_run = paragraph.add_run("加粗标题：")
        bold_run.bold = True
        bold_run.font.size = Pt(14)
        body_run = paragraph.add_run("普通正文 ABC-123。")
        body_run.font.size = Pt(10)
        body_run.font.color.rgb = RGBColor(0x33, 0x66, 0x99)
        aligned = source.add_paragraph("居中段落")
        aligned.alignment = WD_ALIGN_PARAGRAPH.CENTER
        table = source.add_table(rows=1, cols=2)
        table.style = "Table Grid"
        table.rows[0].cells[0].text = "表头甲"
        table.rows[0].cells[1].text = "表头乙"
        source.save(source_path)

        translated = Document(str(source_path))
        replacements = {
            "1 产品概述": "1 Overview",
            "加粗标题：普通正文 ABC-123。": "Bold title: body text ABC-123.",
            "居中段落": "Centered paragraph",
            "表头甲": "Header A",
            "表头乙": "Header B",
        }
        for para in translated.paragraphs:
            if para.text in replacements and para.runs:
                para.runs[0].text = replacements[para.text]
                for run in para.runs[1:]:
                    run.text = ""
        for table_item in translated.tables:
            for row in table_item.rows:
                for cell in row.cells:
                    if cell.text in replacements:
                        for para in cell.paragraphs:
                            if para.runs:
                                para.runs[0].text = replacements[cell.text]
                                for run in para.runs[1:]:
                                    run.text = ""
                            else:
                                para.text = replacements[cell.text]
        translated.save(translated_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename=translated_path.name,
            source_lang="zh",
            target_lang="en",
        )
        content, filename = translation._build_bilingual_docx_from_source(
            doc, str(source_path), str(translated_path)
        )
        self.assertEqual(filename, "translated_原文-译文.docx")

        exported = Document(BytesIO(content))
        body_blocks = _body_blocks(exported)
        self.assertEqual(len(body_blocks), 7)
        self.assertEqual([_block_text(item) for item in body_blocks], [
            "1 产品概述",
            "1 Overview",
            "加粗标题：普通正文 ABC-123。",
            "Bold title: body text ABC-123.",
            "居中段落",
            "Centered paragraph",
            "表头甲\nHeader A表头乙\nHeader B",
        ])

        heading = body_blocks[0]
        self.assertEqual(heading.style.name, "Heading 1")

        left_paragraph = body_blocks[2]
        runs = left_paragraph.runs
        self.assertTrue(runs[0].bold)
        self.assertEqual(runs[0].font.size, Pt(14))
        self.assertEqual(runs[1].font.size, Pt(10))
        self.assertEqual(str(runs[1].font.color.rgb), "336699")

        self.assertEqual(body_blocks[4].alignment, WD_ALIGN_PARAGRAPH.CENTER)

        # Tables stay a single block; each cell stacks original above translation.
        table_cells = body_blocks[6].rows[0].cells
        self.assertEqual(
            [[paragraph.text for paragraph in cell.paragraphs] for cell in table_cells],
            [["表头甲", "Header A"], ["表头乙", "Header B"]],
        )

    def test_translated_text_is_not_split_mid_word(self):
        source_path = Path(tempfile.mkdtemp()) / "toc.docx"

        source = Document()
        paragraph = source.add_paragraph()
        paragraph.add_run("1. ")
        paragraph.add_run("检验目的")
        paragraph.add_run("3")
        source.save(source_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename="",
            source_lang="zh",
            target_lang="en",
        )
        pairs = [{"source": "1. 检验目的3", "target": "1. Inspection Purpose\t3"}]
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), "", pairs
        )

        exported = Document(BytesIO(content))
        body_blocks = _body_blocks(exported)
        self.assertEqual([_block_text(item) for item in body_blocks], [
            "1. 检验目的3",
            "1. Inspection Purpose 3",
        ])
        translated = body_blocks[1]
        self.assertNotIn("Purpo", [run.text for run in translated.runs])

    def test_translated_column_drops_source_tab_stops(self):
        source_path = Path(tempfile.mkdtemp()) / "tabs.docx"

        source = Document()
        paragraph = source.add_paragraph()
        run = paragraph.add_run("检验目的")
        run.add_tab()
        run.add_text("3")
        source.save(source_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename="",
            source_lang="zh",
            target_lang="en",
        )
        pairs = [{"source": "检验目的\t3", "target": "Inspection purpose\t3"}]
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), "", pairs
        )

        exported = Document(BytesIO(content))
        body_blocks = _body_blocks(exported)
        self.assertIn("\t", body_blocks[0].text)
        self.assertNotIn("\t", body_blocks[1].text)
        self.assertEqual(body_blocks[1].text, "Inspection purpose 3")

    def test_missing_translated_file_keeps_source_formatting(self):
        source_path = Path(tempfile.mkdtemp()) / "source.docx"
        missing_translated_path = source_path.with_name("missing_en.docx")
        self.assertFalse(missing_translated_path.exists())

        source = Document()
        source.add_heading("产品概述", level=1)
        source.add_paragraph("正文内容")
        source.save(source_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename=missing_translated_path.name,
            source_lang="zh",
            target_lang="en",
        )
        pairs = [
            {"source": "产品概述", "target": "Product overview"},
            {"source": "正文内容", "target": "Body text"},
        ]
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), str(missing_translated_path), pairs
        )

        exported = Document(BytesIO(content))
        body_blocks = _body_blocks(exported)
        self.assertEqual(_block_text(body_blocks[0]), "产品概述")
        self.assertEqual(body_blocks[0].style.name, "Heading 1")
        self.assertEqual(_block_text(body_blocks[1]), "Product overview")
        self.assertEqual(_block_text(body_blocks[3]), "Body text")

    def test_exported_docx_identifiers_are_unique(self):
        source_path = Path(tempfile.mkdtemp()) / "ids.docx"
        translated_path = source_path.with_name("ids_en.docx")

        source = Document()
        source.add_heading("标题", level=1)
        for index in range(3):
            source.add_paragraph(f"正文段落 {index}")
        source.save(source_path)

        translated = Document(str(source_path))
        for paragraph in translated.paragraphs:
            if paragraph.runs:
                paragraph.runs[0].text = f"EN {paragraph.text}"
                for run in paragraph.runs[1:]:
                    run.text = ""
        translated.save(translated_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename=translated_path.name,
            source_lang="zh",
            target_lang="en",
        )
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), str(translated_path)
        )

        with zipfile.ZipFile(BytesIO(content)) as archive:
            document_xml = archive.read("word/document.xml").decode("utf-8")
        drawing_ids = re.findall(r'<wp:docPr id="(\d+)"', document_xml)
        self.assertEqual(len(drawing_ids), len(set(drawing_ids)))

        exported = Document(BytesIO(content))
        texts = [_block_text(block) for block in _body_blocks(exported)]
        self.assertEqual(texts[:5], ["标题", "EN 标题", "正文段落 0", "EN 正文段落 0", "正文段落 1"])

    def test_bilingual_order_can_put_translation_first(self):
        source_path = Path(tempfile.mkdtemp()) / "order.docx"

        source = Document()
        source.add_paragraph("检验目的")
        source.save(source_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename="",
            source_lang="zh",
            target_lang="en",
        )
        pairs = [{"source": "检验目的", "target": "Inspection purpose"}]
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), "", pairs, order="target"
        )

        exported = Document(BytesIO(content))
        self.assertEqual(
            [_block_text(block) for block in _body_blocks(exported)],
            ["Inspection purpose", "检验目的"],
        )

    def test_stored_pair_wins_over_positional_fallback_for_trimmed_text(self):
        source_path = Path(tempfile.mkdtemp()) / "spaces.docx"
        translated_path = source_path.with_name("spaces_en.docx")

        source = Document()
        source.add_paragraph("  ★图10-1       ★图10-2  ")
        source.save(source_path)

        translated = Document(str(source_path))
        # The translated file drifted: its paragraph no longer matches the source.
        translated.paragraphs[0].runs[0].text = "Note: unrelated paragraph"
        translated.save(translated_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename=translated_path.name,
            source_lang="zh",
            target_lang="en",
        )
        pairs = [{"source": "★图10-1       ★图10-2", "target": "★Figure 10-1       ★Figure 10-2"}]
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), str(translated_path), pairs
        )

        exported = Document(BytesIO(content))
        self.assertEqual(
            [_block_text(block) for block in _body_blocks(exported)],
            ["  ★图10-1       ★图10-2  ", "★Figure 10-1 ★Figure 10-2"],
        )

    def test_footer_with_page_fields_keeps_fields_on_source_line_only(self):
        from docx.oxml import OxmlElement

        source_path = Path(tempfile.mkdtemp()) / "footer.docx"

        source = Document()
        source.add_paragraph("正文")
        footer_paragraph = source.sections[0].footer.paragraphs[0]
        footer_paragraph.add_run("知识产权，属华大智造所有。")
        field_run = footer_paragraph.add_run()
        begin = OxmlElement("w:fldChar")
        begin.set(f"{WORD_NS}fldCharType", "begin")
        field_run._r.append(begin)
        instr_run = footer_paragraph.add_run()
        instr = OxmlElement("w:instrText")
        instr.text = "PAGE"
        instr_run._r.append(instr)
        source.save(source_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename="",
            source_lang="zh",
            target_lang="en",
        )
        pairs = [
            {"source": "正文", "target": "Body"},
            {
                "source": "知识产权，属华大智造所有。",
                "target": "Intellectual property, owned by MGI.",
            },
        ]
        content, _ = translation._build_bilingual_docx_from_source(
            doc, str(source_path), "", pairs
        )

        exported = Document(BytesIO(content))
        footer_paragraphs = [
            paragraph
            for paragraph in exported.sections[0].footer.paragraphs
            if paragraph.text.strip()
        ]
        self.assertEqual(
            [paragraph.text for paragraph in footer_paragraphs],
            ["知识产权，属华大智造所有。", "Intellectual property, owned by MGI."],
        )
        self.assertTrue(
            any(True for _ in footer_paragraphs[0]._p.iter(f"{WORD_NS}fldChar"))
        )
        self.assertFalse(
            any(True for _ in footer_paragraphs[1]._p.iter(f"{WORD_NS}fldChar"))
        )

    def test_outer_paragraph_ignores_nested_text_box_text(self):
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        paragraph = Document().add_paragraph("外层文字")._p
        text_box = parse_xml(
            f'<w:r {nsdecls("w")}><w:drawing><w:txbxContent>'
            '<w:p><w:r><w:t>文本框文字</w:t></w:r></w:p>'
            "</w:txbxContent></w:drawing></w:r>"
        )
        paragraph.append(text_box)

        text_nodes = translation._docx_paragraph_text_nodes(paragraph)
        self.assertEqual([node.text for node in text_nodes], ["外层文字"])

    def test_xlsx_cell_pairing_ignores_surrounding_whitespace(self):
        from openpyxl import Workbook, load_workbook

        source_path = Path(tempfile.mkdtemp()) / "spaces.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet["A1"] = "  ★图10-1      "
        workbook.save(source_path)

        content = translation._build_bilingual_xlsx(
            str(source_path), {"★图10-1": "★Figure 10-1"}
        )
        exported = load_workbook(BytesIO(content)).active
        self.assertEqual(exported["A1"].value, "★图10-1\n★Figure 10-1")
        self.assertTrue(exported["A1"].alignment.wrap_text)

    def test_bilingual_download_rebuilds_from_pairs(self):
        from unittest.mock import patch

        upload_dir = Path(tempfile.mkdtemp())
        Document().save(upload_dir / "manual.docx")
        doc_id = self._create_doc()
        with patch.object(translation, "UPLOAD_DIR", str(upload_dir)), patch.object(
            translation,
            "_render_bilingual_export",
            return_value=(b"rebuilt-bytes", "manual_双语对照.docx"),
        ) as render:
            response = self.client.get(
                f"/api/translation/download/{doc_id}?variant=bilingual",
                headers=self._auth_headers(),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"rebuilt-bytes")
        self.assertIn("manual_", response.headers["content-disposition"])
        render.assert_called_once()

    def test_export_text_order_is_configurable(self):
        response = self.client.post(
            "/api/translation/export/bilingual",
            headers=self._auth_headers(),
            json={
                "source_text": "第一段\n\n第二段",
                "translated_text": "First\n\nSecond",
                "order": "target",
            },
        )

        self.assertEqual(response.status_code, 200)
        exported = Document(BytesIO(response.content))
        self.assertEqual(
            [paragraph.text for paragraph in exported.paragraphs if paragraph.text in {
                "第一段", "第二段", "First", "Second",
            }],
            ["First", "第一段", "Second", "第二段"],
        )

    def test_numbered_heading_keeps_a_single_number_per_pair(self):
        source_path = Path(tempfile.mkdtemp()) / "numbered.docx"

        from docx.oxml import OxmlElement

        source = Document()
        for text in ("检验项目", "检验标准"):
            paragraph = source.add_paragraph(text)
            pPr = paragraph._p.get_or_add_pPr()
            numPr = OxmlElement("w:numPr")
            num_id = OxmlElement("w:numId")
            num_id.set(f"{WORD_NS}val", "1")
            numPr.append(num_id)
            pPr.append(numPr)
        source.save(source_path)

        doc = SimpleNamespace(
            filename=source_path.name,
            translated_filename="",
            source_lang="zh",
            target_lang="en",
        )
        pairs = [
            {"source": "检验项目", "target": "Inspection Items"},
            {"source": "检验标准", "target": "Inspection Standards"},
        ]

        for order, expected_numbered in (
            ("source", ["检验项目", "检验标准"]),
            ("target", ["Inspection Items", "Inspection Standards"]),
        ):
            content, _ = translation._build_bilingual_docx_from_source(
                doc, str(source_path), "", pairs, order=order
            )
            exported = Document(BytesIO(content))
            numbered = [
                paragraph.text
                for paragraph in exported.paragraphs
                if paragraph._p.find(f"{WORD_NS}pPr/{WORD_NS}numPr") is not None
            ]
            self.assertEqual(numbered, expected_numbered)

if __name__ == "__main__":
    unittest.main()
