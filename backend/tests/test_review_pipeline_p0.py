"""P0/P1 审核召回链路回归：截断解除、页码通道、视觉 category、降级留痕。"""

import json
from types import SimpleNamespace

from app.api import review as review_api
from app.review_engine.annotation_baseline import (
    HumanAnnotation,
    _issue_blob,
    _matches_annotation_strictly,
    _matches_expected_rule,
    evaluate_against_annotations,
)


def _annotation(**kwargs):
    payload = {
        "file": "doc.pdf",
        "page": "1",
        "annotation_type": "Highlight",
        "author": "reviewer",
        "comment": "comment",
        "selected_text": "selected",
        "context": "context text here",
        "category": "术语拼写",
        "layer": "deterministic",
        "expected_rule": "DET-TERM-SPELL-001",
    }
    payload.update(kwargs)
    return HumanAnnotation(**payload)


def _issue(**kwargs):
    payload = {
        "id": 1,
        "source": "rule",
        "rule": "SPELL-TRANS",
        "category": "拼写错误",
        "severity": "general",
        "original_text": "Ilde",
        "suggestion": "Idle",
        "description": "spelling",
        "audit_basis": "规范",
        "context": "Status: Ilde",
    }
    payload.update(kwargs)
    return payload


def test_t1_page_metadata_keeps_all_pages(monkeypatch):
    document = SimpleNamespace(file_type="pdf", filename="g99.pdf")
    monkeypatch.setattr(review_api, "_get_document_upload_path", lambda document: None)
    content = "\n\f\n".join(f"page {index} body text" for index in range(1, 245))

    metadata = review_api._extract_pdf_page_metadata(document, content)

    assert metadata["page_count"] == 244
    assert len(metadata["pages"]) == 244
    assert metadata["pages"][-1]["page_number"] == 244


def test_t2_suspicious_candidates_are_not_capped_at_30():
    pages = []
    for index in range(1, 189):
        pages.append({
            "page_number": index,
            "text_preview": f"Table {index} layout | col | col",
            "footer_preview": [],
            "block_counts": {"table": 2},
            "table_like_line_count": 3,
            "line_count": 50,
            "char_start": index * 10,
            "char_end": index * 10 + 5,
        })

    result = review_api._collect_pdf_suspicious_pages({
        "enabled": True,
        "pages": pages,
        "page_count": 188,
    })

    assert result["candidate_count"] == 188
    assert len(result["candidates"]) == 188


def test_t3_pdf_limit_keeps_tail_pages_and_records_unscanned_range():
    assert review_api._review_content_limit("pdf") == 500000

    pages = [f"page-{index}-" + ("x" * 40) for index in range(1, 6)]
    content = "\n\f\n".join(pages)
    kept, info = review_api._truncate_content_at_page_boundary(content, 90)

    assert info["truncated"] is True
    assert "\f" not in kept or kept.count("\f") < content.count("\f")
    assert info["unscanned_page_start"] is not None
    assert info["unscanned_page_end"] == 5
    assert info["kept_pages"] < 5
    assert kept in content or content.startswith(kept.split("\n\f\n")[0])
    assert "page-5-" not in kept


def test_t4_offsets_use_production_content_not_extract_pdf(monkeypatch):
    document = SimpleNamespace(file_type="pdf", filename="demo.pdf")
    production = "AAA\n\f\nBBB\n\f\nCCC"
    monkeypatch.setattr(review_api, "_get_document_upload_path", lambda document: review_api.PROJECT_ROOT / "backend")
    monkeypatch.setattr(
        review_api,
        "extract_pdf",
        lambda path: {
            "page_texts": ["AAAA" * 80, "BBBB" * 80, "CCCC" * 80],
            "blocks": [],
        },
    )

    metadata = review_api._extract_pdf_page_metadata(document, production)
    pages = review_api._split_content_pages(production)
    offsets = review_api._page_offsets_from_pages(production)

    assert metadata["page_count"] == 3
    for index, (start, end) in enumerate(offsets):
        assert metadata["pages"][index]["char_start"] == start
        assert metadata["pages"][index]["char_end"] == end
        assert metadata["pages"][index]["char_count"] == len(pages[index])


def test_t5_english_layout_candidate_can_be_promoted():
    candidate = {
        "page_number": 3,
        "reasons": ["table_layout", "dense_table_or_layout"],
        "text_preview": "Revision History Version Date column width table header",
    }
    assert review_api._should_promote_page_candidate_without_visual(candidate) is True


