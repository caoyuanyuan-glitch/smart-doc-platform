import json
import sys
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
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


if __name__ == "__main__":
    unittest.main()
