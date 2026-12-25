"""PDF page-region classification shared by parsing, review, and reports."""

from __future__ import annotations

import re
from collections import Counter

PAGE_KINDS = frozenset({"cover", "toc", "body", "table_heavy"})
_BLANK_RE = re.compile(r"\s+")
_DOT_LEADER_RE = re.compile(r"\.{2,}\s*\d+\s*$")
_TITLE_PAGE_RE = re.compile(r"^(.{2,90}?)\s+(\d{1,4})$")
_PAGE_NUMBER_RE = re.compile(r"^(?:\d{1,4}|[ivxlcdm]{1,8})$", re.IGNORECASE)
_NUMBERED_HEADING_RE = re.compile(r"^\d+(?:\.\d+)*\s+\S")
_CONTENTS_LINE_RE = re.compile(
    r"^(?:contents|table of contents|目录|目\s*录|index|索引|缩略语(?:表)?|abbreviations|glossary)$",
    re.IGNORECASE,
)
_INDEX_LINE_RE = re.compile(r"^(?:index|索引)$", re.IGNORECASE)
_CONTENTS_FOOTER_RE = re.compile(
    r"^(?:contents|table of contents|目录|目\s*录)$",
    re.IGNORECASE,
)
_FRONT_MATTER_RE = re.compile(
    r"^(?:revision history|版本记录|foreword|preface|声明|disclaimer|copyright|版权)",
    re.IGNORECASE,
)


def _clean_line(line: str) -> str:
    return _BLANK_RE.sub(" ", str(line or "")).strip()


def _toc_line_title(line: str) -> str:
    value = _clean_line(line)
    value = _DOT_LEADER_RE.sub("", value).strip()
    match = _TITLE_PAGE_RE.match(value)
    if match:
        return match.group(1).strip()
    return value


def _is_toc_line(line: str, allow_numbered_title: bool = False) -> bool:
    value = _clean_line(line)
    if not value or _PAGE_NUMBER_RE.match(value) or _CONTENTS_LINE_RE.match(value):
        return False
    if _DOT_LEADER_RE.search(value):
        title = _toc_line_title(value)
        return 2 <= len(title) <= 90
    match = _TITLE_PAGE_RE.match(value)
    if not match:
        return False
    title, page_no = match.group(1).strip(), int(match.group(2))
    if page_no <= 0 or page_no > 9999:
        return False
    if len(title) > 90 or re.search(r"[。.!?；;:]$", title):
        return False
    if not re.search(r"[A-Za-z\u4e00-\u9fff]", title):
        return False
    # Numeric table rows such as "1 Flow cell A 1" can resemble a title plus
    # page number. 目录页带 Contents/目录 标记时，编号标题（"2.1 Installation 5"）
    # 是正常写法，只在无标记页继续拒绝含数字标题。
    if re.search(r"\d", title):
        if not allow_numbered_title:
            return False
        return bool(re.search(r"[A-Za-z\u4e00-\u9fff]{2,}", title))
    return True


def _page_toc_score(lines: list[str]) -> tuple[int, int, str]:
    contents_marker_lines = [
        line for line in lines
        if _CONTENTS_LINE_RE.match(line) and not _INDEX_LINE_RE.match(line)
    ]
    marker_line = contents_marker_lines[0] if contents_marker_lines else next(
        (_clean_line(line) for line in lines[:3] if _CONTENTS_LINE_RE.match(_clean_line(line))),
        "",
    )
    repeated_marker = sum(1 for line in lines if _CONTENTS_LINE_RE.match(_clean_line(line)))
    marker = sum(1 for line in lines[:3] if _CONTENTS_LINE_RE.match(_clean_line(line)))
    marker += repeated_marker
    # 有 Contents/目录/Index 标记时放宽编号标题，否则 "1 Flow cell A 1" 这类表格行会被误判。
    allow_numbered = bool(marker_line)
    entries = [line for line in lines if _is_toc_line(line, allow_numbered)]
    toc_lines = len(entries)
    # PDF text extraction often emits a title and its printed page number as
    # separate lines. Count those adjacent pairs as toc entries as well.
    paired_lines = set()
    for index in range(len(lines) - 1):
        title = _clean_line(lines[index])
        page_no = _clean_line(lines[index + 1])
        if not _PAGE_NUMBER_RE.match(page_no) or _CONTENTS_LINE_RE.match(title):
            continue
        if len(title) > 90 or _PAGE_NUMBER_RE.match(title):
            continue
        if re.search(r"[。.!?；;:]$", title):
            continue
        if re.search(r"[A-Za-z\u4e00-\u9fff]", title):
            paired_lines.update((index, index + 1))
    paired_entries = sum(1 for index in range(len(lines) - 1) if index in paired_lines and index + 1 in paired_lines and _PAGE_NUMBER_RE.match(_clean_line(lines[index + 1])))
    toc_lines += paired_entries
    # 目录页的特征是多个“标题 + 页码”条目，且大部分行都带页码；
    # 只有命中一条交叉引用或表格标题的正文页不会被误判。
    enough_ratio = bool(entries or paired_entries) and (
        toc_lines >= 8 and toc_lines >= len(lines) * 0.35
    )
    if marker or enough_ratio:
        return toc_lines, marker, marker_line
    return 0, 0, ""


