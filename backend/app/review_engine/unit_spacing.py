"""数值-单位写法一致性检查（DET-SPACE 系列）。

为什么单独成文件：
1) `℃`(U+2103) 与 `°C`(U+2100 + 'C') 在视觉上几乎相同，但码位不同。
   NFKC 归一化会把 U+2103 展开成 `°C`，因此**任何只写 `℃` 的正则，
   在归一化文本上必然 100% 漏检**。本模块的匹配式一律同时覆盖两种码位。
2) 「数字与单位之间必须有空格」不是通用规则：`5%`、`10^6L`、`1M`、`0V`
   紧贴才是正确写法。只按「紧贴即报错」实现会产生大量误报，故本模块
   只上报**同一文档内同一部件单位写法不一致**这一确定性事实。
"""

from __future__ import annotations

import json
import os
import re


# 单位写法变体：同一物理单位在正文中的不同书写。
# key 是归一化后的「单位身份」，value 是允许的书写形态（正则片段）。
_UNIT_FORMS: dict[str, str] = {
    "degc": r"(?:℃|°\s*C)",
    "degf": r"℉",
    "celsius": r"Celsius",
    "percent": r"%",
    "microlitre": r"(?:μL|µL|uL)",
    "millilitre": r"mL",
    "rpm": r"rpm",
}

# 数值后紧跟单位、但缺少空格的形态。
# 注意排除 %（百分号紧贴是正确写法）与数量级前缀（M/m/u/k/n/μ）。
_NUM_UNIT_NOSPACE_RE = re.compile(
    r"(?<=\d)"
    r"(?:"
    r"℃|°\s*C"
    r"|mL|mg|ng|kg|μL|µL|uL|nm|μg|µg|mm|cm|km|μm|µm"
    r"|rpm|min|sec|Hz|kHz|mA|kV|bar|psi"
    r")"
)


from app.review_engine.issue_position_utils import (
    encode_position as _encode_position,
    page_at as _page_at,
    build_context as _build_context,
)


def _context(text: str, start: int, end: int, radius: int = 60) -> str:
    return _build_context(text, start, end, radius)


def _issue(rule, text, start, end, original, description, suggestion, *, chapter=""):
    return {
        "severity": "general",
        "category": "数值与单位写法",
        "rule": rule,
        "chapter": chapter,
        "original_text": original,
        "context": _context(text, start, end),
        "suggestion": suggestion,
        "description": description,
        "audit_basis": "数值与单位书写规范",
        "confidence": 82,
        "source": "rule",
        "status": "pending",
        "position": _encode_position(start, end, page=_page_at(text, start), area="正文"),
    }


def check_unit_consistency(text: str, *, parsed: bool = True) -> list[dict]:
    """同一文档内数值-单位写法不一致时上报（DET-SPACE-UNIT）。

    只报可确定性判定的两类：
    1. 温度单位码位混用（`℃` 与 `°C` 并存）；
    2. 同一单位的不同书写形式并存（如 `μL` 与 `uL`、`℃` 与 `Celsius`）。
    """
    source = str(text or "")
    if not parsed or not source.strip():
        return []

    issues = []

    # --- 1) 温度单位码位混用 -------------------------------------------
    # 必须在原始文本上统计，不能用 NFKC 归一化后的文本：归一化会抹平差异。
    single = len(re.findall(r"℃", source))
    degree = len(re.findall(r"°\s*C", source))
    if single and degree:
        majority = "℃" if single >= degree else "°C"
        other = "°C" if majority == "℃" else "℃"
        for match in re.finditer(r"℃" if other == "℃" else r"°\s*C", source):
            issues.append(_issue(
                "DET-SPACE-UNIT", source, match.start(), match.end(), match.group(0),
                f"全文温度单位混用：`℃` 出现 {single} 次，`°C` 出现 {degree} 次。"
                f"两种写法视觉接近但码位不同，跨系统复制或字体替换时易丢失单位。",
                f"建议统一为 {majority}。",
            ))
            break  # 同类问题只报首处，避免逐条刷屏

    # --- 2) 同一单位多种书写形式并存 ------------------------------------
    for identity, form in _UNIT_FORMS.items():
        variants: dict[str, int] = {}
        for variant_re in re.finditer(form, source):
            key = re.sub(r"\s+", "", variant_re.group(0))
            variants[key] = variants.get(key, 0) + 1
        # 只有一种写法即无问题；°C/℃ 的重复情形已在第 1 项处理。
        if len(variants) < 2:
            continue
        if identity in {"degc", "degf"}:
            continue  # 温度码位混用已单独处理，避免重复上报
        majority = max(variants, key=lambda key: variants[key])
        for variant, count in variants.items():
            if variant == majority:
                continue
            match = re.search(form, source)
            if not match:
                continue
            issues.append(_issue(
                "DET-SPACE-UNIT", source, match.start(), match.end(), match.group(0),
                f"同一单位存在多种书写形式：{'、'.join(f'{k}({v}次)' for k, v in sorted(variants.items(), key=lambda kv: -kv[1]))}。"
                "单位书写不统一会影响检索与跨文档比对。",
                f"建议统一为 {majority}（全文出现 {variants[majority]} 次）。",
            ))
            break

    return issues


