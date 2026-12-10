"""UI 判定一致性回归：HOLD 迁移 helper 的单条/批量共用口径。"""
from types import SimpleNamespace

from app.api.review import _migrate_hold_publish_state


def test_hold_issue_migrates_on_confirm_or_false_positive():
    for status in ("confirmed", "false_positive"):
        issue = SimpleNamespace(publish_state="hold")
        assert _migrate_hold_publish_state(issue, status) is True
        assert issue.publish_state == "confirmed"


def test_hold_issue_stays_hold_for_pending_or_ignored():
    for status in ("pending", "ignored", None):
        issue = SimpleNamespace(publish_state="hold")
        assert _migrate_hold_publish_state(issue, status) is False
        assert issue.publish_state == "hold"


def test_non_hold_issue_is_untouched():
    issue = SimpleNamespace(publish_state="confirmed")
    assert _migrate_hold_publish_state(issue, "confirmed") is False
    assert issue.publish_state == "confirmed"
