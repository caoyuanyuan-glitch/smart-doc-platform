"""审核依据统一取数层：把「知识库模块」与「审核模块」真正打通。

背景（2026-12-03 诊断）
------------------------
平台知识库（`knowledge_files` 表 + `~/.smart-doc-platform/knowledge/` 物理文件）
与审核模块此前只有一条极窄的连接：`review.py::_get_review_spec_files_from_knowledge`
按**硬编码的 4 个文件名**去匹配知识库目录树，取不到就整体回退到本地兜底副本。

实测问题：
  1. 43 个登记知识文件**物理全部不可读**（Windows ACL：文件级显式 deny ACE，
     目录 ACL 正常但文件级拒绝；写入正常、读取 PermissionError；同目录新建文件
     同样不可读）→ DB 路径读出的永远是空串。
  2. 硬编码只认 4 个文件名，其余 **38/43** 个知识文件（含「审核依据汇总」
     「技术文档审核规则库」「句式清单」「拼写检查模块检查项清单」）**完全不进 prompt**。
  3. 结果：审核依据实际来源 = 本地兜底副本，**与平台知识库脱钩**；
     用户往知识库上传的审核规范没真正进 prompt，评测数据与真实场景存在偏差。

本模块提供的能力
----------------
1. **目录树驱动的分类**：不再认文件名，认「目录路径 + 语义角色」。
   写作规范/写作风格指南 → style_guide；常见错误清单 → common_errors；
   审核依据汇总 → human_review_kb；技术文档审核规则库 → rule_library；
   句式清单 → sentence_pattern；说明书自检checklist → checklist。
2. **多级取数**：同一份依据按 `DB 正文快照 → DB 物理文件 → 仓库 seed 副本 → 本地兜底`
   依次尝试，首个非空结果胜出；DB 原文优先，seed 次之，本地兜底最后。
   - DB 正文快照（`knowledge_files.content`）是**上传即生效**的关键：
     runtime 知识目录 `~/.smart-doc-platform/knowledge` 在部分机器上文件级 ACL
     拒绝读取（写可、读不可），物理文件与 seed 副本都拿不到用户新上传的规范。
   - seed 副本在**仓库内**（随 git 版本化、团队共享），不依赖被 ACL 锁死的路径。
3. **按需裁剪**：每类依据给出默认字符上限，避免把 45KB 的人工审核知识库整篇灌进 prompt。
4. **可观测**：每次取数返回 `source`（kb_file / seed_repo / local_fallback）与字符数，
   供审核 trace 记录，回答"这份报告的 prompt 依据到底来自哪里"。

对外入口
--------
    load_review_basis(db, document_language, document_name) -> dict[str, BasisEntry]

`BasisEntry` 字段：
    text     最终取到的文本（可能为空串）
    source   "db_content" | "kb_file" | "seed_repo" | "local_fallback" | "none"
    origin   具体来源描述（DB 文件路径 / seed 相对路径 / 兜底目录），便于回查
    role     语义角色（style_guide / common_errors / human_review_kb / ...）
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from app.utils.runtime_paths import repo_seed_dir

# ---------------------------------------------------------------------------
# 语义角色定义
# ---------------------------------------------------------------------------

ROLE_STYLE_GUIDE_CN = "style_guide_cn"
ROLE_STYLE_GUIDE_EN = "style_guide_en"
ROLE_COMMON_ERRORS = "common_errors"
ROLE_HUMAN_REVIEW_KB = "human_review_kb"
ROLE_RULE_LIBRARY = "rule_library"
ROLE_SENTENCE_PATTERN = "sentence_pattern"
ROLE_CHECKLIST = "checklist"

# 目录名 → 目录角色。命中即用目录语义，不再依赖文件名。
# 风格指南目录特殊：一个目录里同时放中英文两份，故拆成两个语言角色。
FOLDER_ROLE_MAP: dict[str, str] = {
    "写作风格指南": "style_guide",
    "常见错误清单": ROLE_COMMON_ERRORS,
    "审核依据汇总": ROLE_HUMAN_REVIEW_KB,
    "技术文档审核规则库": ROLE_RULE_LIBRARY,
    "句式清单": ROLE_SENTENCE_PATTERN,
    "说明书自检checklist": ROLE_CHECKLIST,
}

# 目录角色 → 具体取数角色（风格指南按语言二分，其余一对一）。
FOLDER_ROLE_TO_ROLES: dict[str, tuple[str, ...]] = {
    "style_guide": (ROLE_STYLE_GUIDE_CN, ROLE_STYLE_GUIDE_EN),
    ROLE_COMMON_ERRORS: (ROLE_COMMON_ERRORS,),
    ROLE_HUMAN_REVIEW_KB: (ROLE_HUMAN_REVIEW_KB,),
    ROLE_RULE_LIBRARY: (ROLE_RULE_LIBRARY,),
    ROLE_SENTENCE_PATTERN: (ROLE_SENTENCE_PATTERN,),
    ROLE_CHECKLIST: (ROLE_CHECKLIST,),
}

# 具体取数角色 → 所属目录角色（seed 路径兜底匹配时用）。
ROLE_TO_FOLDER_ROLE: dict[str, str] = {
    ROLE_STYLE_GUIDE_CN: "style_guide",
    ROLE_STYLE_GUIDE_EN: "style_guide",
    ROLE_COMMON_ERRORS: ROLE_COMMON_ERRORS,
    ROLE_HUMAN_REVIEW_KB: ROLE_HUMAN_REVIEW_KB,
    ROLE_RULE_LIBRARY: ROLE_RULE_LIBRARY,
    ROLE_SENTENCE_PATTERN: ROLE_SENTENCE_PATTERN,
    ROLE_CHECKLIST: ROLE_CHECKLIST,
}

# 统一层角色 → review.py 使用的 spec_key（保持旧调用点不变）。
ROLE_TO_SPEC_KEY = {
    ROLE_STYLE_GUIDE_CN: "cn_style",
    ROLE_STYLE_GUIDE_EN: "en_style",
    ROLE_COMMON_ERRORS: "common_errors",
    ROLE_HUMAN_REVIEW_KB: "human_review_kb",
    ROLE_RULE_LIBRARY: "rule_library",
    ROLE_SENTENCE_PATTERN: "sentence_pattern",
    ROLE_CHECKLIST: "final_checklists",
}

# 各角色默认字符上限（超长内容会按结构边界截断，避免整篇灌入 prompt）。
DEFAULT_ROLE_LIMITS: dict[str, int] = {
    ROLE_STYLE_GUIDE_CN: 2200,
    ROLE_STYLE_GUIDE_EN: 2200,
    ROLE_COMMON_ERRORS: 1800,
    ROLE_HUMAN_REVIEW_KB: 4000,
    ROLE_RULE_LIBRARY: 1600,
    ROLE_SENTENCE_PATTERN: 1200,
    ROLE_CHECKLIST: 2200,
}

# 语言归属判定：文件名关键词 → 语言。
_CN_HINTS = ("中文", "简体", "cn_style", "zh")
_EN_HINTS = ("英文", "english", "en_style", "mgi")

# 本地兜底目录（与 writing_standards_fallback 共用同一来源）。
DEFAULT_FALLBACK_DIR = r"C:\MyFileAudit\审核工作区\审核依据"
FALLBACK_FILENAMES: dict[str, str] = {
    "style_guide_cn": "中文技术文档写作风格指南.md",
    "style_guide_en": "MGI英文技术文档写作风格指南.md",
    "common_errors": "技术文档常见错误清单与规范.md",
    "human_review_kb": "2026历史人工审核意见知识库.md",
}

# seed 仓库副本里，规范原文的目录位置（相对 repo_seed_dir）。
_SEED_ROLE_FILES: dict[str, list[str]] = {
    "style_guide_cn": ["写作规范/写作风格指南/MGI/中文技术文档写作风格指南.md",
                       "写作规范/写作风格指南/中文技术文档写作风格指南.md"],
    "style_guide_en": ["写作规范/写作风格指南/MGI/MGI英文技术文档写作风格指南.md",
                       "写作规范/写作风格指南/MGI英文技术文档写作风格指南.md"],
    "common_errors": ["写作规范/常见错误清单/技术文档常见错误清单与规范.md",
                      "写作规范/常见错误清单/拼写检查模块检查项清单.md"],
    "human_review_kb": ["写作规范/审核依据汇总/2026历史人工审核意见知识库.md",
                        "写作规范/审核依据汇总/一致性体例规则_1426实测.md"],
    "rule_library": ["写作规范/技术文档审核规则库/说明书审核能力补强方案.md"],
    "sentence_pattern": ["写作规范/句式清单/来自平台反馈/平台反馈的句式清单.md"],
    "checklist": ["写作规范/说明书自检checklist/中文说明书写作Checklist.xlsx",
                  "写作规范/说明书自检checklist/英文说明书写作Checklist.xlsx"],
}

SOURCE_DB_CONTENT = "db_content"
SOURCE_KB_FILE = "kb_file"
SOURCE_SEED_REPO = "seed_repo"
SOURCE_LOCAL_FALLBACK = "local_fallback"
SOURCE_NONE = "none"


@dataclass
class BasisEntry:
    """一份审核依据的取数结果。"""

    role: str
    text: str = ""
    source: str = SOURCE_NONE
    origin: str = ""
    language: str = "both"
    limit: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def spec_key(self) -> str:
        return ROLE_TO_SPEC_KEY.get(self.role, self.role)

    @property
    def is_available(self) -> bool:
        return bool(self.text)


# ---------------------------------------------------------------------------
# 文件读取
# ---------------------------------------------------------------------------

def _read_text_file(path: Path) -> str:
    """读文本文件；任何读取失败都返回空串（不抛异常，打断审核链路）。"""
    try:
        return path.read_text(encoding="utf-8-sig", errors="ignore")
    except (OSError, PermissionError, UnicodeDecodeError):
        return ""


def _read_xlsx_text(path: Path) -> str:
    try:
        from openpyxl import load_workbook
    except Exception:
        return ""
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return ""
    lines: list[str] = []
    try:
        for sheet in workbook.worksheets:
            lines.append(f"[{sheet.title}]")
            for row in sheet.iter_rows(values_only=True):
                cells = [str(cell).strip() for cell in row if cell not in (None, "")]
                if cells:
                    lines.append(" | ".join(cells))
    except Exception:
        return ""
    finally:
        try:
            workbook.close()
        except Exception:
            pass
    return "\n".join(lines)


def _read_docx_text(path: Path) -> str:
    try:
        import docx2txt
    except Exception:
        return ""
    try:
        return docx2txt.process(str(path)) or ""
    except Exception:
        return ""


def read_basis_file(path) -> str:
    """按扩展名读取知识文件为纯文本。不可读一律返回空串。"""
    if not path:
        return ""
    try:
        path = Path(path)
    except TypeError:
        return ""
    if not path.is_file():
        return ""
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        return _read_xlsx_text(path)
    if suffix == ".docx":
        return _read_docx_text(path)
    if suffix in {".md", ".txt", ".csv", ".tsv", ".json", ".py", ".cmd", ".vbs", ".hta"}:
        return _read_text_file(path)
    return _read_text_file(path)


# ---------------------------------------------------------------------------
# 知识库目录树遍历
# ---------------------------------------------------------------------------

def _flatten_folders(tree: Iterable[dict]) -> list[dict]:
    out: list[dict] = []
    for node in tree or []:
        out.append(node)
        out.extend(_flatten_folders(node.get("children") or []))
    return out


def _folder_path(folder: dict, folders_by_id: dict) -> str:
    names: list[str] = []
    current = folder
    while current:
        names.append(str(current.get("name") or ""))
        current = folders_by_id.get(current.get("parent_id"))
    return "/".join(reversed([n for n in names if n]))


def _detect_language(name: str, text: str = "") -> str:
    """判断依据语言：cn / en / both。文件名优先，其次看正文。"""
    lowered = (name or "").lower()
    if any(h in lowered for h in _CN_HINTS):
        return "cn"
    if any(h in lowered for h in _EN_HINTS):
        return "en"
    sample = (text or "")[:4000]
    if not sample:
        return "both"
    chinese = sum(1 for ch in sample if "\u4e00" <= ch <= "\u9fff")
    return "cn" if chinese / max(len(sample), 1) > 0.2 else "en"


def collect_knowledge_files(db) -> list[dict]:
    """遍历知识库目录树，按目录语义给每个文件打上 role。

    返回 [{name, role, folder_path, file_path, language}]。
    只认「写作规范」子树下的规范类目录，其余（资源库/脚本/测试件）不作为审核依据。
    风格指南目录按语言拆成 style_guide_cn / style_guide_en 两个角色。
    """
    try:
        from app.crud.knowledge import get_folder_tree
        tree = get_folder_tree(db, None)
    except Exception:
        return []

    folders = _flatten_folders(tree)
    folders_by_id = {f.get("id"): f for f in folders}

    out: list[dict] = []
    for folder in folders:
        path = _folder_path(folder, folders_by_id)
        if not path.startswith("写作规范"):
            continue
        folder_role = None
        for part in path.split("/"):
            if part in FOLDER_ROLE_MAP:
                folder_role = FOLDER_ROLE_MAP[part]
                break
        if not folder_role:
            continue
        try:
            files = folder.get("files") or []
        except Exception:
            files = []
        for item in files:
            name = str(item.get("name") or item.get("filename") or "")
            if not name:
                continue
            language = _detect_language(name)
            for role in FOLDER_ROLE_TO_ROLES.get(folder_role, ()):
                # 风格指南按语言归属；其余角色不区分语言。
                if role == ROLE_STYLE_GUIDE_CN and language == "en":
                    continue
                if role == ROLE_STYLE_GUIDE_EN and language == "cn":
                    continue
                out.append({
                    "name": name,
                    "role": role,
                    "folder_path": path,
                    "file_path": str(item.get("file_path") or ""),
                    "language": language,
                    # DB 正文快照（上传/编辑时入库）。runtime 知识目录文件级 ACL
                    # 可能拒绝读取物理文件，正文快照是此时唯一可靠的内容来源。
                    "content": item.get("content") or "",
                })
    return out


# ---------------------------------------------------------------------------
# 三级取数
# ---------------------------------------------------------------------------

def _seed_root() -> Path:
    try:
        return repo_seed_dir()
    except Exception:
        return Path("backend/seed/knowledge")


_SEED_NAME_INDEX_CACHE: dict[str, list[str]] | None = None


def _seed_name_index() -> dict[str, list[str]]:
    """seed 仓内「文件名 → 相对路径列表」索引（带进程内缓存）。

    用途：DB 目录树与 seed 目录树存在分叉（DB 沿用旧目录结构，
    seed 已重构）。同一份规范文件在两边的相对路径可能不同，
    故按**文件名**全仓索引兜底，保证 DB 登记的文件能找到 seed 副本。
    """
    global _SEED_NAME_INDEX_CACHE
    if _SEED_NAME_INDEX_CACHE is not None:
        return _SEED_NAME_INDEX_CACHE

    index: dict[str, list[str]] = {}
    root = _seed_root()
    try:
        if root.is_dir():
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                index.setdefault(path.name, []).append(
                    str(path.relative_to(root)).replace("\\", "/")
                )
    except OSError:
        pass
    _SEED_NAME_INDEX_CACHE = index
    return index


def reset_seed_cache() -> None:
    """测试或 seed 内容变更后重置索引缓存。"""
    global _SEED_NAME_INDEX_CACHE
    _SEED_NAME_INDEX_CACHE = None


def _seed_candidates(role: str, name: str) -> list[Path]:
    """seed 仓库副本候选路径：已知相对路径 → 目录语义 → 全仓同名。

    name 为空时只返回该角色的已知相对路径（目录语义与全仓同名都需要文件名，
    无法在无文件名时定位）。
    """
    root = _seed_root()
    cands: list[Path] = []
    for rel in _SEED_ROLE_FILES.get(role, []):
        cands.append(root / rel)
    if not name:
        return cands

    # 目录语义兜底：写作规范/<目录>/<文件名>
    folder_role = ROLE_TO_FOLDER_ROLE.get(role)
    for folder_name, mapped_role in FOLDER_ROLE_MAP.items():
        if mapped_role != folder_role:
            continue
        direct = root / "写作规范" / folder_name / name
        if direct not in cands:
            cands.append(direct)

    # 全仓同名兜底（DB 与 seed 目录树分叉时使用）
    for rel in _seed_name_index().get(name, []):
        candidate = root / rel
        if candidate not in cands:
            cands.append(candidate)
    return cands


def _fallback_dir() -> Path | None:
    raw = os.getenv("REVIEW_WRITING_STANDARDS_DIR") or DEFAULT_FALLBACK_DIR
    path = Path(raw)
    return path if path.is_dir() else None


def _pick_language_entry(entries: list[BasisEntry], language: str) -> BasisEntry:
    """在同角色的多个文件里，按语言挑一份；找不到就用任意一份。"""
    if not entries:
        return BasisEntry(role="")
    if language in ("cn", "en"):
        for entry in entries:
            if entry.language == language:
                return entry
    for entry in entries:
        if entry.language == "both":
            return entry
    return entries[0]


def _truncate_by_structure(text: str, limit: int) -> str:
    """按结构边界（空行分段）截断，尽量不把句子拦腰切断。

    单段超限时**跳过该段继续扫后面的段**，而不是立刻停止——否则
    「开头一个超长段」会把后面所有内容都丢掉（实测 36012 → 1076 字符）。
    若没有任何段能装下，才退回硬截断。
    """
    if limit <= 0 or len(text) <= limit:
        return text
    chunks = re.split(r"\n\s*\n", text)
    out: list[str] = []
    used = 0
    for chunk in chunks:
        if used + len(chunk) + 2 > limit:
            # 单段超限：跳过，继续看后续较小的段
            continue
        out.append(chunk)
        used += len(chunk) + 2
        if used >= limit:
            break
    if out:
        return "\n\n".join(out)
    return text[:limit].rstrip() + "\n…（已截断）"


# 角色化提取：把"方案叙述型"文档压成"判定要点条目"，
# 避免把背景/说明段落灌进 prompt 稀释注意力。
_SKIP_SECTIONS = ("背景", "目标", "现状", "后续", "说明", "前言", "概述")


def _extract_rule_items(text: str, limit: int) -> str:
    """从规则库文档里抽取"小节标题 + 条目"，跳过背景叙述段。

    保留形如 `### 版本记录` 的小节标题与其下的 `- xxx` 条目，
    丢弃 `## 背景` 这类叙述性小节。
    """
    lines = text.split("\n")
    out: list[str] = []
    section = ""
    skipping = False
    for raw in lines:
        line = raw.rstrip()
        if line.startswith("## ") and not line.startswith("### "):
            heading = line[3:].strip()
            skipping = any(heading.startswith(word) for word in _SKIP_SECTIONS)
            if not skipping:
                section = ""
            continue
        if skipping:
            continue
        if line.startswith("### "):
            section = line[4:].strip()
            if len(section) > 30:
                section = ""
            continue
        if line.startswith("- ") or line.startswith("* "):
            item = line.lstrip("-* ").strip()
            if len(item) < 6:
                continue
            out.append(f"- {section}：{item}" if section else f"- {item}")
    if not out:
        return _truncate_by_structure(text, limit)
    result = "\n".join(out)
    return _truncate_by_structure(result, limit)


# 每个角色的正文处理器（None = 原样使用）。
_ROLE_TEXT_PROCESSORS = {
    ROLE_RULE_LIBRARY: _extract_rule_items,
}


def _process_role_text(role: str, text: str, limit: int, apply_budget: bool = True) -> str:
    processor = _ROLE_TEXT_PROCESSORS.get(role)
    if processor is None:
        return _truncate_by_structure(text, limit) if apply_budget else text
    return processor(text, limit)


def load_role_basis(
    role: str,
    db_files: list[dict],
    document_language: str = "both",
    limit: int = 0,
    apply_budget: bool = True,
) -> BasisEntry:
    """取一份指定角色的依据文本（DB 正文 → DB 文件 → seed → 本地兜底）。

    role 为 style_guide_cn / style_guide_en 时，只取对应语言的文件。

    预算按**文件**分配：角色总预算平分给各文件（单文件再按自己的上限封顶），
    避免第一个文件吃掉全部预算、后面的文件完全进不来。

    apply_budget=False 时返回**未截断的完整原文**——供需要解析全文的场景
    （如从知识库抽取替换词库/免报清单/判定规则）使用。
    """
    limit = limit or DEFAULT_ROLE_LIMITS.get(role, 2000)
    want_language = "cn" if role == ROLE_STYLE_GUIDE_CN else ("en" if role == ROLE_STYLE_GUIDE_EN else "")

    candidates = [f for f in db_files if f.get("role") == role]
    if want_language:
        candidates = [
            f for f in candidates
            if f.get("language") == want_language or f.get("language") == "both"
        ]

    entry = _resolve_single(candidates, want_language or document_language, role)
    if entry.is_available:
        if apply_budget:
            entry.text = _apply_role_budget(role, entry, limit)
        else:
            # 完整原文模式：只做角色化加工（条目化），**不截断**
            entry.text = _process_role_text(role, entry.text, limit, apply_budget=False)
        entry.limit = limit
        entry.role = role
        return entry
    return _fallback_entry(role, document_language, limit)


def _apply_role_budget(role: str, entry: BasisEntry, limit: int) -> str:
    """把角色总预算按文件平分，逐文件截断后合并。

    文件数为 0 或只有 1 个时，退回整段截断。
    配额计算已把合并分隔符算在内，合并后不再整体截断——
    否则整体截断会把最后一个文件整段挤掉（"第一个文件吃光预算"的同类问题）。
    """
    files = (entry.extra or {}).get("files") or []
    if len(files) <= 1:
        return _process_role_text(role, entry.text, limit)

    count = len(files)
    separator_cost = 2 * (count - 1)
    per_file = max(300, (limit - separator_cost) // count)

    parts: list[str] = []
    for item in files:
        text = _process_role_text(role, item.get("text") or "", per_file)
        if text:
            parts.append(text)
    merged = "\n\n".join(parts)
    # 防御性收尾：只削尾部，不动文件边界
    if len(merged) > limit:
        merged = merged[:limit].rstrip()
    return merged


def _resolve_single(candidates: list[dict], language: str, role: str) -> BasisEntry:
    """取一个角色的全部候选文件内容并合并。

    取数顺序（每级都是"首个非空胜出"）：
      ① DB 正文快照（`knowledge_files.content`）——上传/编辑时入库，
         不依赖物理文件，是 runtime 知识目录 ACL 受限时唯一可靠来源。
      ② DB 登记的物理文件——文件级 ACL 正常时读到原文。
      ③ 仓库 seed 副本——DB 物理文件读不到时的等效来源（随 git 版本化）。

    **seed 基线始终并入**：DB 目录树与 seed 目录树存在分叉（DB 沿用旧结构），
    DB 里某个角色可能只登记了部分文件，而 seed 里有更完整的规范原文
    （例：DB「审核依据汇总」只有 3 个文件，seed 里有核心的
    `2026历史人工审核意见知识库.md`）。若只取 DB 候选会丢内容。
    同名文件以 DB 为准（用户上传/编辑的版本优先），不同名则合并。

    **预算按文件分配**：每个文件先各自截断到配额，再合并，最后整体再截断。
    若先合并再统一截断，会出现"前一个文件吃掉全部预算、后面的文件完全进不来"。

    每份标注来源，便于回查"这份 prompt 依据到底来自哪个文件"。
    """
    collected: list[tuple[str, str, str]] = []  # (text, source, origin)
    covered_names: set[str] = set()

    def _collect(text: str, source: str, origin: str, name: str = "") -> None:
        if not text:
            return
        collected.append((text, source, origin))
        if name:
            covered_names.add(name)

    ordered = sorted(
        candidates,
        key=lambda f: 0 if f.get("language") == language else (1 if f.get("language") == "both" else 2),
    )
    for cand in ordered:
        cand_name = str(cand.get("name") or "")

        # ① DB 正文快照
        snapshot = str(cand.get("content") or "").strip()
        if snapshot:
            _collect(snapshot, SOURCE_DB_CONTENT, cand_name, cand_name)
            continue

        # ② DB 物理文件
        path = Path(cand.get("file_path") or "")
        text = read_basis_file(path)
        if text:
            _collect(text, SOURCE_KB_FILE, str(path), cand_name)
            continue

        # ③ 仓库 seed 副本（同名）
        for seed_path in _seed_candidates(role, cand_name):
            seed_text = read_basis_file(seed_path)
            if seed_text:
                _collect(seed_text, SOURCE_SEED_REPO, _seed_rel(seed_path), cand_name)
                break

    # seed 基线补漏：DB 未登记但 seed 里有该角色的规范文件，一并并入。
    # 同名文件已被 DB 覆盖则跳过（用户版本优先）。
    for seed_path in _seed_candidates(role, ""):
        seed_name = seed_path.name
        if seed_name in covered_names:
            continue
        seed_text = read_basis_file(seed_path)
        if seed_text:
            _collect(seed_text, SOURCE_SEED_REPO, _seed_rel(seed_path), seed_name)

    if not collected:
        return BasisEntry(role=role)

    return BasisEntry(
        role=role,
        text="\n\n".join(text for text, _, _ in collected),
        source=_merge_source([source for _, source, _ in collected]),
        origin=" | ".join(origin for _, _, origin in collected),
        language=language or "both",
        extra={"files": [{"text": t, "source": s, "origin": o, "chars": len(t)}
                         for t, s, o in collected]},
    )


def _merge_source(sources: list[str]) -> str:
    unique = sorted(set(sources))
    return unique[0] if len(unique) == 1 else "mixed"


def _seed_rel(path: Path) -> str:
    """seed 路径 → 相对仓库 seed 根的相对路径（便于回查）。"""
    root = _seed_root()
    try:
        if path.is_relative_to(root):
            return str(path.relative_to(root)).replace("\\", "/")
    except (ValueError, AttributeError):
        pass
    return str(path).replace("\\", "/")


def _fallback_entry(role: str, document_language: str, limit: int) -> BasisEntry:
    """本地兜底副本（最后一级）。

    复用 writing_standards_fallback.load_fallback_spec_texts()，不另写一份读取逻辑——
    两份实现会随时间漂移（曾导致兜底内容与统一层不一致）。
    """
    try:
        from app.review_engine.writing_standards_fallback import load_fallback_spec_texts
        fallback_texts = load_fallback_spec_texts()
    except Exception:
        fallback_texts = {}

    key_map = {
        ROLE_STYLE_GUIDE_CN: ["cn_style"],
        ROLE_STYLE_GUIDE_EN: ["en_style"],
        ROLE_COMMON_ERRORS: ["common_errors"],
        ROLE_HUMAN_REVIEW_KB: ["human_review_kb"],
    }
    keys = key_map.get(role)
    if not keys:
        return BasisEntry(role=role, language=document_language, limit=limit)

    parts: list[str] = []
    origins: list[str] = []
    for key in keys:
        if key == "style_guide_en" and document_language == "cn":
            continue
        if key == "style_guide_cn" and document_language == "en":
            continue
        text = fallback_texts.get(key) or ""
        if text:
            parts.append(text)
            origins.append(key)
    if not parts:
        return BasisEntry(role=role, language=document_language, limit=limit)
    merged = "\n\n".join(parts)
    return BasisEntry(
        role=role,
        text=_truncate_by_structure(merged, limit),
        source=SOURCE_LOCAL_FALLBACK,
        origin=", ".join(origins),
        language=document_language,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------

DEFAULT_ROLES: tuple[str, ...] = (
    ROLE_STYLE_GUIDE_CN,
    ROLE_STYLE_GUIDE_EN,
    ROLE_COMMON_ERRORS,
    ROLE_HUMAN_REVIEW_KB,
    ROLE_RULE_LIBRARY,
    ROLE_SENTENCE_PATTERN,
    ROLE_CHECKLIST,
)


def load_review_basis(
    db,
    document_language: str = "both",
    document_name: str = "",
    roles: Iterable[str] | None = None,
    apply_budget: bool = True,
) -> dict[str, BasisEntry]:
    """加载全部审核依据（按角色）。

    返回 {role: BasisEntry}。未命中的角色也会出现在结果里（text 为空），
    便于调用方区分"没有"与"没取到"。

    apply_budget=False → 返回未截断的完整原文（供需要解析全文的场景）。
    """
    wanted = list(roles) if roles else list(DEFAULT_ROLES)
    db_files = collect_knowledge_files(db)
    result: dict[str, BasisEntry] = {}
    for role in wanted:
        result[role] = load_role_basis(
            role, db_files, document_language=document_language, apply_budget=apply_budget
        )
    return result


def basis_diagnostics(basis: dict[str, BasisEntry]) -> dict:
    """生成可观测的取数诊断（写进审核 trace / summary）。"""
    return {
        role: {
            "source": entry.source,
            "origin": entry.origin,
            "chars": len(entry.text or ""),
            "available": entry.is_available,
        }
        for role, entry in (basis or {}).items()
    }