_PART_NO_TAIL_RE = re.compile(r"[A-Za-z0-9\-_.]*$")


def _is_inside_part_number(source: str, start: int) -> bool:
    """判断匹配点是否落在货号/型号内部（如 `71474-1L`、`S128511-1L` 的 `1L`）。

    判据：左侧同一词片段含连字符且存在 ≥3 位连续数字组。
    不要求含字母——本仓真实货号是纯数字型 `71474-1L`；
    也刻意排除 `20-30` 这类量程（两个 2 位数），避免把正常写法漏报。
    """
    left = source[max(0, start - 32):start]
    match = _PART_NO_TAIL_RE.search(left)
    if not match:
        return False
    token = match.group(0)
    return "-" in token and bool(re.search(r"\d{3,}", token))


def _number_start(source: str, unit_start: int) -> int:
    """从单位字符向左回退，取到完整数值的起点。

    正则用零宽后顾 `(?<=\\d)` 匹配单位，`match.start()` 落在单位字符上，
    只回退 1 位只能拿到 `0℃`；必须回退整个数字串才得到 `40℃`。
    """
    i = unit_start
    while i > 0 and (source[i - 1].isdigit() or source[i - 1] in ".,"):
        i -= 1
    return i


def check_number_unit_spacing(text: str, *, parsed: bool = True) -> list[dict]:
    """数值与单位之间缺少空格的孤立写法（DET-SPACE-GAP）。

    仅在**多数写法正确、少数漏空格**时报出，即以全文众数为准；
    若全文均为紧贴（如通篇 `5%`）则判定为该文档的既定风格，不报。
    """
    source = str(text or "")
    if not parsed or not source.strip():
        return []

    spaced = len(re.findall(rf"\d+[ \t]+(?:mL|mg|ng|kg|nm|mm|cm|rpm|min|Hz)", source))
    tight = len(_NUM_UNIT_NOSPACE_RE.findall(source))
    if not tight or not spaced:
        return []
    if tight >= spaced:
        # 紧贴占多数，属既定书写风格。
        return []

    issues = []
    reported = 0
    for match in _NUM_UNIT_NOSPACE_RE.finditer(source):
        start = match.start()
        span_start = _number_start(source, start)
        if span_start >= start:
            # 单位前没有数字，不是「数值+单位」，不报。
            continue
        # 只跳过换行/换页造成的折行；行内空格是正常上下文，不能跳
        # （`then 5mL` 正是要报的少数派写法）。
        if source[max(0, span_start - 1):span_start] in {"\n", "\f"}:
            continue
        if _is_inside_part_number(source, span_start):
            continue
        issues.append(_issue(
            "DET-SPACE-GAP", source, span_start, match.end(), source[span_start:match.end()],
            f"数值与单位之间缺少空格。全文同类写法中，带空格 {spaced} 处、"
            f"紧贴 {tight} 处，本处属于少数写法。",
            "建议按全文多数写法，在数值与单位之间补一个空格。",
        ))
        reported += 1
        if reported >= 5:
            break
    return issues


