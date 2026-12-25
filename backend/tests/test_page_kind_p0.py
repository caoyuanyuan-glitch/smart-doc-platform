"""P0-7 页区域分类与消费链路回归。"""

import json

from app.api import review as review_api
from app.crud.review import normalize_issue_position_anchor
from app.review_engine.page_kind import (
    classify_page,
    classify_page_text,
    normalize_page_kind,
    page_kind_allows_rule,
    summarize_page_kinds,
)
from app.schemas.review import IssueCreate


def test_classifier_recognizes_toc_same_line_and_adjacent_page_numbers():
    same_line = (
        "Contents\n"
        "Overview 1\n"
        "Installation 3\n"
        "Operation 5\n"
        "Maintenance 7"
    )
    adjacent = (
        "Contents\n"
        "Overview\n1\n"
        "Installation\n3\n"
        "Operation\n5\n"
        "Maintenance\n7"
    )

    assert classify_page_text(same_line)[0] == "toc"
    assert classify_page_text(adjacent)[0] == "toc"


def test_classifier_recognizes_index_and_toc_continuation():
    index = "Index\nBuffer 12\nFlow cell 14\nReagent 18\nWaste 22"
    continuation = "Contents\nUser Manual\nEuropean representative information\n87\nIndex\n89\nIV"

    assert classify_page_text(index) == ("toc", "index_entries=4")
    assert classify_page_text(continuation)[0] == "toc"


def test_classifier_rejects_numeric_table_rows_as_toc():
    page = (
        "No. Item Description\n"
        "1 Flow cell A 1\n"
        "2 Flow cell B 2\n"
        "3 Buffer tube C 3\n"
        "4 Cartridge D 4\n"
        "5 Reagent A 5\n"
        "6 Reagent B 6\n"
        "7 Tip box C 7\n"
        "8 Waste box D 8"
    )

    assert classify_page_text(page) == ("body", "")


def test_layout_table_signals_override_body_text():
    kind, reason = classify_page(
        "Symbol Title Description Serial number Manufacturer",
        table_context_count=1,
        table_row_count=12,
        table_area_ratio=0.38,
    )

    assert kind == "table_heavy"
    assert "table_area=0.38" in reason


def test_page_kind_normalization_and_summary():
    metadata = {
        "pages": [
            {"page_kind": "toc"},
            {"page_kind": "table_heavy"},
            {"page_kind": "cover"},
            {"page_kind": "unknown"},
        ]
    }

    assert normalize_page_kind("unknown") == "body"
    assert summarize_page_kinds(metadata) == {
        "cover": 1,
        "toc": 1,
        "body": 1,
        "table_heavy": 1,
    }


def test_table_heavy_allows_term_unit_numeric_and_blocks_generic_rules():
    assert page_kind_allows_rule("TERM-EN-001", "table_heavy") is True
    assert page_kind_allows_rule("UNIT-003", "table_heavy") is True
    assert page_kind_allows_rule("CYY-CN-UNIT-001", "table_heavy") is True
    assert page_kind_allows_rule("DOC-SPACE-003", "table_heavy") is True
    assert page_kind_allows_rule("DOC-BRACKET-001", "table_heavy") is False
    assert page_kind_allows_rule("LEARN-PATCH-001", "table_heavy") is False
    assert page_kind_allows_rule("AI-PAGE-REVIEW", "table_heavy") is False


def test_toc_allows_only_directory_integrity_rules():
    assert page_kind_allows_rule("TOC-001", "toc") is True
    assert page_kind_allows_rule("INDEX-001", "toc") is True
    assert page_kind_allows_rule("TERM-EN-001", "toc") is False
    assert page_kind_allows_rule("LEARN-PATCH-001", "toc") is False


def test_page_kind_policy_routes_region_issues_to_hold():
    metadata = {
        "pages": [
            {"page_number": 1, "page_kind": "toc", "page_kind_reason": "toc_lines=8"},
            {"page_number": 2, "page_kind": "table_heavy", "page_kind_reason": "table_rows=12"},
        ]
    }
    issues = [
        {"rule": "LEARN-PATCH-001", "page_number": 1, "severity": "general"},
        {"rule": "INDEX-001", "page_number": 1, "severity": "general"},
        {"rule": "DOC-BRACKET-001", "page_number": 2, "severity": "general"},
        {"rule": "TERM-EN-001", "page_number": 2, "severity": "general"},
    ]

    counts = review_api._apply_page_kind_policy(issues, metadata)

    assert counts == {"visible": 2, "hold": 2}
    assert issues[0]["publish_state"] == "hold"
    assert issues[0]["hold_reason"] == "region:toc"
    assert issues[1].get("publish_state") in (None, "")
    assert issues[2]["hold_reason"] == "region:table_heavy"
    assert issues[3].get("publish_state") in (None, "")
    positions = [json.loads(issue["position"]) for issue in issues]
    assert positions[0]["page_kind"] == "toc"
    assert positions[2]["page_kind"] == "table_heavy"
    assert positions[2]["page_kind_reason"] == "table_rows=12"