def test_t6_visual_category_prefers_layout_over_figure_and_footer():
    assert review_api._page_visual_issue_category(
        ["dense_table_or_layout", "figure_table_numbering", "table_layout"]
    ) == "表格/版式"
    assert review_api._page_visual_issue_category(
        ["figure_table_numbering", "footer_or_page_number", "table_layout"]
    ) == "表格/版式"


def test_t7_visual_category_keeps_figure_only_as_numbering():
    assert review_api._page_visual_issue_category(["figure_table_numbering"]) == "图表编号"


def test_t8_page_channel_does_not_drop_ref_style_text_hits():
    annotations = []
    issues = []
    samples = [
        ("74", 12, "Make DNB reaction mixture 1 on Page 66:"),
        ("77", 19, "Make DNB reaction mixture 1 on Page 69."),
        ("78", 21, "Table 39 on Page 71."),
        ("80", 25, "Make DNB reaction mixture 1 on Page 73"),
        ("84", 30, "Make DNB reaction mixture 1 on Page 76 as V"),
        ("87", 40, "Make DNB reaction mixture 1 on Page 79 as V"),
    ]
    for index, (ann_page, issue_page, selected) in enumerate(samples, start=1):
        annotations.append(_annotation(
            page=ann_page,
            comment="取消交叉引用，改成 the table below",
            selected_text=selected,
            context=f"shown in {selected}",
            category="交叉引用",
            expected_rule="DET-MATERIAL-001",
        ))
        issues.append(_issue(
            id=index,
            rule="REF-STYLE",
            category="交叉引用",
            original_text=selected,
            suggestion="the table below",
            description="交叉引用写法不规范",
            position=json.dumps({"page_number": issue_page}),
        ))

    result = evaluate_against_annotations(issues, annotations)
    assert result["strict_matched"] == 6


def test_t9_same_page_layout_issue_strict_hits_p69():
    annotation = _annotation(
        page="69",
        comment="检查下样式，太挤了",
        selected_text="s\nT",
        context="Tips The manu actual du Reagents or mucos protective",
        category="表格/版式",
        expected_rule="STRUCT-LAYOUT-001",
    )
    issue = _issue(
        rule="PDF-VISUAL-001",
        category="表格/版式",
        original_text="unrelated visual preview without selected tokens",
        description="PDF 页级渲染复核确认疑点",
        position=json.dumps({"page_number": 69}),
    )

    # 页级视觉 issue 对表格/版式批注按同页+类别计严格命中，
    # 与 test_page_level_visual_layout_issue_matches_same_page 对齐。
    assert _matches_annotation_strictly(annotation, issue, _issue_blob(issue)) is True
    result = evaluate_against_annotations([issue], [annotation])
    assert result["strict_matched"] == 1


def test_t10_page_anchor_is_or_not_and():
    annotation = _annotation(
        page="74",
        comment="取消交叉引用，改成 the table below",
        selected_text="Make DNB reaction mixture 1 on Page 66:",
        context="Making DNBs Perform the following steps Make DNB reaction mixture 1 on Page 66:",
        category="交叉引用",
        expected_rule="DET-MATERIAL-001",
    )
    issue = _issue(
        rule="REF-STYLE",
        category="交叉引用",
        original_text="Make DNB reaction mixture 1 on Page 66:",
        suggestion="the table below",
        position=json.dumps({"page_number": 12}),
    )

    assert _matches_annotation_strictly(annotation, issue, _issue_blob(issue)) is True


def test_t11_spell_trans_family_is_accepted():
    item = _annotation(
        page="31",
        comment="拼写错误，应该是 Idle",
        selected_text="Ilde",
        context="Status: Ilde",
        expected_rule="DET-TERM-SPELL-001",
    )
    for rule in ("SPELL-TRANS", "SPELL-INS", "SPELL-SPLIT"):
        issue = _issue(rule=rule, category="拼写错误", original_text="", description="")
        assert _matches_expected_rule(item, issue, _issue_blob(issue)) is True


