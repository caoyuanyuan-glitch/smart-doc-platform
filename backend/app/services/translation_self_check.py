"""Deterministic quality self-check for finished translations.

The checker intentionally uses transparent rules instead of another AI call:
every reported issue can be traced back to a concrete pair of strings, and the
result is reproducible across runs. It covers three groups of problems:

* missing translation (empty output, untranslated source language left in place,
  source paragraphs that never produced a pair);
* suspicious mistranslation (numbers, product codes or placeholders that changed,
  text that is far too short, one target reused for unrelated sources);
* format inconsistency (list markers, brackets, colon style, Chinese punctuation
  inside an English translation).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from app.services.translation_numbering import (
    enumeration_value,
    is_chinese_enumeration_marker,
    localize_chinese_enumeration,
)

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
LATIN_RE = re.compile(r"[A-Za-z]")
PAGE_ONLY_RE = re.compile(r"^[0-9IVXLCDMivxlcdm\s\-./]+$")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
CODE_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:[-_/][A-Za-z0-9]+)+\b|\b[A-Za-z]+\d+[A-Za-z0-9]*\b")
PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}|%[sd]|<[^<>]{1,30}>|\[\[[^\]]+\]\]")
LIST_MARKER_RE = re.compile(
    r"^\s*(?:[（(]?(?:\d{1,3}|[一二三四五六七八九十两]{1,3})[)）.．、：:]|[①-⑳]"
    r"|[IVXLCDM]{1,7}[.)）]|[A-Za-z][.)）]|[-•●▪◆·])\s*"
)
BRACKET_PAIRS = (("（", "）"), ("(", ")"), ("【", "】"), ("[", "]"), ("「", "」"))
CHINESE_PUNCTUATION = "，。；：！？、（）【】《》“”‘’"

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


@dataclass
class SelfCheckIssue:
    kind: str
    severity: str
    message: str
    source_text: str = ""
    target_text: str = ""
    location: str = ""
    pair_index: int = 0

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "message": self.message,
            "source_text": self.source_text,
            "target_text": self.target_text,
            "location": self.location,
            "pair_index": self.pair_index,
        }


@dataclass
class SelfCheckResult:
    status: str
    summary: str
    issues: list[SelfCheckIssue] = field(default_factory=list)
    checked_pairs: int = 0
    severity_counts: dict = field(default_factory=dict)
    kind_counts: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "summary": self.summary,
            "checked_pairs": self.checked_pairs,
            "issue_count": len(self.issues),
            "severity_counts": self.severity_counts,
            "kind_counts": self.kind_counts,
            "issues": [issue.as_dict() for issue in self.issues],
        }


@dataclass
class AutoRepairResult:
    pairs: list[dict]
    result: SelfCheckResult
    rounds: int = 0
    retranslated_pairs: int = 0
    format_fixed_pairs: int = 0
    added_pairs: int = 0
    changed_pairs: int = 0
    before_issue_count: int = 0
    before_status: str = ""

    @property
    def changed(self) -> bool:
        return bool(self.retranslated_pairs or self.format_fixed_pairs or self.added_pairs)

    def meta(self) -> dict:
        return {
            "enabled": True,
            "changed": self.changed,
            "rounds": self.rounds,
            "retranslated_pairs": self.retranslated_pairs,
            "format_fixed_pairs": self.format_fixed_pairs,
            "added_pairs": self.added_pairs,
            "changed_pairs": self.changed_pairs,
            "before_status": self.before_status,
            "after_status": self.result.status,
            "before_issue_count": self.before_issue_count,
            "after_issue_count": len(self.result.issues),
        }


def _normalize_key(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(text or ""))


def _has_latin(text: str) -> bool:
    return bool(LATIN_RE.search(text or ""))


def _is_trivial(text: str) -> bool:
    stripped = str(text or "").strip()
    if not stripped or PAGE_ONLY_RE.fullmatch(stripped):
        return True
    return len(stripped) <= 1 and not _has_cjk(stripped)


def _clip(text: str, limit: int = 160) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    return value if len(value) <= limit else f"{value[:limit - 1]}…"


def _numeric_tokens(text: str) -> set[str]:
    return {token.replace(",", "") for token in NUMBER_RE.findall(str(text or ""))}


NUMBER_WORDS = {
    "0": {"en": ("zero",), "zh": ("零",)},
    "1": {"en": ("one",), "zh": ("一",)},
    "2": {"en": ("two", "both"), "zh": ("二", "两")},
    "3": {"en": ("three",), "zh": ("三",)},
    "4": {"en": ("four",), "zh": ("四",)},
    "5": {"en": ("five",), "zh": ("五",)},
    "6": {"en": ("six",), "zh": ("六",)},
    "7": {"en": ("seven",), "zh": ("七",)},
    "8": {"en": ("eight",), "zh": ("八",)},
    "9": {"en": ("nine",), "zh": ("九",)},
    "10": {"en": ("ten",), "zh": ("十",)},
}


def _number_word_present(number: str, target_text: str, target_lang: str) -> bool:
    words = NUMBER_WORDS.get(number)
    if not words:
        return False
    if _target_looks_english(target_lang):
        return any(
            re.search(rf"\b{re.escape(word)}\b", target_text, re.IGNORECASE)
            for word in words["en"]
        )
    return any(word in target_text for word in words["zh"])


def _code_tokens(text: str) -> set[str]:
    codes = set()
    for token in CODE_RE.findall(str(text or "")):
        if not any(char.isdigit() for char in token):
            continue
        normalized = re.sub(r"[-_/]", "", token).lower()
        if len(normalized) >= 3:
            codes.add(normalized)
    return codes


def _normalized_compact(text: str) -> str:
    return re.sub(r"[\s\-_/]", "", str(text or "")).lower()


def _placeholder_tokens(text: str) -> list[str]:
    return [token.strip() for token in PLACEHOLDER_RE.findall(str(text or ""))]


def _leading_marker(text: str) -> str:
    match = LIST_MARKER_RE.match(str(text or ""))
    return match.group(0).strip() if match else ""


def _strip_leading_marker(text: str) -> str:
    return LIST_MARKER_RE.sub("", str(text or ""), count=1)


def _marker_equivalent(source_marker: str, target_marker: str) -> bool:
    # Chinese prose such as "第2步" carries its order in the text, so an English
    # translation that adds "2." is legitimate. Only flag a dropped source marker.
    if not source_marker:
        return True
    if not target_marker:
        return False
    source_value = enumeration_value(source_marker)
    target_value = enumeration_value(target_marker)
    if source_value and target_value:
        return source_value == target_value
    return source_marker.rstrip(")）.、") == target_marker.rstrip(")）.、")


def _marker_uses_roman(marker: str) -> bool:
    return bool(re.match(r"^\s*[（(]?[IVXLCDM]{1,7}[)）.、)]", str(marker or "")))


def _target_needs_enumeration_localization(source_marker: str, target_marker: str, target_lang: str) -> bool:
    return bool(
        source_marker
        and target_marker
        and is_chinese_enumeration_marker(source_marker)
        and not _target_looks_chinese(target_lang)
        and not _marker_uses_roman(target_marker)
    )


def _bracket_totals(text: str) -> tuple[int, int]:
    opening = sum(str(text or "").count(left) for left, _ in BRACKET_PAIRS)
    closing = sum(str(text or "").count(right) for _, right in BRACKET_PAIRS)
    return opening, closing


def _target_looks_english(target_lang: str) -> bool:
    return str(target_lang or "").lower().startswith("en")


def _source_looks_chinese(source_lang: str) -> bool:
    return str(source_lang or "").lower().startswith("zh")


def _target_looks_chinese(target_lang: str) -> bool:
    return str(target_lang or "").lower().startswith("zh")


def _length_ratio_issue(source_text: str, target_text: str, source_lang: str = "", target_lang: str = "") -> str:
    source_len = len(_normalize_key(source_text))
    target_len = len(_normalize_key(target_text))
    if source_len < 8 or target_len == 0:
        return ""
    ratio = target_len / source_len
    # Chinese is information-dense per character; a faithful English translation
    # routinely reaches 4-5x the character count. Only extreme outliers are useful.
    if _source_looks_chinese(source_lang) and _target_looks_english(target_lang):
        lower, upper = 0.15, 6.0
    elif _target_looks_chinese(target_lang) and not _source_looks_chinese(source_lang):
        lower, upper = 0.1, 2.5
    else:
        lower, upper = 0.25, 4.0
    if ratio < lower:
        return f"译文长度仅为原文的 {ratio:.0%}，疑似漏译"
    if ratio > upper:
        return f"译文长度达到原文的 {ratio:.0%}，疑似错译或重复"
    return ""


def _check_pair(index: int, source_text: str, target_text: str, source_lang: str, target_lang: str) -> list[SelfCheckIssue]:
    issues: list[SelfCheckIssue] = []
    source_text = str(source_text or "")
    target_text = str(target_text or "")
    location = f"第 {index} 段"

    def add(kind: str, severity: str, message: str) -> None:
        issues.append(
            SelfCheckIssue(
                kind=kind,
                severity=severity,
                message=message,
                source_text=_clip(source_text),
                target_text=_clip(target_text),
                location=location,
                pair_index=index,
            )
        )

    if not source_text.strip() or _is_trivial(source_text):
        return issues

    if not target_text.strip():
        add("missing_translation", "high", "原文存在但没有译文")
        return issues

    if source_text.strip() == target_text.strip() and not _is_trivial(source_text):
        untranslated = False
        if _source_looks_chinese(source_lang) and _has_cjk(source_text):
            untranslated = True
        elif _target_looks_english(target_lang) and _has_cjk(source_text):
            untranslated = True
        elif not _target_looks_english(target_lang) and _has_latin(source_text):
            untranslated = True
        if untranslated:
            add("missing_translation", "high", "译文与原文完全相同，疑似未翻译")

    if _source_looks_chinese(source_lang) and _has_cjk(target_text):
        remaining = len(CJK_RE.findall(target_text))
        total = max(1, len(_normalize_key(target_text)))
        if remaining / total >= 0.3 or remaining >= 4:
            add("missing_translation", "high", "译文仍包含大量中文，疑似漏译片段")

    if _target_looks_english(target_lang):
        chinese_punctuation = [char for char in target_text if char in CHINESE_PUNCTUATION]
        if chinese_punctuation:
            add(
                "format_inconsistency",
                "low",
                f"英文译文含中文标点：{''.join(sorted(set(chinese_punctuation)))}",
            )

    source_numbers = _numeric_tokens(source_text)
    target_numbers = _numeric_tokens(target_text)
    if source_numbers:
        missing_numbers = sorted(
            number
            for number in source_numbers - target_numbers
            if not _number_word_present(number, target_text, target_lang)
        )
        if missing_numbers:
            add(
                "possible_mistranslation",
                "medium",
                f"原文数字未在译文中出现：{', '.join(missing_numbers[:6])}",
            )

    source_codes = _code_tokens(source_text)
    if source_codes:
        compact_target = _normalized_compact(target_text)
        missing_codes = sorted(code for code in source_codes if code not in compact_target)
        if missing_codes:
            add(
                "possible_mistranslation",
                "medium",
                f"原文编号/型号未在译文中保留：{', '.join(missing_codes[:6])}",
            )

    source_placeholders = _placeholder_tokens(source_text)
    if source_placeholders:
        target_placeholders = _placeholder_tokens(target_text)
        if sorted(source_placeholders) != sorted(target_placeholders):
            add(
                "possible_mistranslation",
                "medium",
                f"占位符不一致：原文 {source_placeholders} / 译文 {target_placeholders}",
            )

    source_marker = _leading_marker(source_text)
    target_marker = _leading_marker(target_text)
    if _target_needs_enumeration_localization(source_marker, target_marker, target_lang):
        add(
            "format_inconsistency",
            "medium",
            f"列表编号未转换为罗马数字：原文 “{source_marker}” / 译文 “{target_marker}”",
        )
    elif not _marker_equivalent(source_marker, target_marker):
        add(
            "format_inconsistency",
            "medium",
            f"列表编号/项目符号不一致：原文 “{source_marker}” / 译文 “{target_marker or '缺失'}”",
        )

    target_opening, target_closing = _bracket_totals(_strip_leading_marker(target_text))
    if target_opening != target_closing:
        add("format_inconsistency", "low", "译文括号不配对")

    source_ends_colon = source_text.rstrip().endswith(("：", ":"))
    target_ends_colon = target_text.rstrip().endswith(("：", ":"))
    if source_ends_colon and not target_ends_colon:
        add("format_inconsistency", "low", "原文以冒号结尾，译文缺少冒号")

    ratio_issue = _length_ratio_issue(source_text, target_text, source_lang, target_lang)
    if ratio_issue:
        add("possible_mistranslation", "medium", ratio_issue)

    return issues


def run_self_check(
    pairs: list[dict],
    source_entries: list[dict] | None = None,
    source_lang: str = "zh",
    target_lang: str = "en",
    max_issues: int = 200,
) -> SelfCheckResult:
    """Inspect bilingual pairs and optional full source coverage.

    ``pairs`` is the stored bilingual pair list. ``source_entries`` is an
    optional list of ``{"text": ..., "location": ...}`` for every paragraph that
    should have been translated; it lets the checker report source paragraphs
    that never made it into a pair at all.
    """
    all_issues: list[SelfCheckIssue] = []
    checked_pairs = 0
    seen_pairs: dict[str, str] = {}
    conflicting_sources: set[str] = set()
    target_to_sources: dict[str, set[str]] = {}

    for index, item in enumerate(pairs or [], start=1):
        if not isinstance(item, dict):
            continue
        source_text = str(item.get("source") or "")
        target_text = str(item.get("target") or "")
        if not source_text.strip() and not target_text.strip():
            continue
        checked_pairs += 1
        all_issues.extend(_check_pair(index, source_text, target_text, source_lang, target_lang))

        key = _normalize_key(source_text)
        if key:
            previous = seen_pairs.get(key)
            if previous is not None and previous != target_text.strip():
                conflicting_sources.add(key)
            else:
                seen_pairs[key] = target_text.strip()

        normalized_target = _normalize_key(target_text)
        if normalized_target and len(normalized_target) >= 4:
            target_to_sources.setdefault(normalized_target, set()).add(key)

    for key in conflicting_sources:
        matching = next(
            (
                (index, item)
                for index, item in enumerate(pairs or [], start=1)
                if isinstance(item, dict) and _normalize_key(item.get("source")) == key
            ),
            None,
        )
        index, item = matching or (0, {})
        all_issues.append(
            SelfCheckIssue(
                kind="possible_mistranslation",
                severity="medium",
                message="同一原文对应了多个不同译文，疑似错配",
                source_text=_clip(item.get("source", "")),
                target_text=_clip(item.get("target", "")),
                location=f"第 {index} 段",
                pair_index=index,
            )
        )

    for target, sources in target_to_sources.items():
        if len(sources) >= 4 and len(target) >= 8:
            preview = next(
                (
                    item.get("source", "")
                    for item in pairs or []
                    if isinstance(item, dict) and _normalize_key(item.get("target")) == target
                ),
                "",
            )
            all_issues.append(
                SelfCheckIssue(
                    kind="possible_mistranslation",
                    severity="low",
                message=f"有 {len(sources)} 个不同原文使用了同一条译文，疑似批量错配",
                source_text=_clip(preview),
                target_text=_clip(target),
                location="全局",
                pair_index=next(
                    (
                        index
                        for index, item in enumerate(pairs or [], start=1)
                        if isinstance(item, dict) and _normalize_key(item.get("target")) == target
                    ),
                    0,
                ),
            )
        )

    if source_entries:
        covered_targets = {
            _normalize_key(item.get("source")): str(item.get("target") or "")
            for item in pairs or []
            if isinstance(item, dict)
        }
        seen_source_keys = set()
        for entry in source_entries:
            text = str(entry.get("text") or "")
            if not text.strip() or _is_trivial(text):
                continue
            key = _normalize_key(text)
            if key in seen_source_keys:
                continue
            seen_source_keys.add(key)
            target_text = covered_targets.get(key, "")
            if not target_text.strip():
                all_issues.append(
                    SelfCheckIssue(
                        kind="missing_translation",
                        severity="high",
                        message="原文段落没有生成译文",
                        source_text=_clip(text),
                        target_text="",
                        location=str(entry.get("location") or "正文"),
                    )
                )

    deduped: list[SelfCheckIssue] = []
    seen_issue_keys = set()
    for issue in all_issues:
        key = (issue.kind, issue.message, issue.source_text, issue.location)
        if key in seen_issue_keys:
            continue
        seen_issue_keys.add(key)
        deduped.append(issue)

    deduped.sort(key=lambda issue: (SEVERITY_ORDER.get(issue.severity, 9), issue.kind, issue.location))
    severity_counts = {"high": 0, "medium": 0, "low": 0}
    kind_counts: dict[str, int] = {}
    for issue in deduped:
        severity_counts[issue.severity] = severity_counts.get(issue.severity, 0) + 1
        kind_counts[issue.kind] = kind_counts.get(issue.kind, 0) + 1

    if severity_counts.get("high"):
        status = "failed"
    elif severity_counts.get("medium") or severity_counts.get("low"):
        status = "warning"
    else:
        status = "passed"

    summary = _build_summary(status, checked_pairs, severity_counts, kind_counts)
    return SelfCheckResult(
        status=status,
        summary=summary,
        issues=deduped[:max_issues],
        checked_pairs=checked_pairs,
        severity_counts=severity_counts,
        kind_counts=kind_counts,
    )


def _build_summary(status: str, checked_pairs: int, severity_counts: dict, kind_counts: dict) -> str:
    if status == "passed":
        return f"自检通过：已检查 {checked_pairs} 段，未发现漏译、错译或格式问题"
    parts = [f"共检查 {checked_pairs} 段"]
    labels = {
        "missing_translation": "漏译",
        "possible_mistranslation": "疑似错译",
        "format_inconsistency": "格式不一致",
    }
    detail = "、".join(f"{labels.get(kind, kind)} {count} 处" for kind, count in kind_counts.items())
    if detail:
        parts.append(detail)
    severity_bits = []
    if severity_counts.get("high"):
        severity_bits.append(f"高 {severity_counts['high']}")
    if severity_counts.get("medium"):
        severity_bits.append(f"中 {severity_counts['medium']}")
    if severity_bits:
        parts.append("严重度：" + "，".join(severity_bits))
    return "；".join(parts)


CHINESE_TO_ASCII_PUNCTUATION = {
    "，": ", ",
    "。": ". ",
    "；": "; ",
    "：": ": ",
    "！": "! ",
    "？": "? ",
    "、": ", ",
    "（": " (",
    "）": ") ",
    "【": " [",
    "】": "] ",
    "《": ' "',
    "》": '" ',
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
}


def _replace_chinese_punctuation(text: str) -> str:
    converted = str(text or "")
    for chinese, ascii_text in CHINESE_TO_ASCII_PUNCTUATION.items():
        converted = converted.replace(chinese, ascii_text)
    converted = re.sub(r"[ \t]+", " ", converted).strip()
    converted = re.sub(r"\s+([,.;:!?])", r"\1", converted)
    return converted


def _balance_brackets(text: str) -> str:
    balanced = str(text or "")
    for left, right in BRACKET_PAIRS:
        difference = balanced.count(left) - balanced.count(right)
        if difference > 0:
            balanced = f"{balanced}{right * difference}"
        elif difference < 0:
            balanced = f"{left * (-difference)}{balanced}"
    return balanced


def _fix_format_issue(source_text: str, target_text: str, issue: SelfCheckIssue, target_lang: str) -> str:
    fixed = str(target_text or "")
    message = issue.message or ""
    if "列表编号" in message:
        source_marker = _leading_marker(source_text)
        if source_marker and is_chinese_enumeration_marker(source_marker):
            fixed = localize_chinese_enumeration(source_text, fixed, target_lang)
        else:
            target_marker = _leading_marker(fixed)
            if source_marker:
                body = _strip_leading_marker(fixed) if target_marker else fixed
                fixed = f"{source_marker} {body.lstrip()}"
    if "中文标点" in message:
        fixed = _replace_chinese_punctuation(fixed)
    if "括号" in message and "列表编号" not in message:
        fixed = _balance_brackets(fixed)
    if "冒号" in message:
        colon = "：" if _target_looks_chinese(target_lang) else ":"
        stripped = fixed.rstrip()
        if stripped.endswith(("。", "，", "；", "！", "？", ".", ",", ";", "!", "?")):
            fixed = stripped[:-1] + colon
        elif not stripped.endswith(("：", ":")):
            fixed = stripped + colon
    return fixed


def _issue_pair_indices(pairs: list[dict], issue: SelfCheckIssue) -> set[int]:
    index = int(issue.pair_index or 0)
    if index < 1 or index > len(pairs):
        return set()
    base = pairs[index - 1]
    if "同一原文" in (issue.message or ""):
        key = _normalize_key(base.get("source"))
        return {
            pair_index
            for pair_index, item in enumerate(pairs)
            if _normalize_key(item.get("source")) == key
        }
    if "同一条译文" in (issue.message or ""):
        key = _normalize_key(base.get("target"))
        return {
            pair_index
            for pair_index, item in enumerate(pairs)
            if _normalize_key(item.get("target")) == key
        }
    return {index - 1}


def _pair_issue_score(pair: dict, source_lang: str, target_lang: str) -> int:
    result = run_self_check([pair], source_lang=source_lang, target_lang=target_lang)
    weights = {"high": 100, "medium": 10, "low": 1}
    return sum(weights.get(issue.severity, 0) for issue in result.issues)


def repair_translations(
    pairs: list[dict],
    source_entries: list[dict] | None = None,
    source_lang: str = "zh",
    target_lang: str = "en",
    retranslate: Callable[[str, str, list[str]], str] | None = None,
    max_rounds: int = 2,
    max_retranslate: int = 40,
) -> AutoRepairResult:
    """Repair a translation, then run the checker again on the repaired pairs.

    Format-only issues are fixed deterministically. Missing or suspicious
    translations are sent to ``retranslate(source, current, issue_messages)``;
    a retranslation is accepted only when the pair's own score does not get
    worse, so an unavailable or unhelpful AI provider cannot degrade output.
    """
    working = [
        {
            "source": str(item.get("source") or "").strip(),
            "target": str(item.get("target") or "").strip(),
        }
        for item in pairs or []
        if isinstance(item, dict)
    ]
    covered = {_normalize_key(item["source"]) for item in working if item["source"]}
    added_indices: list[int] = []
    for entry in source_entries or []:
        text = str(entry.get("text") or "").strip()
        key = _normalize_key(text)
        if not key or key in covered or _is_trivial(text):
            continue
        if retranslate is None:
            break
        working.append({"source": text, "target": ""})
        added_indices.append(len(working) - 1)
        covered.add(key)

    initial = run_self_check(
        working,
        source_entries=source_entries,
        source_lang=source_lang,
        target_lang=target_lang,
    )
    report = initial
    attempted: set[int] = set()
    fixed_indices: set[int] = set()
    retranslated_indices: set[int] = set()
    rounds = 0

    for _ in range(max(0, max_rounds)):
        pending: dict[int, list[str]] = {}
        changed = False

        for issue in report.issues:
            for index in _issue_pair_indices(working, issue):
                if issue.kind == "format_inconsistency":
                    source_text = working[index]["source"]
                    current = working[index]["target"]
                    fixed = _fix_format_issue(source_text, current, issue, target_lang)
                    if fixed != current:
                        working[index]["target"] = fixed
                        fixed_indices.add(index)
                        changed = True
                    continue
                if issue.kind in {"missing_translation", "possible_mistranslation"}:
                    if index in attempted or len(pending) >= max_retranslate:
                        continue
                    pending.setdefault(index, []).append(issue.message)

        for index, messages in pending.items():
            attempted.add(index)
            if retranslate is None:
                continue
            source_text = working[index]["source"]
            current = working[index]["target"]
            if not source_text:
                continue
            try:
                candidate = str(retranslate(source_text, current, messages) or "").strip()
            except Exception:
                continue
            if not candidate or candidate == current:
                continue
            old_score = _pair_issue_score(working[index], source_lang, target_lang)
            new_score = _pair_issue_score(
                {"source": source_text, "target": candidate},
                source_lang,
                target_lang,
            )
            duplicate_issue = any("同一原文" in message or "同一条译文" in message for message in messages)
            if new_score > old_score or (new_score == old_score and not duplicate_issue):
                continue
            working[index]["target"] = candidate
            retranslated_indices.add(index)
            changed = True

        if not changed:
            break
        rounds += 1
        report = run_self_check(
            working,
            source_entries=source_entries,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        if report.status == "passed":
            break

    return AutoRepairResult(
        pairs=[{"source": item["source"], "target": item["target"]} for item in working],
        result=report,
        rounds=rounds,
        retranslated_pairs=len(retranslated_indices),
        format_fixed_pairs=len(fixed_indices),
        added_pairs=sum(1 for index in added_indices if working[index]["target"].strip()),
        changed_pairs=len(
            fixed_indices
            | retranslated_indices
            | {index for index in added_indices if working[index]["target"].strip()}
        ),
        before_issue_count=len(initial.issues),
        before_status=initial.status,
    )
