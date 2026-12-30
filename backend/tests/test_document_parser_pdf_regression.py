import json
import re
from pathlib import Path

from difflib import SequenceMatcher

import pytest

from app.utils import document_parser


WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
REGRESSION_SUITE = WORKSPACE_ROOT / ".monkeycode" / "docs" / "ifu-pdf-regression-cases-20260819.json"
BASELINE_PDF = WORKSPACE_ROOT / "H-020-001371-00 DNBelab C Series High-throughput Single-cell 5'RNA&V(D)J Library Preparation Set V2.0 Instructions for Use_English_RUO_QD_R01.pdf"
CANDIDATE_PDF = WORKSPACE_ROOT / "H-020-001371-00 DNBelab C Series High-throughput Single-cell 5'RNA&V(D)J Library Preparation Set V2 Tina..pdf"


def _load_regression_cases():
    payload = json.loads(REGRESSION_SUITE.read_text(encoding="utf-8"))
    return payload["cases"]


def _operator_spacing_consistent(reference: str, candidate: str) -> bool:
    return document_parser.clean_pdf_text(reference) == document_parser.clean_pdf_text(candidate)


def _rowspan_group_preserved(reference: str, candidate: str) -> bool:
    candidate_lines = [line.strip() for line in candidate.splitlines() if line.strip()]
    repeated_group_lines = 0
    for line in candidate_lines:
        cells = [cell.strip() for cell in line.split("|") if cell.strip()]
        if len(cells) >= 2 and cells[0] == cells[1]:
            repeated_group_lines += 1
    return repeated_group_lines == 0 and len(candidate_lines) <= len([line for line in reference.splitlines() if line.strip()]) + 1


def _figure_anchor_present(reference: str, candidate: str) -> bool:
    reference_has_anchor = "Figure" in reference or "Fig." in reference
    reference_has_image_signal = "[IMAGE]" in reference or "image placeholder" in reference.lower()
    candidate_has_anchor = "Figure" in candidate or "Fig." in candidate
    candidate_has_image_signal = "[IMAGE]" in candidate or "image placeholder" in candidate.lower()
    return reference_has_anchor and reference_has_image_signal and candidate_has_anchor and candidate_has_image_signal


def _short_window_fuzzy_ok(reference: str, candidate: str, threshold: float = 0.96) -> bool:
    ratio = SequenceMatcher(None, reference, candidate).ratio()
    extra_single_char_tokens = [
        token
        for token in re.findall(r"[A-Za-z]+", candidate)
        if len(token) == 1 and token not in re.findall(r"[A-Za-z]+", reference)
    ]
    return ratio >= threshold and not extra_single_char_tokens


def _sentence_alignment_gap_free(reference: str, candidate: str) -> bool:
    ref_sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", reference) if item.strip()]
    cand_sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", candidate) if item.strip()]
    missing = [sentence for sentence in ref_sentences if sentence not in cand_sentences]
    return not missing


def test_clean_pdf_text_normalizes_operator_spacing_and_units():
    raw = "Cytoactivity<5%\n6μL\nCat.No.: ABC-001\n4℃"

    cleaned = document_parser.clean_pdf_text(raw)

    assert "Cytoactivity < 5%" in cleaned
    # 数字与单位连写本身就是要审核的缺陷（DOC-SPACE-003/HR004），
    # 解析阶段不能替作者补空格，否则规则从输入里永远看不到连写。
    assert "6μL" in cleaned
    assert "6 μL" not in cleaned
    assert "Cat. No.: ABC-001" in cleaned
    assert "4℃" in cleaned


def test_clean_pdf_text_removes_toc_dot_lines_and_merges_hyphen_breaks():
    raw = "Chapter 1........12\nhigh-\nthroughput workflow\n\nKeep this paragraph."

    cleaned = document_parser.clean_pdf_text(raw)

    assert "Chapter 1........12" not in cleaned
    assert "highthroughput workflow" in cleaned
    assert "Keep this paragraph." in cleaned


