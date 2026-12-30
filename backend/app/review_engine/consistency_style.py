"""文档内体例一致性扫描（DET-CONSIST-*）。

1426 实测五类线索见知识库 `一致性体例规则_1426实测.md`：
词序 / 泛指冠词 / 并列逗号 / 单复数 / 范围写法。

本模块只落两类高置信、可形态学判定的检测：
  1. 词序颠倒（A and B / B and A）
  2. 范围写法（A~B / A to B）

冠词、并列逗号、单复数是语境或人工体例偏好：1426 复跑里裸词单复数
85 条候选全是噪声，短语版也多是正常数量变化。这类交给知识库规则给 AI
当线索，脚本不扫。

铁律：多数写法即基准，只报少数那处；两种各一次无多数 → 不定性，不报。
"""

from __future__ import annotations

import re
from collections import defaultdict

from app.review_engine.issue_position_utils import build_context as _context
from app.review_engine.issue_position_utils import encode_position as _encode_position
from app.review_engine.issue_position_utils import page_at as _page_at

_MAX_REPORTS_PER_PATTERN = 6
_ORDER_RE = re.compile(
    r"\b([A-Za-z][A-Za-z]{2,})\s+and\s+([A-Za-z][A-Za-z]{2,})\b"
)
# 两侧单位必须捕获并纳入分组键：否则「20~80%」与「20 to 80 mL」因数字对
# 相同被误判为「同一数值范围的两种写法」（实测误报并抹掉 mL）。长单位在前，
# 避免 `m` 抢先匹配 `mL`/`min`。
_UNIT = r"(?:%|℃|°C|mL|uL|μL|mg|ng|kg|mm|cm|min|sec|bp|kb|Mb|Gb|g|h|L|s|m)"
_RANGE_TILDE_RE = re.compile(
    rf"\b(\d+(?:\.\d+)?)\s*({_UNIT})?\s*~\s*(\d+(?:\.\d+)?)\s*({_UNIT})?",
    re.IGNORECASE,
)
_RANGE_TO_RE = re.compile(
    rf"\b(\d+(?:\.\d+)?)\s*({_UNIT})?\s+to\s+(\d+(?:\.\d+)?)\s*({_UNIT})?",
    re.IGNORECASE,
)


def _norm_unit(unit):
    """按量纲类归一化：无量纲/百分比/温度兼容（沿用原口径），实体单位各自独立。

    这样「20%~80%」与省略百分号的「20 to 80」仍可配对，而「20~80%」与
    「20 to 80 mL」因 % 与 mL 量纲不同不会误配。
    """
    u = str(unit or "").strip().lower()
    return "" if u in ("", "%", "℃", "°c") else u
_ORDER_STOP = frozenset([
    "the", "for", "nor", "yet", "but", "not", "both", "each", "few", "more",
    "most", "other", "some", "such", "only", "own", "same", "than", "then",
    "when", "while", "what", "which", "who", "whom", "whose", "that", "this",
    "these", "those", "there", "here", "with", "from", "into", "onto", "upon",
    "over", "under", "after", "before", "above", "below", "between", "among",
    "also", "just", "even", "very", "much", "many", "less", "least", "well",
    "still", "already",
])


def _issue(rule, text, start, end, original, description, suggestion,
           *, category="术语一致性", severity="general", confidence=84,
           audit_basis="文档内体例多数基准"):
    return {
        "severity": severity,
        "category": category,
        "rule": rule,
        "chapter": "",
        "original_text": original,
        "context": _context(text, start, end, 70),
        "suggestion": suggestion,
        "description": description,
        "audit_basis": audit_basis,
        "confidence": confidence,
        "source": "rule",
        "status": "pending",
        "position": _encode_position(start, end, page=_page_at(text, start), area="正文"),
    }


def _majority_and_minority(counts: dict):
    """返回 (多数键, 少数键)；平局或不足两种写法时返回 (None, None)。"""
    if len(counts) < 2:
        return None, None
    ordered = sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))
    majority_key, majority_count = ordered[0]
    minority_key, minority_count = ordered[1]
    if majority_count <= minority_count:
        return None, None
    return majority_key, minority_key


def _scan_word_order(text: str) -> list[dict]:
    """同一术语两种词序并存时，只报少数写法。"""
    pairs: dict[tuple[str, str], dict[tuple[str, str], list[tuple[int, int, str]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for match in _ORDER_RE.finditer(text):
        left, right = match.group(1), match.group(2)
        a, b = left.lower(), right.lower()
        if a == b or a in _ORDER_STOP or b in _ORDER_STOP:
            continue
        key = tuple(sorted((a, b)))
        pairs[key][(a, b)].append((match.start(), match.end(), match.group(0)))

    issues: list[dict] = []
    for orders in pairs.values():
        counts = {order: len(hits) for order, hits in orders.items()}
        majority_order, minority_order = _majority_and_minority(counts)
        if majority_order is None:
            continue
        majority_hits = orders[majority_order]
        minority_hits = orders[minority_order]
        majority_surface = majority_hits[0][2]
        for start, end, surface in minority_hits[:_MAX_REPORTS_PER_PATTERN]:
            issues.append(_issue(
                "DET-CONSIST-ORDER-001", text, start, end, surface,
                f"本文档同一术语存在两种词序：`{majority_surface}` "
                f"（{counts[majority_order]} 次）与 `{surface}` "
                f"（{counts[minority_order]} 次）。多数写法是体例基准，此处为少数写法。",
                f"建议统一为 `{majority_surface}`。",
                confidence=86,
            ))
    return issues


def _scan_range_notation(text: str) -> list[dict]:
    """同一数值对同时出现 A~B 与 A to B 时，只报少数写法。"""
    grouped: dict[tuple, dict[str, list[tuple[int, int, str]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for match in _RANGE_TILDE_RE.finditer(text):
        key = (match.group(1), _norm_unit(match.group(2)),
               match.group(3), _norm_unit(match.group(4)))
        grouped[key]["tilde"].append((match.start(), match.end(), match.group(0)))
    for match in _RANGE_TO_RE.finditer(text):
        key = (match.group(1), _norm_unit(match.group(2)),
               match.group(3), _norm_unit(match.group(4)))
        grouped[key]["to"].append((match.start(), match.end(), match.group(0)))

    issues: list[dict] = []
    for forms in grouped.values():
        counts = {form: len(hits) for form, hits in forms.items() if hits}
        majority_form, minority_form = _majority_and_minority(counts)
        if majority_form is None:
            continue
        majority_surface = forms[majority_form][0][2]
        for start, end, surface in forms[minority_form][:_MAX_REPORTS_PER_PATTERN]:
            issues.append(_issue(
                "DET-CONSIST-RANGE-001", text, start, end, surface,
                f"本文档同一数值范围存在两种写法：`{majority_surface}` "
                f"（{counts[majority_form]} 次）与 `{surface}` "
                f"（{counts[minority_form]} 次）。多数写法是体例基准，此处为少数写法。",
                f"建议统一为 `{majority_surface}`。",
                category="格式与写法",
                confidence=88,
            ))
    return issues


def check_consistency_style(text: str, *, parsed: bool = True) -> list[dict]:
    """文档内体例多数基准入口：词序颠倒 + 范围写法。"""
    source = str(text or "")
    if not parsed or not source.strip():
        return []
    issues = _scan_word_order(source)
    issues.extend(_scan_range_notation(source))
    return issues
