import unittest

from app.review_engine.annotation_baseline import (
    HumanAnnotation,
    _issue_blob,
    _matches_annotation_strictly,
)


def _annotation(page):
    return HumanAnnotation(
        file="sample.pdf", page=str(page), annotation_type="Square", author="tester",
        comment="", selected_text="sample text", context="", category="格式",
        layer="text", expected_rule="TEST-RULE",
    )


def _issue(page):
    return {"rule": "TEST-RULE", "original_text": "sample text",
            "page_number": page, "position": "{}"}


class StrictPageFirstTest(unittest.TestCase):
    def test_cross_page_text_match_is_rejected(self):
        issue = _issue(9)
        self.assertFalse(_matches_annotation_strictly(_annotation(2), issue, _issue_blob(issue)))

    def test_same_page_text_match_is_accepted(self):
        issue = _issue(2)
        self.assertTrue(_matches_annotation_strictly(_annotation(2), issue, _issue_blob(issue)))


if __name__ == "__main__":
    unittest.main()
