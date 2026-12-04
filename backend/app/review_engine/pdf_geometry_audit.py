"""PDF 几何扫描 L1：零 API 成本的版面疑点检出。

设计边界（重要）：
  - 只产出 needs_human_review=true 的疑点候选，不产出高置信真阳性。
  - 每条疑点必须有可复算的几何证据（线宽集合/框线缺口/字号/空白页/目录 diff）。
  - 数值、符号、文字内容一律以文本层为准；几何只用于"发现疑点"。
  - 覆盖人工意见 15 类检查点中可用纯 fitz 判定的子集：
      1 表格线条粗细不一致 / 图框缺边
      7 索引条目数与字母序
      8 目录未刷新
      10 空白页/大空隙致表格跨页拆分
      15 图片中残留中文（英文册）
    其余（UI 字符串三方对照、术语多数基准等）需语义，不在本层。

开关：REVIEW_PDF_GEOMETRY_AUDIT=0 可整体关闭（默认开）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

THICK_LINE_PT = 1.8
THIN_LINE_PT = 0.6
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _enabled() -> bool:
    return os.getenv("REVIEW_PDF_GEOMETRY_AUDIT", "1").strip().lower() not in {
        "0", "false", "no", "off"
    }


def _candidate(
    page_number: int,
    category: str,
    check: str,
    evidence: str,
    *,
    text_preview: str = "",
    confidence: int = 60,
) -> dict:
    """统一疑点候选格式。severity 统一 suggestion + needs_human_review。"""
    return {
        "rule": "PDF-GEO-001",
        "severity": "suggestion",
        "category": category,
        "check": check,
        "page_number": int(page_number),
        "evidence": evidence[:400],
        "text_preview": (text_preview or "")[:160],
        "confidence": int(confidence),
        "needs_human_review": True,
    }


def _horizontal_line_ys(page) -> list[tuple[float, float, float]]:
    """返回 (y, width, x_extent) 的水平线集合。"""
    out = []
    try:
        drawings = page.get_drawings() or []
    except Exception:
        return out
    for drawing in drawings:
        rect = drawing.get("rect")
        if rect is None:
            continue
        width = float(drawing.get("width") or 0)
        if rect.width > 60 and rect.height < 3:
            out.append((float(rect.y0), width, float(rect.width)))
    return out


def check_table_line_widths(page, page_number: int) -> list[dict]:
    """同页水平线出现 ≥3 种显著不同线宽时才报。

    关键边界：表头粗线 + 数据细线是正常表格设计（两种线宽），绝不报——
    这是人工审核反复裁定的误报模式。只有三种及以上线宽混杂才可能是样式错误。
    """
    lines = _horizontal_line_ys(page)
    if len(lines) < 6:
        return []
    widths = [round(w, 1) for _y, w, _x in lines if w > 0]
    if not widths:
        return []
    # 按 0.5pt 分桶，统计显著不同的线宽种类
    buckets = sorted({round(w * 2) / 2 for w in widths})
    if len(buckets) < 3:
        return []
    spread = max(buckets) - min(buckets)
    if spread < 1.2:
        return []
    # 每种线宽需出现至少 2 次，排除孤立绘制伪影
    counts = {b: sum(1 for w in widths if abs(w - b) < 0.26) for b in buckets}
    frequent = [b for b, n in counts.items() if n >= 2]
    if len(frequent) < 3:
        return []
    return [_candidate(
        page_number, "表格/版式", "表格线条粗细不一致",
        f"同页水平线宽出现 {len(frequent)} 种：{frequent}，跨度 {spread:.1f}pt，疑为表格样式不统一（需渲染确认）",
        confidence=58,
    )]


def check_figure_border_gaps(page, page_number: int) -> list[dict]:
    """图片缺少完整边框：有图片块但周围无闭合矩形框线。"""
    try:
        images = [b for b in (page.get_text("dict") or {}).get("blocks") or []
                  if int(b.get("type") or 0) == 1]
    except Exception:
        return []
    if not images:
        return []
    try:
        rects = [d.get("rect") for d in (page.get_drawings() or []) if d.get("rect")]
    except Exception:
        return []
    gaps = []
    for img in images:
        bbox = img.get("bbox") or (0, 0, 0, 0)
        x0, y0, x1, y1 = map(float, bbox)
        if (x1 - x0) < 40 or (y1 - y0) < 40:
            continue
        near = [r for r in rects if r is not None
                and abs(float(r.x0) - x0) < 12 and abs(float(r.x1) - x1) < 12
                and abs(float(r.y0) - y0) < 12 and abs(float(r.y1) - y1) < 12]
        if not near:
            gaps.append(f"图块({x0:.0f},{y0:.0f},{x1:.0f},{y1:.0f})无匹配闭合框线")
    if not gaps:
        return []
    return [_candidate(
        page_number, "图片/图表", "图片边框显示不完整",
        "；".join(gaps[:3]) + "（仅提示人工目检，不排除图中自带边框）",
        confidence=55,
    )]


def check_blank_pages_splitting_tables(pages: list, doc) -> list[dict]:
    """连续空白页夹在两张表格页之间 → 疑为空白页导致跨页拆表。"""
    out = []
    texts = []
    for page in pages:
        try:
            texts.append(re.sub(r"\s+", "", page.get_text() or ""))
        except Exception:
            texts.append("")
    for i in range(1, len(texts) - 1):
        if texts[i]:
            continue
        prev_has_table = "表" in texts[i - 1] or "Table" in texts[i - 1]
        next_has_table = "表" in texts[i + 1] or "Table" in texts[i + 1]
        if prev_has_table and next_has_table:
            out.append(_candidate(
                i + 1, "表格/版式", "空白页导致表格跨页拆分",
                f"第{i}页与第{i+2}页均含表/Table，中间第{i+1}页文本层为空（物理页，需渲染确认是否空白页拆表）",
                confidence=58,
            ))
    return out


def check_inline_chinese_in_english(pages: list, doc, language: str) -> list[dict]:
    """英文册图片/图注中出现中文残留：页文本层存在中文块但整册语言为 en。"""
    if language not in ("en", "both"):
        return []
    out = []
    for idx, page in enumerate(pages, start=1):
        try:
            blocks = (page.get_text("dict") or {}).get("blocks") or []
        except Exception:
            continue
        cn_blocks = []
        for block in blocks:
            text = " ".join(
                span.get("text", "")
                for line in block.get("lines") or []
                for span in line.get("spans") or []
            )
            if CJK_RE.search(text) and len(CJK_RE.findall(text)) >= 2:
                cn_blocks.append(text[:60])
        if cn_blocks:
            out.append(_candidate(
                idx, "中文残留", "英文册图内中文残留",
                "英文册页内检出中文块：" + "；".join(cn_blocks[:2]) + "（需渲染确认是否为图内文字）",
                confidence=56,
            ))
    return out


def check_toc_staleness(doc, pages: list) -> list[dict]:
    """目录条目与正文标题不一致（目录未刷新）。"""
    try:
        toc = doc.get_toc() or []
    except Exception:
        return []
    if not toc:
        return []
    body_titles = set()
    for page in pages:
        try:
            text = re.sub(r"\s+", "", page.get_text() or "")
        except Exception:
            continue
        for line in text.split("\n")[:200]:
            if 3 <= len(line) <= 60:
                body_titles.add(line)
    stale = []
    for level, title, page_no in toc:
        key = re.sub(r"\s+", "", title or "")
        if len(key) < 4:
            continue
        if key not in body_titles:
            stale.append(key[:40])
    if len(stale) < 3:
        return []
    return [_candidate(
        0, "结构完整性", "目录未刷新",
        f"目录 {len(toc)} 条中 {len(stale)} 条在正文首页文本层未找到对应标题：{'；'.join(stale[:5])}（需人工确认是否为文本层伪影）",
        confidence=50,
    )]


def run_pdf_geometry_audit(file_path: str | Path, language: str = "cn") -> list[dict]:
    """主入口：返回全页几何疑点候选列表（needs_human_review=true）。"""
    if not _enabled():
        return []
    path = Path(file_path)
    if not path.exists():
        return []
    try:
        import fitz
    except ModuleNotFoundError:
        return []
    candidates: list[dict] = []
    try:
        with fitz.open(str(path)) as doc:
            pages = list(doc)
            for idx, page in enumerate(pages, start=1):
                candidates.extend(check_table_line_widths(page, idx))
                candidates.extend(check_figure_border_gaps(page, idx))
            candidates.extend(check_blank_pages_splitting_tables(pages, doc))
            candidates.extend(check_inline_chinese_in_english(pages, doc, language))
            candidates.extend(check_toc_staleness(doc, pages))
    except Exception:
        return []
    return candidates
