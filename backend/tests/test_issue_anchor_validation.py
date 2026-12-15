import json
import unittest

from app.api.review import _cluster_merge_issues
from app.crud.review import issue_anchor_missing_reasons, normalize_issue_position_anchor
from app.schemas.review import IssueCreate


def _issue(**overrides):
    data = dict(
        review_id=1,
        severity="general",
        category="测试",
        rule="",
        chapter="p1",
        original_text="sample text",
        source="ai",
        position="{}",
        page_number=1,
        anchor_text="sample text",
    )
    data.update(overrides)
    return IssueCreate(**data)


class IssueAnchorValidationTest(unittest.TestCase):
    def test_normalize_writes_anchor_into_position(self):
        issue = _issue(page_number=9, anchor_text="sample text", anchor_bbox="[1,2,3,4]")
        payload = normalize_issue_position_anchor(issue)
        self.assertEqual(payload["anchor"]["page"], 9)
        self.assertEqual(payload["anchor"]["quote"], "sample text")
        self.assertEqual(payload["anchor"]["quality"], "ok")
        self.assertEqual(payload["anchor"]["bbox"], "[1,2,3,4]")

    def test_complete_anchor_has_no_missing_reason(self):
        self.assertEqual(issue_anchor_missing_reasons(_issue()), [])

    def test_missing_page_and_quote_are_reported(self):
        issue = _issue(page_number=None, anchor_text="", original_text="ab", position="{}")
        self.assertEqual(issue_anchor_missing_reasons(issue), ["page", "quote"])

    def test_page_can_come_from_position_payload(self):
        pos = json.dumps({"page_number": 7, "char_start": 0, "char_end": 8})
        issue = _issue(page_number=None, position=pos)
        self.assertEqual(issue_anchor_missing_reasons(issue), [])

    def test_short_quote_falls_back_to_original_text(self):
        issue = _issue(anchor_text="", original_text="enough text")
        self.assertEqual(issue_anchor_missing_reasons(issue), [])

    def test_compare_source_is_not_validated(self):
        issue = _issue(source="compare_bilingual", page_number=None, anchor_text="")
        self.assertEqual(issue_anchor_missing_reasons(issue), [])


class ClusterPositionTest(unittest.TestCase):
    def test_merged_positions_carry_page_and_quote(self):
        def item(page, text, start):
            return {
                "rule": "DOC-SPACE-003", "category": "格式", "source": "ai",
                "chapter": f"p{page}", "original_text": text,
                "description": "单位前面缺少空格",
                "position": json.dumps({"start": start, "end": start + len(text),
                                        "anchor": {"page": page, "quote": text}}),
            }
        merged = _cluster_merge_issues([item(5, "5 mL", 10), item(9, "24 h", 50)])
        self.assertEqual(len(merged), 1)
        pos = json.loads(merged[0]["position"])
        self.assertEqual([p["page"] for p in pos["positions"]], [5, 9])
        self.assertEqual([p["quote"] for p in pos["positions"]], ["5 mL", "24 h"])


if __name__ == "__main__":
    unittest.main()