def test_t12_injective_matching_still_pairs_one_issue_to_one_annotation():
    annotations = [
        _annotation(
            page="69",
            comment="检查下样式，太挤了",
            selected_text="s\nT",
            context="Tips The manu actual du",
            category="表格/版式",
            expected_rule="STRUCT-LAYOUT-001",
        ),
        _annotation(
            page="69",
            comment="粗线条",
            selected_text="",
            context="SE100 2.0 8.0 0.5 PE150 3.0 14.0 0.5",
            category="表格/版式",
            expected_rule="STRUCT-LAYOUT-001",
        ),
    ]
    issue = _issue(
        rule="PDF-VISUAL-001",
        category="表格/版式",
        original_text="unrelated visual preview",
        position=json.dumps({"page_number": 69}),
    )

    result = evaluate_against_annotations([issue], annotations)
    # 一条页级视觉 issue 最多命中一条同页版式批注，不会把同页两条批注都刷中。
    assert result["strict_matched"] == 1
    assert result["strict_matched_issue_count"] == 1


def test_t13_provider_unavailable_emits_manual_review_issue(monkeypatch):
    document = SimpleNamespace(file_type="pdf", filename="demo.pdf")
    suspicious_pages = {
        "enabled": True,
        "candidate_count": 1,
        "page_count": 10,
        "candidates": [{
            "page_number": 3,
            "reasons": ["table_layout", "dense_table_or_layout"],
            "char_start": 20,
            "char_end": 80,
            "text_preview": "Revision History Version Date column width table header",
            "table_blocks": 4,
        }],
    }
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_enabled", lambda: True)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_limit", lambda: 24)
    monkeypatch.setattr(review_api, "_visual_provider_available", lambda name: False)
    monkeypatch.setattr(review_api, "set_progress", lambda *args, **kwargs: None)

    filtered, diagnostics = review_api._apply_pdf_visual_verification(
        123, document, "dummy", [], suspicious_pages
    )

    assert diagnostics["reason"] == "provider_unavailable"
    assert diagnostics["page_issue_count"] > 0
    assert any(item.get("rule") == "PDF-VISUAL-001" for item in filtered)
    assert any(item.get("category") == "表格/版式" for item in filtered)


def test_t14_page_backfill_coverage_and_no_conflict():
    pages = [f"page-{index}-content" for index in range(1, 11)]
    content = "\n\f\n".join(pages)
    offsets = review_api._page_offsets_from_pages(content)

    issues = []
    for index, (start, end) in enumerate(offsets, start=1):
        if index <= 3:
            issues.append({
                "original_text": f"known-{index}",
                "position": json.dumps({"start": start, "end": end, "page_number": index}),
            })
        else:
            issues.append({
                "original_text": f"need-fill-{index}",
                "position": json.dumps({"start": start, "end": end}),
            })

    filled = review_api._backfill_issue_page_numbers(issues, content)
    assert filled == 7

    with_page = 0
    for index, issue in enumerate(issues, start=1):
        meta = json.loads(issue["position"])
        assert int(meta["page_number"]) == index
        with_page += 1
    assert with_page / len(issues) >= 0.7


def test_t15_geometry_reasons_map_to_layout_category():
    assert review_api._page_visual_issue_category(["crowded_lines"]) == "表格/版式"
    assert review_api._page_visual_issue_category(["thick_rules"]) == "表格/版式"
    assert review_api._page_visual_issue_category(["image_off_center"]) == "表格/版式"


def test_t16_english_celsius_extra_space_rule():
    issues = review_api._run_manual_engineering_audit(
        "Store the cartridge at 4 ℃ overnight. Keep it at 35 ℃.",
        "pdf",
    )
    # 统一带空格是 SI 合法写法，不再单点报「℃ 前多余空格」。
    assert [item for item in issues if item.get("rule") == "DOC-SPACE-006"] == []

    mixed_issues = review_api._run_manual_engineering_audit(
        "Store at 4℃ overnight. Keep it at 35 ℃.",
        "pdf",
    )
    space_issues = [item for item in mixed_issues if item.get("rule") == "DOC-SPACE-006"]
    assert space_issues
    originals = " ".join(str(item.get("original_text") or "") for item in space_issues)
    assert "℃" in originals
    annotation = _annotation(
        page="82",
        comment="全文温度写法不一致",
        selected_text="4℃",
        context="Remove the lid. Store at 4℃ overnight.",
        category="单位/空格",
        expected_rule="DET-SPACE-001",
    )
    issue = space_issues[0]
    issue["position"] = json.dumps({"page_number": 82})
    assert _matches_expected_rule(annotation, issue, _issue_blob(issue)) is True
    assert _matches_annotation_strictly(annotation, issue, _issue_blob(issue)) is True