def test_clean_pdf_text_keeps_form_feed_page_breaks():
    raw = "Background 91, 100\n206\fB\n\n保险丝 3, 6\n207\fQ\n\n清洗类型 114\n208"

    cleaned = document_parser.clean_pdf_text(raw)

    assert cleaned.count("\f") == 2
    assert "Background 91, 100" in cleaned.split("\f")[0]
    assert "保险丝 3, 6" in cleaned.split("\f")[1]


def test_clean_pdf_text_joins_cjk_wrapped_lines_without_space():
    # 中文折行拼接不应插入空格，否则审核会误报「中文文字间多余空格」
    raw = "分析软件完成数据处理和分析后，再通\n过ZLIMS Lite 查看分析结果。"

    cleaned = document_parser.clean_pdf_text(raw)

    assert "再通过ZLIMS Lite" in cleaned
    assert "再通 过" not in cleaned
    # 英文折行仍需保留空格分隔
    english = document_parser.clean_pdf_text("the workflow\ncontinues here")
    assert "workflow continues here" in english


def test_should_soft_join_only_same_line_continuation():
    from app.utils.document_parser import TextBlock

    page_width = 595.0
    # 单行正文排到页面右侧，下一块在同一行内缩进续写：应合并
    prev = TextBlock("本系统将根据所设定的配置", 1, "body", (79.6, 574.4, 578.3, 603.0))
    cont = TextBlock("信息治理符合条件的数据。", 1, "body", (93.5, 588.4, 213.0, 617.0))
    assert document_parser._should_soft_join(prev, cont, page_width) is True

    # 目录条目（前块含换行且未排到右侧）不应合并
    toc_prev = TextBlock("通用安全\n2", 1, "body", (161.6, 209.8, 578.3, 241.2))
    toc_next = TextBlock("电气安全\n2", 1, "body", (161.6, 228.5, 578.3, 259.9))
    assert document_parser._should_soft_join(toc_prev, toc_next, page_width) is False

    # 流程图节点（前块靠左，未排到右侧）不应合并
    node_prev = TextBlock("数据类型", 1, "body", (303.7, 385.8, 339.7, 411.5))
    node_next = TextBlock("混合", 1, "body", (312.3, 406.4, 330.3, 432.1))
    assert document_parser._should_soft_join(node_prev, node_next, page_width) is False

    # 上一块以句末标点结尾：视为独立句子，不应合并
    end_prev = TextBlock("这是完整的一句。", 1, "body", (79.6, 500.0, 578.3, 528.0))
    end_next = TextBlock("下一句开始", 1, "body", (93.5, 514.0, 213.0, 542.0))
    assert document_parser._should_soft_join(end_prev, end_next, page_width) is False


def test_clean_pdf_text_keeps_break_for_repeated_boundary_tokens():
    # 表格相邻单元格/相邻条目重复时不应被拼成「宿主判定宿主判定」这类伪重复
    raw = "MPS序列过滤\n宿主判定\n宿主判定\nSMS序列过滤"
    cleaned = document_parser.clean_pdf_text(raw)
    assert "宿主判定宿主判定" not in cleaned

    # 2x2 表格按 token 交错重复（状态/空闲/状态/空闲）同样不应被拼合
    grid = document_parser.clean_pdf_text("状态\n空闲\n状态\n空闲\n清洗")
    assert "状态空闲状态空闲" not in grid

    caption = document_parser.clean_pdf_text("图 6　全部应用界面\n界面信息说明如下：")
    assert "界面界面" not in caption
    assert "界面信息说明如下" in caption


@pytest.mark.skipif(not BASELINE_PDF.exists() or not CANDIDATE_PDF.exists(), reason="IFU PDF samples not present in workspace")
def test_parse_pdf_keeps_ifu_pair_text_equivalent():
    baseline = document_parser.parse_pdf(str(BASELINE_PDF))
    candidate = document_parser.parse_pdf(str(CANDIDATE_PDF))

    assert baseline == candidate
    assert "Cytoactivity < 5%" in baseline
    assert "vortex mixer to mix thoroughly" in baseline


