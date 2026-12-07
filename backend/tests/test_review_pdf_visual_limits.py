"""F7：页级 issue 上限由 LAYOUT_LIMIT 与 PAGE_BUDGET 共同支配。"""

from types import SimpleNamespace

import pytest

from app.api import review as review_api


@pytest.mark.parametrize(
    "limit, layout, budget, expected",
    [
        (24, 48, 0, 48),
        (6, 48, 0, 48),
        (6, 12, 0, 12),
        (6, 6, 0, 6),
        (6, 6, 6, 6),
        (24, 48, 8, 8),
    ],
)
def test_visual_page_limit_is_dominated_by_layout_and_budget(
    monkeypatch, limit, layout, budget, expected
):
    document = SimpleNamespace(file_type="pdf", filename="demo.pdf")
    pages = []
    for index in range(1, 61):
        pages.append({
            "page_number": index,
            "reasons": ["table_layout", "dense_table_or_layout"],
            "char_start": index * 10,
            "char_end": index * 10 + 5,
            "text_preview": "Revision History Version Date column width table header",
            "table_blocks": 4,
        })
    suspicious_pages = {
        "enabled": True,
        "candidate_count": 60,
        "page_count": 60,
        "candidates": pages,
    }
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_enabled", lambda: True)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_limit", lambda: limit)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_layout_limit", lambda: layout)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_page_budget", lambda: budget)
    monkeypatch.setattr(review_api, "_visual_provider_available", lambda name: False)
    monkeypatch.setattr(review_api, "_should_promote_page_candidate_without_visual", lambda cand: True)
    monkeypatch.setattr(review_api, "set_progress", lambda *args, **kwargs: None)

    filtered, diagnostics = review_api._apply_pdf_visual_verification(
        123, document, "dummy", [], suspicious_pages
    )
    visual = [item for item in filtered if item.get("rule") == "PDF-VISUAL-001"]
    assert diagnostics["page_candidate_count"] == expected
    assert diagnostics["page_issue_count"] == expected
    assert len(visual) == expected


def test_visual_gate_does_not_hold_text_verifiable_format_issues():
    issue = {
        "category": "格式排版",
        "original_text": "检测需取用198μL",
        "description": "数字与单位之间缺少空格",
        "suggestion": "检测需取用 198 μL",
    }
    assert review_api._issue_requires_visual_evidence(issue, "pdf") is False


def test_visual_gate_holds_true_layout_issues():
    issue = {
        "category": "版式",
        "original_text": "表3 试剂信息",
        "description": "表格跨页后表头缺失，列内容错位",
        "suggestion": "补全跨页表头",
    }
    assert review_api._issue_requires_visual_evidence(issue, "pdf") is True


def test_visual_dependent_issues_are_held_when_no_provider(monkeypatch):
    """无视觉 provider 时，必须看图才能成立的 AI 问题不得留成 confirmed。"""
    document = SimpleNamespace(file_type="pdf", filename="demo.pdf")
    issues = [
        {
            "source": "ai",
            "category": "操作步骤",
            "original_text": "点击 ，暂停当前实验流程",
            "description": "按钮图标在文本层缺失，需确认界面是否真的有该按钮",
            "page_number": 3,
        },
        {
            "source": "ai",
            "category": "术语一致性",
            "original_text": "样本管",
            "description": "同一术语前后不一致",
        },
    ]
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_enabled", lambda: True)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_limit", lambda: 6)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_layout_limit", lambda: 6)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_page_budget", lambda: 0)
    monkeypatch.setattr(review_api, "_visual_provider_available", lambda name: False)
    monkeypatch.setattr(review_api, "set_progress", lambda *args, **kwargs: None)

    filtered, diagnostics = review_api._apply_pdf_visual_verification(
        123, document, "dummy", issues, {}
    )
    assert diagnostics["reason"] == "provider_unavailable"
    assert diagnostics["held_visual_count"] == 1
    assert filtered[0]["publish_state"] == "hold"
    assert filtered[0]["hold_reason"] == "visual:provider_unavailable"
    assert filtered[1].get("publish_state") != "hold"