def test_r3_celsius_skips_chinese_local_context():
    mixed = "保存温度 95 ℃，Store the cartridge at 4 ℃ overnight."
    mixed_issues = review_api._run_manual_engineering_audit(mixed, "pdf")
    mixed_space = [item for item in mixed_issues if item.get("rule") == "DOC-SPACE-006"]
    assert mixed_space == []

    chinese = "试剂应在 95 ℃ 水浴中加热 5 分钟，随后置于 25 ℃。"
    chinese_issues = review_api._run_manual_engineering_audit(chinese, "pdf")
    chinese_space = [item for item in chinese_issues if item.get("rule") == "DOC-SPACE-006"]
    assert chinese_space == []

    english = "Incubate at 95 ℃ for 5 min, then keep at 25 ℃ and 4 ℃."
    english_issues = review_api._run_manual_engineering_audit(english, "pdf")
    english_space = [item for item in english_issues if item.get("rule") == "DOC-SPACE-006"]
    assert english_space == []

    mixed_style = "保存温度 95℃，Store the cartridge at 4 ℃ overnight."
    style_issues = review_api._run_manual_engineering_audit(mixed_style, "pdf")
    assert [item for item in style_issues if item.get("rule") == "DOC-SPACE-006"]


def test_t17_visual_selection_fills_high_layout_score_pages():
    candidates = []
    for page in range(1, 21):
        candidates.append({
            "page_number": page,
            "reasons": ["table_layout"],
            "table_blocks": 1,
            "layout_signals": {
                "crowding_score": 0.95 if page == 17 else 0.05,
                "thick_line_ratio": 0.8 if page == 17 else 0.0,
                "image_offset_ratio": 0.0,
            },
        })
    picked = review_api._select_visual_page_candidates(candidates, 6, 20)
    pages = {int(item["page_number"]) for item in picked}
    assert 17 in pages
    assert len(picked) == 6


def test_t18_layout_visual_limit_defaults_are_relaxed():
    assert review_api._review_pdf_visual_verify_limit() == 24
    assert review_api._review_pdf_visual_verify_layout_limit() == 24
    assert review_api._review_pdf_visual_verify_page_budget() == 60


def test_t19_visual_selection_keeps_same_bucket_table_pages():
    gold = {69, 70, 76, 79, 90, 158, 213}
    candidates = []
    for page in range(1, 245):
        if page in gold:
            reasons = ["dense_table_or_layout", "table_layout"] if page in {69, 70, 158, 213} else ["table_layout"]
            table_blocks = {69: 8, 70: 7, 158: 5, 213: 5, 90: 3, 76: 2, 79: 2}[page]
        else:
            reasons = ["crowded_lines"]
            table_blocks = 0
        candidates.append({
            "page_number": page,
            "reasons": reasons,
            "table_blocks": table_blocks,
            "layout_signals": {
                "crowding_score": 0.9 if page not in gold else 0.0,
                "thick_line_ratio": 0.0,
                "image_offset_ratio": 0.0,
                "drawing_line_count": 80 if page in gold else 4,
            },
        })
    picked = review_api._select_visual_page_candidates(candidates, 48, 244)
    pages = {int(item["page_number"]) for item in picked}
    assert gold <= pages
    assert len(picked) == 48


def test_t20_caption_block_marks_figure_numbering():
    result = review_api._collect_pdf_suspicious_pages({
        "enabled": True,
        "page_count": 1,
        "pages": [{
            "page_number": 159,
            "text_preview": "Device maintenance Sequencer maintenance",
            "footer_preview": [],
            "block_counts": {"caption": 1, "body": 13},
            "table_like_line_count": 0,
            "line_count": 30,
            "char_start": 10,
            "char_end": 20,
            "layout_signals": {},
        }],
    })
    assert result["candidate_count"] == 1
    assert "figure_table_numbering" in result["candidates"][0]["reasons"]


def test_t21_page_backfill_enables_space_anchor():
    # 用缺空格（DOC-SPACE-003）验证页码回填，不再依赖已废弃的「℃ 前多余空格」。
    content = "\f".join(["page one text", "Store at 4℃ overnight and keep 35℃."])
    issues = review_api._run_manual_engineering_audit(content, "pdf")
    space_issues = [item for item in issues if item.get("rule") == "DOC-SPACE-003"]
    assert space_issues
    filled = review_api._backfill_issue_page_numbers(space_issues, content)
    assert filled >= 1
    annotation = _annotation(
        page="2",
        comment="数值与单位之间应加空格",
        selected_text="4℃",
        context="Store at 4℃ overnight.",
        category="单位/空格",
        expected_rule="DET-SPACE-001",
    )
    assert any(
        _matches_annotation_strictly(annotation, item, _issue_blob(item))
        for item in space_issues
    )


