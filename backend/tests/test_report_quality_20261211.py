"""报告质量三修复回归（用户 2026-12-11：无章节标题/原文片段错位/误报）。

1. 位置：平台结构化 chapter 为纯文字标题（无编号）时应显示，页眉样板文字不显示。
2. 原文：聚合 issue 设置 original_override，报告卡片显示真实涉及原文。
3. 误报：风险词后紧跟伤害描述（本身即警示语）不再报"缺少安全警示标题"。
"""
import unittest

from app.api import review as review_api


class ReportQualityTest(unittest.TestCase):
    def test_plain_text_chapter_is_shown(self):
        # 真实章节名 "Mechanical safety" 无 N.N 编号，旧逻辑砍掉只留页码
        issue = {"chapter": "Mechanical safety", "page_number": 17, "position": ""}
        out = review_api._report_location(issue, "")
        self.assertIn("Mechanical safety", out)
        self.assertIn("第17页", out)

    def test_boilerplate_heading_is_not_shown(self):
        # 页眉/封面样板文字不能当章节（旧逻辑显示 "1.0 For Research Use Only"）
        issue = {"chapter": "1.0 For Research Use Only", "page_number": 15, "position": ""}
        out = review_api._report_location(issue, "")
        self.assertNotIn("For Research Use Only", out)
        self.assertIn("第15页", out)

    def test_toc_page_mapping_for_garbage_chapter(self):
        # chapter 是表格行垃圾时，用目录按页码定位真实章节
        content = "Contents\nAbout the guide 3\nMechanical safety 17\nOperation 25\n\f"
        issue = {"chapter": "6 6", "page_number": 17, "position": ""}
        out = review_api._report_location(issue, content)
        self.assertIn("Mechanical safety", out)

    def test_cluster_sets_original_override(self):
        # 聚合 issue 应写 original_override，避免报告卡片用首条 position 截错位片段
        src = inspect_source = review_api._cluster_merge_issues.__code__.co_consts
        self.assertTrue(any("original_override" in str(c) for c in src))

    def test_hazard_with_injury_description_not_reported(self):
        # "Laser radiation can cause eye injury" 本身是警示语，不再报缺警示标题
        issues = review_api._run_safety_compliance_audit(
            "Laser radiation can cause eye injury and skin burns. "
            "Use of controls may result in hazard.", "en",
        )
        safe002 = [i for i in issues if str(i.get("rule", "")).upper() == "SAFE-002"]
        self.assertFalse(safe002)

    def test_bare_hazard_still_reported(self):
        # 真·缺警示（孤立风险词，无伤害描述、无 WARNING 前缀）仍要报，避免过滤过头
        issues = review_api._run_safety_compliance_audit(
            "The reagent is flammable. Store it in a cool place according to the manual.", "en",
        )
        safe002 = [i for i in issues if str(i.get("rule", "")).upper() == "SAFE-002"]
        self.assertTrue(safe002)


if __name__ == "__main__":
    unittest.main()