# 人工主流报「单位前缺空格」的安全单位：紧贴即可报，不含 % / M / μ。
# 顺序要求：复合单位必须排在单单位前面，否则 "5mL/min" 会被 mL 抢先匹配掉。
# 注意：分支末尾不能留空 "|"，(?:a|b|) 会匹配空串，导致每个数字后都产出一条 issue。
_SAFE_TIGHT_UNIT_RE = re.compile(
    r"(?<=\d)(?:"
    r"mL/min|mL/h|L/min|L/h|"
    r"℃|°\s*C|"
    r"mL|µL|uL|"
    r"rpm|"
    r"VDC|VAC|VA|kW|mW|"
    r"mA|µA|uA|mV|kV|"
    r"Hz|kHz|MHz|"
    r"kg|mg|µg|ug|"
    r"kPa|MPa|bar|"
    r"mm|cm|nm|bp|"
    r"min|sec|"
    r"L|V|A|W|g|N|Pa|s"
    r")(?![A-Za-z])"
)


def check_safe_tight_unit_gap(text: str, *, parsed: bool = True) -> list[dict]:
    """对安全单位表上报数值紧贴单位的孤立写法（DET-SPACE-GAP）。"""
    source = str(text or "")
    if not parsed or not source.strip():
        return []
    issues = []
    for match in _SAFE_TIGHT_UNIT_RE.finditer(source):
        start = match.start()
        span_start = _number_start(source, start)
        if span_start >= start:
            continue
        if source[max(0, span_start - 1):span_start] in {"\n", "\f"}:
            continue
        # 货号 `71474-1L` 的 `1L` 不是「数值+单位」，补空格会把货号改坏。
        if _is_inside_part_number(source, span_start):
            continue
        issues.append(_issue(
            "DET-SPACE-GAP", source, span_start, match.end(), source[span_start:match.end()],
            "数值与单位之间缺少空格。本规范要求数值与单位分开写。",
            "建议在数值与单位之间补一个空格。",
        ))
        if len(issues) >= 5:
            break
    return issues


# ---------------------------------------------------------------------------
# 英文标点前后空格（DET-PUNCT-SPACE，2026-12-09 新增）
#
# 为什么单独成函数：
# 现有 unit_spacing 只覆盖「数值-单位」，英文行里「句号/分号/冒号 前后缺或多
# 空格」完全没有规则命中。人工批注里这类问题占确定性层漏检的相当比例
# （实测 15 条标点类漏检中 12 条所在页已有其它 issue，说明页被读过、只是没报）。
#
# 范围收敛（避免与既有/并行规则重复）：
#   1) 只报 `.` `;` `:`，逗号留给全文标点规则，避免同一缺陷两处同时上报；
#   2) 只在 ASCII 占比 >= 70% 的行上生效，中文行不参与（中文用全角标点）；
#   3) 跳过缩写（`U.S.`、`e.g.`）、版本号、路径/网址、小数；
#   4) 每篇最多 8 条，防止整篇刷屏。
# ---------------------------------------------------------------------------

_PUNCT_AFTER_RE = re.compile(r"[A-Za-z]{2,}([.;:])(?=[A-Za-z]{2,})")
# 前置词至少 3 个字母：实测单字母（`n .`、`r .`）几乎都是 PDF 文本层的
# 拆分伪影而不是真实的多空格；并要求标点后紧跟空格+大写词，确保是句读位置。
_PUNCT_BEFORE_RE = re.compile(r"[A-Za-z]{3,}([ \t]{1,3})([.;:])(?= [A-Z(]|\s*\n|\s*$)")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_ASCII_CTRL_RE = re.compile(r"[\x00-\x7f]")
_ABBREV_TAIL_RE = re.compile(r"\b[A-Za-z]\.[A-Za-z]\.")
_ABBREV_HEAD_RE = re.compile(r"[A-Za-z]\.[A-Za-z]\.")
_PATH_HINT_RE = re.compile(r"[/\\~%#]|www\.|@")
# 文件名/扩展名伪影：`test.fq.gz`、`test.arc`、`<arch>.tar.gz` 这类点号后
# 紧跟扩展名的位置不是句读，必须排除（实测 001396 一份文档里漏进来 20+ 条）。
_FILE_EXT_RE = re.compile(
    r"[A-Za-z0-9_\-]{1,12}\.(?:gz|tgz|tar|zip|7z|rar|arc|fa|fq|fastq|bam|sam|log|csv|tsv|"
    r"json|jsonl|txt|xml|xlf|xlsx|xls|docx|doc|pdf|pptx|ppt|dll|exe|py|sh|bat|ps1|"
    r"ini|conf|cfg|yml|yaml|md|html|htm)\b",
    re.IGNORECASE,
)