def test_t22_uncertain_layout_page_emits_manual_review(monkeypatch):
    document = SimpleNamespace(file_type="pdf", filename="demo.pdf")
    dummy_path = SimpleNamespace()
    dummy_path.exists = lambda: True
    suspicious_pages = {
        "enabled": True,
        "candidate_count": 1,
        "page_count": 220,
        "candidates": [{
            "page_number": 213,
            "reasons": ["table_layout", "dense_table_or_layout", "image_off_center"],
            "char_start": 20,
            "char_end": 80,
            "text_preview": "software screenshot not centered",
            "table_blocks": 1,
        }],
    }
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_enabled", lambda: True)
    monkeypatch.setattr(review_api, "_review_pdf_visual_verify_limit", lambda: 24)
    monkeypatch.setattr(review_api, "_visual_provider_available", lambda name: True)
    monkeypatch.setattr("app.review_engine.visual.visual_provider_chain", lambda: ["deepseek"])
    monkeypatch.setattr(review_api, "_get_document_upload_path", lambda document: dummy_path)
    monkeypatch.setattr(review_api, "_render_pdf_page_png_bytes", lambda *args, **kwargs: b"png")
    monkeypatch.setattr(
        review_api,
        "_verify_review_issue_visually",
        lambda *args, **kwargs: {
            "decision": "uncertain",
            "reason": "cannot exclude off-center image",
            "confidence": 40,
            "visual_status": "skipped",
        },
    )
    monkeypatch.setattr(review_api, "set_progress", lambda *args, **kwargs: None)

    filtered, diagnostics = review_api._apply_pdf_visual_verification(
        123, document, "dummy", [], suspicious_pages
    )

    assert diagnostics["uncertain_count"] == 1
    visual_issues = [item for item in filtered if item.get("rule") == "PDF-VISUAL-001"]
    assert visual_issues
    assert visual_issues[0]["category"] == "表格/版式"
    assert int(visual_issues[0].get("confidence") or 0) < 85


def test_t23_pipeline_keeps_space_issues_on_different_pages():
    from app.review_engine.pipeline import select_review_issues

    issues = []
    for page, start in ((82, 100), (88, 500)):
        issues.append({
            "source": "rule",
            "rule": "DOC-SPACE-006",
            "category": "空格与排版",
            "severity": "general",
            "original_text": "4 ℃",
            "suggestion": "4℃",
            "description": "英文文档使用 ℃ 时，数值与单位之间的空格属于多余空格",
            "confidence": 92,
            "chapter": "Storage",
            "position": json.dumps({"start": start, "end": start + 4, "page_number": page}),
        })
    selected = select_review_issues(issues)
    pages = set()
    for item in selected:
        mapping = item if isinstance(item, dict) else item
        position = mapping.get("position") if isinstance(mapping, dict) else None
        if position is None:
            position = getattr(mapping, "position", "")
        payload = json.loads(position) if isinstance(position, str) else (position or {})
        pages.add(int(payload.get("page_number") or 0))
    assert pages == {82, 88}
    deduped = review_api.dedupe_issues_by_original(issues)
    deduped_pages = set()
    for item in deduped:
        payload = json.loads(item["position"])
        deduped_pages.add(int(payload.get("page_number") or 0))
    assert deduped_pages == {82, 88}


def test_split_content_pages_mixed_separators():
    text = "page1\n\f\npage2\fpage3\n\f\npage4"
    pages = review_api._split_content_pages(text)
    assert pages == ["page1", "page2", "page3", "page4"]
    offsets = review_api._page_offsets_from_pages(text)
    assert len(offsets) == 4
    assert offsets[0] == (0, text.index("page1") + len("page1"))
    assert offsets[-1][1] == len(text)