@pytest.mark.parametrize("case", _load_regression_cases(), ids=lambda case: case["id"])
def test_ifu_json_regression_cases_are_executable(case):
    reference = case["synthetic_reference"]
    candidate = case["synthetic_candidate"]
    strategy = case["strategy"]

    if strategy == "operator_spacing_consistency":
        assert _operator_spacing_consistent(reference, reference) is True
        assert _operator_spacing_consistent(reference, candidate) is True
        return

    if strategy == "rowspan_group_preservation":
        assert _rowspan_group_preserved(reference, reference) is True
        assert _rowspan_group_preserved(reference, candidate) is False
        return

    if strategy == "figure_anchor_presence":
        assert _figure_anchor_present(reference, reference) is True
        assert _figure_anchor_present(reference, candidate) is False
        return

    if strategy == "short_window_fuzzy_compare":
        assert _short_window_fuzzy_ok(reference, reference) is True
        assert _short_window_fuzzy_ok(reference, candidate) is False
        return

    if strategy == "sentence_alignment_gap_detection":
        assert _sentence_alignment_gap_free(reference, reference) is True
        assert _sentence_alignment_gap_free(reference, candidate) is False
        return

    raise AssertionError(f"Unhandled regression strategy: {strategy}")


def test_pdf_image_placeholder_stays_out_of_page_text():
    import fitz

    from app.utils import document_parser

    class _FakePage:
        rect = type("Rect", (), {"width": 400.0, "height": 600.0})()

        def get_text(self, *args, **kwargs):
            return {
                "blocks": [
                    {
                        "type": 0,
                        "bbox": (10, 10, 300, 50),
                        "lines": [{"spans": [{"text": "Real page text", "size": 12, "font": "Arial"}]}],
                    },
                    {"type": 1, "bbox": (0, 60, 400, 560)},
                ]
            }

    class _FakeDoc:
        def __iter__(self):
            return iter([_FakePage()])

        def close(self):
            pass

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(fitz, "open", lambda *args, **kwargs: _FakeDoc())
    try:
        extracted = document_parser.extract_pdf("ignored.pdf")
    finally:
        monkeypatch.undo()

    assert extracted["page_texts"] == ["Real page text"]
    assert "[IMAGE]" not in extracted["full_text"]
    assert extracted["page_diagnostics"][0]["image_block_count"] == 1
    assert extracted["page_diagnostics"][0]["image_block_ratio"] > 0
    assert extracted["page_diagnostics"][0]["page_kind"] == "body"
    assert "Real page text" in extracted["page_diagnostics"][0]["raw_text"]


def test_pdf_table_context_is_collected_without_changing_page_text(tmp_path):
    import fitz

    from app.utils import document_parser

    path = tmp_path / "table.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Body text stays in the page.")
    for index in range(3):
        y = 150 + index * 30
        page.draw_line(fitz.Point(100, y), fitz.Point(280, y))
    for index in range(3):
        x = 100 + index * 90
        page.draw_line(fitz.Point(x, 150), fitz.Point(x, 180))
    for row in range(2):
        for col in range(2):
            page.insert_text((110 + col * 90, 170 + row * 30), f"cell-{row}{col}")
    doc.save(path)
    doc.close()

    extracted = document_parser.extract_pdf(str(path))

    assert "Body text stays in the page." in extracted["full_text"]
    assert extracted["table_context"]
    table = extracted["table_context"][0]
    assert table["context_only"] is True
    assert table["page_number"] == 1
    assert "cell-00 | cell-01" in table["text"]
    assert extracted["table_context_note"] == ""


