import asyncio
import inspect
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.api import review as review_api


class OpsFixesTest(unittest.TestCase):
    def test_mark_failed_persists_error_and_worker(self):
        db = MagicMock()
        review = SimpleNamespace(id=1, total_issues=0, error_message=None, worker_id=None, retry_count=0)
        with patch.object(review_api, "update_review_status", return_value=review), \
             patch.object(review_api, "set_progress"):
            result = review_api._mark_review_as_failed(db, review, "heartbeat timeout")
            self.assertEqual(result.error_message, "heartbeat timeout")
            self.assertTrue(result.worker_id)
            self.assertEqual(result.retry_count, 1)
            # 重复失败回收累加，不再恒为 0
            review_api._mark_review_as_failed(db, review, "again")
            self.assertEqual(result.retry_count, 2)
        db.commit.assert_called()

    def test_cancel_signature_accepts_request(self):
        params = inspect.signature(review_api.cancel_review_task).parameters
        self.assertIn("request", params)

    def test_queued_review_can_be_cancelled_with_operator(self):
        db = MagicMock()
        review = SimpleNamespace(id=7, status="queued", total_issues=0)
        request = SimpleNamespace(client=SimpleNamespace(host="10.0.0.9"))
        user = SimpleNamespace(username="alice", id=1)
        with patch.object(review_api, "_require_review_access", return_value=(review, None)), \
             patch.object(review_api, "_reconcile_review_runtime_state", return_value=review), \
             patch.object(review_api, "request_review_cancel") as cancel_mock, \
             patch.object(review_api, "_mark_review_as_cancelled", return_value=review) as mark_mock:
            asyncio.run(review_api.cancel_review_task(7, request, db, user))
        cancel_mock.assert_called_once_with(7)
        message = mark_mock.call_args.kwargs.get("message") or ""
        self.assertIn("alice", message)
        self.assertIn("10.0.0.9", message)

    def test_report_response_includes_review_id_source(self):
        source = inspect.getsource(review_api.generate_report)
        self.assertIn('"review_id": review_id', source)


if __name__ == "__main__":
    unittest.main()