def test_page_kind_policy_does_not_downgrade_fatal_issue():
    metadata = {"pages": [{"page_number": 1, "page_kind": "toc"}]}
    issue = {"rule": "TERM-EN-001", "page_number": 1, "severity": "fatal"}

    review_api._apply_page_kind_policy([issue], metadata)

    assert issue.get("publish_state") in (None, "")


def test_position_normalization_preserves_page_kind_metadata():
    issue = IssueCreate(
        review_id=1,
        severity="general",
        category="翻译",
        rule="TERM-EN-001",
        chapter="Safety",
        original_text="sample text",
        position=json.dumps({
            "start": 0,
            "end": 11,
            "page_kind": "table_heavy",
            "page_kind_reason": "table_rows=12",
            "page_number": 14,
        }),
        page_number=14,
        anchor_text="sample text",
    )

    payload = normalize_issue_position_anchor(issue)

    assert payload["page_kind"] == "table_heavy"
    assert payload["page_kind_reason"] == "table_rows=12"
    assert payload["anchor"]["page"] == 14


def test_table_heavy_snippet_restores_original_line_without_joining():
    page_text = (
        "Symbol\nTitle\nDescription\n"
        "Manufacturer\n"
        "Indicates the medical device manufacture\n"
        "Catalogue number\n"
        "Indicates the catalogue number\n"
    )

    snippet, status = review_api._backfill_snippet_from_page(
        "Indicates the medical device manufacture",
        page_text,
        page_kind="table_heavy",
    )

    assert status == "unreliable_region"
    assert snippet == "Indicates the medical device manufacture"
    assert "\uFF5C" not in snippet
    assert snippet in page_text


def test_toc_snippet_is_marked_unreliable_region():
    page_text = "Contents\nLogging in to the control software\n50\n"

    snippet, status = review_api._backfill_snippet_from_page(
        "Logging in to the control software",
        page_text,
        page_kind="toc",
    )

    assert status == "unreliable_region"
    assert snippet == "Logging in to the control software"


def test_page_review_skips_toc_cover_and_table_heavy_pages(monkeypatch):
    monkeypatch.setenv("REVIEW_PAGE_REVIEW_ENABLED", "1")
    monkeypatch.setenv("REVIEW_PAGE_LEVEL", "1")
    monkeypatch.setenv("REVIEW_PAGE_VISIBLE_MAX_ISSUES_PER_DOC", "24")
    monkeypatch.delenv("REVIEW_PAGE_MAX_ISSUES_PER_DOC", raising=False)
    monkeypatch.delenv("REVIEW_PAGE_REVIEW_MAX", raising=False)

    page = (
        "Turn off the device.The LED turns green.\n"
        "Wait for 30 seconds before opening the door.\n"
    )
    calls = []

    def fake_chat_with_provider(provider, messages, **kwargs):
        calls.append(messages)
        return json.dumps({"issues": []})

    monkeypatch.setattr(review_api.ai_client, "chat_with_provider", fake_chat_with_provider)

    review_api._run_page_level_review(
        1,
        f"{page}\f{page}\f{page}\f{page}",
        [],
        "demo.pdf",
        page_kinds={1: "cover", 2: "toc", 3: "table_heavy", 4: "body"},
    )

    assert len(calls) == 1
    assert "页码：第 4 页" in calls[0][1]["content"]


def test_hold_reason_labels_cover_region_prefixes():
    assert review_api._hold_reason_label({"hold_reason": "region:toc"}) == (
        "来自目录页的非目录问题，已隔离，待人工确认"
    )
    assert review_api._hold_reason_label({"hold_reason": "region:table_heavy"}) == (
        "来自表格密集页的非术语/单位/数值问题，已隔离，待人工确认"
    )


def test_classifier_accepts_numbered_toc_lines_only_with_contents_marker():
    numbered = (
        "Contents\n"
        "1 Introduction 1\n"
        "2.1 Installation 5\n"
        "2.2 Operation 9\n"
        "3 Maintenance 15"
    )

    assert classify_page_text(numbered)[0] == "toc"
    # 同一批编号行若没有 Contents 标记，仍按数字表格行处理，避免误判正文表格页
    assert classify_page_text("\n".join(numbered.splitlines()[1:]))[0] == "body"


def test_page_kind_policy_counts_fatal_as_kept_not_hold():
    metadata = {"pages": [{"page_number": 1, "page_kind": "toc"}]}
    issue = {"rule": "TERM-EN-001", "page_number": 1, "severity": "fatal"}

    counts = review_api._apply_page_kind_policy([issue], metadata)

    assert counts["hold"] == 0
    assert counts.get("kept_fatal") == 1
    assert issue.get("publish_state") in (None, "")
