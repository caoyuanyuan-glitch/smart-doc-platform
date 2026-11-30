import json
import sys
import unittest
from pathlib import Path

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
from app.services.translation_self_check import run_self_check  # noqa: E402


class TranslationSelfCheckRulesTest(unittest.TestCase):
    def _check(self, pairs, source_entries=None):
        return run_self_check(
            pairs,
            source_entries=source_entries,
            source_lang="zh",
            target_lang="en",
        )

    def test_clean_translation_passes(self):
        result = self._check(
            [
                {"source": "温度设置为 65℃ 保持 30 分钟", "target": "Set the temperature to 65°C for 30 minutes"},
                {"source": "第2步：执行", "target": "2. Execute"},
                {"source": "请勿打开（危险）", "target": "Do not open (danger)"},
                {"source": "A、B、C、D级面定义见下图", "target": "The definitions of Grade A, B, C, and D surfaces are shown below"},
                {"source": "a）主机上进口商标贴内容如下图：", "target": "a) The importer label content on the main unit is shown below:"},
                {"source": "ECN/TCN", "target": "ECN/TCN"},
            ]
        )
        self.assertEqual(result.status, "passed")
        self.assertEqual(result.issues, [])

    def test_english_to_chinese_compact_translation_passes(self):
        result = run_self_check(
            [
                {"source": "Inspection Purpose", "target": "检验目的"},
                {"source": "Do not open the rear panel while the instrument is running.", "target": "仪器运行期间请勿打开后背板。"},
            ],
            source_lang="en",
            target_lang="zh",
        )
        self.assertEqual(result.status, "passed")
        self.assertEqual(result.issues, [])

    def test_empty_target_is_missing_translation_and_fails(self):
        result = self._check([{"source": "文件名称", "target": "  "}])
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.issues[0].kind, "missing_translation")
        self.assertEqual(result.issues[0].severity, "high")

    def test_untranslated_target_is_reported(self):
        result = self._check([{"source": "请填写文件名称", "target": "请填写文件名称"}])
        self.assertEqual(result.status, "failed")
        self.assertTrue(any(issue.kind == "missing_translation" for issue in result.issues))

    def test_source_entry_without_pair_is_reported(self):
        result = self._check(
            [{"source": "第一段", "target": "First paragraph"}],
            source_entries=[
                {"text": "第一段", "location": "正文"},
                {"text": "第二段", "location": "表格 1"},
            ],
        )
        self.assertEqual(result.status, "failed")
        missing = [issue for issue in result.issues if issue.kind == "missing_translation"]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0].location, "表格 1")

    def test_dropped_number_and_code_warn(self):
        result = self._check(
            [
                {"source": "温度设置为 65℃ 保持 30 分钟", "target": "Set the temperature for 30 minutes"},
                {"source": "编号 PP-000-024-02-07", "target": "No. PP-000-024-02"},
            ]
        )
        self.assertEqual(result.status, "warning")
        kinds = {issue.kind for issue in result.issues}
        self.assertIn("possible_mistranslation", kinds)
        self.assertFalse(any(issue.severity == "high" for issue in result.issues))

    def test_format_problems_warn(self):
        result = self._check([{"source": "1. 准备", "target": "Prepare，ready"}])
        self.assertEqual(result.status, "warning")
        messages = [issue.message for issue in result.issues]
        self.assertTrue(any("列表编号" in message for message in messages))
        self.assertTrue(any("中文标点" in message for message in messages))

    def test_same_source_with_conflicting_targets_is_reported(self):
        result = self._check(
            [
                {"source": "请勿打开", "target": "Do not open"},
                {"source": "请勿打开", "target": "Keep closed"},
            ]
        )
        self.assertTrue(
            any(
                issue.kind == "possible_mistranslation" and "多个不同译文" in issue.message
                for issue in result.issues
            )
        )


class TranslationSelfCheckApiTest(unittest.TestCase):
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
        db = self.SessionLocal()
        try:
            user = User(
                username="self_check_user",
                password_hash="test-hash",
                display_name="self_check_user",
                role="writer",
                status="active",
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            self.user_id = user.id
        finally:
            db.close()
        self.headers = {"Authorization": f"Bearer {create_access_token({'sub': 'self_check_user'})}"}

    def _create_doc(self, **overrides):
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
                "bilingual_pairs": json.dumps(
                    [
                        {"source": "第一段", "target": "First paragraph"},
                        {"source": "文件名称", "target": ""},
                    ],
                    ensure_ascii=False,
                ),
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

    def test_rerun_persists_report_and_get_returns_it(self):
        doc_id = self._create_doc()
        rerun = self.client.post(
            f"/api/translation/docs/{doc_id}/self-check",
            headers=self.headers,
        )
        self.assertEqual(rerun.status_code, 200)
        payload = rerun.json()
        self.assertEqual(payload["status"], "failed")
        self.assertGreaterEqual(payload["issue_count"], 1)
        self.assertEqual(payload["severity_counts"]["high"], payload["issue_count"])

        fetched = self.client.get(
            f"/api/translation/docs/{doc_id}/self-check",
            headers=self.headers,
        )
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["status"], "failed")
        self.assertEqual(fetched.json()["issue_count"], payload["issue_count"])

    def test_status_payload_includes_self_check(self):
        doc_id = self._create_doc()
        self.client.post(f"/api/translation/docs/{doc_id}/self-check", headers=self.headers)
        status = self.client.get(
            f"/api/translation/translate/file/{doc_id}/status",
            headers=self.headers,
        )
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["self_check"]["status"], "failed")

    def test_rerun_requires_completed_translation(self):
        doc_id = self._create_doc(translated_filename="")
        response = self.client.post(
            f"/api/translation/docs/{doc_id}/self-check",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
