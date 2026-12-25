from types import SimpleNamespace

import pytest

from app.api import review as review_api
from app.review_engine.visibility import (
    HIDDEN,
    HOLD,
    VISIBLE,
    hidden_issues,
    hold_issues,
    issue_visibility,
    visible_issues,
)


def _issue(**overrides):
    payload = {
        "status": "pending",
        "publish_state": "",
        "rule": "TERM-001",
        "original_text": "alpha",
        "context": "alpha",
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


def test_issue_visibility_defaults_blank_publish_state_to_confirmed():
    assert issue_visibility(_issue()) == VISIBLE
    assert issue_visibility(_issue(publish_state="confirmed")) == VISIBLE


def test_issue_visibility_marks_hold_and_hidden_states():
    assert issue_visibility(_issue(publish_state="hold")) == HOLD
    assert issue_visibility(_issue(publish_state="suppressed")) == HIDDEN


def test_issue_visibility_keeps_fatal_confirmed():
    fatal = _issue(severity="fatal", publish_state="hold")

    assert issue_visibility(fatal) == VISIBLE
    assert review_api._review_issue_publish_state(fatal) == "confirmed"


@pytest.mark.parametrize("status", ["ignored", "false_positive"])
def test_issue_visibility_hides_ignored_and_false_positive_statuses(status):
    assert issue_visibility(_issue(status=status)) == HIDDEN


def test_issue_visibility_page_review_switch_defaults_to_visible():
    issue = _issue(rule="AI-PAGE-REVIEW", original_text="alpha beta")

    assert issue_visibility(issue, page_review_enabled=True) == VISIBLE
    assert issue_visibility(issue, page_review_enabled=False) == HIDDEN


def test_issue_visibility_hides_r024_duplicate_word_noise_only():
    noise = _issue(
        rule="R024",
        original_text="alpha alpha",
        context="alpha alpha\n\nTable 1",
    )
    ordinary = _issue(rule="R024", original_text="alpha alpha", context="alpha alpha")

    assert issue_visibility(noise) == HIDDEN
    assert issue_visibility(ordinary) == VISIBLE


def test_visibility_collection_helpers_partition_three_states():
    issues = [
        _issue(original_text="visible"),
        _issue(publish_state="hold", original_text="hold"),
        _issue(publish_state="suppressed", original_text="hidden"),
    ]

    assert [issue.original_text for issue in visible_issues(issues)] == ["visible"]
    assert [issue.original_text for issue in hold_issues(issues)] == ["hold"]
    assert [issue.original_text for issue in hidden_issues(issues)] == ["hidden"]


def test_report_entry_keeps_visible_and_hold_but_not_hidden():
    issues = [
        _issue(original_text="visible"),
        _issue(publish_state="hold", original_text="hold"),
        _issue(status="ignored", original_text="hidden"),
    ]

    selected = review_api._issues_for_report(issues)

    assert [issue.original_text for issue in selected] == ["visible", "hold"]


def test_fatal_issue_is_not_held_for_triage():
    fatal = _issue(
        severity="fatal",
        rule="SAFE-002",
        original_text="corrosive",
        publish_state="confirmed",
    )

    review_api._mark_issue_hold(fatal, "page_quota")

    assert fatal.publish_state == "confirmed"
    assert issue_visibility(fatal) == VISIBLE


def test_overview_stats_show_three_state_totals_and_unexpanded_count():
    report_issues = [{"visibility": VISIBLE, "severity": "general", "rule": "SPELL"}]
    hold_issues = [
        {
            "visibility": HOLD,
            "severity": "general",
            "rule": "AI-PAGE-REVIEW",
            "hold_reason": "page_quota",
        }
    ]
    hidden_issues = [{"visibility": HIDDEN, "publish_state": "suppressed"}]

    html = review_api._build_overview_stats_html(
        report_issues,
        report_issues + hold_issues + hidden_issues,
        hold_issues,
        "建议修改",
    )

    assert "三态核对" in html
    assert "可见 1 + 待裁定 1 + 抑制 1 = 3" in html
    assert "未展开" in html
    assert "1 条（配额溢出转 HOLD）" in html


def test_report_html_keeps_hidden_count_in_three_state_summary():
    review = SimpleNamespace(id=7, document_id=1, created_at=None, completed_at=None)
    doc = SimpleNamespace(filename="demo.pdf", file_type="pdf", content="alpha beta gamma")
    base = {
        "rule": "SPELL-001",
        "severity": "general",
        "category": "拼写",
        "original_text": "alpha",
        "context": "alpha beta gamma",
        "suggestion": "alpha",
        "description": "spelling",
        "audit_basis": "spell",
        "status": "pending",
        "publish_state": "confirmed",
    }
    hidden = dict(base, original_text="beta", publish_state="suppressed")
    html = review_api._generate_review_html_content(review, doc, [base, hidden])

    assert "三态核对" in html
    assert "可见 1 + 待裁定 0 + 抑制 1 = 2" in html


def test_report_html_keeps_hold_count_in_three_state_summary():
    review = SimpleNamespace(id=7, document_id=1, created_at=None, completed_at=None)
    doc = SimpleNamespace(filename="demo.pdf", file_type="pdf", content="alpha beta gamma")
    base = {
        "rule": "PARSE-PDF-001",
        "severity": "general",
        "category": "解析质量",
        "original_text": "alpha",
        "context": "alpha beta gamma",
        "suggestion": "复核",
        "description": "解析质量不足",
        "audit_basis": "parse",
        "status": "pending",
        "publish_state": "hold",
        "hold_reason": "needs_human_review",
    }
    second = dict(base, original_text="beta")
    html = review_api._generate_review_html_content(review, doc, [base, second])

    assert "三态核对" in html
    assert "可见 0 + 待裁定 2 + 抑制 0 = 2" in html


def test_issue_dimension_uses_rule_whitelist_and_other_fallback():
    assert review_api._issue_dimension({"rule": "DOC-GRAMMAR-002", "category": "安全合规"}) == "语言质量"
    assert review_api._issue_dimension({"rule": "AI-PAGE-REVIEW", "category": "语法"}) == "其他"
    assert review_api._issue_dimension({"rule": "R024", "category": "文法"}) == "其他"
    assert review_api._issue_dimension({"rule": "SAFE-002", "category": "其他"}) == "安全合规"


def test_normalize_display_adds_backend_visibility_to_dict_and_orm_like_items():
    visible = {"status": "pending", "rule": "TERM-001", "original_text": "alpha", "context": "", "position": "{}"}
    hold = SimpleNamespace(
        status="pending",
        publish_state="hold",
        rule="TERM-001",
        original_text="beta",
        context="",
        suggestion="",
        position="{}",
    )

    normalized = review_api._normalize_review_issue_display([visible, hold])

    assert normalized[0]["visibility"] == VISIBLE
    assert normalized[0]["publish_state"] == "confirmed"
    assert normalized[1].visibility == HOLD
    assert normalized[1].publish_state == "hold"


def test_ai_default_hold_switch_defaults_off(monkeypatch):
    monkeypatch.delenv("REVIEW_AI_DEFAULT_HOLD", raising=False)
    issue = _issue(
        source="ai",
        rule="AI-GENERAL-001",
        publish_state="confirmed",
    )

    issues = review_api._hold_ai_suggestions_by_default([issue])

    assert issues[0].publish_state == "confirmed"
    assert issue_visibility(issues[0]) == VISIBLE


def test_ai_default_hold_switch_holds_and_logs_rule_distribution(monkeypatch, capsys):
    monkeypatch.setenv("REVIEW_AI_DEFAULT_HOLD", "1")
    first = _issue(
        source="ai",
        rule="AI-GENERAL-001",
        publish_state="confirmed",
    )
    second = _issue(
        source="ai",
        rule="AI-GENERAL-002",
        publish_state="confirmed",
    )
    deterministic = _issue(
        source="rule",
        rule="DOC-GRAMMAR-002",
        publish_state="confirmed",
    )

    issues = review_api._hold_ai_suggestions_by_default(
        [first, second, deterministic]
    )

    assert issues[0].publish_state == "hold"
    assert issues[0].hold_reason == "ai:default_hold"
    assert issues[1].publish_state == "hold"
    assert issues[2].publish_state == "confirmed"
    output = capsys.readouterr().out
    assert "AI建议默认转HOLD: 2 个" in output
    assert "AI-GENERAL-001=1" in output
    assert "AI-GENERAL-002=1" in output
