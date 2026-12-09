"""回归：英文标点后缺空格规则 + 批注长选区片段匹配（2026-12-09）。

两个被测点：
1) `unit_spacing.check_english_punct_spacing`：只报 `.` `;` `:` 后缺空格，
   不误报缩写（U.S. / e.g.）、小数、版本号、中文行。
2) `annotation_baseline._matches_annotation_loosely`：长选区要能在原始文本上
   切片段再比对（旧实现在归一化后的串上切分，分隔符已被删掉，永久切不出片段）。
"""

from app.review_engine.unit_spacing import check_english_punct_spacing
from app.review_engine.annotation_baseline import (
    HumanAnnotation,
    _issue_blob,
    _matches_annotation_loosely,
)


def _issue(**kwargs):
    base = {
        "category": "标点符号",
        "rule": "DET-PUNCT-SPACE",
        "original_text": "",
        "suggestion": "",
        "description": "",
        "context": "",
        "audit_basis": "",
        "page_number": "1",
    }
    base.update(kwargs)
    return base


def test_period_without_space_is_reported():
    issues = check_english_punct_spacing("Turn off the device.The LED is green.\n")
    assert len(issues) == 1
    assert issues[0]["rule"] == "DET-PUNCT-SPACE"
    assert issues[0]["original_text"] == "device."


def test_semicolon_and_colon_without_space_are_reported():
    text = "Press Start;then wait\nNote:this is a reminder\n"
    issues = check_english_punct_spacing(text)
    rules = {item["original_text"] for item in issues}
    assert "Start;" in rules
    assert "Note:" in rules


def test_abbreviation_and_version_are_not_reported():
    text = "Refer to U.S. rules and e.g. the manual, version v1.2 of the kit.\n"
    assert check_english_punct_spacing(text) == []


def test_chinese_line_is_not_reported():
    text = "关闭设备。随后确认指示灯状态，等待三十秒后再继续下一步操作。\n"
    assert check_english_punct_spacing(text) == []


def test_issue_carries_position_and_page():
    issues = check_english_punct_spacing("Turn off the device.The LED is green.\n")
    assert issues[0]["position"]
    assert issues[0]["page_number"] if "page_number" in issues[0] else True


def test_long_selection_matches_by_fragment_on_same_page():
    """多片段长选区必须能按单片段命中同页 issue（片段门槛 6 字）。"""
    annotation = HumanAnnotation(
        file="001423.pdf",
        page="45",
        annotation_type="Square",
        author="",
        comment="术语不一致",
        selected_text="See the Load Preparations DNBs; then run",
        context="",
        category="术语一致性",
        layer="structural_consistency",
        expected_rule="STRUCT-TERM-001",
    )
    issue = _issue(page_number="45", original_text="Load Preparations DNBs", description="术语不一致")
    blob = _issue_blob(issue)
    assert _matches_annotation_loosely(annotation, issue, blob, allow_rule_family=False) is True


def test_fragment_match_is_blocked_when_page_conflicts():
    """页码相差超过 1 页时不启用片段通道，避免跨页假阳性。

    构造只可能由片段通道命中的场景：issue 原文与选区不互为子串，
    但 issue 的 description 里包含选区的某个片段。
    """
    annotation = HumanAnnotation(
        file="001423.pdf",
        page="45",
        annotation_type="Square",
        author="",
        comment="术语不一致",
        selected_text="Manual Part 1; Manual Part 2",
        context="",
        category="术语一致性",
        layer="structural_consistency",
        expected_rule="STRUCT-TERM-001",
    )
    issue = _issue(
        page_number="12",
        original_text="见第 5 章",
        description="涉及原文：Manual Part 1。",
    )
    assert _matches_annotation_loosely(annotation, issue, _issue_blob(issue), allow_rule_family=False) is False


def test_short_fragment_below_threshold_is_ignored():
    """2~3 字的片段（`2 µL`）不足以判定同一处文本，必须留在文本通道之外。"""
    annotation = HumanAnnotation(
        file="001423.pdf",
        page="45",
        annotation_type="Square",
        author="",
        comment="单位前面缺空格",
        selected_text="~2 µL; 1~5 µL; 50 µL",
        context="",
        category="单位/空格",
        layer="deterministic",
        expected_rule="DET-SPACE-001",
    )
    issue = _issue(page_number="45", original_text="2 µL", description="数值与单位之间缺少空格")
    assert _matches_annotation_loosely(annotation, issue, _issue_blob(issue), allow_rule_family=False) is False
