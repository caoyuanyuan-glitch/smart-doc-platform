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
        # suggestion 与原文不同，避免被报告层"空操作"软过滤转成待裁定
        "suggestion": "alpha updated",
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


def test_style_baseline_hold_skips_deterministic_rules():
    deterministic = _issue(
        source="rule",
        rule="DOC-GRAMMAR-002",
        category="语法错误",
        publish_state="confirmed",
    )
    ai_style = _issue(
        source="ai",
        rule="STYLE-001",
        category="风格",
        publish_state="confirmed",
    )

    review_api._hold_style_baseline_issues([deterministic, ai_style])

    # 确定性语法规则属已确认问题，不能被风格基线降级
    assert deterministic.publish_state == "confirmed"
    assert issue_visibility(deterministic) == VISIBLE
    # AI 风格建议仍维持原有降级行为
    assert ai_style.publish_state == "hold"
    assert ai_style.hold_reason == "style:baseline"


def test_restore_holds_deterministic_rule_without_promoting_to_confirmed():
    joined = {
        "source": "spellcheck",
        "rule": "SPELL-JOIN",
        "original_text": "cleanroom",
        "suggestion": "clean room",
        "severity": "general",
        "publish_state": "confirmed",
    }

    restored = review_api._restore_high_value_rule_issues([], [joined], "Wear cleanroom garments.")

    # 恢复为待裁定，既不丢召回也不污染确认表（实测复合词误报率高于召回收益）
    assert restored[0]["publish_state"] == "hold"
    assert restored[0]["hold_reason"] == "pipeline:deterministic_rule_dropped"


def test_quote_relookup_skips_synthesized_original():
    synthesized = {
        "source": "rule",
        "rule": "CYY-CN-PAGE-001",
        "original_text": "页码 1（第22个PDF页面）",
        "original_is_quote": False,
        "publish_state": "confirmed",
    }
    missing = {
        "source": "rule",
        "rule": "DOC-PUNCT-001",
        "original_text": "这句原文并不存在于正文",
        "publish_state": "confirmed",
    }

    review_api._quote_relookup_issues([synthesized, missing], "Some unrelated body text.")

    assert synthesized["publish_state"] == "confirmed"
    assert missing["publish_state"] == "hold"
    assert missing["hold_reason"] == "evidence:quote_not_found"


def test_page_number_issue_marks_synthesized_original():
    issues = review_api._detect_page_number_sequence_issues("\f".join(["Cover", "1", "2", "1"]))

    assert issues, "页码回跳应被检出"
    assert all(issue["original_is_quote"] is False for issue in issues)


def test_issue_context_html_highlights_snippet_with_surrounding_text():
    content = "Repeat the step in in the manual when the reagent is loaded."
    start = content.index("in in")
    issue = {
        "original_text": "in in",
        "position": '{"start": %d, "end": %d}' % (start, start + 5),
    }

    html = review_api._issue_context_html(issue, content)

    assert 'class="ctx-hit"' in html
    assert "Repeat the step" in html
    assert "the manual when" in html


def test_shorten_issue_description_keeps_problem_point():
    long_text = (
        "问题点：编号与标题之间缺少空格。"
        "依据 GB/T 标准及本平台英文技术文档规范，章节编号后应保留一个半角空格，"
        "否则会影响阅读与自动目录生成，需要全文统一；此外英文缩写与全称首次出现时"
        "应同时给出，单位和数值之间必须保留半角空格，避免后续审校反复返工。"
    )

    short, rest = review_api._shorten_issue_description(long_text)

    assert short.startswith("问题点：编号与标题之间缺少空格")
    assert len(short) <= 71
    assert rest


def test_report_footer_carries_module_version():
    footer = review_api._review_report_footer()

    assert review_api.REVIEW_MODULE_VERSION in footer
    assert review_api.REVIEW_FILTER_POLICY_VERSION in footer
    assert "WorkBuddy" not in footer


