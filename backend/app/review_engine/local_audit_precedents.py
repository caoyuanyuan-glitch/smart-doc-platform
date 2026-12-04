"""从本地审核工作区（.workbuddy/skills + .workbuddy/memory）抽取审核依据。

背景（2026-12-02 园园裁定）：审核依据必须同时调取
  ① 平台知识库模块（写作规范/常见错误清单/checklist，见 writing_standards_fallback）
  ② 本地 skill（tech-doc-consistency-audit 等 4 个审核工作流）
  ③ 本地 memory（MEMORY.md + 审核方法细则.md 的判定规则与免报裁定）

平台原先只接了 ① 的四个规范文件，②③ 完全未接入，导致"误报防火墙""定级四问"
"免报清单"这些人工审核的核心方法论没有进入 prompt。

设计约束（防止把 46KB 方法细则整篇塞进 prompt 撑爆上下文）：
  - 只抽取**判定规则条目**（带标题编号的条目行），不整篇灌入
  - 按文档语言/关键词相关性筛选，只注入命中的条目
  - 每条保留出处小节号，便于回查
  - 总量有硬上限，超出按优先级截断

来源目录可用环境变量 REVIEW_WORKSPACE_DIR 覆盖；
默认指向 C:/MyFileAudit/审核工作区。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_WORKSPACE_DIR = r"C:\MyFileAudit\审核工作区"

# 抽取的条目类型与默认优先级（数值越大越优先，截断时保留优先级高的）。
_ENTRY_PRIORITY = {
    "免报": 100,      # 人工明示不需改，命中即排除
    "裁定": 95,       # 用户明确裁定
    "误报": 90,       # 误报防火墙
    "定级": 88,       # 定级纪律
    "不报": 88,       # 明确不报项
    "必查": 80,       # 必查项
    "审核": 70,
    "检查": 70,
    "规范": 65,
    "要求": 60,
}

# 高频关键裁定关键词 → 额外提权（这些条目对应平台上最常见的误报来源）。
_KEY_ENTRY_BOOSTS = (
    "过程档", "部件残留", "禁止凭", "字符级编码", "定级前四问",
    "同一对象", "数值自洽", "表格空单元格", "索引须", "跨页编号",
)

# 与审核任务类型相关的关键词 → 命中的额外小节（如 OEM 多册要点只在审 OEM 册时注入）。
_OEM_KEYWORDS = ("OEM", "换标", "母版", "多册", "同源", "IVDR", "RUO", "POSEQ", "MLOPTIC", "T7+RS", "Thailand", "Thai")
_CN_ONLY_KEYWORDS = ("中文", "简体", "宣", "扉页", "目录")

# 方法细则的章节标题 → 抽取范围。只抽这些，避免把报告写作规范、代码评审规范
# 等与文档审核无关的内容灌进 prompt。
_METHOD_SECTIONS = {
    "二、核心判定规则": "判定规则",
    "十五、OEM 换标多册审核要点": "OEM 多册要点",
}

_ENTRY_RE = re.compile(r"^\s*(?:\d{1,2}[a-z]?[\.、)]|\-|\*)\s*(.+)$")
# 分组标题行（如 `13c. **【…免报清单，务必先查】**`）：只有标题没有实质内容，
# 其下的缩进子条目才是内容。此类标题不单独作为条目注入。
_GROUP_HEADING_RE = re.compile(r"^\s*\d{1,2}[a-z]?[\.、)]\s*\*\*【[^】]*】\*\*\s*$")

# 条目压缩：条目正文通常包含「判定要点 + 举例 + 补充说明」三段。
# 举例对模型判定当前文档无用且吃 token，压缩时优先去掉括号内的举例。
_EXAMPLE_PATTERNS = (
    re.compile(r"（[^（）]{12,}）"),
    re.compile(r"\([^()]{12,}\)"),
)


def _compress_entry(body: str, limit: int = 220) -> str:
    """压缩条目正文：保留判定要点，去掉冗长举例，控制在 limit 字符内。

    压缩而非截断：直接按字符数切会把判定要点拦腰截断，反而有害。
    先剥离括号内举例，仍超长再按句号断句取舍。
    """
    text = body.strip()
    for pat in _EXAMPLE_PATTERNS:
        text = pat.sub("", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if len(text) <= limit:
        return text
    # 按中文句号/分号断句，保留前若干完整分句
    parts = re.split(r"(?<=。|；)", text)
    out = ""
    for part in parts:
        if not part.strip():
            continue
        if len(out) + len(part) > limit:
            break
        out += part
    return out.strip() or text[:limit]


def workspace_dir() -> Path | None:
    raw = os.getenv("REVIEW_WORKSPACE_DIR") or DEFAULT_WORKSPACE_DIR
    path = Path(raw)
    return path if path.is_dir() else None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def _extract_section(text: str, heading_prefix: str) -> list[tuple[str, str]]:
    """抽取指定标题下的条目，返回 [(小节标签, 条目文本)]。

    处理分组标题：`13c. **【…免报清单】**` 这类行本身不注入，
    其下的缩进子条目继承该标题作为上下文前缀。
    """
    lines = text.split("\n")
    start = None
    for i, line in enumerate(lines):
        if line.startswith("## ") and heading_prefix in line:
            start = i + 1
            break
    if start is None:
        return []
    out: list[tuple[str, str]] = []
    section_label = heading_prefix
    pending_group = ""
    for line in lines[start:]:
        if line.startswith("## "):
            break
        if line.startswith("### "):
            section_label = line[4:].strip()
            pending_group = ""
            continue
        if _GROUP_HEADING_RE.match(line):
            # 分组标题：记下作为子条目前缀，不单独作为条目
            m = re.search(r"【([^】]*)】", line)
            pending_group = (m.group(1).strip() if m else "")[:40]
            continue
        m = _ENTRY_RE.match(line)
        if not m:
            continue
        body = m.group(1).strip()
        if len(body) < 8 or len(body) > 900:
            continue
        if pending_group and line.startswith((" ", "\t")):
            body = f"{pending_group}：{body}"
        out.append((section_label, body))
    return out


def _priority_of(entry: str) -> int:
    best = 50
    for key, val in _ENTRY_PRIORITY.items():
        if key in entry:
            best = max(best, val)
    for key in _KEY_ENTRY_BOOSTS:
        if key in entry:
            best = max(best, 92)
    return best


def load_review_precedents(
    document_language: str = "en",
    document_name: str = "",
    max_chars: int = 4200,
) -> dict[str, str]:
    """加载本地 skill/memory 的审核依据（判定规则 + 免报裁定）。

    返回 {"firewall": text, "methodology": text}：
      firewall     —— 误报防火墙与免报裁定（命中即排除的条目，优先注入）
      methodology  —— 与本任务类型相关的审核方法要点（如 OEM 多册要点）
    """
    ws = workspace_dir()
    if not ws:
        return {}

    result: dict[str, str] = {}
    is_oem = any(k in (document_name or "") for k in _OEM_KEYWORDS)

    # ① 审核方法细则：第二章「核心判定规则」= 误报防火墙；第十五章 = OEM 多册要点
    method_path = ws / ".workbuddy" / "memory" / "审核方法细则.md"
    firewall_lines: list[tuple[str, str]] = []
    methodology_lines: list[tuple[str, str]] = []
    if method_path.is_file():
        text = _read_text(method_path)
        firewall_lines = _extract_section(text, "二、核心判定规则")
        if is_oem:
            methodology_lines = _extract_section(text, "十五、OEM 换标多册审核要点")

    # ② MEMORY.md：取「误报防火墙 / 免报 / 裁定」相关条目（用户级长期记忆）
    memory_path = ws / ".workbuddy" / "memory" / "MEMORY.md"
    memory_lines: list[tuple[str, str]] = []
    if memory_path.is_file():
        for label, body in _extract_section(_read_text(memory_path), "审核模块规则口径"):
            memory_lines.append((label, body))
        # MEMORY.md 里未分二级标题的免报条目也一并纳入
        for label, body in _extract_section(_read_text(memory_path), "免报"):
            memory_lines.append((label, body))

    def _render(lines: list[tuple[str, str]], budget: int, title: str) -> str:
        if not lines:
            return ""
        scored = sorted(
            ((_priority_of(body), lbl, body) for lbl, body in lines),
            key=lambda x: -x[0],
        )
        out = [title]
        used = len(title)
        for _prio, label, body in scored:
            line = f"- {_compress_entry(body)}"
            if used + len(line) + 1 > budget:
                continue  # 单条超预算则跳过，继续尝试更短的条目
            out.append(line)
            used += len(line) + 1
        return "\n".join(out) if len(out) > 1 else ""

    # 预算分配：针对性要点（methodology）优先于通用防火墙，
    # 通用防火墙条目多、价值密度低，靠前会被吃光预算。
    method_budget = int(max_chars * 0.45)
    firewall_budget = max_chars - method_budget

    methodology = _render(
        methodology_lines,
        method_budget,
        "【本类文档审核方法要点】",
    )
    firewall = _render(
        firewall_lines + memory_lines,
        firewall_budget,
        "【人工审核裁定与误报防火墙（命中即排除，优先于一般规范）】",
    )

    payload = {}
    if firewall:
        payload["firewall"] = firewall
    if methodology:
        payload["methodology"] = methodology
    return payload
