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


def test_visual_gate_holds_text_layer_extraction_artifacts():
    """001423：表格列、步骤号、括号、型号被文本层压平后，必须走视觉。"""
    samples = [
        {
            "source": "ai",
            "category": "信息不完整",
            "original_text": "3) Add 35 mL of the washing reagent 1 into well No.",
            "description": "Operation step missing required object/well number",
        },
        {
            "source": "ai",
            "category": "操作步骤",
            "original_text": "10.Get a pipette",
            "description": "Missing space between step number and text",
        },
        {
            "source": "rule",
            "category": "标点符号",
            "original_text": "5% NaClO (Analytical",
            "description": "行内左括号缺少对应的右括号，请补齐",
        },
        {
            "source": "ai",
            "category": "术语一致性",
            "original_text": "Table 1 ... T7+ AppD FCL PE100",
            "description": "Product model name casing/hyphenation consistency",
        },
    ]
    for issue in samples:
        assert review_api._issue_requires_visual_evidence(issue, "pdf") is True


def test_unverified_visual_hold_is_not_persisted():
    """视觉 provider 不可用时，视觉 HOLD 只留诊断，不进问题清单。"""
    issue = {
        "rule": "DOC-BRACKET-001",
        "original_text": "5% NaClO (Analytical",
        "publish_state": "hold",
        "hold_reason": "visual:provider_unavailable",
        "visual_verification": {"status": "provider_unavailable"},
    }
    assert review_api._should_drop_unverified_visual_hold(issue) is True
    confirmed = {
        "rule": "DOC-SPACE-003",
        "original_text": "1L",
        "publish_state": "confirmed",
        "visual_verification": {"status": "not_required"},
    }
    assert review_api._should_drop_unverified_visual_hold(confirmed) is False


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


def test_deterministic_space_punct_rules_skip_visual_hold():
    """DOC-SPACE/PUNCT 等确定性规则是文本层可自证的，不受视觉门控影响。

    回归：无视觉 key 时把这些规则产出的真问题转视觉 HOLD 会被整条丢弃，
    导致 1187/1409 的单位空格、标点类人工批注成批漏检。
    """
    for rule in ("DOC-SPACE-003", "DOC-SPACE-007", "DOC-PUNCT-002",
                 "DOC-BRACKET-001", "DOC-QUOTE-002"):
        issue = {
            "source": "rule", "rule": rule,
            "category": "空格与排版",
            "original_text": "300bp",
            "description": "单位前面缺少空格",
        }
        assert review_api._issue_requires_visual_evidence(issue, "pdf") is False, rule