def classify_page_text(page_text: str) -> tuple[str, str]:
    """Return (page_kind, reason) from one extracted page's text.

    This text-only classifier is conservative: layout table counts are added
    by :func:`classify_page` so plain-text callers and PDF extraction agree.
    """
    lines = [_clean_line(line) for line in str(page_text or "").splitlines() if _clean_line(line)]
    if not lines:
        return "cover", "empty"
    toc_lines, _marker, marker_line = _page_toc_score(lines)
    is_index = bool(_INDEX_LINE_RE.match(marker_line))
    if is_index and toc_lines >= 4:
        return "toc", f"index_entries={toc_lines}"
    if marker_line and not is_index and toc_lines >= 2:
        return "toc", f"toc_lines={toc_lines}"
    if not marker_line and toc_lines >= 8 and toc_lines >= len(lines) * 0.35:
        return "toc", f"toc_lines={toc_lines}"
    if (
        marker_line
        and not is_index
        and len(lines) <= 10
        and any(_CONTENTS_FOOTER_RE.match(line) for line in lines[:3] + lines[-3:])
        and any(_PAGE_NUMBER_RE.match(line) for line in lines[-2:])
    ):
        return "toc", f"toc_continuation_entries={toc_lines}"

    joined = "\n".join(lines)
    letters = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", joined))
    digits = len(re.findall(r"\d", joined))
    if digits and digits >= max(20, int(letters * 0.85)):
        return "table_heavy", f"numeric_ratio={digits}/{letters}"
    if (
        letters < 80
        and len(lines) <= 12
        and (
            _FRONT_MATTER_RE.match(lines[0])
            or re.search(
                r"\b(?:user manual|version|date|revision history|initial release|manufacturer|catalog number)\b",
                joined,
                re.IGNORECASE,
            )
        )
    ):
        return "cover", "front_matter"
    return "body", ""


def classify_page(
    page_text: str,
    *,
    block_counts: dict[str, int] | None = None,
    table_like_line_count: int = 0,
    line_count: int = 0,
    table_context_count: int = 0,
    table_row_count: int = 0,
    table_area_ratio: float = 0.0,
) -> tuple[str, str]:
    """Classify one PDF page using text plus extracted layout signals."""
    kind, reason = classify_page_text(page_text)
    if kind == "toc":
        return kind, reason

    counts = dict(block_counts or {})
    table_blocks = int(counts.get("table", 0) or 0) + int(counts.get("table_row", 0) or 0)
    lines = max(int(line_count or 0), len([line for line in str(page_text or "").splitlines() if line.strip()]))
    table_like = int(table_like_line_count or 0)
    table_context = int(table_context_count or 0)
    table_rows = int(table_row_count or 0)
    table_area = float(table_area_ratio or 0.0)
    if table_blocks >= 4 or (table_blocks >= 2 and lines and table_blocks >= lines / 8):
        return "table_heavy", f"table_blocks={table_blocks}, lines={lines}"
    if table_like >= max(4, int(lines * 0.25)) and table_like >= 2:
        return "table_heavy", f"table_like_lines={table_like}, lines={lines}"
    if table_context >= 2 and table_blocks >= 1:
        return "table_heavy", f"table_context={table_context}, table_blocks={table_blocks}"
    # find_tables() often detects real tables whose text blocks were classified
    # as body. Require a substantial table area or a dense multi-table layout
    # so ordinary body pages with one small table stay in the body region.
    if table_context and (table_area >= 0.3 or table_rows >= 12) and table_area >= 0.12:
        return "table_heavy", f"table_area={table_area:.2f}, table_rows={table_rows}"
    if table_context >= 2 and table_area >= 0.2:
        return "table_heavy", f"table_area={table_area:.2f}, table_context={table_context}"
    if kind == "cover":
        return kind, reason
    return kind, reason


def normalize_page_kind(value: str) -> str:
    kind = str(value or "").strip().lower()
    return kind if kind in PAGE_KINDS else "body"


def summarize_page_kinds(page_metadata: dict | None) -> dict[str, int]:
    counts = Counter()
    for page in (page_metadata or {}).get("pages") or []:
        counts[normalize_page_kind(page.get("page_kind"))] += 1
    return {kind: int(counts.get(kind, 0)) for kind in ("cover", "toc", "body", "table_heavy")}


# Only these rule families can meaningfully apply to a table-heavy page.
_TABLE_HEAVY_RULE_PREFIXES = (
    "TERM",
    "DET-TERM",
    "UNIT",
    "NUM-",
    "VALUE-",
    "DOC-UNIT-",
    "DOC-SPACE-",
    "DOC-FMT-",
    "DET-SPACE-",
    "CYY-CN-UNIT-",
    "CYY-CN-FMT-",
    "CYY-CN-RANGE-",
)
_TABLE_HEAVY_EXACT_RULES = {
    "R010",
    "R011",
    "R013",
    "R015",
    "HR004",
    "HR006",
    "HR011",
}
_TOC_ONLY_RULES = {"TOC-001", "INDEX-001"}


def page_kind_allows_rule(rule: str, page_kind: str) -> bool:
    """Return whether a rule family is applicable inside a classified region."""
    kind = normalize_page_kind(page_kind)
    normalized = str(rule or "").strip().upper()
    if kind in {"body", "cover"}:
        return True
    if kind == "toc":
        return normalized in _TOC_ONLY_RULES
    if kind == "table_heavy":
        return (
            normalized in _TABLE_HEAVY_EXACT_RULES
            or any(normalized.startswith(prefix) for prefix in _TABLE_HEAVY_RULE_PREFIXES)
        )
    return True


def page_kind_is_unreliable_region(value: str) -> bool:
    return normalize_page_kind(value) in {"toc", "table_heavy"}


def page_kind_hold_reason(value: str) -> str:
    return f"region:{normalize_page_kind(value)}"
