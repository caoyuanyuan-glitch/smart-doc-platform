import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api import translation as translation_module  # noqa: E402
from app.api.translation import (
    _set_current_translation_doc,
    _set_translation_progress,
    _task_started_at,
    _task_updated_at,
    _touch_translation_progress,
    _translate_dita_xml,
    _translate_xlf_xml,
    _translate_zip_archive,
    _translation_task_stall_timeout_seconds,
    _translation_task_timeout_seconds,
)


class TranslationTaskTimeoutTest(unittest.TestCase):
    def setUp(self):
        self.saved_timeout = os.environ.pop("TRANSLATION_TASK_TIMEOUT_MINUTES", None)
        self.saved_stall = os.environ.pop("TRANSLATION_TASK_STALL_TIMEOUT_SECONDS", None)

    def tearDown(self):
        for key, value in (
            ("TRANSLATION_TASK_TIMEOUT_MINUTES", self.saved_timeout),
            ("TRANSLATION_TASK_STALL_TIMEOUT_SECONDS", self.saved_stall),
        ):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_default_deadline_is_five_minutes_not_thirty(self):
        self.assertEqual(_translation_task_timeout_seconds(), 300)

    def test_deadline_can_be_configured(self):
        os.environ["TRANSLATION_TASK_TIMEOUT_MINUTES"] = "2"
        self.assertEqual(_translation_task_timeout_seconds(), 120)

    def test_default_stall_timeout_is_two_minutes(self):
        self.assertEqual(_translation_task_stall_timeout_seconds(), 120)

    def test_progress_refreshes_task_heartbeat(self):
        doc_id = 987654
        translation_module._translate_tasks[doc_id] = {
            "status": "processing",
            "stage": "preparing",
            "progress": 0.0,
            "updated_at": (datetime.utcnow() - timedelta(minutes=3)).isoformat(),
        }
        self.addCleanup(lambda: translation_module._translate_tasks.pop(doc_id, None))
        self.addCleanup(lambda: _set_current_translation_doc(None, None))
        _set_current_translation_doc(doc_id, None)

        _set_translation_progress("translating", 25)
        refreshed = datetime.fromisoformat(
            translation_module._translate_tasks[doc_id]["updated_at"]
        )
        self.assertLess(datetime.utcnow() - refreshed, timedelta(seconds=2))
        self.assertEqual(translation_module._translate_tasks[doc_id]["progress"], 25.0)

    def test_zip_progress_advances_for_each_member(self):
        doc_id = 987656
        translation_module._translate_tasks[doc_id] = {
            "status": "processing",
            "stage": "translating",
            "progress": 5.0,
            "updated_at": datetime.utcnow().isoformat(),
        }
        self.addCleanup(lambda: translation_module._translate_tasks.pop(doc_id, None))
        self.addCleanup(lambda: _set_current_translation_doc(None, None))
        _set_current_translation_doc(doc_id, None)

        archive = NamedTemporaryFile("wb", suffix=".zip", delete=False)
        archive.close()
        self.addCleanup(lambda: Path(archive.name).unlink(missing_ok=True))
        import io
        import zipfile

        with zipfile.ZipFile(archive.name, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("a.dita", "<topic><title>甲</title></topic>")
            zf.writestr("b.dita", "<topic><title>乙</title></topic>")
            zf.writestr("note.txt", "keep")

        progress_values = []
        original_set_progress = translation_module._set_translation_progress

        def record_progress(stage, percent=None):
            original_set_progress(stage, percent)
            if percent is not None:
                progress_values.append(translation_module._translate_tasks[doc_id]["progress"])

        with patch.object(
            translation_module, "_set_translation_progress", side_effect=record_progress
        ), patch.object(
            translation_module,
            "_do_translate",
            side_effect=lambda text, *_: f"EN[{text}]",
        ):
            _translate_zip_archive(archive.name, "ai", "kimi", "zh", "en", None)

        self.assertIn(35.0, progress_values)
        self.assertIn(65.0, progress_values)
        self.assertEqual(progress_values[-1], 95.0)

    def test_dita_and_xliff_translation_calls_touch_heartbeat(self):
        doc_id = 987655
        translation_module._translate_tasks[doc_id] = {
            "status": "processing",
            "stage": "translating",
            "progress": 5.0,
            "updated_at": (datetime.utcnow() - timedelta(minutes=3)).isoformat(),
        }
        self.addCleanup(lambda: translation_module._translate_tasks.pop(doc_id, None))
        self.addCleanup(lambda: _set_current_translation_doc(None, None))
        _set_current_translation_doc(doc_id, None)

        dita = NamedTemporaryFile("w", suffix=".dita", delete=False, encoding="utf-8")
        dita.write("<topic><title>标题</title></topic>")
        dita.close()
        xlf = NamedTemporaryFile("w", suffix=".xlf", delete=False, encoding="utf-8")
        xlf.write(
            '<xliff version="1.2"><file><body><trans-unit id="1">'
            "<source>你好</source></trans-unit></body></file></xliff>"
        )
        xlf.close()
        self.addCleanup(lambda: Path(dita.name).unlink(missing_ok=True))
        self.addCleanup(lambda: Path(xlf.name).unlink(missing_ok=True))

        with unittest.mock.patch.object(
            translation_module, "_do_translate", side_effect=lambda text, *_: f"EN[{text}]"
        ):
            _translate_dita_xml(dita.name, "ai", "kimi", "zh", "en", None)
            dita_refreshed = datetime.fromisoformat(
                translation_module._translate_tasks[doc_id]["updated_at"]
            )
            self.assertLess(datetime.utcnow() - dita_refreshed, timedelta(seconds=2))

            translation_module._translate_tasks[doc_id]["updated_at"] = (
                datetime.utcnow() - timedelta(minutes=3)
            ).isoformat()
            _translate_xlf_xml(xlf.name, "ai", "kimi", "zh", "en", None)
            xlf_refreshed = datetime.fromisoformat(
                translation_module._translate_tasks[doc_id]["updated_at"]
            )
            self.assertLess(datetime.utcnow() - xlf_refreshed, timedelta(seconds=2))

    def test_touch_progress_without_thread_binding_is_noop(self):
        self.addCleanup(lambda: _set_current_translation_doc(None, None))
        _set_current_translation_doc(None, None)
        _touch_translation_progress()

    def test_task_timestamps_are_parsed(self):
        now = datetime.utcnow()
        task = {
            "started_at": (now - timedelta(minutes=3)).isoformat(),
            "updated_at": (now - timedelta(minutes=1)).isoformat(),
        }
        self.assertIsNotNone(_task_started_at(task))
        self.assertIsNotNone(_task_updated_at(task))
        self.assertLess(_task_updated_at(task), _task_started_at(task) + timedelta(minutes=3))


if __name__ == "__main__":
    unittest.main()
