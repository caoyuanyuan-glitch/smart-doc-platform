import os
import unittest
from unittest.mock import patch

from app.review_engine.accuracy_upgrades import annotate_cross_chunk_occurrences


def _issue(page, text="5 mL"):
    return {
        "rule": "DOC-SPACE-003",
        "category": "格式",
        "original_text": text,
        "description": "单位前面缺少空格",
        "page_number": page,
    }


class CrossChunkAggregationTest(unittest.TestCase):
    def test_marks_repeated_text_as_fulltext_review(self):
        issues = [_issue(5), _issue(9), _issue(11, "other text")]
        result = annotate_cross_chunk_occurrences(issues)
        self.assertEqual(len(result), 3)
        grouped = [i for i in result if i.get("cross_chunk_group_id")]
        self.assertEqual(len(grouped), 2)
        self.assertEqual(grouped[0]["cross_chunk_pages"], [5, 9])
        self.assertEqual(grouped[0]["check_scope"], "全文")
        self.assertIn("全文聚合", grouped[0]["description"])

    def test_env_can_disable(self):
        issues = [_issue(5), _issue(9)]
        with patch.dict(os.environ, {"REVIEW_CROSS_CHUNK_AGGREGATION": "0"}):
            result = annotate_cross_chunk_occurrences(issues)
        self.assertFalse(any(i.get("cross_chunk_group_id") for i in result))


if __name__ == "__main__":
    unittest.main()
