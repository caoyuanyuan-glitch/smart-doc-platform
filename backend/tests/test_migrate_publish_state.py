from types import SimpleNamespace

from scripts.migrate_publish_state import (
    migrate_issues,
    should_suppress_page_review_residue,
)


def _issue(**overrides):
    payload = {
        "rule": "AI-PAGE-REVIEW",
        "publish_state": "confirmed",
        "hold_reason": None,
        "original_text": "page residue",
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


def test_should_suppress_only_when_channel_disabled():
    issue = _issue()
    assert should_suppress_page_review_residue(issue, channel_enabled=True) is False
    assert should_suppress_page_review_residue(issue, channel_enabled=False) is True


def test_should_skip_ruled_fp_and_already_suppressed():
    ruled = _issue(publish_state="hold", hold_reason="ruled_fp:strict")
    done = _issue(publish_state="suppressed", hold_reason="channel_disabled")
    other = _issue(rule="SPELL-001")

    assert should_suppress_page_review_residue(ruled, channel_enabled=False) is False
    assert should_suppress_page_review_residue(done, channel_enabled=False) is False
    assert should_suppress_page_review_residue(other, channel_enabled=False) is False


def test_migrate_issues_dry_run_and_apply_are_idempotent():
    issues = [
        _issue(),
        _issue(hold_reason="ruled_fp:soft_filter", publish_state="hold"),
        _issue(rule="SPELL-001"),
        _issue(publish_state="suppressed", hold_reason="channel_disabled"),
    ]

    dry = migrate_issues(issues, apply=False, channel_enabled=False)
    assert dry == {
        "scanned": 4,
        "to_suppress": 1,
        "suppressed": 0,
        "skipped": 3,
        "dry_run": True,
    }
    assert issues[0].publish_state == "confirmed"

    applied = migrate_issues(issues, apply=True, channel_enabled=False)
    assert applied["to_suppress"] == 1
    assert applied["suppressed"] == 1
    assert applied["dry_run"] is False
    assert issues[0].publish_state == "suppressed"
    assert issues[0].hold_reason == "channel_disabled"
    assert issues[1].publish_state == "hold"

    again = migrate_issues(issues, apply=True, channel_enabled=False)
    assert again["to_suppress"] == 0
    assert again["suppressed"] == 0
    assert again["skipped"] == 4
