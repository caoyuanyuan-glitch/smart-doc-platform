"""PDF layout geometry signals for visual-candidate ranking only.

Constraint C3: these scores may rank pages, attach diagnostics, or seed
manual-review hints. They must not emit high-confidence true positives.
"""

from __future__ import annotations

from pathlib import Path
import re


THICK_LINE_PT = 1.8


def _line_gaps(page) -> list[float]:
    gaps = []
    try:
        data = page.get_text("dict") or {}
    except Exception:
        return gaps
    ys = []
    for block in data.get("blocks") or []:
        for line in block.get("lines") or []:
            bbox = line.get("bbox") or (0, 0, 0, 0)
            ys.append(float(bbox[1]))
    ys.sort()
    for index in range(1, len(ys)):
        gap = ys[index] - ys[index - 1]
        if 0.5 < gap < 80:
            gaps.append(gap)
    return gaps


def _drawing_widths(page) -> list[float]:
    widths = []
    try:
        drawings = page.get_drawings() or []
    except Exception:
        return widths
    for drawing in drawings:
        width = drawing.get("width")
        if width is None:
            continue
        try:
            widths.append(abs(float(width)))
        except (TypeError, ValueError):
            continue
    return widths


def _image_offset_ratio(page) -> float:
    rect = page.rect
    page_cx = (rect.x0 + rect.x1) / 2.0
    page_cy = (rect.y0 + rect.y1) / 2.0
    width = max(float(rect.width or 1.0), 1.0)
    height = max(float(rect.height or 1.0), 1.0)
    best = 0.0
    try:
        data = page.get_text("dict") or {}
    except Exception:
        return 0.0
    for block in data.get("blocks") or []:
        if int(block.get("type") or 0) != 1:
            continue
        bbox = block.get("bbox") or (0, 0, 0, 0)
        cx = (float(bbox[0]) + float(bbox[2])) / 2.0
        cy = (float(bbox[1]) + float(bbox[3])) / 2.0
        offset = abs(cx - page_cx) / width + abs(cy - page_cy) / height
        if offset > best:
            best = offset
    return round(best, 4)


def collect_page_layout_signals(page) -> dict:
    gaps = _line_gaps(page)
    widths = _drawing_widths(page)
    median_gap = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    crowding = 0.0
    if median_gap:
        crowding = max(0.0, min(1.0, (14.0 - median_gap) / 10.0))
    thick = sum(1 for width in widths if width >= THICK_LINE_PT)
    thick_ratio = (thick / len(widths)) if widths else 0.0
    return {
        "drawing_line_count": len(widths),
        "thick_line_count": thick,
        "thick_line_ratio": round(thick_ratio, 4),
        "line_gap_median": round(median_gap, 2),
        "crowding_score": round(crowding, 4),
        "image_offset_ratio": _image_offset_ratio(page),
    }


