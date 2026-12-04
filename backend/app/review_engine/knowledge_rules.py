"""知识库驱动的审核规则生成器：把知识库正文转成可执行的检测资产。

为什么需要这个
--------------
知识库是**动态更新**的：园园往「写作规范 / 审核依据汇总」里新增或修订规范后，
审核应当**立即**用上，不需要改代码、不需要跑脚本。

但现状是：
  - 拼写词典 2702 条**硬编码在 `spell_checker.py` 的 Python 字典里**
  - 免报清单只在本地 memory/skill 里（`local_audit_precedents.py`），
    知识库里那份 32 条权威免报清单**完全没接入**
  - 27 条判定规则（R-A1…R-I1）**一条都没变成可执行检测**，
    只作为文本塞进 prompt，模型自由发挥

本模块把知识库正文解析成三类结构化资产，运行时动态读取：
  ① 替换对照词库 → 拼写错词词典（错误写法 → 标准写法 + 溯源）
  ② 免报清单 → 豁免规则（命中即不报）
  ③ 判定规则 → 规则元数据（规则号 / 标题 / 级别 / 触发条件 / 例外）

所有解析结果带**缓存 + 内容指纹**：知识库内容变了 → 指纹变 → 自动重解析，
调用方无需做任何事。这是「动态更新」的落地方式。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from app.review_engine.knowledge_basis import (
    ROLE_HUMAN_REVIEW_KB,
    load_review_basis,
)

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass
class TypoEntry:
    """一条替换对照词（错误写法 → 标准写法）。"""

    wrong: str
    correct: str
    language: str = "en"      # cn / en
    source: str = ""         # 溯源（文档号 + 页码）
    source_docs: list[str] = field(default_factory=list)  # 溯源文档号列表
    # 溯源页码（PDF 物理页序，从 1 起）——按「文档号 → 页码」分组。
    # 划词证据是**页级**的：`表示该→表明` 溯源 H-020-001181-00 p11，
    # 人工标的是该文档 p11 图形符号说明表里那一行；该文档 p74 的
    # 「表示该」是 SJ/T 11364 环保标识的**法定标准原文**，不能报。
    # 文档级绑定挡不住这种情况，必须落到页级。
    source_pages: dict[str, list[int]] = field(default_factory=dict)
    # 该对照是否被知识库标注为「上下文依赖（术语选择）」——
    # 知识库 § R-B2 明确列出这类词「只有在人工明确指出该处上下文时
    # 才可替换；同词在其他语境可能是正确用法」，故不进错别字检测通道。
    context_dependent: bool = False

    @property
    def key(self) -> str:
        return self.wrong.lower()


@dataclass
class ExemptionEntry:
    """一条免报规则。"""

    label: str                # 免报情形
    precedent: str = ""       # 人工先例原文
    count: int = 0            # 人工意见条数
    keywords: list[str] = field(default_factory=list)  # 命中关键词


@dataclass
class TermPair:
    """一条术语统一对照（原写法 → 建议写法），非拼写错误。"""

    original: str
    preferred: str
    note: str = ""
    source: str = ""


@dataclass
class ExemptWord:
    """一个具体免报词（平台命中但人工判为不必改）。"""

    word: str
    reason: str = ""


@dataclass
class RuleEntry:
    """一条判定规则（元数据，不含正文，供检索与引用）。"""

    rule_no: str              # R-A1
    title: str                # 数值与单位之间必须有空格
    severity: str = ""        # 必报·低 → low
    category: str = ""        # A / B / C ...
    trigger: str = ""         # 触发条件
    exception: str = ""       # 例外条件
    fix: str = ""             # 修改建议


@dataclass
class KnowledgeAssets:
    """从知识库解析出的全部可执行资产。"""

    typos: list[TypoEntry] = field(default_factory=list)
    term_pairs: list[TermPair] = field(default_factory=list)
    exempt_words: list[ExemptWord] = field(default_factory=list)
    exemptions: list[ExemptionEntry] = field(default_factory=list)
    rules: list[RuleEntry] = field(default_factory=list)
    fingerprint: str = ""
    source_role: str = ""

    @property
    def typo_map(self) -> dict[str, TypoEntry]:
        return {t.key: t for t in self.typos}

    def summary(self) -> dict:
        return {
            "fingerprint": self.fingerprint,
            "typos": len(self.typos),
            "term_pairs": len(self.term_pairs),
            "exempt_words": len(self.exempt_words),
            "exemptions": len(self.exemptions),
            "rules": len(self.rules),
        }


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

# 规则号 → 类别字母（R-A1 → A）
_RULE_NO_RE = re.compile(r"R-([A-Z])(\d+)")
# 级别：【必报·低/中】 【必报·中/严重】 【必报·流程要求】 【必报·待裁定】
_SEVERITY_RE = re.compile(r"【[^】]*?·\s*([^】/]+?)(?:/[^】]*)?】")
# 表格行：| 错误写法 | 标准写法 | 来源 |
_MD_ROW_RE = re.compile(r"^\|(.+)\|\s*$")


def _split_md_row(line: str) -> list[str]:
    m = _MD_ROW_RE.match(line.strip())
    if not m:
        return []
    return [cell.strip() for cell in m.group(1).split("|")]


def _clean_cell(text: str) -> str:
    """清洗表格单元格：剥 markdown 强调/反引号、去掉尾随星号。"""
    out = (text or "").strip()
    out = out.replace("`", "")
    # **粗体** → 粗体
    while out.startswith("**") and out.endswith("**") and len(out) > 4:
        out = out[2:-2].strip()
    while out.startswith("*") and out.endswith("*") and len(out) > 2:
        out = out[1:-1].strip()
    return out.strip(" ⚠")


def _is_chinese(text: str) -> bool:
    if not text:
        return False
    chinese = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return chinese / max(len(text), 1) > 0.3


# ---------------------------------------------------------------------------
# 表类型识别（按表头语义，不按章节号 —— 章节号会变，表头语义稳定）
# ---------------------------------------------------------------------------

# 表头 → 表类型
_TABLE_KIND_TYPO = "typo"              # 错误写法 | 标准写法 | 来源
_TABLE_KIND_TERM = "term"              # 原写法 | 建议写法 | 说明
_TABLE_KIND_EXEMPT_WORD = "exempt_word"  # 词 | 人工原话
_TABLE_KIND_EXEMPT = "exempt"          # # | 免报情形 | 人工先例 | 条数

_TYPO_HEADER_HINTS = ("错误写法", "错误词", "错别字")
_TERM_HEADER_HINTS = ("原写法", "现写法", "当前写法")
_PREFERRED_HEADER_HINTS = ("标准写法", "建议写法", "正确写法", "推荐写法")
_EXEMPT_WORD_HEADER_HINTS = ("词", "词语")


def _classify_table(header_cells: list[str]) -> str:
    """按表头语义判定表类型。无法判定返回空串（该表不参与资产抽取）。"""
    if not header_cells:
        return ""
    first = _clean_cell(header_cells[0])
    second = _clean_cell(header_cells[1]) if len(header_cells) > 1 else ""

    # 免报情形表：首列是序号或"免报情形"
    if first == "免报情形" or first == "#":
        return _TABLE_KIND_EXEMPT
    # 免报词表：首列是"词"，第二列是"人工原话"
    if first in _EXEMPT_WORD_HEADER_HINTS and "人工" in second:
        return _TABLE_KIND_EXEMPT_WORD
    # 错别字表：首列"错误写法" + 第二列"标准写法"
    if any(h in first for h in _TYPO_HEADER_HINTS) and any(
        h in second for h in _PREFERRED_HEADER_HINTS
    ):
        return _TABLE_KIND_TYPO
    # 术语统一表：首列"原写法" + 第二列"建议写法"
    if any(h in first for h in _TERM_HEADER_HINTS) and any(
        h in second for h in _PREFERRED_HEADER_HINTS
    ):
        return _TABLE_KIND_TERM
    return ""


def _iter_tables(text: str):
    """遍历正文里所有 markdown 表格。

    产出 (表类型, 行列表)。表头行跳过分隔行后即数据行。
    分隔行（`|---|---|`）不计入。
    """
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line.startswith("|"):
            i += 1
            continue
        # 收集表头
        header = _split_md_row(line)
        if not header or len(header) < 2:
            i += 1
            continue
        if all(set(c) <= set("-: ") for c in header):
            i += 1
            continue
        kind = _classify_table(header)
        if not kind:
            i += 1
            continue
        # 收集数据行
        rows: list[list[str]] = []
        j = i + 1
        while j < len(lines):
            nxt = lines[j].strip()
            if not nxt.startswith("|"):
                break
            cells = _split_md_row(nxt)
            if not cells or all(set(c) <= set("-: ") for c in cells):
                j += 1
                continue
            rows.append(cells)
            j += 1
        yield kind, rows
        i = j


def _pick_sourcing_cell(cells: list[str]) -> str:
    """从数据行里挑出**真正带划词证据**的那一列。

    知识库里错词表有两种列结构，溯源列位置不同：

      | 错误写法 | 正确写法 | 来源 |                    ← 附录表 12.1
      | 错误写法 | 正确写法 | 证据等级 | 来源 |              ← R-B2 权威表

    ⚠️ 曾固定读 `cells[2]`，在 R-B2 表上读到的是「A」/「A·划词」这种
    **证据等级**而不是溯源 → `_has_sourcing` 判否 → **整张权威表被丢弃**，
    实际生效的是附录表。后果：R-B2 标 `涡漩` 在 p59/p61，附录表只标 p59
    → 权威表的 p61 证据丢失（实测：修正后 source_pages 从
    `{000876: [59]}` 变为 `{000876: [59, 61]}`）。

    改为**扫描第 3 列及之后，取第一个含划词证据的列**。这样两种表结构
    都能取到真正的溯源列，且不依赖列序假设。
    """
    for raw in cells[2:]:
        cell = _clean_cell(raw)
        if cell and _has_sourcing(cell):
            return cell
    return ""


def parse_replacement_pairs(text: str, context_dependent: set[str] | None = None) -> list[TypoEntry]:
    """抽取「错误写法 → 标准写法」错词对照。

    **只认表头语义为「错误写法 | 标准写法」的表**，且要求**某列**带
    划词证据（来源含文档号 `H-020-xxxxxx-xx` 或页码 `pNN`）。
    无溯源的条目不进检测——凭"看起来像错词"猜出来的对照会造成误报。

    `context_dependent` 是知识库 § R-B2 标注的「上下文依赖（术语选择）」
    词集合：这些词即使形态上像错别字，也**不能**当错别字报
    （`操作平台`→`操作台` 是术语选择，不是错别字），只标 context_dependent
    供调用方区分。
    """
    out: list[TypoEntry] = []
    index: dict[str, TypoEntry] = {}
    context_dependent = context_dependent or set()
    for kind, rows in _iter_tables(text):
        if kind != _TABLE_KIND_TYPO:
            continue
        for cells in rows:
            if len(cells) < 2:
                continue
            wrong = _clean_cell(cells[0])
            correct = _clean_cell(cells[1])
            source = _pick_sourcing_cell(cells)
            if not wrong or not correct:
                continue
            # 必须有划词证据
            if not _has_sourcing(source):
                continue
            if set(wrong) <= set("-: ") or set(correct) <= set("-: "):
                continue
            if len(wrong) > 24 or len(correct) > 40:
                continue
            if " " in wrong or " " in correct:
                continue
            # 语言属性必须一致：中文错词对中文正词，英文错词对英文正词
            if _is_chinese(wrong) != _is_chinese(correct):
                continue
            if wrong.lower() == correct.lower():
                continue
            key = wrong.lower()
            existing = index.get(key)
            if existing is not None:
                # 同一错词在权威表与附录表各出现一次 → **合并溯源证据**，
                # 不能「首次出现胜出」把后来的页码丢掉。
                # 实测：`涡漩` 在 R-B2 标 p59/p61、附录表标 p59，
                # 合并后 source_pages = {000876: [59, 61], 000619: [26]}。
                _merge_sourcing(existing, source)
                continue
            entry = TypoEntry(
                wrong=wrong,
                correct=correct,
                language="cn" if _is_chinese(wrong) else "en",
                source=source,
                source_docs=_extract_source_docs(source),
                source_pages=_extract_source_pages(source),
                context_dependent=key in context_dependent,
            )
            index[key] = entry
            out.append(entry)
    return out


def _merge_sourcing(entry: TypoEntry, source: str) -> None:
    """把另一条同 key 记录的溯源证据并进已有条目。"""
    for doc in _extract_source_docs(source):
        if doc not in entry.source_docs:
            entry.source_docs.append(doc)
    for doc, pages in _extract_source_pages(source).items():
        target = entry.source_pages.setdefault(doc, [])
        for page in pages:
            if page not in target:
                target.append(page)


_DOC_NO_RE = re.compile(r"H-\d{3}-\d{6}-\d{2}")


# 「上下文依赖（不可无条件替换）」清单所在行。
# 知识库 § R-B2 用这张表把**错别字**与**术语选择**分开：
#   `展示`→`显示`、`清洗液`→`清洁剂`、`操作平台`→`操作台` 等属于
#   「术语选择」——「只有在人工明确指出该处上下文时才可替换；
#     同词在其他语境可能是正确用法」。
# 这些词虽然也出现在词库溯源表里，但**不能**当错别字报：
# 实测「操作平台」在 jieba 里被切成「操作」+「平台」，形态判据会认为
# 它"不是正常构词"，从而把术语选择误报成错别字。
_CONTEXT_DEPENDENT_RE = re.compile(r"\*\*上下文依赖[^*]*\*\*\s*\|(.*)\|")


def parse_context_dependent_words(text: str) -> set[str]:
    """抽取知识库标注为「上下文依赖（不可无条件替换）」的词。

    返回小写词集合。命中这些词的对照**不进错别字检测通道**，
    只能由 AI 层结合当前上下文判断（知识库 § R-B2 的裁定）。

    解析策略：定位含「上下文依赖」表头的行 → 取该行最后一列（内容列）
    → 抽出所有反引号包裹的词 → 再把 `X`/`Y` 斜杠并列形式拆开。
    """
    out: set[str] = set()
    for line in text.split("\n"):
        if "上下文依赖" not in line:
            continue
        # 取该行 `|` 分隔后的内容部分（跳过首列的标签）
        parts = [p for p in line.split("|") if p.strip()]
        if not parts:
            continue
        content = parts[-1] if len(parts) >= 2 else ""
        for token in re.findall(r"`([^`]+)`", content):
            token = token.strip()
            if not token:
                continue
            # `试剂槽`/`试剂盒` → 两个词；`耗材`/`试剂` → 两个词
            for piece in re.split(r"/|、|→", token):
                piece = piece.strip().strip("`").strip()
                if not piece or len(piece) > 12:
                    continue
                # 去掉 `X`→`Y` 对照中的箭头后部分，只取**左侧**的原写法
                if "→" in piece:
                    piece = piece.split("→")[0].strip()
                if not piece:
                    continue
                out.add(piece.lower())
    return out


def _extract_source_docs(source: str) -> list[str]:
    """从溯源列提取文档号列表（如 `cyy H-020-001370-00 p40` → ['H-020-001370-00']）。"""
    if not source:
        return []
    seen: list[str] = []
    for match in _DOC_NO_RE.findall(source):
        if match not in seen:
            seen.append(match)
    return seen


def _extract_source_pages(source: str) -> dict[str, list[int]]:
    """从溯源列提取「文档号 → 页码列表」。

    溯源写法有三种，都要认：
      · `cyy H-020-001370-00 p40`              —— 单文档单页
      · `ivy H-020-000876-00 p59/p61`          —— 单文档多页
      · `ivy H-020-000876-00 p59；joe H-020-000619-00 p26` —— 多文档各带页码

    页码一律按 **PDF 物理页序**（从 1 起）解释。已实测校验：
      · H-020-000876-00 的「涡漩」标注 p59/p61 → PDF 物理 p59/p61 确有
      · H-020-000876-00 的「即刻置」标注 p65    → PDF 物理 p65 确有
      · H-020-001249-00 的「consumbles」标注 p14 → PDF 物理 p14 确有
      · H-020-001249-00 的「T-Regent」标注 p27  → PDF 物理 p27 确有
      · H-020-001181-00 的「表示该」标注 p11    → PDF 物理 p11 确有
    （不是印刷页码——1181 的物理 p11 印刷页码是 4。）
    """
    if not source:
        return {}
    out: dict[str, list[int]] = {}
    # 逐段扫描「文档号 … 页码」：页码跟在文档号后面，中间隔 0~3 个分页符
    for seg in re.split(r"[；;、]", source):
        if not seg:
            continue
        doc_match = _DOC_NO_RE.search(seg)
        if not doc_match:
            continue
        doc_no = doc_match.group(0)
        tail = seg[doc_match.end():]
        pages: list[int] = []
        for p_match in re.finditer(r"p(\d{1,3})", tail):
            page = int(p_match.group(1))
            if page > 0 and page not in pages:
                pages.append(page)
        if not pages:
            continue
        out.setdefault(doc_no, [])
        for page in pages:
            if page not in out[doc_no]:
                out[doc_no].append(page)
    return out


def _has_sourcing(source: str) -> bool:
    """判断来源列是否含划词证据（文档号 H-020-xxxxxxxx-xx 或页码 pNN）。"""
    if not source:
        return False
    if re.search(r"H-\d{3}-\d{6}-\d{2}", source):
        return True
    if re.search(r"\bp\d{1,3}\b", source):
        return True
    return False


def parse_term_pairs(text: str) -> list[TermPair]:
    """抽取「原写法 → 建议写法」术语统一对照（非拼写错误）。"""
    out: list[TermPair] = []
    seen: set[str] = set()
    for kind, rows in _iter_tables(text):
        if kind != _TABLE_KIND_TERM:
            continue
        for cells in rows:
            if len(cells) < 2:
                continue
            original = _clean_cell(cells[0])
            preferred = _clean_cell(cells[1])
            if not original or not preferred:
                continue
            if "二选一" in preferred:
                # 「A / B → 二选一」：是候选项提示，不是确定映射，跳过
                continue
            if original.lower() == preferred.lower():
                continue
            key = original.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(TermPair(
                original=original,
                preferred=preferred,
                note=_clean_cell(cells[2]) if len(cells) > 2 else "",
            ))
    return out


def parse_exempt_words(text: str) -> list[ExemptWord]:
    """抽取「免报词」——平台命中但人工判为不必改的具体词。"""
    out: list[ExemptWord] = []
    seen: set[str] = set()
    for kind, rows in _iter_tables(text):
        if kind != _TABLE_KIND_EXEMPT_WORD:
            continue
        for cells in rows:
            if len(cells) < 1:
                continue
            word = _clean_cell(cells[0])
            if not word or word in ("词", "词语"):
                continue
            reason = _clean_cell(cells[1]) if len(cells) > 1 else ""
            key = word.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(ExemptWord(word=word, reason=reason))
    return out


def parse_exemptions(text: str) -> list[ExemptionEntry]:
    """抽取免报规则。

    **严格隔离**：只取表头语义为「免报情形 | 人工先例 | 条数」的表里的行。

    知识库里另有两节明确写着「应走待裁定」「实为必改（不得当免报）」——
    那是**反向清单**（这些情形必须报），一旦混入免报会让平台漏报真问题，
    是本模块最危险的失效模式。这两节的内容**表头语义与免报表不同**
    （首列是「待裁定情形」「实为必改」），因此按表头识别天然隔离。
    """
    out: list[ExemptionEntry] = []
    seen: set[str] = set()

    for kind, rows in _iter_tables(text):
        if kind != _TABLE_KIND_EXEMPT:
            continue
        for cells in rows:
            if len(cells) < 2:
                continue
            label = ""
            precedent = ""
            count = 0
            # 表结构：| # | 免报情形 | 人工先例（原文） | 条数 |
            if cells[0].isdigit() and len(cells) >= 3:
                label, precedent = cells[1], cells[2]
                if len(cells) >= 4 and cells[3].isdigit():
                    count = int(cells[3])
            else:
                label, precedent = cells[0], cells[1]
                if len(cells) >= 3 and cells[2].isdigit():
                    count = int(cells[2])
            label = _clean_cell(label)
            precedent = _clean_cell(precedent)
            if not label or label in ("免报情形", "#"):
                continue
            # 兜底：明显不是免报的表述一律排除。
            # 第 11 项「功能语义误用须改正而非不报」虽列在免报表里，
            # 但其先例都带必改动词，属必改——不能当免报用。
            if ("待裁定" in label or "必改" in label or "不得当免报" in label
                    or "而非不报" in label or "须改正" in label):
                continue
            key = label
            if key in seen:
                continue
            seen.add(key)
            out.append(ExemptionEntry(
                label=label,
                precedent=precedent,
                count=count,
                keywords=_extract_keywords(label),
            ))
    return out


def _extract_keywords(label: str) -> list[str]:
    """从免报情形描述里抽可匹配的关键词（去掉修饰词，留核心词）。"""
    cleaned = re.sub(r"[（(].*?[)）]", "", label)
    cleaned = re.sub(r"^\d+[.、]\s*", "", cleaned)
    parts = re.split(r"[、，,；;：:]", cleaned)
    keywords: list[str] = []
    for part in parts:
        part = part.strip()
        if len(part) < 2 or len(part) > 20:
            continue
        keywords.append(part)
    return keywords[:5]


def parse_rules(text: str) -> list[RuleEntry]:
    """从知识库抽取 `### R-xxx　标题　【必报·级别】` 形式的判定规则。"""
    out: list[RuleEntry] = []
    lines = text.split("\n")
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line.startswith("### "):
            continue
        body = line[4:].strip()
        m = _RULE_NO_RE.match(body)
        if not m:
            continue
        rule_no = f"R-{m.group(1)}{m.group(2)}"
        # 去掉规则号后的全角空格
        title = body[m.end():].strip()
        severity = ""
        sev_m = _SEVERITY_RE.search(title)
        if sev_m:
            severity = sev_m.group(1).strip()
            title = title[:sev_m.start()].strip()
        title = title.strip("　 \t")
        if not title:
            continue

        trigger = ""
        exception = ""
        fix = ""
        for follow in lines[i + 1:i + 14]:
            f = follow.strip()
            if f.startswith("### ") or f.startswith("## "):
                break
            if "触发条件" in f and "|" in f:
                cells = _split_md_row(f)
                if len(cells) >= 2:
                    trigger = cells[1]
            elif "例外条件" in f and "|" in f:
                cells = _split_md_row(f)
                if len(cells) >= 2:
                    exception = cells[1]
            elif "修改建议" in f and "|" in f:
                cells = _split_md_row(f)
                if len(cells) >= 2:
                    fix = cells[1]

        out.append(RuleEntry(
            rule_no=rule_no,
            title=title,
            severity=severity,
            category=m.group(1),
            trigger=trigger,
            exception=exception,
            fix=fix,
        ))
    return out


# ---------------------------------------------------------------------------
# 动态加载（带内容指纹缓存）
# ---------------------------------------------------------------------------

_ASSETS_CACHE: KnowledgeAssets | None = None
_ASSETS_FINGERPRINT: str = ""


def _fingerprint(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


def load_knowledge_assets(db=None, force: bool = False) -> KnowledgeAssets:
    """从知识库加载全部可执行资产。

    **动态更新机制**：缓存以「知识库正文指纹」为键。知识库内容一变
    （园园在平台上改了规范），指纹随之改变，下次调用自动重解析。
    调用方不需要做任何事，也不需要重启服务。
    """
    global _ASSETS_CACHE, _ASSETS_FINGERPRINT

    if db is None:
        try:
            from app.database import SessionLocal
            db = SessionLocal()
            owns_session = True
        except Exception:
            return KnowledgeAssets()
    else:
        owns_session = False

    try:
        # 解析需要**完整原文**（§ 十一免报清单 / § 十二词库 在文件尾部，
        # 走 prompt 预算会被截断掉），故 apply_budget=False。
        basis = load_review_basis(db, document_language="both", apply_budget=False)
        entry = basis.get(ROLE_HUMAN_REVIEW_KB)
        text = (entry.text if entry else "") or ""
        if not text:
            return KnowledgeAssets()

        fingerprint = _fingerprint(text)
        if not force and _ASSETS_CACHE is not None and _ASSETS_FINGERPRINT == fingerprint:
            return _ASSETS_CACHE

        assets = KnowledgeAssets(
            typos=parse_replacement_pairs(text, parse_context_dependent_words(text)),
            term_pairs=parse_term_pairs(text),
            exempt_words=parse_exempt_words(text),
            exemptions=parse_exemptions(text),
            rules=parse_rules(text),
            fingerprint=fingerprint,
            source_role=ROLE_HUMAN_REVIEW_KB,
        )
        _ASSETS_CACHE = assets
        _ASSETS_FINGERPRINT = fingerprint
        return assets
    finally:
        if owns_session:
            try:
                db.close()
            except Exception:
                pass


def reset_assets_cache() -> None:
    """测试用：清空缓存。"""
    global _ASSETS_CACHE, _ASSETS_FINGERPRINT
    _ASSETS_CACHE = None
    _ASSETS_FINGERPRINT = ""


# ---------------------------------------------------------------------------
# 消费方便捷接口
# ---------------------------------------------------------------------------


def get_typo_map(db=None) -> dict[str, TypoEntry]:
    """错词 → 标准写法（供拼写检查动态注入）。"""
    return load_knowledge_assets(db).typo_map


def get_exemption_keywords(db=None) -> list[str]:
    """免报关键词全集（供 issue 过滤层使用）。"""
    assets = load_knowledge_assets(db)
    out: list[str] = []
    for item in assets.exemptions:
        out.extend(item.keywords)
    return out


def get_rule_entries(db=None) -> list[RuleEntry]:
    """判定规则元数据。"""
    return load_knowledge_assets(db).rules


def render_assets_digest(db=None, max_chars: int = 1200) -> str:
    """把资产渲染成一段可注入 prompt 的摘要（给 AI 判定用）。

    只给「结构化判定要点」，不给原文长篇——避免稀释注意力。
    """
    assets = load_knowledge_assets(db)
    if not (assets.typos or assets.exemptions or assets.rules):
        return ""

    lines: list[str] = []
    if assets.typos:
        pairs = "；".join(f"{t.wrong}→{t.correct}" for t in assets.typos[:40])
        lines.append(f"【已溯源错词对照（共 {len(assets.typos)} 条，示例）】{pairs}")
    if assets.exemptions:
        items = "；".join(e.label for e in assets.exemptions[:15])
        lines.append(f"【免报情形（共 {len(assets.exemptions)} 类，命中即不报）】{items}")
    if assets.rules:
        items = "；".join(f"{r.rule_no} {r.title}" for r in assets.rules[:30])
        lines.append(f"【判定规则清单（共 {len(assets.rules)} 条）】{items}")
    return "\n".join(lines)[:max_chars]


def render_exemption_section(db=None, max_chars: int = 2000) -> str:
    """渲染「人工已裁定不需改」清单，连人工先例原文一起给 AI。

    与 `render_assets_digest` 的区别：这里给**先例原文**，让 AI 能看到
    「人工当时看到的是什么、判了什么」，而不是只看到一个抽象标签。
    先例原文是知识库里最硬的依据——它把判断从"模型自己猜"变成
    "照人工的判例做"。
    """
    assets = load_knowledge_assets(db)
    if not assets.exemptions:
        return ""

    lines: list[str] = [
        "【人工已裁定「不需要改」的情形——命中即不得上报】",
        "以下情形是人工审核员在既往文档中明确裁定为「不必改 / 平台误报」的，"
        "并附了当时的原文先例。遇到与先例同型的问题，直接不报。",
    ]
    for entry in assets.exemptions:
        count = f"（人工意见 {entry.count} 条）" if entry.count else ""
        precedent = entry.precedent.strip()
        line = f"· {entry.label}{count}"
        if precedent:
            line += f"\n    人工先例：{precedent[:180]}"
        lines.append(line)

    if assets.exempt_words:
        words = "、".join(w.word for w in assets.exempt_words[:20])
        lines.append(
            f"\n【免报词（平台拼写检查命中但人工判为不必改）】{words}\n"
            "这些词不得作为拼写错误上报。"
        )
    return "\n".join(lines)[:max_chars]


def render_rules_section(db=None, max_chars: int = 3600) -> str:
    """渲染判定规则清单（规则号 + 标题 + 级别 + 触发条件 + 例外）。

    带**例外条件**是关键——人工规则的价值往往在"什么情况下不适用"。
    只给标题会让模型把规则当成绝对律（例如"数值与单位间必须有空格"
    对"2 ℃ to 8 ℃"这类写法并不适用）。

    **预算按规则分配，不做整体硬截断**：整体截断会把最后几条规则整条丢掉
    （实测 R-I1「人工明示待确认」被切掉，R-J1 的例外被切一半）——
    而被切掉的往往正是防误报边界和"待裁定"这类最该给模型看的规则。
    这里改为：先给每条规则保底额度（标题+级别+触发），再按剩余额度
    补例外内容，优先级低的先舍弃。
    """
    assets = load_knowledge_assets(db)
    if not assets.rules:
        return ""

    header = [
        "【人工审核判定规则清单】",
        "以下规则来自人工审核意见归纳，每条含级别、触发条件与例外条件。"
        "判定时先看触发条件是否命中，再看例外条件是否适用；两者都要过。",
    ]
    header_len = sum(len(h) + 1 for h in header)

    # 每条规则渲染成两段：核心（规则号+标题+级别+触发）与补充（例外）
    cores: list[str] = []
    extras: list[str] = []
    for rule in assets.rules:
        head = f"· {rule.rule_no} {rule.title}"
        if rule.severity:
            head += f"【{rule.severity}】"
        core = head
        if rule.trigger:
            core += f"\n    触发：{rule.trigger[:160]}"
        cores.append(core)
        extras.append(f"\n    例外：{rule.exception[:160]}" if rule.exception else "")

    # 预算分配：**先保证每条规则的核心，再按剩余额度补例外**。
    # 例外只补能完整放下的条目——宁可少一条例外，也不放半条
    # （半条例外比没有例外更危险：模型会以为规则没有边界）。
    used = header_len + sum(len(c) + 1 for c in cores)
    remaining = max_chars - used

    kept_extras: list[str] = []
    if remaining > 0:
        for extra in extras:
            if not extra:
                continue
            cost = len(extra) + 1
            if cost > remaining:
                continue
            remaining -= cost
            kept_extras.append(extra)

    lines = list(header)
    extra_idx = 0
    for core, extra in zip(cores, extras):
        lines.append(core)
        if extra and extra_idx < len(kept_extras) and kept_extras[extra_idx] == extra:
            lines.append(extra)
            extra_idx += 1

    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n…（规则清单已截断）"
    return text


def render_typo_section(db=None, max_chars: int = 1600) -> str:
    """渲染「已溯源错词对照」，供 AI 判定用。

    与确定性通道（`knowledge_typo_rules`）分工：

      · **确定性通道**：英文非词典词（`Pirmer`/`Mangement`/`teh`）直接报——
        词典已证明其错，零误报风险；本身是合法词的与中文错别字要求
        **溯源文档绑定**，避免跨文档把用词习惯当错误。
      · **AI 通道**（本函数）：把对照与**划词证据**给模型，由模型结合
        当前文档的上下文判断是否同型。对**新文档**同样有效——这才是
        知识库动态更新的价值所在。

    因此本函数必须明确写清「证据来自其他文档，需自行判断是否同型」，
    否则模型会把别的文档的错字硬套到当前文档上（这正是 few-shot
    通道实测稳定 −3 条的机制）。
    """
    assets = load_knowledge_assets(db)
    if not assets.typos:
        return ""

    cn = [t for t in assets.typos if t.language == "cn"]
    en = [t for t in assets.typos if t.language == "en"]
    lines = [
        "【已溯源错词对照（人工划词确认过，供判定参考）】",
        "以下错误写法是人工在**既往文档**中划词确认的。",
        "**证据属于别的文档**——只有当当前文档的语境与先例确实同型时才算错；",
        "同一写法在别的语境下可能完全正确，不得照搬。",
    ]
    if en:
        items = "；".join(f"{t.wrong}→{t.correct}" for t in en[:22])
        lines.append(f"英文（{len(en)} 条）：{items}")
    if cn:
        items = "；".join(f"{t.wrong}→{t.correct}" for t in cn[:16])
        lines.append(f"中文（{len(cn)} 条）：{items}")
    return "\n".join(lines)[:max_chars]


def render_term_pairs_section(db=None, max_chars: int = 800) -> str:
    """渲染术语统一对照（原文库里的「原写法 → 建议写法」）。

    这类是**术语统一**不是拼写错误，判定条件是"文档内两种写法混用"，
    与错词检测的共现判据一致。
    """
    assets = load_knowledge_assets(db)
    if not assets.term_pairs:
        return ""
    items = "；".join(
        f"{p.original}→{p.preferred}" + (f"（{p.note}）" if p.note else "")
        for p in assets.term_pairs[:20]
    )
    return (
        f"【术语统一对照（人工已确认的统一写法，共 {len(assets.term_pairs)} 组）】\n"
        f"{items}\n"
        "仅当文档中两种写法混用时才报；文档只出现一种写法时不报。"
    )[:max_chars]