_PUNCT_MAX_ISSUES = 8
_ASCII_LINE_MIN_RATIO = 0.70
_ASCII_LINE_MIN_LEN = 20
# 占位模板行：日期/时间输入框的截图占位文本
_TEMPLATE_LINE_RE = re.compile(r"(?i)xxxx|xx/xx|xx\.xx")
# 文件名词占位符（`XX.fq.gz`）
_PLACEHOLDER_TOKEN_RE = re.compile(r"(?<![A-Za-z])[Xx]{2,}(?:[.;:])")
# 「标点前多空格」通道默认关闭：实测 1090 页里 `Idle :`、`tar.`、`xx:` 这类
# 命中绝大多数来自 PDF 文本层拆分伪影（列表标签、文件扩展名、时间戳），
# 误报率过高。保留实现待后续用「行内词数 + 位置框」二次校验再启用。
_PUNCT_INCLUDE_BEFORE_SPACE = False


def _is_ascii_dominant_line(line: str) -> bool:
    """英文行判定：整行按字符统计 ASCII 占比，中文行一律排除。"""
    stripped = line.strip()
    if len(stripped) < _ASCII_LINE_MIN_LEN:
        return False
    # 界面截图式的占位模板行（`XX/XX/XXXX XX:XX:XX`、`Idle xx/xx/xxxx`）不是正文，
    # 其中的 `xx:`、`XX.` 会被当成缺空格，实测 001408/001409 一份就刷出十几条。
    if _TEMPLATE_LINE_RE.search(stripped):
        return False
    visible = [c for c in stripped if not c.isspace()]
    if not visible:
        return False
    ascii_count = len(_ASCII_CTRL_RE.findall("".join(visible)))
    return ascii_count / len(visible) >= _ASCII_LINE_MIN_RATIO


def _looks_like_abbrev_or_path(line: str, start: int, end: int) -> bool:
    """缩写/路径/网址等不属于「缺空格」的情形。"""
    window = line[max(0, start - 8): min(len(line), end + 8)]
    if _PATH_HINT_RE.search(window):
        return True
    if _FILE_EXT_RE.search(window):
        return True
    # `XX.fq.gz`、`XX.summaryReport.html` 这类文件名占位模板
    if _PLACEHOLDER_TOKEN_RE.match(line, start):
        return True
    # `U.S.` / `e.g.` 这类连续单字母缩写
    if _ABBREV_TAIL_RE.match(line, start) or _ABBREV_HEAD_RE.match(line, start):
        return True
    # 前后是单个大写字母且紧邻点号（如 `U.S` 截断形态）
    if line[start].isupper() and start + 2 < len(line) and line[start + 2].isupper():
        return True
    return False


def _punct_issue(text: str, start: int, end: int, original: str, description: str, suggestion: str) -> dict:
    return {
        "severity": "general",
        "category": "标点符号",
        "rule": "DET-PUNCT-SPACE",
        "chapter": "",
        "original_text": original,
        "context": _context(text, start, end),
        "suggestion": suggestion,
        "description": description,
        "audit_basis": "英文标点前后空格规范",
        "confidence": 78,
        "source": "rule",
        "status": "pending",
        "position": _encode_position(start, end, page=_page_at(text, start), area="正文"),
    }