def test_report_header_strips_upload_storage_prefix():
    name = (
        "7890189c-2789-4d1d-837c-6c7bd74ade3e_"
        "H-020-001426-00 DNBSEQ-T7+ Genetic Sequencer User Manual_English_IVDR_WH R01.pdf"
    )
    assert review_api._clean_document_display_name(name).startswith("H-020-001426-00")
    assert review_api._clean_document_display_name(
        "0123456789abcdef0123456789abcdef_manual.pdf"
    ) == "manual.pdf"
    # 正常文件名不应被改动
    assert review_api._clean_document_display_name("manual_v2.pdf") == "manual_v2.pdf"


def test_tilde_range_rule_in_bilingual_doc_uses_local_context():
    # 中英混排：中文句子的范围写法要报，英文参数表里的百分比区间不报
    content = "本设备适用温度 15~30 ℃，湿度 20~80%。\nStorage humidity: 20~80%.\n"
    issues = review_api._run_manual_engineering_audit(content, "pdf")

    tilde = [i for i in issues if i.get("rule") == "DOC-SPACE-007"]
    originals = [str(i.get("original_text") or "") for i in tilde]
    assert originals, "中文上下文里的范围写法应被检出"
    # 中文句内两处都要报；英文参数表那一行的 20~80% 不报
    assert len(originals) == 2
    assert "15~30" in originals


def test_finalize_attaches_snippet_anchor_and_render_reuses_it():
    content = "Intro paragraph.\fRepeat the step in in the manual when loading."
    start = content.index("in in")
    issue = {
        "rule": "DOC-DUP-007",
        "severity": "general",
        "category": "格式",
        "original_text": "in in",
        "suggestion": "in",
        "description": "重复词",
        "audit_basis": "dup",
        "status": "pending",
        "publish_state": "confirmed",
        "source": "rule",
        "position": '{"start": %d, "end": %d, "page_number": 2}' % (start, start + 5),
    }

    final, _diag = review_api._finalize_review_issues([issue], content, set())

    assert final, "问题应保留"
    anchor = review_api._issue_meta(final[0]).get("snippet_anchor")
    assert isinstance(anchor, dict) and anchor.get("snippet"), "生成期应写入片段锚点"
    # 渲染时不传 page_texts，仍能给出片段，说明走的是预计算锚点
    html = review_api._snippet_field_html(final[0], None)
    assert "in in" in html
    assert "文本层缺失" not in html


def test_report_location_display_returns_chapter_leaf_only():
    section_index = {5: [(1, "Device overview", 0, "Device overview > Right view")]}
    issue = {"original_text": "x", "position": '{"start": 0, "end": 1, "page_number": 5}'}

    assert review_api._report_location_display(issue, "body", section_index) == "Device overview"
    assert (
        review_api._report_location_full_display(issue, "body", section_index)
        == "Device overview > Right view"
    )


def test_report_location_falls_back_to_nearest_previous_section():
    section_index = {3: [(1, "Safety", 0, "Safety")]}
    issue = {"original_text": "x", "position": '{"start": 0, "end": 1, "page_number": 9}'}

    assert review_api._report_location_display(issue, "body", section_index) == "Safety"


def test_chinese_context_halfwidth_punctuation_is_reported():
    content = "点击【登录】进入登录界面:\n\n后续步骤见第 3 章。"
    issues = review_api._run_manual_engineering_audit(content, "pdf")
    hits = [i for i in issues if i.get("rule") == "DOC-PUNCT-003"]

    assert hits, "中文语境下的半角冒号应被检出"
    assert "：" in hits[0]["suggestion"]

    # 网址、时间、比例不应误报（冒号左侧不是中文）
    clean = "打开 http://example.com 并等待 10:30，比例为 1:2。"
    clean_hits = [
        i for i in review_api._run_manual_engineering_audit(clean, "pdf")
        if i.get("rule") == "DOC-PUNCT-003"
    ]
    assert not clean_hits