def test_pdf_table_context_scan_is_deterministic_across_pages(tmp_path):
    import fitz

    from app.utils import document_parser  # noqa: I001

    path = tmp_path / "two-tables.pdf"
    doc = fitz.open()
    for page_index in range(2):
        page = doc.new_page()
        page.insert_text((72, 80), f"Page {page_index + 1}")
        for index in range(3):
            y = 140 + index * 30
            page.draw_line(fitz.Point(100, y), fitz.Point(280, y))
        for index in range(3):
            x = 100 + index * 90
            page.draw_line(fitz.Point(x, 140), fitz.Point(x, 200))
        for row in range(2):
            for col in range(2):
                page.insert_text(
                    (110 + col * 90, 165 + row * 30),
                    f"p{page_index + 1}-cell-{row}{col}",
                )
    doc.save(path)
    doc.close()

    extracted = document_parser.extract_pdf(str(path))

    table_pages = {item["page_number"] for item in extracted["table_context"]}
    assert table_pages == {1, 2}
    assert extracted["table_context_note"] == ""


def test_pdf_superscript_footnote_is_separated_by_font_size_and_baseline():
    from app.utils import document_parser

    block = {
        "lines": [
            {
                "spans": [
                    {"text": "DC power", "size": 9.0, "origin": (10, 489.0)},
                    {"text": "b,c", "size": 5.25, "origin": (60, 486.0)},
                    {"text": " 3 V (150 kHz to 80 MHz)", "size": 9.0, "origin": (80, 489.0)},
                ]
            }
        ]
    }

    text = document_parser._extract_pdf_block_text(block, page_body_size=9.0)

    assert text == "DC power[b,c] 3 V (150 kHz to 80 MHz)"


def test_pdf_superscript_detection_does_not_guess_from_word_shape():
    from app.utils import document_parser

    block = {
        "lines": [
            {
                "spans": [
                    {"text": "pH and mm", "size": 9.0, "origin": (10, 100.0)},
                    {"text": "normal", "size": 9.0, "origin": (70, 100.0)},
                ]
            }
        ]
    }

    text = document_parser._extract_pdf_block_text(block, page_body_size=9.0)

    assert text == "pH and mmnormal"


def test_pdf_table_context_unavailable_returns_note(monkeypatch):
    import fitz

    from app.utils import document_parser

    class _FakePage:
        rect = type("Rect", (), {"width": 400.0, "height": 600.0})()

        def get_text(self, *args, **kwargs):
            return {"blocks": []}

    class _FakeDoc:
        page_count = 1

        def __iter__(self):
            return iter([_FakePage()])

        def close(self):
            pass

    monkeypatch.setattr(fitz, "open", lambda *args, **kwargs: _FakeDoc())

    extracted = document_parser.extract_pdf("ignored.pdf")

    assert extracted["table_context"] == []
    assert "find_tables" in extracted["table_context_note"]


def test_merge_ocr_page_text_drops_near_duplicate_lines():
    from app.utils import document_parser

    existing = "Version R01\nDo not open the cover.\nInstallation"
    ocr = (
        "Version RO1\n"
        "Do not open the cover\n"
        "Installatlon\n"
        "Load the DNB mixture into the cartridge"
    )

    merged = document_parser._merge_ocr_page_text(existing, ocr)

    # P1-1 修复：仅精确指纹去重，不再折叠形近字/放宽单字符编辑距离，
    # 避免把仅差 1 位的型号行（R01/RO1、Installation/Installatlon）吞掉。
    assert "Version RO1" in merged
    assert "Installatlon" in merged
    assert merged.count("Do not open the cover") == 1
    assert "Load the DNB mixture into the cartridge" in merged


def test_merge_ocr_page_text_keeps_short_serial_difference():
    from app.utils import document_parser

    merged = document_parser._merge_ocr_page_text("SNABC123", "SNABC124")

    assert "SNABC123" in merged
    assert "SNABC124" in merged


