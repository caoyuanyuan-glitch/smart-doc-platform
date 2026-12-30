"""Rulebook v1 false-positive matchers for the default review pipeline.

These patterns encode confirmed human rulings from
`.monkeycode/docs/误报过滤规则库_v1_20260821.md`. They drop only
structurally identifiable noise; they do not blanket-drop rule IDs.
"""

from __future__ import annotations

import re
from typing import Any


def _value(issue: Any, key: str, default: str = "") -> str:
    if isinstance(issue, dict):
        return str(issue.get(key, default) or default)
    return str(getattr(issue, key, default) or default)


def _blob(issue: Any) -> str:
    return " ".join(
        _value(issue, key)
        for key in (
            "original_text",
            "context",
            "suggestion",
            "description",
            "category",
            "audit_basis",
            "rule",
        )
    )


def rulebook_false_positive_reason(issue: Any) -> str | None:
    original = _value(issue, "original_text").strip()
    context = _value(issue, "context").strip()
    suggestion = _value(issue, "suggestion").strip()
    description = _value(issue, "description").strip()
    category = _value(issue, "category").strip()
    blob = _blob(issue)
    lowered = blob.casefold()
    complaint = " ".join([suggestion, description, category, _value(issue, "rule")])

    if "following status" in lowered:
        return "accepted_pdf_phrase_following_status"
    if "turn on it" in lowered:
        return "accepted_pdf_phrase_turn_on_it"

    if re.search(
        r"(?<![\w-])(?:https?://)?(?:www\.)?global-mgitech\.com(?:/|$|\s|[?&#])",
        f"{original} {context}",
        re.IGNORECASE,
    ) and re.search(r"官网|网址|url|术语一致|address", complaint, re.IGNORECASE):
        return "official_global_site"

    if re.search(r"https?://www\.completegenomics\.com", f"{original} {context}", re.IGNORECASE):
        return "complete_genomics_url"

    if _is_nested_list_numbering_noise(original, context, complaint):
        return "nested_ordered_list_numbering"

    if _is_body_trademark_repeat_noise(original, complaint):
        return "body_trademark_repeat"

    if _is_product_output_filename_noise(original, complaint):
        return "product_output_filename"

    if _is_english_email_only_contact_noise(original, context, complaint, blob):
        return "english_manual_email_only_contact"

    if _is_catalogue_spelling_variant_noise(original, complaint):
        return "catalogue_catalog_variant"

    if _is_company_technical_support_article_noise(original, complaint):
        return "company_fixed_phrase_technical_support"

    if _is_all_caps_warning_article_noise(original, complaint):
        return "all_caps_warning_banner_article"

    if _is_figure_placeholder_mask_noise(issue):
        return "figure_placeholder_mask"

    if _is_pdf_trademark_text_layer_noise(issue):
        return "pdf_trademark_text_layer"

    if re.search(r'["”’][\.,;:](?:\s|$)', blob) and re.search(
        r"引号|quote|标点|punctuation|句号",
        lowered,
        re.IGNORECASE,
    ):
        return "british_quote_punctuation_style"

    if re.search(r'[“‘][^\n]{0,120}["\']', blob) or re.search(r'["\'][^\n]{0,120}[”’]', blob):
        if re.search(r"引号|quote|混用|inconsistent", lowered, re.IGNORECASE):
            return "quote_mapping_artifact"

    if original and len(original) >= 4:
        compact_original = re.sub(r"\s+", "", original)
        compact_context = re.sub(r"\s+", "", context)
        if compact_original and compact_original * 2 in compact_context:
            return "duplicated_text_layer_artifact"
    if re.search(r"重复文本层|双层文本层|text\s+layer\s+repeat|duplicate(?:d)?\s+text\s+layer", lowered):
        return "duplicated_text_layer_artifact"

    if "this page is intentionally left blank" in lowered and re.search(
        r"blank|hyphen|dash|format|punct|删除|移除|空白页|连字符|破折号|格式|标点",
        lowered,
    ):
        return "intentionally_blank_page"

    if re.search(r"缺页码|missing\s+page\s+number|页码.*不符", lowered) and re.search(
        r"隔页|留白|intentionally|chapter\s+separator|章号",
        lowered,
    ):
        return "chapter_separator_page"

    if re.search(r"表\s*17|表\s*18|table\s*17|table\s*18", lowered) and re.search(
        r"标题完全相同|identical\s+title|凸阵式探头|声输出",
        lowered,
    ):
        return "same_probe_frequency_table_title"

    return None


def is_rulebook_false_positive(issue: Any) -> bool:
    return rulebook_false_positive_reason(issue) is not None


def _is_nested_list_numbering_noise(original: str, context: str, complaint: str) -> bool:
    if not re.search(r"格式不统一|numbering|编号差异|列表编号|list\s+style|ol\s+嵌套", complaint, re.IGNORECASE):
        return False
    evidence = f"{original} {context}"
    has_outer = bool(re.search(r"(?:^|\n)\s*\d+\.\s+\S", evidence)) or bool(re.search(r"\b\d+\.\s+\S", original))
    has_inner = bool(re.search(r"(?:^|\n)\s*\d+\)\s+\S", evidence)) or bool(re.fullmatch(r"\d+\)", original.strip()))
    mixed = bool(re.search(r"\d+\.", evidence) and re.search(r"\d+\)", evidence))
    return bool(has_inner or mixed or (has_outer and has_inner))


def _is_body_trademark_repeat_noise(original: str, complaint: str) -> bool:
    if re.search(r"声明页|trademark\s+statement|首次出现", complaint, re.IGNORECASE):
        return False
    if not re.search(r"商标|trademark|®|\bTM\b", complaint, re.IGNORECASE):
        return False
    return bool(re.search(r"正文|running\s+text|repeat|重复标注|再加", complaint, re.IGNORECASE))


