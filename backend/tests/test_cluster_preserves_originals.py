"""同类合并必须保留各处原文证据（不能只留首条）。

回归：1409 的 DOC-SPACE-003 合并 7 处（1L/54min/300bp/200fmol…），
旧逻辑 description 只有"全文共7处"+章节名，其余 6 处原文全丢，
导致 4 条人工批注被误判漏检（离线回放保留原文后 0→4 命中）。
"""
import unittest

from app.api.review import _cluster_merge_issues, _collapse_repeated_ai_findings


class TestClusterPreservesOriginals(unittest.TestCase):
    def test_cluster_merge_keeps_all_originals(self):
        issues = [
            {"rule": "DOC-SPACE-003", "category": "空格与排版", "source": "rule",
             "original_text": "1L", "description": "数值与单位之间应保留空格",
             "chapter": "Ch1", "position": '{"start": 1, "end": 3}'},
            {"rule": "DOC-SPACE-003", "category": "空格与排版", "source": "rule",
             "original_text": "54min", "description": "数值与单位之间应保留空格",
             "chapter": "Ch2", "position": '{"start": 10, "end": 15}'},
            {"rule": "DOC-SPACE-003", "category": "空格与排版", "source": "rule",
             "original_text": "300bp", "description": "数值与单位之间应保留空格",
             "chapter": "Ch3", "position": '{"start": 20, "end": 25}'},
        ]
        merged = _cluster_merge_issues(issues)
        self.assertEqual(len(merged), 1, "同类应折叠为一条")
        desc = str(merged[0].get("description", ""))
        self.assertIn("全文共 3 处", desc)
        for text in ("1L", "54min", "300bp"):
            self.assertIn(text, desc, f"合并后应保留原文 {text}")

    def test_ai_collapse_keeps_all_originals(self):
        issues = [
            {"source": "ai", "category": "术语一致性",
             "original_text": "clean vs cleaning", "description": "Term form inconsistent across sections"},
            {"source": "ai", "category": "术语一致性",
             "original_text": "install vs installing", "description": "Term form inconsistent across sections"},
        ]
        kept = _collapse_repeated_ai_findings(issues)
        self.assertEqual(len(kept), 1)
        desc = str(kept[0].get("description", ""))
        self.assertIn("clean vs cleaning", desc)
        self.assertIn("install vs installing", desc)

    def test_single_issue_unchanged(self):
        issue = {"rule": "DOC-SPACE-003", "category": "空格与排版", "source": "rule",
                 "original_text": "1L", "description": "原描述", "position": '{"start":1,"end":3}'}
        merged = _cluster_merge_issues([issue])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["description"], "原描述", "单条不应被改写")


if __name__ == "__main__":
    unittest.main()
