"""逐页审核通道（`page_review`）回归。2026-12-09。

全部用例走假 provider（不联网），验证的是**通道本身的硬闸**：
片段必须在页文本里定位得到、太短的不收、与既有 issue 重复的不收、
单页/单文档上限生效、单页失败不拖垮整篇。
"""

import json

from app.api import review as review_api
from app.review_engine.page_review import (
    MAX_ISSUES_PER_PAGE,
    RULE_ID,
    build_page_messages,
    locate_snippet,
    page_review_enabled,
    normalize_page_issues,
    parse_issues_payload,
    review_pages,
)

PAGE = (
    "Turn off the device.The LED turns green.\n"
    "Wait for 30 seconds before opening the door.\n"
    "Do not touch the sample during the run.\n"
)


def _reply(issues):
    return json.dumps({"issues": issues}, ensure_ascii=False)


def _item(original_text, description="表达不清", suggestion="改写", category="表达与句式", confidence=80):
    return {
        "original_text": original_text,
        "description": description,
        "suggestion": suggestion,
        "category": category,
        "confidence": confidence,
    }


def test_page_issue_located_and_positioned():
    out = review_pages([PAGE], lambda messages: _reply([_item("device.The LED turns green.")]))
    assert len(out) == 1
    issue = out[0]
    assert issue["rule"] == RULE_ID
    assert issue["page_number"] == 1
    assert issue["original_text"] == "device.The LED turns green."
    assert "start" in issue["position"] and "end" in issue["position"]


def test_unlocatable_snippet_is_dropped():
    out = review_pages([PAGE], lambda messages: _reply([_item("这句是模型自己编的原文")]))
    assert out == []


def test_too_short_snippet_is_dropped():
    out = review_pages([PAGE], lambda messages: _reply([_item("the")]))
    assert out == []


def test_empty_page_is_skipped_without_calling_model():
    calls = []

    def chat(messages):
        calls.append(messages)
        return _reply([])

    out = review_pages(["", "   \n", PAGE], chat)
    assert out == []
    assert len(calls) == 1


def test_duplicate_of_existing_issue_is_dropped():
    existing = [{"original_text": "device.The LED turns green."}]
    out = normalize_page_issues([_item("device.The LED turns green.")], PAGE, 1, existing=existing)
    assert out == []


def test_per_page_cap_is_enforced():
    items = [
        _item("device.The LED turns green."),
        _item("Turn off the device"),
        _item("The LED turns green"),
        _item("turns green"),
        _item("Wait for 30 seconds"),
        _item("30 seconds before"),
        _item("before opening the door"),
        _item("Do not touch the sample"),
        _item("during the run"),
    ]
    out = normalize_page_issues(items, PAGE, 1)
    assert len(out) == MAX_ISSUES_PER_PAGE


def test_single_page_failure_does_not_break_the_document():
    errors = []

    def chat(messages):
        user = messages[1]["content"]
        page_no = int(user.split("页码：第 ")[1].split(" ")[0])
        if page_no == 2:
            raise RuntimeError("timeout")
        snippet = "Turn off the device" if page_no == 1 else "during the run"
        return _reply([_item(snippet)])

    out = review_pages([PAGE, PAGE, PAGE], chat, on_error=lambda n, e: errors.append(n))
    assert errors == [2]
    assert {item["page_number"] for item in out} == {1, 3}


def test_code_fence_and_noise_are_tolerated():
    raw = '好的，下面是结果：\n```json\n{"issues": []}\n```\n以上。'
    assert parse_issues_payload(raw) == []


def test_broken_json_yields_no_issues():
    assert parse_issues_payload("这不是 JSON") == []
    assert parse_issues_payload('{"issues": [{"original_text": "x"') == []


def test_low_confidence_issue_is_dropped():
    """置信度低于闸门（60）的不进清单：这是实测过 recall 88% 的配置。"""
    out = normalize_page_issues([_item("Do not touch the sample", confidence=40)], PAGE, 1)
    assert out == []