def test_page_issue_whitelist_survives_select():
    from app.review_engine.pipeline import is_noise, select_review_issues

    categories = ["表格/版式", "目录一致性", "页脚异常", "图表编号", "页面复核"]
    for category in categories:
        for confidence in (72, 88, 92):
            issue = {
                "rule": "PDF-VISUAL-001",
                "category": category,
                "severity": "general",
                "confidence": confidence,
                "source": "rule",
                "original_text": f"page preview {category}",
                "suggestion": "请人工复核该页版式、页脚、图表编号或目录一致性",
                "description": "PDF 页级渲染复核确认疑点，原因: layout",
                "audit_basis": "PDF 页级渲染复核",
                "context": "page preview",
            }
            assert is_noise(issue) is False
            assert select_review_issues([issue])

    blocked = [
        {"rule": "STRUCT-LAYOUT-001", "category": "表格/版式", "confidence": 90},
        {"rule": "DET-TYPO-001", "category": "字体/版式细节", "confidence": 90},
        {"rule": "EXT-R015", "category": "表格/版式", "confidence": 90},
        {"rule": "EXT-R017", "category": "表格/版式", "confidence": 90},
        {"rule": "EXT-R018", "category": "表格/版式", "confidence": 90},
        {"rule": "CYY-CN-LAYOUT-001", "category": "表格/版式", "confidence": 70},
    ]
    for item in blocked:
        issue = {
            "severity": "general",
            "source": "rule",
            "original_text": "layout noise",
            "suggestion": "fix layout",
            "description": "visual layout noise",
            **item,
        }
        assert is_noise(issue) is True
        assert select_review_issues([issue]) == []


def test_page_issue_meta_flags():
    candidate = {
        "page_number": 2,
        "char_start": 10,
        "char_end": 40,
        "text_preview": "Revision History table",
        "reasons": ["table_layout"],
    }
    issue = review_api._build_pdf_page_visual_issue(
        candidate,
        {"decision": "confirm", "reason": "layout issue", "confidence": 88, "source": "ai"},
    )
    assert issue["needs_human_review"] is True
    assert issue["page_number"] == 2
    meta = review_api._decode_issue_position(issue["position"])
    assert meta.get("needs_human_review") is True
    assert int(meta.get("page_number") or 0) == 2

    manual = review_api._build_pdf_page_manual_review_issue(candidate, "visual_model_unavailable")
    assert manual["needs_human_review"] is True
    assert manual["page_number"] == 2
    manual_meta = review_api._decode_issue_position(manual["position"])
    assert manual_meta.get("needs_human_review") is True
    assert int(manual_meta.get("page_number") or 0) == 2


def test_report_issue_dict_projects_page_meta():
    with_meta = {
        "rule": "PDF-VISUAL-001",
        "position": json.dumps({"start": 10, "end": 40, "page_number": 2, "needs_human_review": True}),
    }
    payload = review_api._report_issue_to_dict(with_meta)
    assert payload["page_number"] == 2
    assert payload["needs_human_review"] is True

    no_meta = {"rule": "DOC-SPACE-006", "position": json.dumps({"start": 10, "end": 20})}
    payload = review_api._report_issue_to_dict(no_meta)
    assert payload["page_number"] is None
    assert payload["needs_human_review"] is False

    old = {"rule": "DOC-SPACE-006", "position": "100-120"}
    payload = review_api._report_issue_to_dict(old)
    assert payload["page_number"] is None
    assert payload["needs_human_review"] is False

    top_only = {
        "rule": "PDF-VISUAL-001",
        "needs_human_review": True,
        "position": json.dumps({"start": 10, "end": 40}),
    }
    payload = review_api._report_issue_to_dict(top_only)
    assert payload["needs_human_review"] is True


def test_visual_issue_location_uses_chapter_path_without_page_number():
    content = "Chapter 1 Overview\nAAA\n\f\nChapter 2 Overview\nBBB"
    issue = review_api._build_pdf_page_visual_issue(
        {
            "page_number": 2,
            "char_start": 0,
            "char_end": 3,
            "text_preview": "Chapter 2 Overview BBB",
            "reasons": ["table_layout"],
        },
        {"decision": "confirm", "reason": "layout", "confidence": 88},
    )
    assert review_api._report_resolve_chapter(issue, content) == "document_root"
    location = review_api._format_issue_location(issue, content)
    assert "第2页" not in location
    assert review_api._report_location(issue, content, {}) == "document_root"


def test_report_location_prefers_trusted_outline_path():
    content = "Safety\nSymbols\nLabel\n\fUser manual\nIndicates the operator should follow the manual."
    issue = {
        "rule": "DOC-DUP-001",
        "chapter": "User manual",
        "original_text": "Indicates the operator should follow the manual.",
        "page_number": 2,
    }
    section_index = {
        2: [
            (3, "User manual", 0, "Safety > Symbols > User manual"),
        ]
    }

    location = review_api._report_location(issue, content, section_index)

    assert location == "Safety > Symbols > User manual"
    assert "第2页" not in location


