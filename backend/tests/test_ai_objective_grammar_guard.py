# -*- coding: utf-8 -*-
"""客观英语语法问题不得被低价值改写过滤器误杀。"""

from app.review_engine.validation import validate_ai_issue_candidate
from app.api import review as review_api


def _issue(original, suggestion, description):
    return {
        "source": "ai",
        "category": "语法与表达",
        "original_text": original,
        "suggestion": suggestion,
        "description": description,
    }


def test_subject_verb_agreement_is_accepted():
    content = "DNBs enters the inlet channel through this groove."
    issue = _issue(
        "DNBs enters the inlet channel",
        "DNBs enter the inlet channel",
        "Subject-verb agreement: plural subject 'DNBs' requires plural verb 'enter'.",
    )
    result = validate_ai_issue_candidate(issue, content)
    assert result.accepted, result.reason


def test_duplicate_article_is_accepted():
    content = "For details about each control in the this interface, see the table."
    issue = _issue(
        "in the this interface",
        "in this interface",
        "Article redundancy: duplicate article 'the this'.",
    )
    result = validate_ai_issue_candidate(issue, content)
    assert result.accepted, result.reason


def test_pure_style_rewrite_stays_low_value():
    content = "The device is used to load the flow cell."
    issue = _issue(
        "The device is used to load the flow cell.",
        "This device is used to load the flow cell.",
        "Prefer 'This device' for consistency.",
    )
    result = validate_ai_issue_candidate(issue, content)
    assert not result.accepted
    assert result.reason == "low_value_english_rewrite"


def test_number_unit_claim_contradicted_by_original_is_rejected():
    content = "检测需取用 198 μL 缓冲液。"
    issue = _issue(
        "检测需取用 198 μL",
        "检测需取用 198μL",
        "数字与单位之间必须保留空格。",
    )
    result = validate_ai_issue_candidate(issue, content)
    assert not result.accepted
    assert result.reason in {"claim_contradicts_original", "number_unit_spacing_regression", "truncated_word_fragment"}


def test_cjk_space_claim_contradicted_by_original_is_rejected():
    content = "维护清洗试剂槽1中的2、3、4、5号试剂管必须在位。"
    issue = _issue(
        "维护清洗试剂槽1中的2、3、4、5号试剂管",
        "维护清洗试剂槽1 中的2、3、4、5号试剂管",
        "中文文字间不能有多余空格。",
    )
    result = validate_ai_issue_candidate(issue, content)
    assert not result.accepted
    assert result.reason in {"claim_contradicts_original", "number_unit_spacing_regression", "truncated_word_fragment"}


def test_repeated_ai_findings_are_collapsed_to_two_samples():
    issues = [
        {
            "source": "ai",
            "category": "格式排版",
            "description": "数字与单位之间必须保留空格",
            "original_text": f"检测需取用 {n} μL",
            "publish_state": "confirmed",
        }
        for n in (198, 200, 500)
    ]
    kept = review_api._collapse_repeated_ai_findings(issues, max_per_signature=2)
    assert len(kept) == 2
    assert kept[0]["duplicate_count"] == 3