def test_unknown_category_falls_back_to_default():
    out = normalize_page_issues([_item("Do not touch the sample", category="胡说类")], PAGE, 1)
    assert out and out[0]["category"] == "表达与句式"


def test_newline_whitespace_difference_still_locates():
    """PDF 抽取的换行与模型复述的空格不一致时仍要能定位（空白无关，但不做模糊相似）。"""
    span = locate_snippet(PAGE, "green.  Wait   for 30 seconds")
    assert span is not None
    assert PAGE[span[0]:span[1]].startswith("green.")


def test_parallel_workers_keep_page_order_and_dedupe_across_pages():
    """并发必须保持页码顺序，且同一片段多页重复只留第一条（否则并发会让条数漂）。"""

    def chat(messages):
        page_no = int(messages[1]["content"].split("页码：第 ")[1].split(" ")[0])
        return _reply([_item("Do not touch the sample")])

    out = review_pages([PAGE, PAGE, PAGE], chat, workers=3)
    assert len(out) == 1 and out[0]["page_number"] == 1


def test_prompt_carries_document_and_page_context():
    messages = build_page_messages("manual.pdf", 7, PAGE, prev_tail="上一页结尾", next_head="下一页开头")
    assert messages[0]["role"] == "system"
    user = messages[1]["content"]
    assert "manual.pdf" in user and "第 7 页" in user
    assert "仅供参考" in user


def test_doc_cap_zero_means_unlimited():
    def chat(messages):
        page_no = int(messages[1]["content"].split("页码：第 ")[1].split(" ")[0])
        snippet = "Turn off the device" if page_no == 1 else "during the run"
        return _reply([_item(snippet)])

    out = review_pages([PAGE, PAGE], chat, max_per_doc=0)
    assert {item["page_number"] for item in out} == {1, 2}


def test_failed_page_is_retried_once():
    calls = []

    def chat(messages):
        calls.append(1)
        raise RuntimeError("timeout")

    errors = []
    review_pages([PAGE], chat, on_error=lambda n, e: errors.append(n))
    assert len(calls) == 2
    assert errors == [1]


def test_stats_are_reported():
    stats = {}
    review_pages([PAGE], lambda messages: _reply([]), stats=stats)
    assert stats["pages_total"] == 1
    assert stats["pages_ok"] == 1
    assert stats["pages_failed"] == 0
    assert stats["issues_total"] == 0


def test_page_review_channel_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("REVIEW_PAGE_REVIEW_ENABLED", raising=False)
    assert page_review_enabled() is False

    stats = {}
    result = review_api._run_page_level_review(
        1, f"{PAGE}\f{PAGE}", [], "demo.pdf", stats_out=stats,
    )

    assert result == []
    assert stats["enabled"] is False


def test_page_review_doc_cap_defaults_to_24(monkeypatch):
    monkeypatch.delenv("REVIEW_PAGE_REVIEW_MAX", raising=False)
    monkeypatch.delenv("REVIEW_PAGE_MAX_ISSUES_PER_DOC", raising=False)
    from app.review_engine import page_review
    assert page_review.MAX_ISSUES_PER_DOC == 24


def test_disabled_page_review_filter_marks_residual_suppressed(monkeypatch):
    monkeypatch.delenv("REVIEW_PAGE_REVIEW_ENABLED", raising=False)
    issues = [
        {"rule": "AI-PAGE-REVIEW", "original_text": "page issue"},
        {"rule": "SPELL-001", "original_text": "confirmed issue"},
    ]

    marked = review_api._filter_disabled_page_review_issues(issues)

    # 降噪必须可逆：不删除，只写状态位
    assert [item["original_text"] for item in marked] == ["page issue", "confirmed issue"]
    assert marked[0]["publish_state"] == "suppressed"
    assert marked[0]["hold_reason"] == "channel_disabled"
    assert marked[1].get("publish_state") in (None, "")