def test_section_picker_returns_empty_when_anchor_missing():
    """D3：原文找不到时不回退该页第一个标题，标章节不确定。"""
    issue = {
        "rule": "TERM-001",
        "original_text": "this sentence is not present",
        "page_number": 2,
    }
    titles = [
        (1, "Network requirements", 0, "Site requirements > Network requirements"),
        (1, "Site requirements", 100, "Site requirements"),
    ]
    assert review_api._pick_section_title(titles, issue, "page one\fnetwork text", 2) == ""


def test_section_picker_uses_last_heading_before_anchor():
    """D3：取命中位置之前最后一个标题，不取页内最后一个标题。"""
    page = "0.1 Safety\nGeneral text\nNetwork requirements\nISO 12345 applies here.\nAppendix"
    content = "cover\f" + page
    issue = {
        "rule": "TERM-001",
        "original_text": "ISO 12345 applies here.",
        "page_number": 2,
    }
    titles = [
        (1, "Safety", 0, "Safety"),
        (2, "Network requirements", 30, "Safety > Network requirements"),
        (1, "Appendix", 80, "Appendix"),
    ]
    assert review_api._pick_section_title(titles, issue, content, 2) == "Safety > Network requirements"


def test_report_location_strips_legacy_page_references():
    assert review_api._report_location_path_text("Site requirements（第47页）") == "Site requirements"
    assert review_api._report_location_path_text("Site requirements (page 40)") == "Site requirements"
    assert review_api._report_location_path_text("第47页") == "document_root"


def test_missing_snippet_moves_issue_to_hold():
    issue = {
        "rule": "TERM-001",
        "severity": "general",
        "original_text": "this text is not on the page",
        "context": "this text is not on the page",
        "position": json.dumps({"start": 0, "end": 27, "page_number": 1}),
        "publish_state": "confirmed",
    }

    prepared = review_api._prepare_report_issues(
        [issue],
        "page one body",
        {},
        {1: "page one body"},
    )

    assert len(prepared) == 1
    assert prepared[0]["visibility"] == "hold"
    assert prepared[0]["hold_reason"] == "snippet:missing"
    assert review_api._hold_reason_label(prepared[0]) == "文本层缺失，需人工看图"


def test_parse_quality_issue_does_not_embed_page_number_in_visible_text():
    issue = review_api._build_pdf_parse_quality_issue({
        "page_number": 17,
        "grade": "poor",
        "notes": ["text_chars=39"],
    })

    assert issue["page_number"] == 17
    assert "第17页" not in issue["chapter"]
    assert "第17页" not in issue["original_text"]
    assert "第17页" not in issue["anchor_text"]


def test_metadata_section_count_uses_unique_outline_anchors():
    doc = SimpleNamespace(filename="demo.pdf", file_type="pdf")
    content = "1. Overview\nAAA\n\f\n2. Details\nBBB"
    section_index = {
        1: [(1, "Overview", 0, "Overview")],
        2: [
            (1, "Overview", 0, "Overview"),
            (2, "Details", 0, "Overview > Details"),
        ],
    }

    metadata = review_api._extract_document_metadata(doc, content, section_index)

    assert metadata["section_count"] == 2


def test_html_report_renders_needs_human_review_badge():
    content = "Revision History table\nAAA\n\f\nChapter 2 Overview\nBBB"
    review = SimpleNamespace(id=7, document_id=1, created_at=None, completed_at=None)
    doc = SimpleNamespace(filename="demo.pdf", file_type="pdf", content=content)
    flagged = review_api._build_pdf_page_visual_issue(
        {
            "page_number": 1,
            "char_start": 0,
            "char_end": 22,
            "text_preview": "Revision History table",
            "reasons": ["table_layout"],
        },
        {"decision": "confirm", "reason": "layout issue", "confidence": 90, "source": "ai"},
    )
    ordinary = {
        "severity": "general",
        "category": "术语一致性",
        "rule": "TERM-001",
        "chapter": "1.1",
        "original_text": "Chapter 2 Overview",
        "context": "Chapter 2 Overview BBB",
        "suggestion": "keep wording",
        "description": "ordinary term issue",
        "audit_basis": "术语规范",
        "confidence": 92,
        "source": "rule",
        "status": "pending",
        "position": json.dumps({"start": content.find("Chapter 2 Overview"), "end": content.find("Chapter 2 Overview") + 18}),
    }
    html = review_api._generate_review_html_content(review, doc, [flagged, ordinary])
    assert "badge-manual" in html
    assert "待裁定（HOLD）" in html
    assert html.count("待裁定（HOLD）") == 1


