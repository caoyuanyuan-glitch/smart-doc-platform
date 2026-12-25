"""PDF visual verification status helpers."""

from __future__ import annotations

from datetime import datetime, timezone
import os
import re


VISUAL_STATUSES = {
    "verified", "rejected", "skipped", "failed", "provider_unavailable",
    "not_required", "disabled", "limit_zero", "no_candidates",
    "no_visual_candidate", "render_failed", "source_file_missing",
}

# provider 侧故障信号（鉴权失败、限流、网络异常、SDK 超时）。
# 命中这些必须归到 provider_unavailable，否则回退链会就地中止，
# 后续 provider 不再尝试 —— qwen 因此永远拿不到接管机会。
# 与"渲染失败"（图像本身没渲染出来）严格区分，二者在输出中必须可区分。
_PROVIDER_FAULT_RE = re.compile(
    r"\b(?:401|403|429)\b"
    r"|invalid[\s_-]?api[\s_-]?key"
    r"|unauthori[sz]ed"
    r"|forbidden"
    r"|rate[\s_-]?limit"
    r"|too[\s_-]?many[\s_-]?requests"
    r"|insufficient[\s_-]?(?:quota|balance)"
    r"|authentication"
    r"|connection[\s_-]?(?:error|refused|reset)"
    r"|(?:timed?\s?out|timeout)"
    r"|temporarily[\s_-]?unavailable"
    r"|service[\s_-]?unavailable"
    r"|bad[\s_-]?gateway"
)


def visual_provider_chain() -> list[str]:
    # 默认链顺序：kimi → qwen → visual（通用 OpenAI 兼容视觉插槽）。
    # visual 插槽在未配置 VISUAL_API_KEY/VISUAL_BASE_URL 时会被
    # _visual_provider_available 判为不可用而跳过，不影响其余 provider。
    raw = str(os.getenv("REVIEW_VISUAL_PROVIDERS", "kimi,qwen,visual") or "")
    providers = []
    seen = set()
    for item in raw.split(","):
        name = item.strip().lower()
        if name and name not in seen:
            seen.add(name)
            providers.append(name)
    return providers or ["kimi"]


def map_visual_status(decision: str, reason: str = "") -> str:
    value = str(decision or "").strip().lower()
    why = str(reason or "").strip().lower()
    # 显式状态枚举直接透传；failed/error 仍需走 provider 故障判定，
    # 避免把 "401 invalid api key" 提前截成 failed 而中断回退链。
    if value in VISUAL_STATUSES and value not in {"verified", "rejected", "failed", "skipped"}:
        return value
    explicit = {
        "disabled": "disabled",
        "limit_zero": "limit_zero",
        "no_candidates": "no_candidates",
        "no_visual_candidate": "no_visual_candidate",
        "source_file_missing": "source_file_missing",
    }
    for token, status in explicit.items():
        if value == token or why == token:
            return status
    if value == "not_required":
        return "not_required"
    if value == "confirm":
        return "verified"
    if value == "reject":
        return "rejected"

    # 顺序很关键：先判 provider 信号，再判渲染失败。
    # 否则 "401 invalid api key" 会被 decision=error 直接判成 failed，
    # 回退链随即中止，qwen 无从接管 —— 这正是 qwen 被结构性短路的根因之一。
    if _PROVIDER_FAULT_RE.search(why):
        return "provider_unavailable"

    if value in {"error", "failed"} or "render" in why:
        return "failed"
    if value in {"skipped", "provider_unavailable"} or "unavailable" in why:
        if "unavailable" in why or value == "provider_unavailable":
            return "provider_unavailable"
        return "skipped"
    if value in VISUAL_STATUSES:
        return value
    return "skipped"


def is_verified_status(status: str) -> bool:
    return str(status or "").strip().lower() == "verified"


def visual_failure_kind(status: str, error_text: str | None) -> str:
    """把模型自由文本的失败原因收敛成可统计的枚举。"""
    state = str(status or "").strip().lower()
    error = str(error_text or "")
    lowered = error.lower()
    if state == "provider_unavailable" or "provider_unavailable" in lowered:
        return "provider_unavailable"
    if "截图未提供" in error or "未提供页面截图" in error or "no screenshot" in lowered:
        return "screenshot_missing"
    if state in {"skipped", "failed", "attempted"} and error:
        return "model_reported"
    return ""


def build_visual_verification(
    *,
    status: str,
    provider: str = "",
    attempts=1,
    error_code=None,
    verified_at=None,
    evidence_page=None,
    **extra,
) -> dict:
    mapped = map_visual_status(status, str(error_code or extra.get("reason") or ""))
    if mapped not in VISUAL_STATUSES:
        mapped = "skipped"
    attempt_count = attempts if isinstance(attempts, int) else len(attempts or [])
    payload = {
        "status": mapped,
        "provider": provider or "",
        "attempts": attempt_count,
        "error_code": error_code,
        "verified_at": verified_at or (datetime.now(timezone.utc).isoformat() if mapped == "verified" else None),
        "evidence_page": evidence_page,
        "visual_status": mapped,
    }
    if mapped in {"skipped", "failed", "provider_unavailable"}:
        payload["failure_kind"] = visual_failure_kind(mapped, error_code or extra.get("reason"))
    if isinstance(attempts, list):
        payload["attempt_log"] = attempts
    payload.update({key: value for key, value in extra.items() if value is not None})
    if "crop_used" in extra:
        payload["crop_used"] = extra.get("crop_used")
    if "crop_source" in extra:
        payload["crop_source"] = extra.get("crop_source")
    if "bbox" in extra:
        payload["bbox"] = extra.get("bbox")
    return payload


def apply_visual_verification(issue: dict, verification: dict) -> dict:
    payload = dict(issue or {})
    visual = build_visual_verification(**{
        "status": verification.get("status") or verification.get("visual_status") or verification.get("decision") or "skipped",
        "provider": verification.get("provider") or "",
        "attempts": verification.get("attempts") if verification.get("attempts") is not None else 1,
        "error_code": verification.get("error_code") or verification.get("reason"),
        "verified_at": verification.get("verified_at"),
        "evidence_page": verification.get("evidence_page") or verification.get("page_number") or verification.get("page"),
        "decision": verification.get("decision"),
        "reason": verification.get("reason"),
        "is_extraction_artifact": verification.get("is_extraction_artifact"),
        "page_candidate": verification.get("page_candidate"),
    })
    payload["visual_verification"] = visual
    status = visual.get("status")
    if status == "verified" and str(payload.get("status") or "") == "confirmed":
        return payload
    if status in {"failed", "provider_unavailable", "skipped"} and str(payload.get("status") or "") not in {"false_positive", "ignored", "confirmed"}:
        payload["status"] = "pending" if status == "skipped" else "blocked"
    return payload
