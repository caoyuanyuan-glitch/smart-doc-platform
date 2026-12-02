"""PDF 几何扫描 L1 的边界测试。

守护：
  1. 开关关闭时不产出；
  2. 所有候选都是 needs_human_review=true、rule=PDF-GEO-001、
     severity=suggestion（不得产出高置信真阳性）；
  3. 表格线宽检测不因"表头粗线 vs 数据细线"两种正常线宽误报；
  4. 英文册中文残留只在语言=en/both 时触发。
"""
import os
from types import SimpleNamespace

import pytest

from app.review_engine import pdf_geometry_audit as geo


def _page(drawings=None, blocks=None, text="", toc=None):
    page = SimpleNamespace(
        rect=SimpleNamespace(x0=0, y0=0, x1=600, y1=800, width=600, height=800),
        get_drawings=lambda: drawings or [],
        get_text=lambda *a, **k: {"blocks": blocks or []} if a and a[0] == "dict" else text,
    )
    return page


def test_disabled_returns_empty(monkeypatch):
    monkeypatch.setenv("REVIEW_PDF_GEOMETRY_AUDIT", "0")
    assert geo.run_pdf_geometry_audit("/nonexistent.pdf") == []


def test_candidate_shape_is_always_manual_review():
    c = geo._candidate(3, "表格/版式", "test", "evidence")
    assert c["rule"] == "PDF-GEO-001"
    assert c["severity"] == "suggestion"
    assert c["needs_human_review"] is True
    assert c["page_number"] == 3


def test_table_line_widths_ignore_normal_header_vs_data(monkeypatch):
    # 两种线宽（表头 1.8pt + 数据 0.5pt）是正常设计，不应报
    drawings = [
        {"rect": SimpleNamespace(x0=10, y0=100 + i * 20, x1=500, y1=101 + i * 20, width=490, height=1), "width": 1.8 if i == 0 else 0.5}
        for i in range(5)
    ]
    page = _page(drawings=drawings)
    assert geo.check_table_line_widths(page, 1) == []


def test_table_line_widths_detect_three_distinct_widths(monkeypatch):
    widths = [2.4, 1.2, 0.4, 2.4, 0.4, 1.2]
    drawings = [
        {"rect": SimpleNamespace(x0=10, y0=100 + i * 20, x1=500, y1=101 + i * 20, width=490, height=1), "width": w}
        for i, w in enumerate(widths)
    ]
    page = _page(drawings=drawings)
    out = geo.check_table_line_widths(page, 1)
    assert len(out) == 1
    assert out[0]["check"] == "表格线条粗细不一致"


def test_inline_chinese_only_for_english(monkeypatch):
    text_block = {
        "type": 0,
        "lines": [{"spans": [{"text": "样本泄露检测"}]}],
    }
    page = _page(blocks=[text_block])
    assert geo.check_inline_chinese_in_english([page], None, "cn") == []
    out = geo.check_inline_chinese_in_english([page], None, "en")
    assert len(out) == 1
    assert out[0]["check"] == "英文册图内中文残留"
    assert out[0]["needs_human_review"] is True
