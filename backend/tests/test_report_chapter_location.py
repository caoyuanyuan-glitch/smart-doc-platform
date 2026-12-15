"""报告章节定位：形态判定、大纲一致性与目录兜底的回归测试。

对应 PR #224 的章节整改（假章节过滤 + 目录页码兜底）。这些函数是纯文本
逻辑，不依赖 DB/路由，改动风险集中在正则上，用测试锁住边界。
"""
import unittest

from app.api.review import (
    _chapter_form_trusted,
    _chapter_outline_consistent,
    _chapter_title_usable,
    _toc_page_to_heading,
)


def pages(*items):
    return "\f".join(items)


class ChapterUsableTest(unittest.TestCase):
    def test_boilerplate_rejected(self):
        self.assertFalse(_chapter_title_usable("1.0 For Research Use Only"))
        self.assertFalse(_chapter_title_usable("All rights reserved"))
        self.assertFalse(_chapter_title_usable("H-T-163 使用说明书 3.0"))

    def test_real_heading_accepted(self):
        self.assertTrue(_chapter_title_usable("3.2.2 Denaturation"))
        self.assertTrue(_chapter_title_usable("Warnings and precautions"))


class ChapterFormTest(unittest.TestCase):
    def test_numeric_step_bracket_single_level(self):
        self.assertTrue(_chapter_form_trusted("1.0 Address", set()))
        self.assertTrue(_chapter_form_trusted("Step 3.1.1 Pipetting", set()))
        self.assertTrue(_chapter_form_trusted("【Intended use】", set()))
        self.assertTrue(_chapter_form_trusted("9 命令速查", set()))

    def test_sentence_and_table_rejected(self):
        self.assertFalse(_chapter_form_trusted(
            "Vortex all thawed reagents, briefly centrifuge", set()))
        self.assertFalse(_chapter_form_trusted("N ×", set()))
        self.assertFalse(_chapter_form_trusted("1 EA 1 EA", set()))

    def test_page_number_tail_is_ignored(self):
        self.assertTrue(_chapter_form_trusted("7 软件激活（正式版） 9", set()))


class OutlineConsistencyTest(unittest.TestCase):
    def test_short_numeric_heading_must_be_in_outline(self):
        self.assertFalse(_chapter_outline_consistent("1.0 Address", {"产品概述"}))
        self.assertTrue(_chapter_outline_consistent("1.0 Address", set()))
        self.assertTrue(_chapter_outline_consistent("3.2.2 Denaturation", {"产品概述"}))


class TocFallbackTest(unittest.TestCase):
    def test_two_line_toc_returns_section(self):
        content = pages(
            "封面",
            "目录\n第1 章 介绍\n1\n1.1 预期用途\n1\n第2 章 安装\n3\n1.2 检验原理\n2",
            "第1章 介绍\n正文内容",
            "1.1 预期用途\n正文内容",
            "1.2 检验原理\n正文内容",
            "第2 章 安装\n正文内容",
            "正文内容",
        )
        title = _toc_page_to_heading(content, 8)
        self.assertIn(title, {"第1 章 介绍", "1.1 预期用途", "1.2 检验原理", "第2 章 安装"})

    def test_no_toc_returns_empty(self):
        content = pages("封面", "正文一", "正文二")
        self.assertEqual(_toc_page_to_heading(content, 3), "")

    def test_dot_leader_title_is_cleaned(self):
        """正文目录「标题......页码」不能把点导引符带进报告章节名。"""
        content = pages(
            "封面",
            "目录\nSafety .......... 1\nInstallation ...... 2\nOperation ....... 3",
            "Safety", "Installation", "Operation",
        )
        self.assertEqual(_toc_page_to_heading(content, 3), "Safety")
        self.assertEqual(_toc_page_to_heading(content, 4), "Installation")


if __name__ == "__main__":
    unittest.main()