def test_t11_ai_mode_runs_supplemental_deterministic_audit():
    """AI 模式必须补跑确定性补充审计（goldset6 -20℃ 漏检回归）。

    双保险之一：源码断言——补充审计调用块必须挂在 ai_deep_review 阶段
    之后、且条件为 engine_mode == "ai"。
    """
    source = open(review_api.__file__, encoding="utf-8").read()
    marker = review_api._run_reference_and_term_consistency_audit.__name__
    idx = source.find("ai_supplemental_issues = " + marker)
    assert idx > 0, "review.py 中找不到 AI 模式补充确定性审计调用块"
    # 必须在 ai_deep_review 阶段结束之后
    assert source.find('_end_stage("ai_deep_review"', 0, idx) > 0
    # 条件必须是 engine_mode == "ai"（rule/hybrid 分支已有同调用，不可互相替代）
    guard = source[max(0, idx - 400):idx]
    assert 'engine_mode == "ai"' in guard


def test_t12_reference_term_audit_reports_tight_celsius_on_real_shape():
    """双保险之二：真实解析文本形态——少数派紧贴 -20℃ 必须被报出。"""
    spaced = "\n".join(f"将样品于 {i} ℃ 条件下保存。" for i in range(1, 60))
    tight = "将组织切片的载片置于-20℃预冷的甲醇中。"
    content = spaced + "\n" + tight
    issues = review_api._run_reference_and_term_consistency_audit(None, content)
    assert any(
        issue.get("rule") == "DET-SPACE-GAP" and "20℃" in issue.get("original_text", "")
        for issue in issues
    ), [i.get("rule") for i in issues]


def test_t13_space_unit_rule_survives_sanitize_and_threshold():
    """DET-SPACE-UNIT（℃/°C 混用）必须通过 sanitize + value_score 双关卡。

    goldset6 r10 实测：suggestion 被清空 + 置信降 10 后 score=32<45，
    被 below_threshold 丢弃（drop_log 实录）。修复后应完整保留。
    """
    text = ("存于 2 ℃ 至 8 ℃。\n" * 55
            + "离心 10 min 后置于 2 °C 环境。")
    issues = review_api._sanitize_issue_suggestions(
        review_api.check_units_and_spacing(text)
    )
    unit_issues = [i for i in issues if i.get("rule") == "DET-SPACE-UNIT"]
    assert unit_issues, "DET-SPACE-UNIT 未产出"
    sample = unit_issues[0]
    assert sample.get("suggestion"), "suggestion 被误清空"
    assert int(sample.get("confidence", 0)) >= 80, "confidence 被误降"
    from app.review_engine.pipeline import normalize_issue, value_score
    assert value_score(normalize_issue(sample)) >= 45, "value_score 仍低于流水线阈值"


def test_t14_hold_issue_bypasses_pipeline_noise_and_threshold():
    """HOLD 是一等状态，不能被 noise/阈值二次硬删。"""
    from app.review_engine.pipeline import select_review_issues

    issues = select_review_issues([{
        "id": 1,
        "source": "ai",
        "rule": "AI-VISUAL",
        "category": "版面",
        "severity": "suggestion",
        "original_text": "the this",
        "suggestion": "this",
        "description": "重复冠词",
        "audit_basis": "语法规范",
        "publish_state": "hold",
        "hold_reason": "evidence:visual_control_ambiguity",
        "needs_human_review": True,
    }])

    assert len(issues) == 1
    assert issues[0].get("publish_state") == "hold"


def test_report_location_display_translates_internal_sentinel():
    issue = {"rule": "SPELL-001", "original_text": "alpha", "page_number": 3}

    assert review_api._report_location_display(issue, "alpha", {}) == "全文（未定位到章节）"
    assert review_api._report_location_display(
        {"rule": "DOC-DUP-001", "original_text": "alpha"},
        "alpha",
        None,
    ) == "全文（未定位到章节）"
    # 有章节路径时原样透出，不受兜底文案影响
    assert review_api._report_location_path_text("Safety > Symbols") == "Safety > Symbols"
