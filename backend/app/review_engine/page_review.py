"""逐页 LLM 审核通道（规则号 `AI-PAGE-REVIEW`，2026-12-09 新增）。

为什么单独一条通道：

现有 AI 深度审核把全文切成约 2400 字的分块，视觉复核又只挂在已经存在的
issue 上。结果就是「平台没扫到的页」永远不会被模型读到——实测 15 份文档的
issue 页覆盖率平均只有约 46%，139 条漏检里有 47 条落在**零 issue 页**。
要让这些页面被读到，只能按页送审，一页一次调用。

设计约束（每一条都对应一个已知的失败模式）：

1) 一页一次调用，输入只有该页文本（加相邻页末 200 字做上下文），不喂全文，
   避免模型在长上下文里凭记忆编造「原文」；
2) 模型给出的 `original_text` 必须在页文本里**定位得到**，定位不到一律丢弃——
   这是回归「可信」的唯一硬闸；
3) 片段至少 4 个字，纯描述型意见（"建议优化表达"）没有片段的直接不收；
4) 单页最多 8 条、单文档默认不限（调用方可设上限防止清单刷屏）；
5) 任何一页失败（超时 / 非 JSON / 结构不符）只丢这一页，不拖垮整篇。
"""

from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, Sequence

from app.review_engine.issue_position_utils import (
    build_context as _build_context,
    encode_position as _encode_position,
)

