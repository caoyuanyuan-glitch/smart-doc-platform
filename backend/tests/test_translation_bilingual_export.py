import json
import re
import sys
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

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
        self.assertTrue(filename.endswith("_双语对照.docx"))

        exported = Document(BytesIO(content))
        export_table = exported.tables[0]
        self.assertEqual(len(export_table.columns), 2)

        heading = export_table.rows[1].cells[0].paragraphs[0]
        self.assertEqual(heading.text, "1 产品概述")
        self.assertEqual(heading.style.name, "Heading 1")
        self.assertEqual(export_table.rows[1].cells[1].paragraphs[0].text, "1 Overview")

        left_paragraph = export_table.rows[2].cells[0].paragraphs[0]
        runs = left_paragraph.runs
        self.assertTrue(runs[0].bold)
        self.assertEqual(runs[0].font.size, Pt(14))
        self.assertEqual(runs[1].font.size, Pt(10))
        self.assertEqual(str(runs[1].font.color.rgb), "336699")

        self.assertEqual(export_table.rows[3].cells[0].paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.CENTER)
        self.assertEqual(str(export_table.rows[2].cells[1].paragraphs[0].text), "Bold title: body text ABC-123.")

        nested_left = export_table.rows[4].cells[0].tables[0]
        nested_right = export_table.rows[4].cells[1].tables[0]
        self.assertEqual([cell.text for cell in nested_left.rows[0].cells], ["表头甲", "表头乙"])
        self.assertEqual([cell.text for cell in nested_right.rows[0].cells], ["Header A", "Header B"])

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
        right_column = exported.tables[0].rows[1].cells[1].paragraphs[0]
        self.assertEqual(right_column.text, "1. Inspection Purpose 3")
        self.assertNotIn("Purpo", [run.text for run in right_column.runs])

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
        export_table = exported.tables[0]
        self.assertIn("\t", export_table.rows[1].cells[0].paragraphs[0].text)
        right_text = export_table.rows[1].cells[1].paragraphs[0].text
        self.assertNotIn("\t", right_text)
        self.assertEqual(right_text, "Inspection purpose 3")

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
        export_table = exported.tables[0]
        heading_cell = export_table.rows[1].cells[0].paragraphs[0]
        self.assertEqual(heading_cell.text, "产品概述")
        self.assertEqual(heading_cell.style.name, "Heading 1")
        self.assertEqual(export_table.rows[1].cells[1].paragraphs[0].text, "Product overview")
        self.assertEqual(export_table.rows[2].cells[1].paragraphs[0].text, "Body text")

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
        texts = [
            paragraph.text
            for row in exported.tables[0].rows
            for paragraph in row.cells[0].paragraphs
        ]
        self.assertEqual(texts[:4], ["原文（中文）", "标题", "正文段落 0", "正文段落 1"])


if __name__ == "__main__":
    unittest.main()