def test_pdf_ocr_routing_only_replaces_image_only_and_richer_poor(monkeypatch):
    from app.utils import document_parser

    class _FakePage:
        pass

    class _FakeDoc:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def __len__(self):
            return 3

        def load_page(self, index):
            return _FakePage()

    class _FakeFitz:
        @staticmethod
        def open(path):
            return _FakeDoc()

    monkeypatch.setitem(__import__("sys").modules, "fitz", _FakeFitz)
    monkeypatch.setattr(document_parser, "_ocr_pdf_page_text", lambda page: "OCR short")

    text = [
        "Original text layer with enough characters",
        "This page contains enough confidence for the original poor text layer.",
        "x",
    ]
    diagnostics = [
        {"page_number": 1, "grade": "good", "route": "text", "notes": []},
        {"page_number": 2, "grade": "poor", "route": "ocr_page", "notes": []},
        {"page_number": 3, "grade": "image_only", "route": "ocr_page", "notes": []},
    ]
    output = document_parser._apply_pdf_page_ocr_routing(
        "ignored.pdf",
        text,
        diagnostics,
        [{"page_number": 2}, {"page_number": 3}],
    )

    assert output[1] == text[1]
    assert diagnostics[1]["ocr_applied"] is False
    assert any("ocr_not_richer" in note for note in diagnostics[1]["notes"])
    assert output[2] == "OCR short"
    assert diagnostics[2]["ocr_applied"] is True


def test_confidence_score_ai_rule_id_and_visual_rejected_do_not_add_bonus():
    from app.api import review as review_api

    enriched = {
        "confidence": 80,
        "source": "ai",
        "rule": "AI-PAGE-REVIEW",
        "original_text": "some issue text",
        "evidence": {"location_quality": "verified"},
        "visual_verification": {"status": "rejected"},
    }
    plain = {
        "confidence": 80,
        "source": "ai",
        "rule": "AI-PAGE-REVIEW",
        "original_text": "some issue text",
        "evidence": {"location_quality": "verified"},
        "visual_verification": {"status": "skipped"},
    }

    assert review_api._confidence_score_for_issue(enriched) < review_api._confidence_score_for_issue(plain)


def test_parse_issue_kind_accepts_orm_like_object_without_containment_error():
    from types import SimpleNamespace
    from app.api import review as review_api

    issue = SimpleNamespace(source="rule", rule="", parse_diagnostic='{"grade":"poor"}')
    assert review_api._issue_kind_for(issue) == "parse"


def test_parse_quality_issue_uses_grade_specific_hold_reason_and_visual_error():
    from app.api import review as review_api

    poor_issue = review_api._build_pdf_parse_quality_issue({"page_number": 2, "grade": "poor", "notes": ["x"]})
    image_issue = review_api._build_pdf_parse_quality_issue({"page_number": 3, "grade": "image_only"})

    assert poor_issue["hold_reason"] == "parse:poor"
    assert poor_issue["visual_verification"]["error_code"] == "parse_poor"
    assert image_issue["hold_reason"] == "parse:image_only"
    assert image_issue["visual_verification"]["error_code"] == "parse_image_only"
    assert review_api._hold_reason_label(image_issue) == "PDF 图片页需 OCR/视觉复核"


def test_judgment_stats_reads_legacy_hold_from_position_meta():
    from app.api import review as review_api

    class _Query:
        def filter(self, *args, **kwargs):
            return self

        def all(self):
            return [
                (7, "pending", "ai", "", "AI-PAGE-REVIEW", "", "legacy hold", "legacy hold",
                 '{"needs_human_review": true, "hold_reason": "visual:uncertain"}', ""),
                (7, "confirmed", "ai", "confirmed", "TERM-001", "", "visible", "visible",
                 "{}", ""),
            ]

    class _DB:
        def query(self, *args, **kwargs):
            return _Query()

    stats = review_api._judgment_stats_map(_DB(), [7])

    assert stats[7]["confirmed"] == 1
    assert stats[7]["pending"] == 0
    assert stats[7]["visible"] == 1
    assert stats[7]["hold"] == 1