def test_disabled_page_review_filter_keeps_issues_when_enabled(monkeypatch):
    monkeypatch.setenv("REVIEW_PAGE_REVIEW_ENABLED", "1")
    issues = [
        {"rule": "AI-PAGE-REVIEW", "original_text": "page issue"},
        {"rule": "SPELL-001", "original_text": "confirmed issue"},
    ]

    assert review_api._filter_disabled_page_review_issues(issues) == issues


def test_report_and_export_filter_disabled_page_review_residue(monkeypatch):
    monkeypatch.delenv("REVIEW_PAGE_REVIEW_ENABLED", raising=False)
    issues = [
        {
            "rule": "AI-PAGE-REVIEW",
            "original_text": "page issue",
            "description": "page review noise",
            "suggestion": "ignore it",
            "context": "page issue",
            "severity": "general",
            "category": "表达与句式",
            "status": "pending",
            "source": "ai",
        },
        {
            "rule": "SPELL-001",
            "original_text": "spelling issue",
            "description": "spelling noise",
            "suggestion": "fix it",
            "context": "spelling issue",
            "severity": "general",
            "category": "拼写",
            "status": "pending",
            "source": "rule",
        },
    ]

    prepared = review_api._prepare_report_issues(issues, "page issue spelling issue")
    exported = review_api._select_export_issues(issues)

    prepared_originals = [review_api._issue_value(item, "original_text", "") for item in prepared]
    exported_originals = [review_api._issue_value(item, "original_text", "") for item in exported]
    assert prepared_originals == ["spelling issue"]
    assert exported_originals == ["spelling issue"]


def _patch_page_review_chat(monkeypatch, payloads):
    """让 _run_page_level_review 的 chat 按页返回伪造 JSON。"""
    from app.api import review as review_api_module

    def fake_chat_with_provider(provider, messages, **kwargs):
        user = messages[1]["content"]
        page_no = int(user.split("页码：第 ")[1].split(" ")[0])
        items = payloads.get(page_no, [])
        return _reply(items)

    monkeypatch.setattr(review_api_module.ai_client, "chat_with_provider", fake_chat_with_provider)


def test_page_review_quota_marks_hold_and_keeps_pool(monkeypatch):
    monkeypatch.setenv("REVIEW_PAGE_REVIEW_ENABLED", "1")
    monkeypatch.setenv("REVIEW_PAGE_VISIBLE_MAX_ISSUES_PER_DOC", "3")
    monkeypatch.delenv("REVIEW_PAGE_MAX_ISSUES_PER_DOC", raising=False)
    monkeypatch.delenv("REVIEW_PAGE_REVIEW_MAX", raising=False)

    # 第 1 页 4 条（仅最高 2 条可见），第 2 页 2 条；总配额 3 条
    page1 = [
        _item("Turn off the device", confidence=90),
        _item("device.The LED turns green.", confidence=80),
        _item("Wait for 30 seconds", confidence=70),
        _item("Do not touch the sample", confidence=60),
    ]
    page2 = [
        _item("The LED turns green", confidence=95),
        _item("before opening the door", confidence=85),
    ]
    _patch_page_review_chat(monkeypatch, {1: page1, 2: page2})
    stats = {}
    result = review_api._run_page_level_review(
        1, f"{PAGE}\f{PAGE}", [], "demo.pdf", stats_out=stats,
    )

    # 评测池不能截断：结果仍是全部去重后的 issue
    assert len(result) == 6
    assert stats["issues_total"] == 6
    visible = [i for i in result if i.get("publish_state") != "hold"]
    held = [i for i in result if i.get("publish_state") == "hold"]
    assert len(visible) == 3
    assert len(held) == 3
    assert all(i.get("hold_reason") == "page_quota" for i in held)
    assert stats["held_by_quota"] == 3
    assert stats["suppressed_by_quota"] == 0
    # 每页最多 2 条
    per_page_visible = {}
    for item in visible:
        per_page_visible[item["page_number"]] = per_page_visible.get(item["page_number"], 0) + 1
    assert max(per_page_visible.values()) <= 2
    # 按 confidence 降序选入配额内的 3 条
    assert sorted((i["confidence"] for i in visible), reverse=True) == [95, 90, 85]