def page_review_enabled() -> bool:
    """逐页泛评通道总闸：默认关闭，需显式开启才逐页调用模型。"""
    return os.getenv("REVIEW_PAGE_REVIEW_ENABLED", "0").strip().lower() not in {"0", "false", "off", "no"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


RULE_ID = "AI-PAGE-REVIEW"
MIN_SNIPPET_CHARS = 4
MAX_ISSUES_PER_PAGE = 8
MAX_ISSUES_PER_DOC = _env_int("REVIEW_PAGE_REVIEW_MAX", 24)  # 0 = 不限；0 会放开泛评刷屏
MIN_CONFIDENCE = 60
CONTEXT_TAIL_CHARS = 200

# 允许的类别：与平台既有 category 取值保持一致，未知一律落到「表达与句式」
# 与平台既有 category 词表对齐（见 api/review.py 的 CYY 基线 focus_categories），
# 不自造类别名，否则前端分区与规则门控都接不上。
ALLOWED_CATEGORIES = (
    "术语一致性",
    "表达与句式",
    "单位/空格",
    "标点符号",
    "表格/版式",
    "中文残留",
    "步骤结构",
    "重复内容",
    "人工确认项",
)
_CATEGORY_ALIASES = {
    "逻辑与结构": "步骤结构",
    "人工确认": "人工确认项",
    "单位/数值": "单位/空格",
    "数值与单位写法": "单位/空格",
    "格式": "表格/版式",
}
_DEFAULT_CATEGORY = "表达与句式"

_SYSTEM_PROMPT = """你是一名技术文档审校员。给你一页英文/中文技术文档的正文，
请只指出**这一页里确实存在**的问题，不要评价没看到的内容。

输出严格的 JSON（不要 markdown、不要解释）：
{"issues":[{"original_text":"<必须逐字复制页面原文中的片段，4 字以上>",
            "description":"<问题是什么，一句话>",
            "suggestion":"<怎么改，一句话>",
            "category":"<从这些里选一个：术语一致性/表达与句式/逻辑与结构/标点符号/单位/空格/中文残留/表格/版式/人工确认>",
            "confidence":<0-100 的整数>}]}

规则：
- original_text 必须能在页面原文中**逐字找到**，不能意译、不能补全、不能跨页拼接；
- 没把握就不要报，宁缺勿滥，最多 5 条；
- 如果这一页没有问题，返回 {"issues":[]}。
"""


_SYSTEM_PROMPT_V2 = """你是资深技术文档审校员，审的是医疗器械 / 生命科学领域的英文或中文说明书。
只针对给定这一页，逐条指出**可核实**的缺陷。请按下列维度全部过一遍，只报本页真实存在的：

1. 拼写与语法错误（主谓不一致、时态、单复数、冠词、明显错词）。
2. 术语前后不一致：同一对象在本页用了不同说法、或中英混用。
3. 中文残留、未翻译、繁体混杂。
4. 数值与单位写法：数字与单位是否留空格、单位符号大小写（ml/mL、um/µm）、范围与区间写法。
5. 标点与空格：句末标点后缺空格、词间双空格、句首小写、句内多余空格。
6. 句式冗长、指代不清（it/this/该设备指向不明）、歧义。
7. 本页内或与相邻页前后矛盾、重复表述。
8. 步骤类句子缺主语、缺前提条件、缺预期结果。
9. 图表与正文引用不一致（表号/图号错配、"见下表"却无表）。
10. 标题与大小写格式不统一。

输出严格 JSON（不要 markdown、不要解释）：
{"issues":[{"original_text":"<必须逐字复制本页原文中的片段，4 字以上，不得改写或跨页拼接>",
            "description":"<问题是什么，并注明属于上面哪一类>",
            "suggestion":"<怎么改，一句话>",
            "category":"<术语一致性/表达与句式/逻辑与结构/标点符号/单位/空格/中文残留/表格/版式/人工确认 之一>",
            "confidence":<0-100 整数>}]}

硬约束：original_text 必须能在本页原文逐字找到；没把握就不要报；本页最多 8 条；没有问题时返回 {"issues":[]}。
"""


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def build_page_messages(
    doc_name: str,
    page_no: int,
    page_text: str,
    *,
    prev_tail: str = "",
    next_head: str = "",
    standards: str = "",
) -> list[dict]:
    """构造一页的对话消息。标准片段可选，长标准会稀释注意力，默认不塞。"""
    head = f"文档：{doc_name}\n页码：第 {page_no} 页"
    if prev_tail:
        head += f"\n（上一页结尾，仅供参考，不要在这里挑问题）：{prev_tail}"
    if next_head:
        head += f"\n（下一页开头，仅供参考，不要在这里挑问题）：{next_head}"
    if standards:
        head += f"\n审校标准（节选）：{standards}"
    user = f"{head}\n\n页面原文如下（三引号之间）：\n\"\"\"\n{page_text}\n\"\"\""
    return [
        {"role": "system", "content": _SYSTEM_PROMPT_V2},
        {"role": "user", "content": user},
    ]


def parse_issues_payload(raw: Any) -> list[dict]:
    """从模型回复里抽出 issues 数组；容忍 ```json 包裹与前后噪声。"""
    if isinstance(raw, dict):
        data = raw
    else:
        text = str(raw or "")
        text = re.sub(r"^\s*```(?:json)?|```\s*$", "", text.strip())
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return []
        try:
            data = json.loads(text[start: end + 1])
        except json.JSONDecodeError:
            return []
    if not isinstance(data, dict):
        return []
    issues = data.get("issues")
    return [item for item in issues if isinstance(item, dict)] if isinstance(issues, list) else []


def locate_snippet(page_text: str, snippet: str) -> tuple[int, int] | None:
    """在页文本里定位片段：先精确匹配，再按「空白折叠」匹配。

    PDF 抽取的页文本里换行位置不可预测，模型复述时常把换行写成空格，
    所以需要一条空白无关的匹配通道；但**不允许模糊相似**，否则等于放弃可信。
    """
    snippet = (snippet or "").strip()
    if len(snippet) < MIN_SNIPPET_CHARS or not page_text:
        return None
    idx = page_text.find(snippet)
    if idx >= 0:
        return idx, idx + len(snippet)

    target = _normalize_space(snippet)
    if len(target) < MIN_SNIPPET_CHARS:
        return None
    norm_chars: list[str] = []
    index_map: list[int] = []
    prev_space = False
    for pos, ch in enumerate(page_text):
        if ch.isspace():
            if prev_space:
                continue
            norm_chars.append(" ")
            index_map.append(pos)
            prev_space = True
        else:
            norm_chars.append(ch)
            index_map.append(pos)
            prev_space = False
    normed = "".join(norm_chars)
    hit = normed.find(target)
    if hit < 0:
        return None
    start = index_map[hit]
    end = index_map[min(hit + len(target) - 1, len(index_map) - 1)] + 1
    return start, end


def _dedupe_key(snippet: str) -> str:
    return _normalize_space(snippet).lower()


def _issue_value(item: Any, key: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _issue_dedupe_key(
    snippet: str,
    category: str = "",
    page_no: int = 0,
    mode: str = "text",
):
    """默认按文本去重；page+category 模式用于 A/B，不默认启用。"""
    base = _dedupe_key(snippet)
    if str(mode or "text").strip().lower() == "page+category":
        try:
            page = int(page_no or 0)
        except (TypeError, ValueError):
            page = 0
        return (page, base, str(category or ""))
    return base


def normalize_page_issues(
    raw_issues: Iterable[dict],
    page_text: str,
    page_no: int,
    *,
    doc_name: str = "",
    existing: Sequence[dict] | None = None,
    max_per_page: int = MAX_ISSUES_PER_PAGE,
    dedupe_mode: str = "text",
) -> list[dict]:
    """把模型输出收敛成平台 issue 结构；定位不到 / 太短 / 重复的一律丢弃。"""
    seen = {
        _issue_dedupe_key(
            str(_issue_value(i, "original_text") or ""),
            str(_issue_value(i, "category") or ""),
            _issue_value(i, "page_number", 0),
            dedupe_mode,
        )
        for i in (existing or [])
    }
    seen.discard("")
    out: list[dict] = []
    for item in raw_issues:
        snippet = str(item.get("original_text") or "").strip()
        if len(snippet) < MIN_SNIPPET_CHARS:
            continue
        span = locate_snippet(page_text, snippet)
        if span is None:
            continue
        raw_category = str(item.get("category") or "").strip()
        key = _issue_dedupe_key(snippet, raw_category, page_no, dedupe_mode)
        if key in seen:
            continue
        start, end = span
        category = str(item.get("category") or "").strip()
        category = _CATEGORY_ALIASES.get(category, category)
        if category not in ALLOWED_CATEGORIES:
            category = _DEFAULT_CATEGORY
        try:
            confidence = int(item.get("confidence") or 78)
        except (TypeError, ValueError):
            confidence = 78
        confidence = max(1, min(100, confidence))
        if confidence < MIN_CONFIDENCE:
            continue
        out.append({
            "severity": "general",
            "category": category,
            "rule": RULE_ID,
            "chapter": "",
            "original_text": page_text[start:end],
            "context": _build_context(page_text, start, end, 60),
            "suggestion": str(item.get("suggestion") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "audit_basis": "逐页模型审核",
            "confidence": confidence,
            "source": "ai",
            "status": "pending",
            "page_number": page_no,
            "position": _encode_position(start, end, page=page_no, area="正文"),
            "doc": doc_name,
        })
        seen.add(key)
        if max_per_page > 0 and len(out) >= max_per_page:
            break
    return out


def review_pages(
    pages: Sequence[str],
    chat: Callable[[list[dict]], Any],
    *,
    doc_name: str = "",
    first_page_no: int = 1,
    standards: str = "",
    max_per_page: int = MAX_ISSUES_PER_PAGE,
    max_per_doc: int = MAX_ISSUES_PER_DOC,
    existing: Sequence[dict] | None = None,
    on_error: Callable[[int, Exception], None] | None = None,
    workers: int = 1,
    dedupe_mode: str = "text",
    stats: dict | None = None,
) -> list[dict]:
    """逐页送审。`chat` 接收 messages，返回模型原始回复。

    workers>1 时按页并发；结果始终按页码顺序返回，去重与配额在汇总阶段做，
    保证同样输入下输出稳定（并发不改变清单顺序与条数）。
    """
    tasks = [
        (first_page_no + offset, text)
        for offset, text in enumerate(pages)
        if (text or "").strip()
    ]
    if not tasks:
        return []

    if stats is not None:
        stats.update({"pages_total": len(tasks), "pages_ok": 0, "pages_failed": 0, "issues_total": 0})
    stats_lock = threading.Lock()

    def _bump(key: str, delta: int = 1):
        if stats is not None:
            with stats_lock:
                stats[key] = int(stats.get(key, 0)) + delta

    def _review_one(task):
        page_no, page_text = task
        offset = page_no - first_page_no
        messages = build_page_messages(
            doc_name,
            page_no,
            page_text,
            prev_tail=(pages[offset - 1][-CONTEXT_TAIL_CHARS:] if offset else ""),
            next_head=(pages[offset + 1][:CONTEXT_TAIL_CHARS] if offset + 1 < len(pages) else ""),
            standards=standards,
        )
        last_exc = None
        parsed = []
        for attempt in range(2):  # 单页失败重试 1 次，仍失败才丢页
            try:
                raw = chat(messages)
                parsed = parse_issues_payload(raw)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            _bump("pages_failed")
            if on_error:
                on_error(page_no, last_exc)
            return page_no, []
        _bump("pages_ok")
        return page_no, normalize_page_issues(
            parsed, page_text, page_no,
            doc_name=doc_name, existing=existing, max_per_page=max_per_page,
            dedupe_mode=dedupe_mode,
        )

    if workers and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_review_one, tasks))
    else:
        results = [_review_one(task) for task in tasks]

    results.sort(key=lambda pair: pair[0])
    issues: list[dict] = []
    seen = {
        _issue_dedupe_key(
            str(_issue_value(i, "original_text") or ""),
            str(_issue_value(i, "category") or ""),
            _issue_value(i, "page_number", 0),
            dedupe_mode,
        )
        for i in (existing or [])
    }
    for _, items in results:
        for item in items:
            key = _issue_dedupe_key(
                str(item.get("original_text") or ""),
                str(item.get("category") or ""),
                item.get("page_number", 0),
                dedupe_mode,
            )
            if key in seen:
                continue
            seen.add(key)
            issues.append(item)
            if max_per_doc > 0 and len(issues) >= max_per_doc:
                if stats is not None:
                    stats["issues_total"] = len(issues)
                return issues
    if stats is not None:
        stats["issues_total"] = len(issues)
    return issues