def _is_product_output_filename_noise(original: str, complaint: str) -> bool:
    if not re.search(r"连写|文件名|filename|concatenat", complaint, re.IGNORECASE):
        return False
    return bool(re.search(r"\b[A-Z]{3,}[A-Za-z0-9]+\.(?:csv|tsv|xlsx|txt|json)\b", original))


def _is_catalogue_spelling_variant_noise(original: str, complaint: str) -> bool:
    """catalogue/catalog 目录号拼写差异是已裁定免报项，不是拼写错误。"""
    evidence = original.casefold()
    if not re.search(r"\bcatalog(?:ue)?(?:\s+number)?\b", evidence):
        return False
    if not re.search(
        r"catalog(?:ue)?|拼写|spelling|一致|inconsist|british|american",
        complaint,
        re.IGNORECASE,
    ):
        return False
    return bool(re.search(r"catalogue", complaint, re.IGNORECASE) or "catalogue" in evidence)


def _is_company_technical_support_article_noise(original: str, complaint: str) -> bool:
    """contact the technical support 是我方专用写法，不报多余定冠词 the。"""
    if "contact the technical support" not in original.casefold():
        return False
    return bool(re.search(
        r"多余定冠词|定冠词|冠词|extra\s+the|redundant\s+the|unnecessary\s+the"
        r"|omit(?:ting)?\s+the|remove(?:\s+the)?\s+article|contact technical support",
        complaint,
        re.IGNORECASE,
    ))


def _is_all_caps_warning_article_noise(original: str, complaint: str) -> bool:
    """全大写警示条（HOME HEALTHCARE ENVIRONMENT）缺冠词属页眉/警示块伪影。"""
    compact = re.sub(r"\s+", " ", original).strip()
    letters = re.sub(r"[^A-Za-z]", "", compact)
    if len(letters) < 8 or not letters.isupper():
        return False
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9 /&:,.-]{7,}", compact):
        return False
    return bool(re.search(r"缺冠词|missing article|冠词|add(?:ing)?\s+the\b", complaint, re.IGNORECASE))


def _is_english_email_only_contact_noise(original: str, context: str, complaint: str, _blob: str) -> bool:
    evidence = f"{original} {context}"
    if re.search(r"[\u4e00-\u9fff]", evidence):
        return False
    if not re.search(
        r"missing\s+(?:a\s+)?(?:phone|telephone)|lack(?:s|ing)?\s+(?:a\s+)?(?:phone|telephone)|contact\s+phone|telephone\s+number|缺(?:少|失)?(?:联系)?电话|联系电话",
        complaint,
        re.IGNORECASE,
    ):
        return False
    return bool(re.search(r"[\w.+-]+@[\w.-]+\.\w+", evidence))


_PLACEHOLDER_EXPLICIT_MARKER = re.compile(
    r"\b(?:TBD|TBC|TODO|FIXME|待补充|待填写|待确认|待更新)\b",
    re.IGNORECASE,
)


def is_figure_placeholder_mask_text(text: Any) -> bool:
    """判断文本是否为示意图/界面截图中合法的占位掩码。

    说明书界面截图常用 XXXXXXXX、XX/XX/XXXX、XX:XX:XX、XX-XX、XX% 表示示例值，
    属正常发布内容；显式占位标记（TBD/TODO/待补充等）仍应保留问题。
    """
    value = str(text or "").strip()
    if not value or _PLACEHOLDER_EXPLICIT_MARKER.search(value):
        return False
    if re.search(r"[\u4e00-\u9fff]", value):
        return False
    return bool(re.search(r"[Xx]{2,}", value))


def _is_figure_placeholder_mask_noise(issue: Any) -> bool:
    """抑制界面截图中的 XX 占位掩码误报。

    说明书截图常用 XXXXXXXX、XX/XX/XXXX、XX:XX:XX 表示示例值，属正常发布内容。
    物料编码占位（CYY-CN-MATERIAL-001）和显式标记（TBD/TODO/待补充）仍保留。
    """
    if _value(issue, "rule").strip().upper() == "CYY-CN-MATERIAL-001":
        return False
    complaint = " ".join(
        _value(issue, key) for key in ("suggestion", "description", "category", "rule")
    )
    if not re.search(r"placeholder|占位", complaint, re.IGNORECASE):
        return False
    return is_figure_placeholder_mask_text(_value(issue, "original_text"))


_TRADEMARK_FORMAT_RULES = {
    "DOC-TM-001",
    "DOC-TM-002",
    "CYY-CN-TM-001",
    "CHECKLIST-TRADEMARK",
}


def _is_pdf_trademark_text_layer_noise(issue: Any) -> bool:
    """PDF 文本层把 ™/® 抽成 TM 或与商标名拆开，据此改上标或归属属于误报。"""
    rule = _value(issue, "rule").strip().upper()
    if rule in _TRADEMARK_FORMAT_RULES:
        return True
    complaint = " ".join(
        _value(issue, key) for key in ("suggestion", "description", "category", "rule")
    )
    if not re.search(r"商标|trademark|上标", complaint, re.IGNORECASE):
        return False
    original = _value(issue, "original_text")
    suggestion = _value(issue, "suggestion")
    if re.search(r"(?:^|\s)(?:[®™©]|TM\b)", original):
        return True
    if re.search(r"\b[A-Za-z][A-Za-z0-9]*TM\b", original):
        return True
    if re.search(r"[™®]", suggestion) and re.search(r"\bTM\b", original):
        return True
    return False