def check_english_punct_spacing(text: str, *, parsed: bool = True) -> list[dict]:
    """英文行内标点前后空格缺失或多余（DET-PUNCT-SPACE）。

    只报 `.` `;` `:` 两类确定性事实：
      1) 标点后缺空格：`slides.The`  -> `slides. The`
      2) 标点前多空格：`pipette  .`  -> `pipette.`
    """
    source = str(text or "")
    if not parsed or not source.strip():
        return []

    issues: list[dict] = []
    offset = 0
    for raw_line in source.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if not _is_ascii_dominant_line(line):
            offset += len(raw_line)
            continue

        for match in _PUNCT_AFTER_RE.finditer(line):
            punct_at = match.start(1)
            if _looks_like_abbrev_or_path(line, match.start(), match.end()):
                continue
            end_at = match.end()
            snippet = line[match.start():end_at]
            issues.append(_punct_issue(
                source, offset + match.start(), offset + end_at, snippet,
                f"英文标点 `{match.group(1)}` 后缺少空格，句子与下一词粘连。",
                f"建议改为 `{line[match.start():punct_at + 1]} {line[punct_at + 1:end_at]}`。",
            ))
            if len(issues) >= _PUNCT_MAX_ISSUES:
                return issues

        if _PUNCT_INCLUDE_BEFORE_SPACE:
            for match in _PUNCT_BEFORE_RE.finditer(line):
                if _looks_like_abbrev_or_path(line, match.start(), match.end()):
                    continue
                snippet = line[match.start():match.end()]
                issues.append(_punct_issue(
                    source, offset + match.start(), offset + match.end(), snippet,
                    f"英文标点 `{match.group(2)}` 与前一单词之间多了空格。",
                    f"建议改为 `{line[match.start()]}{match.group(2)}`（去掉中间的空格）。",
                ))
                if len(issues) >= _PUNCT_MAX_ISSUES:
                    return issues

        offset += len(raw_line)

    return issues


# ── 全文标点/空格确定性规则（DET-SPACE-PUNCT）──────────────────────────
# 来源：人工审核意见中反复出现的标点/空格类问题，此前只塞 prompt（覆盖率 4%），
# 这里落成真代码检测。只做两类可确定性判定、低误报的写法：
#   1) 波浪号 `~` 两侧缺空格（`25~50`、`10~30mg`）；
#   2) 英文逗号后紧跟拉丁小写词（`device,pcr`），且同文档存在正确写法（众数法）。
# 白名单：型号/货号/文件名/URL/邮箱/化学式不报。
_PUNCT_WHITELIST_RE = re.compile(
    r"https?://|[\w.+-]+@[\w.-]+|\b(?:DNBSEQ|MGISEQ|B1000|Gamma|alphaCube)\b",
    re.IGNORECASE,
)


