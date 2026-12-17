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
