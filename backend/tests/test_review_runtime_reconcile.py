#!/usr/bin/env python3
"""审核任务状态回收（_reconcile_review_runtime_state）的行为守护。

背景（2026-12-02）：评测跑批时 4 次有 2 次 0956 的审核被标记为
「审核任务已中断，请重新发起审核」。根因是该函数在 progress.status
既非 running 也非 cancelled 时无条件判 failed，而审核在
「AI 审核完成 → 落库 → set_progress(completed)」之间存在收尾窗口期，
此窗口内另一个请求触发 reconcile 就会把正常任务误杀。

这些用例锁定修复后的行为：
1. 收尾窗口期（progress status 缺失/中间态）且心跳新鲜 → 不得判 failed。
2. progress status 为 completed → 不得判 failed（只做状态同步）。
3. 心跳超时 → 仍应判 failed（僵死回收能力不能丢）。
4. 明确 cancelled → 判 cancelled。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest


class _FakeReview:
    def __init__(self, review_id=1, status="running", heartbeat_delta_seconds=0.0):
        self.id = review_id
        self.status = status
        self.total_issues = 0
        self.created_at = datetime.utcnow() - timedelta(seconds=heartbeat_delta_seconds)
        self.started_at = self.created_at
        self.heartbeat_at = datetime.utcnow() - timedelta(seconds=heartbeat_delta_seconds)


@pytest.fixture
def review_api(monkeypatch):
    from app.api import review as review_module

    monkeypatch.setenv("REVIEW_TASK_HEARTBEAT_TIMEOUT", "900")
    return review_module


def _patch_progress(monkeypatch, module, status):
    monkeypatch.setattr(
        module, "get_progress",
        lambda review_id: {"status": status, "step": "", "progress": 0, "message": ""},
    )


def test_finishing_window_is_not_killed(review_api, monkeypatch):
    """收尾窗口期：progress 状态缺失或为中间态，心跳新鲜 → 不得判 failed。"""
    for status in ("", None, "unknown", "结果处理"):
        _patch_progress(monkeypatch, review_api, status)
        review = _FakeReview(heartbeat_delta_seconds=5.0)
        result = review_api._reconcile_review_runtime_state(None, review)
        assert result.status == "running", f"status={status!r} 不应被判失败"


def test_completed_progress_is_not_failed(review_api, monkeypatch):
    """progress 已是 completed → 直接返回，不得判 failed。"""
    _patch_progress(monkeypatch, review_api, "completed")
    review = _FakeReview(heartbeat_delta_seconds=5.0)
    result = review_api._reconcile_review_runtime_state(None, review)
    assert result.status == "running"


def test_stale_heartbeat_still_recovered(review_api, monkeypatch):
    """心跳超时 → 仍判 failed（僵死回收能力必须保留）。"""
    _patch_progress(monkeypatch, review_api, "running")
    review = _FakeReview(heartbeat_delta_seconds=5000.0)
    marked = {}

    def _mark(db, rev, message):
        marked["message"] = message
        rev.status = "failed"
        return rev

    monkeypatch.setattr(review_api, "_mark_review_as_failed", _mark)
    result = review_api._reconcile_review_runtime_state(None, review)
    assert result.status == "failed"
    assert "心跳超时" in marked.get("message", "")


def test_cancelled_still_cancelled(review_api, monkeypatch):
    """明确 cancelled → 判 cancelled，不判 failed。"""
    _patch_progress(monkeypatch, review_api, "cancelled")
    review = _FakeReview(heartbeat_delta_seconds=5.0)
    marked = {}

    def _mark(db, rev, message="用户已停止审核"):
        marked["message"] = message
        rev.status = "cancelled"
        return rev

    monkeypatch.setattr(review_api, "_mark_review_as_cancelled", _mark)
    result = review_api._reconcile_review_runtime_state(None, review)
    assert result.status == "cancelled"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