def collect_page_parse_diagnostic(page, page_number: int) -> dict:
    """逐页文本层质量指标。信号仅用于 OCR 路由、排序与人工提示。"""
    try:
        data = page.get_text("dict", flags=0) or {}
    except Exception:
        data = {}
    text_parts = []
    block_types = {
        "body": 0, "table": 0, "header": 0, "footer": 0,
        "caption": 0, "title": 0, "image": 0,
    }
    image_area = 0.0
    text_area = 0.0
    rect = page.rect
    page_area = max(float(rect.width or 0.0) * float(rect.height or 0.0), 1.0)
    for block in data.get("blocks") or []:
        bbox = block.get("bbox") or (0, 0, 0, 0)
        try:
            x0, y0, x1, y1 = [float(v or 0.0) for v in bbox[:4]]
            area = max(0.0, x1 - x0) * max(0.0, y1 - y0)
        except (TypeError, ValueError):
            area = 0.0
        if int(block.get("type") or 0) == 1:
            block_types["image"] += 1
            image_area += area
            continue
        lines = block.get("lines") or []
        text = " ".join(
            "".join(str(span.get("text") or "") for span in line.get("spans") or [])
            for line in lines
        ).strip()
        if not text:
            continue
        text_parts.append(text)
        y0_norm = y0
        if y0_norm < max(50.0, float(rect.height or 0.0) * 0.06):
            block_types["header"] += 1
        elif y0_norm > max(0.0, float(rect.height or 0.0) - 50.0):
            block_types["footer"] += 1
        elif re.search(r"\b(?:table|figure)\b", text, re.IGNORECASE) and len(lines) <= 2:
            block_types["caption"] += 1
        else:
            block_types["body"] += 1
            text_area += area
    joined = "".join(text_parts)
    non_whitespace = re.sub(r"\s+", "", joined)
    garble_chars = len(re.findall(r"[\ue000-\uf8ff\ufffd\x00-\x1f]", non_whitespace))
    image_ratio = round(min(1.0, image_area / page_area), 4)
    coverage = round(min(1.0, text_area / page_area), 4)
    garble_ratio = round(garble_chars / max(len(non_whitespace), 1), 4)
    text_chars = len(non_whitespace)
    if text_chars <= 2 and (image_ratio >= 0.55 or not text_chars):
        grade = "image_only"
    elif text_chars < 40 or (coverage < 0.015 and image_ratio >= 0.45) or garble_ratio >= 0.2:
        grade = "poor"
    else:
        grade = "good"
    notes = []
    if grade != "good":
        notes.append(
            f"text_chars={text_chars}, coverage={coverage}, "
            f"garble={garble_ratio}, image_ratio={image_ratio}"
        )
    return {
        "page_number": int(page_number),
        "text_chars": text_chars,
        "text_coverage": coverage,
        "garble_ratio": garble_ratio,
        "image_block_ratio": image_ratio,
        "block_types": block_types,
        "noise_repeat_ratio": 0.0,
        "grade": grade,
        "route": "text" if grade == "good" else "ocr_page",
        "notes": notes,
    }


def collect_pdf_parse_diagnostics(file_path: str | Path) -> list[dict]:
    """返回逐页 parse_diagnostics；按页聚合文本层、图片与块类型指标。"""
    path = Path(file_path)
    if not path.exists():
        return []
    try:
        import fitz
    except ModuleNotFoundError:
        return []
    pages = []
    edge_lines: list[list[str]] = []
    try:
        with fitz.open(str(path)) as doc:
            for index, page in enumerate(doc, start=1):
                pages.append(collect_page_parse_diagnostic(page, index))
                text = page.get_text("text") or ""
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                edge_lines.append(lines[:3] + lines[-3:])
    except Exception:
        return []
    if len(pages) >= 3:
        counts: dict[str, int] = {}
        for lines in edge_lines:
            for line in set(lines):
                if 2 <= len(line) <= 90:
                    counts[line] = counts.get(line, 0) + 1
        repeated = {line for line, count in counts.items() if count >= 3}
        for page, lines in zip(pages, edge_lines):
            all_text = page.get("notes") or []
            page["noise_repeat_ratio"] = round(
                sum(1 for line in lines if line in repeated) / max(len(lines), 1), 4
            ) if lines else 0.0
    return pages


def collect_pdf_layout_signals(file_path: str | Path) -> dict[int, dict]:
    """Return 1-based page_number -> signal dict. Empty on parse failure."""
    path = Path(file_path)
    if not path.exists():
        return {}
    try:
        import fitz
    except ModuleNotFoundError:
        return {}
    signals = {}
    try:
        with fitz.open(str(path)) as doc:
            for index, page in enumerate(doc, start=1):
                signals[index] = collect_page_layout_signals(page)
    except Exception:
        return {}
    return signals


def layout_candidate_score(candidate: dict) -> tuple:
    signals = candidate.get("layout_signals") or {}
    reasons = {str(item) for item in (candidate.get("reasons") or [])}
    return (
        2 if str((candidate.get("parse_diagnostic") or {}).get("grade") or "") == "image_only" else
        1 if str((candidate.get("parse_diagnostic") or {}).get("grade") or "") == "poor" else 0,
        1 if "dense_table_or_layout" in reasons else 0,
        1 if reasons.intersection({"table_layout", "layout_keyword"}) else 0,
        int(candidate.get("table_blocks") or 0),
        int(signals.get("drawing_line_count") or 0),
        float(signals.get("crowding_score") or 0.0),
        float(signals.get("thick_line_ratio") or 0.0),
        float(signals.get("image_offset_ratio") or 0.0),
        len(candidate.get("reasons") or []),
        -int(candidate.get("page_number") or 0),
    )
