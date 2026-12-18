import os
import unittest
from unittest.mock import patch

from app.api.review import (
    _persist_visual_evidence_png,
    _review_pdf_visual_verify_limit,
    _review_pdf_visual_verify_layout_limit,
    _review_pdf_visual_verify_page_budget,
)
from app.review_engine.visual import build_visual_verification, visual_failure_kind


class VisualConfigTest(unittest.TestCase):
    def test_default_limits_are_relaxed(self):
        keys = [
            "REVIEW_PDF_VISUAL_VERIFY_LIMIT",
            "REVIEW_PDF_VISUAL_VERIFY_LAYOUT_LIMIT",
            "REVIEW_PDF_VISUAL_VERIFY_PAGE_BUDGET",
        ]
        with patch.dict(os.environ, {k: "" for k in keys}, clear=False):
            for key in keys:
                os.environ.pop(key, None)
            self.assertEqual(_review_pdf_visual_verify_limit(), 24)
            self.assertEqual(_review_pdf_visual_verify_layout_limit(), 24)
            self.assertEqual(_review_pdf_visual_verify_page_budget(), 60)

    def test_env_override_still_wins(self):
        with patch.dict(os.environ, {"REVIEW_PDF_VISUAL_VERIFY_LIMIT": "3",
                                     "REVIEW_PDF_VISUAL_VERIFY_LAYOUT_LIMIT": "4",
                                     "REVIEW_PDF_VISUAL_VERIFY_PAGE_BUDGET": "5"}):
            self.assertEqual(_review_pdf_visual_verify_limit(), 3)
            self.assertEqual(_review_pdf_visual_verify_layout_limit(), 4)
            self.assertEqual(_review_pdf_visual_verify_page_budget(), 5)


class VisualEvidencePathTest(unittest.TestCase):
    def test_persist_png_under_review_folder(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            with patch("app.api.review.runtime_root", return_value=Path(tmp)):
                path = _persist_visual_evidence_png(7, 12, b"PNG")
                self.assertEqual(Path(path).parts[-3:], ("visual_evidence", "7", "page_0012.png"))
                self.assertEqual(Path(path).read_bytes(), b"PNG")


class VisualFailureKindTest(unittest.TestCase):
    def test_screenshot_missing(self):
        payload = build_visual_verification(
            status="skipped", error_code="截图未提供，无法目视确认是否存在多余空行"
        )
        self.assertEqual(payload["status"], "skipped")
        self.assertEqual(payload["failure_kind"], "screenshot_missing")

    def test_provider_unavailable(self):
        payload = build_visual_verification(status="skipped", error_code="provider_unavailable")
        self.assertEqual(payload["failure_kind"], "provider_unavailable")

    def test_verified_has_no_failure_kind(self):
        payload = build_visual_verification(status="verified")
        self.assertNotIn("failure_kind", payload)

    def test_unknown_reason_is_model_reported(self):
        self.assertEqual(visual_failure_kind("failed", "some model error"), "model_reported")

    def test_visual_verification_schema_keeps_crop_source(self):
        from app.schemas.review import VisualVerification

        payload = build_visual_verification(
            status="verified",
            crop_used="crop",
            crop_source="bbox",
            bbox=[1, 2, 3, 4],
            decision="confirm",
            reason="ok",
        )
        parsed = VisualVerification(**payload)

        self.assertEqual(parsed.crop_source, "bbox")


if __name__ == "__main__":
    unittest.main()