def check_fulltext_punctuation_spacing(text: str, *, parsed: bool = True) -> list[dict]:
    """全文级标点/空格确定性检测（DET-SPACE-PUNCT）。

    只报两类人工高频、可确定性判定的写法，带上下文白名单防误报。
    """
    # 方案第5节边界：确定性规则对 recall 贡献实测=0（历史新增 53 条规则 issue，matched 净增 0）。
    # 默认关闭；仅显式开启时作为实验候选，避免默认污染 issue 数与误报率。
    if os.getenv("REVIEW_DET_SPACE_PUNCT", "0") != "1":
        return []
    source = str(text or "")
    if not parsed or not source.strip():
        return []
    issues: list[dict] = []
    seen_pos: set[int] = set()

    # 规则1：`~` 两侧缺空格。收紧为「数值~数值」或「数值~单位词」，
    # 不碰 `~user`（home 目录）、`~~`（markdown 删除线）等。
    # original_text 取包含波浪号的完整片段（如 `~2 μL`、`device,PCR`），
    # 而不是单个符号——评测器要求 issue 原文与人工批注选区有实质重叠。
    tilde_re = re.compile(r"(?<=\d)~(?:[A-Za-z]+)?(?=\d|[A-Za-z])")
    # 门槛：紧贴 `~` 写法总数 ≤3 时才报。
    # - 若全文有大量紧贴（如 001408 的 `25~40 min` 作范围连接号），属既定风格，不报；
    # - 若仅 1~3 处紧贴（如 000892/000954 的人工批注场景），视为孤立漏空格，报。
    # 不依赖「正确写法 ~ 存在」——那可能只在图片/表格里，DB content 抽不到。
    tilde_tight_total = len(re.findall(r"\d~(?:\d|[A-Za-z])", source))
    if tilde_tight_total > 3:
        tilde_re = None
    for m in (tilde_re.finditer(source) if tilde_re else []):
        s, e = m.start(), m.end()
        if s in seen_pos:
            continue
        if _PUNCT_WHITELIST_RE.search(_context(source, max(0, s - 40), min(len(source), e + 40))):
            continue
        # 扩展原文：前后各取到空白边界，覆盖 `~2 μL`、`5~50 μL` 这类完整短语。
        ps = s
        while ps > 0 and not source[ps - 1].isspace() and source[ps - 1] not in "，。；：、（）()":
            ps -= 1
        pe = e
        while pe < len(source) and not source[pe].isspace() and source[pe] not in "，。；：、（）()":
            pe += 1
        # 最多再带一个单位词（如 `μL`），让原文片段与人工选区更接近。
        tail = re.match(r"[ \t]*[A-Za-z°℃μµ]+", source[pe:pe + 12])
        if tail:
            pe += tail.end()
        original = source[ps:pe].strip() or m.group(0)
        issues.append(_issue(
            "DET-SPACE-PUNCT", source, ps, pe, original,
            f"波浪号两侧缺少空格：`{original}`。",
            "建议在 `~` 两侧各补一个空格（如 `25 ~ 50`）。",
        ))
        seen_pos.add(s)

    # 规则2：英文逗号后紧跟拉丁小写词且无空格，众数法——
    # 仅当同文档存在「, 」正确写法（≥1 处）时才报，避免通篇无空格的既定风格误报。
    comma_tight_re = re.compile(r"(?<=[A-Za-z0-9]),(?=[a-z]{2,})")
    tight_hits = list(comma_tight_re.finditer(source))
    correct_spaced = len(re.findall(r",[ \t]+[a-z]", source))
    if tight_hits and correct_spaced:
        for m in tight_hits[:3]:  # 每份最多 3 条，避免刷屏
            s = m.start()
            # 取逗号前后完整词（如 `device,PCR`），与人工批注选区对齐。
            ps = s
            while ps > 0 and (source[ps - 1].isalnum() or source[ps - 1] in "-_"):
                ps -= 1
            pe = m.end()
            while pe < len(source) and (source[pe].isalnum() or source[pe] in "-_"):
                pe += 1
            if s in seen_pos:
                continue
            ctx = _context(source, max(0, s - 40), min(len(source), pe + 40))
            if _PUNCT_WHITELIST_RE.search(ctx):
                continue
            original = source[ps:pe].strip() or source[s:m.end() + 2]
            issues.append(_issue(
                "DET-SPACE-PUNCT", source, ps, pe, original,
                f"英文逗号后缺少空格：`{original}`。全文同类写法中带空格 {correct_spaced} 处。",
                "建议在逗号后补一个空格。",
            ))
            seen_pos.add(s)
    return issues


def check_units_and_spacing(text: str, *, parsed: bool = True) -> list[dict]:
    """数值-单位写法与间距检查入口。"""
    issues = check_unit_consistency(text, parsed=parsed)
    issues.extend(check_number_unit_spacing(text, parsed=parsed))
    issues.extend(check_fulltext_punctuation_spacing(text, parsed=parsed))
    seen = {(item.get("rule"), item.get("original_text"), item.get("position")) for item in issues}
    for item in check_safe_tight_unit_gap(text, parsed=parsed):
        key = (item.get("rule"), item.get("original_text"), item.get("position"))
        if key in seen:
            continue
        issues.append(item)
        seen.add(key)
    for item in check_english_punct_spacing(text, parsed=parsed):
        key = (item.get("rule"), item.get("original_text"), item.get("position"))
        if key in seen:
            continue
        issues.append(item)
        seen.add(key)
    return issues
