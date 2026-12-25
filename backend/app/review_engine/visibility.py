from __future__ import annotations

import logging
import os
import re
from typing import Any, Iterable


VISIBLE, HOLD, HIDDEN = "visible", "hold", "hidden"

logger = logging.getLogger(__name__)


def _val(issue: Any, key: str, default: Any = "") -> Any:
    if isinstance(issue, dict):
        return issue.get(key, default)
    return getattr(issue, key, default)


def _is_pdf_duplicate_word_noise(issue: Any) -> bool:
    rule = str(_val(issue, "rule", "") or "").strip().upper()
    if rule != "R024":
        return False
    original = str(_val(issue, "original_text", "") or "")
    context = str(_val(issue, "context", "") or "")
    tokens = re.findall(r"\b\w+\b", original.lower())
    if len(tokens) != 2 or tokens[0] != tokens[1]:
        return False
    if re.search(r"\n\s*\n", original):
        return True
    return bool(
        re.search(
            r"\b(?:Table|Figure|Cat\.\s*No\.|Recommended brand|Library Type|condition)\b",
            context,
            re.IGNORECASE,
        )
    )


def _page_review_enabled_cached(page_review_enabled: bool | None) -> bool:
    if page_review_enabled is not None:
        return bool(page_review_enabled)
    env_value = os.getenv("REVIEW_PAGE_REVIEW_ENABLED")
    if env_value is not None:
        return str(env_value).strip().lower() not in {"0", "false", "off", "no"}
    try:
        from app.review_engine.page_review import page_review_enabled as _enabled

        return bool(_enabled())
    except (AttributeError, ModuleNotFoundError):
        logger.warning("逐页审核通道开关不可用，按启用处理以保持现有默认行为")
        return True
    except Exception:
        logger.warning("读取逐页审核通道开关失败，按启用处理以保持现有默认行为", exc_info=True)
        return True


def issue_visibility(issue: Any, *, page_review_enabled: bool | None = None) -> str:
    """唯一可见性入口。读路径一律调它，禁止再写第二套判断。"""
    # 致命级是必须处理的阻断项，不能因历史状态被误标而退到待裁定或隐藏区。
    if str(_val(issue, "severity", "") or "").strip().lower() == "fatal":
        return VISIBLE
    state = str(_val(issue, "publish_state", "") or "confirmed").strip().lower()
    status = str(_val(issue, "status", "") or "").strip().lower()
    if state == "suppressed" or status in {"ignored", "false_positive"}:
        return HIDDEN
    if state == "hold":
        return HOLD
    rule = str(_val(issue, "rule", "") or "").strip().upper()
    if rule == "AI-PAGE-REVIEW" and not _page_review_enabled_cached(page_review_enabled):
        return HIDDEN
    if rule == "R024" and _is_pdf_duplicate_word_noise(issue):
        return HIDDEN
    return VISIBLE


def visible_issues(issues: Iterable[Any], **kwargs: Any) -> list[Any]:
    return [issue for issue in issues or [] if issue_visibility(issue, **kwargs) == VISIBLE]


def hold_issues(issues: Iterable[Any], **kwargs: Any) -> list[Any]:
    return [issue for issue in issues or [] if issue_visibility(issue, **kwargs) == HOLD]


def hidden_issues(issues: Iterable[Any], **kwargs: Any) -> list[Any]:
    return [issue for issue in issues or [] if issue_visibility(issue, **kwargs) == HIDDEN]
