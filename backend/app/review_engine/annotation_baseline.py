import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
import os


@dataclass
class HumanAnnotation:
    file: str
    page: str
    annotation_type: str
    author: str
    comment: str
    selected_text: str
    context: str
    category: str
    layer: str
    expected_rule: str


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


# 规则族数据驱动加载（2026-11-06）
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_FAMILIES_FILE = _ASSETS_DIR / "expected_rule_families.json"
_FAMILIES_CACHE: dict | None = None


def reset_families_cache() -> None:
    global _FAMILIES_CACHE
    _FAMILIES_CACHE = None


def _load_families() -> dict:
    """加载规则族定义。失败时返回空 dict，调用方须回退硬编码。"""
    global _FAMILIES_CACHE
    if _FAMILIES_CACHE is not None:
        return _FAMILIES_CACHE
    try:
        _FAMILIES_CACHE = json.loads(_FAMILIES_FILE.read_text(encoding="utf-8"))["entries"]
    except Exception:
        _FAMILIES_CACHE = {}
    return _FAMILIES_CACHE


HUNG_FAMILIES = frozenset({"DET-TRADEMARK-001"})
HUNG_PLATFORM_RULES = frozenset({"EXT-R006", "EXT-R024"})


def _platform_channel_on() -> bool:
    return (os.environ.get("WORKBUDDY_RULE_PLATFORM_CH") or "off").lower() == "on"


def _platform_exact(entry: dict) -> set[str]:
    return {
        str(r).upper()
        for r in (entry.get("platform_rules") or [])
        if str(r).upper() not in HUNG_PLATFORM_RULES
    }


def family_is_reachable(rule_id: str, entry: dict | None) -> bool:
    """Enabled families, plus disabled families whose live platform_rules are switched on."""
    if not entry:
        return False
    if not entry.get("disabled"):
        return True
    if not _platform_channel_on():
        return False
    if rule_id in HUNG_FAMILIES:
        return False
    return bool(_platform_exact(entry))


def _disabled_platform_only_hit(item: HumanAnnotation, entry: dict, issue: dict[str, Any]) -> bool | None:
    """None = enabled family (continue normal match). True/False = disabled-family result."""
    if not entry.get("disabled"):
        return None
    if not _platform_channel_on() or item.expected_rule in HUNG_FAMILIES:
        return False
    rule = str(issue.get("rule", "") or "").upper()
    return rule in _platform_exact(entry)


def _all_in(tokens, haystack) -> bool:
    tokens = [str(t) for t in (tokens or []) if str(t)]
    if not tokens:
        return False
    return all(t.lower() in haystack for t in tokens)


def _cond(when: dict, text: str, blob: str) -> bool:
    keys = [k for k in (when or {}) if (when.get(k) or [])]
    if not keys:
        return False
    for k in keys:
        haystack = text if k == "text_all" else blob
        if not _all_in(when.get(k), haystack):
            return False
    return True


def _parse_bullet(block: str, label: str) -> str:
    match = re.search(rf"^- {re.escape(label)}: (.*)$", block, flags=re.MULTILINE)
    return _clean(match.group(1)) if match else ""


def _parse_bullet_alias(block: str, *labels: str) -> str:
    """按多个候选字段名依次取值，取第一个非空值。

    不同 goldset 的字段命名不统一（中文：人工意见 / comment）。
    """
    for label in labels:
        value = _parse_bullet(block, label)
        if value:
            return value
    return ""


# 兼容两种批注区块头：
#   旧格式 "## 1. 标题 · 第 3 页"（页码在标题行）
#   新格式 "## 批注 1"（页码在正文的 page 字段，可能为空）
_BLOCK_SPLIT_RE = re.compile(r"(?=^## (?:批注\s*)?\d+\b)", flags=re.MULTILINE)
_BLOCK_HEADER_RE = re.compile(r"^## (?:批注\s*)?\d+\.?\s*(.*)$", flags=re.MULTILINE)
_PAGE_IN_HEADER_RE = re.compile(r"第\s*(.*?)\s*页")


def classify_human_annotation(comment: str, selected_text: str = "", context: str = "") -> tuple[str, str, str]:
    comment_text = str(comment or "").lower()
    text = " ".join([comment, selected_text, context]).lower()

    priority_patterns = [
        (r"登录|登陆", "术语一致性", "structural_consistency", "STRUCT-TERM-001"),
        (r"线揽|线缆", "术语拼写", "deterministic", "DET-TERM-SPELL-001"),
        (r"页码.*重复|页码错误|全局页码", "页码异常", "structural_consistency", "STRUCT-PAGE-NUM-001"),
        (r"城南大道|越南大道|地址", "地址字段确认", "ai_assisted", "AI-ADDR-001"),
        (r"出现了中文|中文", "中文残留", "deterministic", "DET-CN-001"),
        (r"缺少.*ne384|ne384.*硬件配置|不是还有ne384|前面.*没有提到.*测序|前面.*没有提到.*载片类型|根本没有这个载片类型", "适用范围/硬件配置", "structural_consistency", "STRUCT-SCOPE-001"),
        (r"图片编号|图.*编号|table.*编号|编号.*连续", "表图编号", "structural_consistency", "STRUCT-FIGTAB-001"),
        (r"系统管理|配置管理|导航栏|菜单栏|服务地址|服务器地址", "术语一致性", "structural_consistency", "STRUCT-TERM-001"),
        (r"读不通顺|读不顺|不通顺", "表达与句式", "ai_assisted", "AI-STYLE-001"),
        (r"操作步骤.*祈使句|祈使句", "操作步骤语气", "ai_assisted", "AI-PROC-001"),
        (r"最新版本记录|版本记录.*最上面|日期留空|修订记录.*删|删除还是不删", "版本记录", "deterministic", "DET-REVISION-001"),
        (r"统一大小写|大小写统一", "标题大小写", "deterministic", "DET-TITLE-CASE-001"),
        (r"物料编码|申请物料编码|0-00x", "物料编码", "deterministic", "DET-MATERIAL-001"),
        (r"母公司|同名|本公司|长光", "公司主体表述", "ai_assisted", "AI-COMPANY-001"),
        (r"nmpa|纸质说明书|电子版说明书", "法规/注册确认", "ai_assisted", "AI-REG-001"),
        (r"冒号", "标点符号", "deterministic", "DET-PUNCT-001"),
        (r"实用工具", "术语一致性", "structural_consistency", "STRUCT-TERM-001"),
    ]
    for pattern, category, layer, rule in priority_patterns:
        if re.search(pattern, comment_text, re.IGNORECASE):
            return category, layer, rule

    structural_patterns = [
        (r"图片丢失|重新链接图片|重新截屏|重新截图|截图|图丑|矢量图|图标|icon|image|figure missing", "图片/对象缺失", "STRUCT-IMAGE-001"),
        (r"搞到下一页|跨页|下一页|分页|page break", "分页与标题边界", "STRUCT-PAGE-001"),
        (r"topic|主题|页眉跨行|appendix|附录", "主题结构", "STRUCT-TOPIC-001"),
        (r"表格|表头|竖线|多了竖线|边框|列宽|行高|均匀分布列|平均分布列|合并单元格|出框|拉大宽度|拉大列宽|调整列宽|溢出单元格|折线|太密集|挪到右边|样式没有设置对|空隙不对", "表格/版式", "STRUCT-LAYOUT-001"),
        (r"结构组成|漏列.*部件|缺.*主体架构|主机.*其他部件|其他部件没有介绍|组成.*部件", "结构完整性", "STRUCT-COMPONENT-001"),
        (r"索引.*页码|索引条目|页码.*偏移", "索引一致性", "STRUCT-INDEX-001"),
        (r"前文都是|统一|一致|同上|同下|同步修改|这个不是试剂名称|平行结构|冒号前面", "术语一致性", "STRUCT-TERM-001"),
        (r"重复出现|重复了|内容重合|意思重复|重复", "重复内容", "STRUCT-DUP-001"),
        (r"有序列表|不是一个步骤|操作步骤如下|操作如下|合并到上一步|序号不连续|引导句样式|^3）$|^1）$|456合并", "步骤结构", "STRUCT-STEP-001"),
    ]
    for pattern, category, rule in structural_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return category, "structural_consistency", rule

    deterministic_patterns = [
        (r"测试方|测试方案|其它胶塞|其他胶塞", "术语拼写", "DET-TERM-SPELL-001"),
        (r"错别字|拼写错误|少了一个r", "术语拼写", "DET-TERM-SPELL-001"),
        (r"测序$", "术语拼写", "DET-TERM-SPELL-001"),
        (r"缺数据|数据缺失|missing data|空值", "信息完整性", "DOC-DATA-001"),
        (r"缺空格|隔开|空格|℃|μl|ml|ng/μl|fmol|单位前面加空格", "单位/空格", "DET-SPACE-001"),
        (r"字号|上角标|下角标|公式|蓝色字|字小|粗了|横线|间隙|距离", "字体/版式细节", "DET-TYPO-001"),
        (r"确认.*版本|是不是\d|version|rev\b|版本", "版本记录", "DET-REVISION-001"),
        (r"标点|句号|逗号|括号|缺句号|多余句号|双引号|反向", "标点符号", "DET-PUNCT-001"),
        (r"地址|网址|global-mgitech|官网|封底", "官网地址", "DET-URL-001"),
        (r"货号|cat\.?\s*no", "货号写法", "DET-CATNO-001"),
        (r"其他$", "术语拼写", "DET-TERM-SPELL-001"),
        (r"trademark|商标声明", "商标声明", "DET-TRADEMARK-001"),
        (r"乘号", "符号规范", "DET-SYMBOL-001"),
        (r"otc.*oct|oct", "术语拼写", "DET-TERM-SPELL-001"),
        (r"为什么是/|不是一个范围", "范围/数值格式", "DET-RANGE-001"),
    ]
    for pattern, category, rule in deterministic_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return category, "deterministic", rule

    ai_patterns = [
        (r"sentence style|语句|表达|措辞|语法|口语化|改为|建议改为|删了|typo|the\b|with\b|that\b|device\b|logging\b|for selecting|夸大|所需|（可选）", "表达与句式", "AI-STYLE-001"),
        (r"确认|检查|是否|当$|真是这样写吗|项目组提供|资质|产品经理|项目经理|源头文件也要改|密码", "人工确认项", "AI-CHECK-001"),
    ]
    for pattern, category, rule in ai_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return category, "ai_assisted", rule

    return "人工审核其他项", "ai_assisted", "AI-HUMAN-OTHER"


def parse_human_annotation_markdown(path: str | Path) -> list[HumanAnnotation]:
    text = Path(path).read_text(encoding="utf-8-sig")
    annotations: list[HumanAnnotation] = []
    blocks = _BLOCK_SPLIT_RE.split(text)
    for block in blocks:
        header = _BLOCK_HEADER_RE.search(block)
        if not header:
            continue
        # 页码优先级：正文 page 字段 > 标题行里的"第 N 页"。
        # 新格式的 page 可能为空（待人工补全），此时不得丢弃整条批注。
        page = _parse_bullet_alias(block, "page", "页码")
        if not page:
            inline_page = _PAGE_IN_HEADER_RE.search(header.group(1) or "")
            page = _clean(inline_page.group(1)) if inline_page else ""
        file_name = _parse_bullet_alias(block, "file", "文件")
        if not file_name:
            file_name = _clean(_PAGE_IN_HEADER_RE.sub("", header.group(1) or ""))

        comment = _parse_bullet_alias(block, "人工意见", "comment", "意见")
        if not comment or comment == "-":
            continue
        selected_text = _parse_bullet_alias(block, "选中文本", "selected_text", "selected")
        context = _parse_bullet_alias(block, "附近正文", "context", "上下文")

        # 新格式已显式给出 category / layer / expected_rule，优先采用；
        # 缺省时才回退到启发式分类，避免把已人工定类的条目改写掉。
        category = _parse_bullet_alias(block, "category", "类别") or ""
        layer = _parse_bullet_alias(block, "layer", "图层") or ""
        expected_rule = _parse_bullet_alias(block, "expected_rule", "期望规则") or ""
        if not (category and layer and expected_rule):
            guessed_category, guessed_layer, guessed_rule = classify_human_annotation(
                comment, selected_text, context
            )
            category = category or guessed_category
            layer = layer or guessed_layer
            expected_rule = expected_rule or guessed_rule

        annotations.append(HumanAnnotation(
            file=file_name,
            page=page,
            annotation_type=_parse_bullet_alias(block, "批注类型", "annotation_type"),
            author=_parse_bullet_alias(block, "批注人", "author"),
            comment=comment,
            selected_text=selected_text,
            context=context,
            category=category,
            layer=layer,
            expected_rule=expected_rule,
        ))
    return annotations


def summarize_annotations(annotations: list[HumanAnnotation]) -> dict[str, Any]:
    by_layer: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_file: dict[str, int] = {}
    by_rule: dict[str, int] = {}
    for item in annotations:
        by_layer[item.layer] = by_layer.get(item.layer, 0) + 1
        by_category[item.category] = by_category.get(item.category, 0) + 1
        by_file[item.file] = by_file.get(item.file, 0) + 1
        by_rule[item.expected_rule] = by_rule.get(item.expected_rule, 0) + 1
    return {
        "total": len(annotations),
        "by_layer": dict(sorted(by_layer.items(), key=lambda pair: (-pair[1], pair[0]))),
        "by_category": dict(sorted(by_category.items(), key=lambda pair: (-pair[1], pair[0]))),
        "by_rule": dict(sorted(by_rule.items(), key=lambda pair: (-pair[1], pair[0]))),
        "by_file": dict(sorted(by_file.items(), key=lambda pair: (-pair[1], pair[0]))),
    }


def annotations_to_json(annotations: list[HumanAnnotation]) -> str:
    payload = {
        "summary": summarize_annotations(annotations),
        "annotations": [asdict(item) for item in annotations],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _norm_for_match(text: Any) -> str:
    text = _clean(text).lower()
    return re.sub(r"[\s\.,;:!?，。；：！？、()（）\[\]【】{}<>\-–—_/|]+", "", text)


def _issue_blob(issue: dict[str, Any]) -> str:
    return _norm_for_match(" ".join(str(issue.get(key, "")) for key in [
        "category", "rule", "original_text", "suggestion", "description", "context", "audit_basis",
    ]))


# 2026-12-08 occurrence 展开：同类合并把多处原文折叠成一条 issue 的
# "涉及原文：A、B、C"文本，评测器此前只看 original_text（首条），导致其余
# 批注被误判漏检。这里把各处原文还原成虚拟 issue 参与单射匹配：
#   - 一条合并 issue 可命中多条同族批注（证据真实存在于 description）；
#   - 每条批注仍只被一条 issue 命中（保留单射约束，不刷高）；
#   - 虚拟 issue 只在宽松匹配生效，strict 仍按原 issue 计（不改变严格口径）。
_OCCURRENCE_MARK = "涉及原文："
_OCCURRENCE_SPLIT = re.compile(r"[、；;]")


def _issue_occurrence_originals(issue: dict[str, Any]) -> list[str]:
    """从合并 issue 的 description 中提取各处原文锚点。"""
    desc = str(issue.get("description", "") or "")
    if _OCCURRENCE_MARK not in desc:
        return []
    tail = desc.split(_OCCURRENCE_MARK, 1)[1]
    # 到句号/换行/右括号为止，避免把后续 description 正文吞进来
    tail = re.split(r"[。\n）)]", tail, 1)[0]
    out: list[str] = []
    seen: set[str] = set()
    for part in _OCCURRENCE_SPLIT.split(tail):
        text = _clean(part).strip()
        norm = _norm_for_match(text)
        if len(norm) < 4 or norm in seen:
            continue
        seen.add(norm)
        out.append(text)
    return out


def _expand_issue_occurrences(issue_pairs: list[tuple[dict[str, Any], str]]) -> list[tuple[dict[str, Any], str]]:
    """把带"涉及原文"的 issue 展开成虚拟 issue，供宽松单射匹配使用。

    虚拟 issue 复制原 issue 全部字段，仅替换 original_text 为该处原文，
    并重算 blob。原 issue 本身保留，避免因展开丢失原有命中。
    """
    expanded: list[tuple[dict[str, Any], str]] = []
    for issue, _blob in issue_pairs:
        expanded.append((issue, _blob))
        for original in _issue_occurrence_originals(issue):
            virtual = dict(issue)
            virtual["original_text"] = original
            virtual["_occurrence_virtual"] = True
            expanded.append((virtual, _issue_blob(virtual)))
    return expanded


def _longest_common_substring_len(left: str, right: str) -> int:
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    best = 0
    for left_char in left:
        current = [0] * (len(right) + 1)
        for index, right_char in enumerate(right, start=1):
            if left_char == right_char:
                current[index] = previous[index - 1] + 1
                best = max(best, current[index])
        previous = current
    return best


CJK_PATTERN = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def _has_substantive_text_overlap(item: HumanAnnotation, issue: dict[str, Any]) -> bool:
    """判断批注与问题是否指向同一处文本。

    批注的 selected_text 与问题原文都可能只是 PDF 文本层的碎片，所以用最长公共子串
    衡量重合程度。仅 2-3 个字符的偶然重合不构成证据：英文里 'nt'、'te' 之类的组合
    随处可见，实测会让单条拼写批注误命中 135/185 条无关问题。中文的 2 字词本身就是
    有效信号，因此单独保留中文碎片判断。
    """
    selected = _norm_for_match(item.selected_text)
    comment = _norm_for_match(item.comment)
    context = _norm_for_match(item.context)
    original = _norm_for_match(issue.get("original_text", ""))
    if not original:
        return False
    if not selected:
        return len(original) >= 4 and (original in comment or original in context)
    if len(original) >= 4 and (original in comment or original in context):
        return True
    if len(selected) >= 4 and selected in original:
        return True
    if comment and len(comment) >= 4 and (comment in original or original in comment):
        return True
    overlap = _longest_common_substring_len(selected, original)
    shorter = min(len(selected), len(original))
    if overlap < 2 or not shorter:
        return False
    if overlap / max(len(selected), len(original)) >= 0.5:
        return True
    # 中文碎片场景：批注只截取了目标文字的一部分，此时看重叠段是否覆盖了批注本身。
    return bool(CJK_PATTERN.search(selected)) and overlap / shorter >= 0.5


# 说明（第 2 档侦察结论，勿重复踩坑）：
# 引擎输出的 category 是「错误类型」维度（标点符号 / 页码异常 / 术语一致性 /
# 句子成分…），而下方各 expected_rule 分支的兜底词用的是 goldset 的「文档结构」
# 维度（表格/版式 / 图片 / 步骤结构 / 表达与句式…）。两套词表不相交，规则族兜底
# 分支形同虚设（实测 33 条批注仅 12 条能过第一层闸）。
#
# 曾试过用「类别别名表」把错误类型词映射到结构维度词。实测结论：
#   - rule_ok>0 的批注 12 → 14，但**严格命中不变**（strict 还要求文本重叠，
#     而文本层才是真瓶颈）；
#   - 反而把宽松通道的 recall 从 0.5758 虚抬到 0.6970 —— 这些新增配对**没有任何
#     文本证据**，纯靠规则族放行，属"把 recall 刷高"而非真实检出。
# 因此不采用别名表。taxonomy 不合一是客观事实，但只能在「文本锚点」层面解决，
# 不能靠放宽规则族口径制造虚高。


def _matches_expected_rule_legacy(item: HumanAnnotation, issue: dict[str, Any], blob: str) -> bool:
    rule = str(issue.get("rule", "") or "").upper()
    category = str(issue.get("category", "") or "")
    text = " ".join([item.comment, item.selected_text, item.context]).lower()

    if item.expected_rule == "DET-REVISION-001":
        return rule.startswith("DOC-REV") or rule.startswith("CYY-CN-REVISION-") or "版本记录" in category or "修订一致性" in category
    if item.expected_rule == "DET-CN-001":
        return rule == "ENG-CN-001" or "中文混入" in category
    if item.expected_rule == "STRUCT-SCOPE-001":
        return rule in {"DOC-SCOPE-001", "DOC-MODEL-002", "CYY-CN-SCOPE-002", "CYY-CN-SCOPE-003"} or ("ne384" in blob and "硬件配置" in blob)
    if item.expected_rule == "STRUCT-FIGTAB-001":
        return rule.startswith("DOC-FIGTAB") or "表图编号" in category
    if item.expected_rule == "STRUCT-LAYOUT-001":
        if "列宽" in text and "储存环境" in blob:
            return True
        return rule.startswith("CYY-CN-LAYOUT-") or "表格/版式" in category
    if item.expected_rule == "STRUCT-IMAGE-001" and all(token in text for token in ["install", "finish", "打开本系统"]):
        return rule == "CYY-CN-LOGIC-007" or "内容逻辑" in category
    if item.expected_rule == "STRUCT-IMAGE-001":
        return rule.startswith("CYY-CN-IMAGE-") or rule == "PDF-VISUAL-001" or "图片" in category or "对象缺失" in category
    if item.expected_rule == "STRUCT-STEP-001":
        return rule in {"CYY-CN-STRUCT-001", "CYY-CN-STEP-004"} or "步骤结构" in category
    if item.expected_rule == "STRUCT-COMPONENT-001":
        return rule.startswith("CYY-CN-ROHS-") or "结构完整" in category
    if item.expected_rule == "STRUCT-INDEX-001":
        return rule.startswith("CYY-CN-INDEX-") or "索引" in category
    if item.expected_rule == "AI-PROC-001":
        return rule == "DOC-PROC-001" or "操作步骤语气" in category
    if item.expected_rule == "DET-TITLE-CASE-001":
        return rule == "DOC-TITLE-001" or "标题大小写" in category
    if item.expected_rule == "AI-CHECK-001" and "pos" in text:
        return rule == "DOC-POS-001" or "台面位置" in category
    if item.expected_rule == "AI-CHECK-001" and all(token in text for token in ["install", "finish", "打开本系统"]):
        return rule == "CYY-CN-LOGIC-007" or "内容逻辑" in category
    if item.expected_rule == "AI-CHECK-001":
        selected = _norm_for_match(item.selected_text)
        if selected and len(selected) >= 2 and selected in blob:
            return True
        return rule.startswith(("CYY-CN-CHECK-", "CYY-CN-ADDR-")) or "人工确认" in category
    if item.expected_rule == "AI-ADDR-001":
        return rule.startswith("CYY-CN-ADDR-") or "地址" in category
    if item.expected_rule == "STRUCT-PAGE-NUM-001":
        return rule.startswith("CYY-CN-PAGE-") or "页码" in category
    if item.expected_rule == "DET-SPACE-001":
        selected = _norm_for_match(item.selected_text)
        if selected and len(selected) >= 2 and selected in blob:
            return True
        return rule in {"R010", "HR004", "UNIT-002", "UNIT-003", "UNIT-004", "HR006", "DOC-FMT-003", "DOC-SPACE-001", "DOC-SPACE-002", "DOC-SPACE-003", "DOC-SPACE-004", "DOC-SPACE-005", "DOC-SPACE-006", "DOC-UNIT-001"} or "格式规范" in category or "空格" in category
    if item.expected_rule == "DET-PUNCT-001":
        return (
            rule.startswith("DOC-PUNCT")
            or rule.startswith("DOC-QUOTE")
            or rule.startswith("CYY-CN-PUNCT")
            or "标点" in category
        )
    if item.expected_rule == "DET-CATNO-001":
        return rule.startswith("DOC-CATNO") or rule.startswith("CYY-CN-PRODUCT-002") or "货号" in category
    if item.expected_rule == "DET-MATERIAL-001":
        return rule in {"CYY-CN-REF-003"} or "物料编码" in category or "交叉引用" in category
    if item.expected_rule == "DET-TYPO-001":
        return rule.startswith("CYY-CN-LAYOUT-") or "字体/版式" in category or "表格/版式" in category
    if item.expected_rule == "DOC-DATA-001":
        return rule == "DOC-DATA-001" or "信息完整性" in category
    if item.expected_rule == "DET-TERM-SPELL-001":
        selected = _norm_for_match(item.selected_text)
        if selected and len(selected) >= 2 and selected in blob:
            return True
        # SPELL-PROP：专有名词拼写确证通道（P1 新增），与 SPELL 同属术语拼写族
        return rule.startswith("CYY-CN-SPELL-") or rule in {
            "CYY-CN-TERM-006",
            "CYY-CN-CONSIST-032",
            "SPELL",
            "SPELL-PHRASE",
            "SPELL-PROP",
            "SPELL-TRANS",
            "SPELL-INS",
            "SPELL-SPLIT",
        } or "术语拼写" in category or "拼写错误" in category or "术语一致性" in category
    if item.expected_rule == "STRUCT-DUP-001":
        return rule.startswith("DOC-DUP") or rule == "CYY-CN-DUP-002" or "重复" in category
    if item.expected_rule == "STRUCT-TERM-001":
        selected = _norm_for_match(item.selected_text)
        if selected and len(selected) >= 4 and selected in blob:
            return True
        # DET-TERM-BASELINE-001 / DET-TERM-CASE-001：文档内术语基线比对（P1 新增）
        # DET-TERM-CANON-001：外部规范写法库（P1 新增）
        return rule.startswith("DOC-TERM") or rule.startswith("CYY-CN-CONSIST-") or rule.startswith("TERM-") or rule == "CYY-CN-NAV-001" or rule in {"STRUCT-TERM-001", "DET-TERM-BASELINE-001", "DET-TERM-CASE-001", "DET-TERM-CANON-001", "DET-CONSIST-ORDER-001", "DET-CONSIST-RANGE-001", "TERM-INCONSIST", "TERM-PAIR", "TERM-FORBIDDEN"} or "术语一致性" in category
    if item.expected_rule == "AI-STYLE-001":
        return rule in {
            "DOC-MICRO-001", "DOC-PROC-001", "GRAMMAR-003", "GRAMMAR-004", "GRAMMAR-005",
            "DOC-GRAM-004", "DOC-GRAM-005", "DOC-GRAM-006", "DOC-GRAM-007", "DOC-GRAM-008",
            "DOC-GRAMMAR-001",
            "DOC-GRAMMAR-002",
            "CYY-CN-STYLE-003", "CYY-CN-GRAMMAR-009", "CYY-CN-GRAMMAR-010", "CYY-CN-GRAMMAR-011",
        } or "表达与句式" in category
    return False


def _matches_expected_rule_data(item: HumanAnnotation, issue: dict[str, Any], blob: str) -> bool:
    families = _load_families()
    entry = families.get(item.expected_rule)
    if not entry:
        return False
    disabled_hit = _disabled_platform_only_hit(item, entry, issue)
    if disabled_hit is not None:
        return disabled_hit

    rule = str(issue.get("rule", "") or "").upper()
    category = str(issue.get("category", "") or "")
    text = " ".join([item.comment, item.selected_text, item.context]).lower()
    selected = _norm_for_match(item.selected_text)
    exact = {str(r).upper() for r in entry.get("exact_rules") or []}
    include_platform = _platform_channel_on()
    if include_platform:
        exact |= _platform_exact(entry)

    for ov in entry.get("overrides") or []:
        when, then = ov.get("when") or {}, ov.get("then") or {}
        if not _cond(when, text, blob):
            continue
        if then.get("always"):
            return True
        if rule in {str(r).upper() for r in then.get("exact_rules") or []}:
            return True
        if any(k and k in category for k in then.get("category_keywords") or []):
            return True
        return False

    min_len = int(entry.get("selected_in_blob_min_len") or 0)
    if min_len and selected and len(selected) >= min_len and selected in blob:
        return True
    if rule in exact:
        return True
    for prefix in entry.get("rule_prefixes") or []:
        if rule.startswith(str(prefix).upper()):
            return True
    for kw in entry.get("category_keywords") or []:
        if kw and kw in category:
            return True
    if _all_in(entry.get("blob_all"), blob):
        return True
    if _all_in(entry.get("text_all"), text):
        return True
    return False


def _rule_family_strong_hit(item: HumanAnnotation, issue: dict[str, Any], blob: str) -> bool:
    """强通道命中：overrides / selected_in_blob / exact_rules / rule_prefixes / blob_all / text_all。"""
    families = _load_families()
    entry = families.get(item.expected_rule)
    if not entry:
        return False
    disabled_hit = _disabled_platform_only_hit(item, entry, issue)
    if disabled_hit is not None:
        return disabled_hit
    rule = str(issue.get("rule", "") or "").upper()
    category = str(issue.get("category", "") or "")
    text = " ".join([item.comment, item.selected_text, item.context]).lower()
    selected = _norm_for_match(item.selected_text)
    exact = {str(r).upper() for r in entry.get("exact_rules") or []}
    include_platform = _platform_channel_on()
    if include_platform:
        exact |= _platform_exact(entry)

    for ov in entry.get("overrides") or []:
        when, then = ov.get("when") or {}, ov.get("then") or {}
        if not _cond(when, text, blob):
            continue
        if then.get("always"):
            return True
        if rule in {str(r).upper() for r in then.get("exact_rules") or []}:
            return True
        if any(k and k in category for k in then.get("category_keywords") or []):
            return True
        return False

    min_len = int(entry.get("selected_in_blob_min_len") or 0)
    if min_len and selected and len(selected) >= min_len and selected in blob:
        return True
    if rule in exact:
        return True
    for prefix in entry.get("rule_prefixes") or []:
        if rule.startswith(str(prefix).upper()):
            return True
    if _all_in(entry.get("blob_all"), blob):
        return True
    if _all_in(entry.get("text_all"), text):
        return True
    return False


def _rule_family_has_text_evidence(item: HumanAnnotation, issue: dict[str, Any], blob: str) -> bool:
    selected = _norm_for_match(item.selected_text)
    if selected and len(selected) >= 4 and selected in blob:
        return True
    context = _norm_for_match(item.context)
    if context and len(context) >= 16 and context[:40] in blob:
        return True
    comment = _norm_for_match(item.comment)
    description = _norm_for_match(issue.get("description", ""))
    if comment and len(comment) >= 8 and (comment in blob or comment in description):
        return True
    original = _norm_for_match(issue.get("original_text", ""))
    if original and len(original) >= 4 and selected and original in selected:
        return True
    return _rule_family_strong_hit(item, issue, blob)


def _matches_expected_rule(item: HumanAnnotation, issue: dict[str, Any], blob: str) -> bool:
    mode = (os.environ.get("WORKBUDDY_RULE_FAMILIES") or "auto").strip().lower()
    if mode == "legacy":
        return _matches_expected_rule_legacy(item, issue, blob)
    families = _load_families()
    if mode == "data":
        if not families:
            raise RuntimeError("expected_rule_families.json 加载失败，无法启用数据驱动模式")
        return _matches_expected_rule_data(item, issue, blob)
    return (
        _matches_expected_rule_data(item, issue, blob)
        if families else _matches_expected_rule_legacy(item, issue, blob)
    )


_CROSS_REF_RE = re.compile(
    r"(?:\bpage\s*\d+|第\s*\d+\s*页|[图表表]\s*\d+|section\s*\d+|步骤\s*\d+)",
    re.IGNORECASE,
)


def _is_cross_reference_fragment(text: str) -> bool:
    """批注选区本身在讲"Page 66/表 39"时，页码不一致是正常现象。"""
    return bool(_CROSS_REF_RE.search(str(text or "")))


def _matches_annotation_strictly(
    item: HumanAnnotation,
    issue: dict[str, Any],
    blob: str,
    *,
    allow_rule_family: bool = True,
) -> bool:
    """严格匹配：规则号/规则族对齐 **且**（文本实质重叠 **或** 页码锚点一致）。

    `allow_rule_family=False` 时只接受规则号精确相等，不再使用规则族（同 category
    或同 rule 前缀）兜底，供二分匹配的"先精确后放宽"两轮使用。

    页码锚点只对"文本通道已经判负"的候选做二次确认，且要求页码一致；
    页码冲突时直接判否（排除跨处误配）。
    """
    expected = str(item.expected_rule or "").upper()
    rule = str(issue.get("rule", "") or "").upper()

    # 页级视觉 issue 是"整页疑点"而非"某处文本"：其 original_text 是整页预览，
    # 若走通用文本通道，会被任意页的批注（selected/comment 恰好出现在整页文本中）
    # 在单射里抢占，导致真正的同页批注无 issue 可用（实测 159p 的视觉 issue 被
    # 其他页批注的文本重叠抢占，页内"样式挤了"批注反而漏检）。
    # 因此页级视觉 issue 直接走专用页码+类别通道，不做规则族/文本匹配——
    # 视觉 issue 的 category（图表编号/页脚异常等）与批注 expected_rule 家族
    # 本就分属两套维度，用规则族闸门会误伤（159p 视觉 issue cat=图表编号，
    # 无法通过 STRUCT-LAYOUT-001 的规则族检查）。
    if rule == "PDF-VISUAL-001":
        # 批注为页级/区域级判断类（表格/版式、图片/图表、图片规范、字体/版式细节、
        # 结构完整性）且页码锚点一致时计为严格命中；外层 injective 单射保证一条
        # 视觉 issue 最多命中一条批注，不会出现同页多条批注被同一条页级 issue 批量刷中。
        if item.category in ("表格/版式", "图片/图表", "图片规范", "字体/版式细节", "结构完整性") and _annotation_page_anchor_matches(item, issue):
            return True
        return False

    if expected and rule == expected:
        rule_ok = True
    elif allow_rule_family:
        rule_ok = _matches_expected_rule(item, issue, blob)
        if rule_ok and not _rule_family_has_text_evidence(item, issue, blob):
            # 纯 category_keywords 弱通道不能单独支撑 strict；
            # 页码锚点一致时留给后面的页码通道做二次确认。
            if not _annotation_page_anchor_matches(item, issue):
                rule_ok = False
    else:
        rule_ok = False
    if not rule_ok:
        return False

    # 页码冲突先于文本通道：跨页同文不得靠文本片段"命中"。
    _exp_page = str(item.page or "").strip()
    _iss_page = _issue_page_from_position(issue)
    if (_exp_page and _iss_page and _iss_page != _exp_page
            and not _is_cross_reference_fragment(item.selected_text)):
        return False

    selected = _norm_for_match(item.selected_text)
    comment = _norm_for_match(item.comment)
    context = _norm_for_match(item.context[:160])
    original = _norm_for_match(issue.get("original_text", ""))
    description = _norm_for_match(issue.get("description", ""))

    # 通道①（selected 包含于 blob，或 original 被 selected 包含）与通道②共用
    # `original in selected` 这一判据，但通道① 此前漏给 original 设长度下限：
    # 一条 3 字符的碎片（如 'a in'）会被判为"包含于"任意更长的 selected_text。
    # 实测这会伪造出「建议移到上一页」（版式类）命中「冠词错误 a in」的错配。
    # 与通道② 对齐为 >= 4，碎片不再具备反向包含能力。
    if selected and len(selected) >= 4 and (
        selected in blob or (original and len(original) >= 4 and original in selected)
    ):
        return True
    if original and len(original) >= 4 and selected and original in selected:
        return True
    if comment and len(comment) >= 8 and (comment in blob or comment in description):
        return True
    if not selected and context and len(context) >= 16 and context[:40] in blob:
        return True
    # 兜底：批注提取的 selected_text 常为乱码碎片（PDF 文本层伪影），
    # 此时用批注 context 与问题原文的 token 重叠度判断是否同一处文本。
    # 不设原文长度门槛：短原文（如 '1 times'，7 字符）的 token 也能精确重叠。
    if context and len(context) >= 16 and original:
        context_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", item.context.lower())}
        original_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", str(issue.get("original_text", "")).lower())}
        if original_tokens and len(context_tokens & original_tokens) / len(original_tokens) >= 0.5:
            return True
    # 页码只做兜底命中，不在这里重复排除（冲突已在文本通道前排除）。
    if _annotation_page_anchor_matches(item, issue):
        return True
    return False


def _issue_page_from_position(issue: dict[str, Any]) -> str:
    """从 issue 顶层或 position 元数据取出页码。"""
    for key in ("page_number", "page", "page_no"):
        value = issue.get(key)
        if value not in (None, ""):
            return str(value).strip()
    position = issue.get("position")
    data: dict[str, Any] = {}
    if isinstance(position, dict):
        data = position
    elif isinstance(position, str) and position.strip().startswith("{"):
        try:
            parsed = json.loads(position)
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = {}
    for key in ("page_number", "page", "page_no"):
        value = data.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _annotation_page_anchor_matches(item: HumanAnnotation, issue: dict[str, Any]) -> bool:
    """页码锚点通道：issue 页码与批注页码一致。"""
    expected_page = str(item.page or "").strip()
    if not expected_page:
        return False
    issue_page = _issue_page_from_position(issue)
    if not issue_page:
        return False
    return issue_page == expected_page


def _matches_annotation_loosely(
    item: HumanAnnotation,
    issue: dict[str, Any],
    blob: str,
    *,
    allow_rule_family: bool = True,
) -> bool:
    selected = _norm_for_match(item.selected_text)
    comment = _norm_for_match(item.comment)
    context = _norm_for_match(item.context[:160])

    if allow_rule_family and _matches_expected_rule(item, issue, blob):
        return True
    if selected and len(selected) >= 2 and selected in blob:
        return True
    if selected and len(selected) >= 2:
        for part in re.split(r"[-,，;；\s]+", selected):
            if part and len(part) >= 2 and part in blob:
                return True
    # 2026-12-09 修复：上面那段在**归一化后**的串上按分隔符切分，而
    # `_norm_for_match` 早已把 `,` `;` `-` 与空白全部删掉，`re.split` 只能
    # 切出 1 段——长选区于是只能整串比对，`~2 µL; 1~5 µL; 50 µL` 这类多值
    # 选区一律漏检。这里改为在**原始 selected_text** 上切分，再逐片段归一。
    # 门槛取 6 字并要求页码不冲突（差 <=1，容忍 PDF 页码与印刷页码的偏移），
    # 避免用 2~3 字的通用片段在跨页问题上刷出假阳性。
    raw_selected = str(item.selected_text or "")
    if raw_selected:
        expected_page = str(item.page or "").strip()
        issue_page = _issue_page_from_position(issue)
        page_conflict = (
            expected_page.isdigit()
            and issue_page.isdigit()
            and abs(int(expected_page) - int(issue_page)) > 1
        )
        if not page_conflict:
            for part in re.split(r"[-,，;；\s]+", raw_selected):
                normalized_part = _norm_for_match(part)
                if normalized_part and len(normalized_part) >= 6 and normalized_part in blob:
                    return True
    if _has_substantive_text_overlap(item, issue):
        return True
    original = _norm_for_match(issue.get("original_text", ""))
    # 2026-12-08：门槛 1→4，去掉孤立逗号/单字母造成的宽松命中虚高。
    # 必须与 occurrence 展开一起实测净效应——展开会补回被合并吃掉的证据，
    # 两者方向相反，单独报任一边都会给出错误信号。
    if original and len(original) >= 4 and selected and original in selected:
        return True
    if comment and len(comment) >= 4 and comment in blob:
        return True
    if context and len(context) >= 12 and context[:40] in blob:
        return True
    return False


def _match_annotations_injectively(
    issue_pairs: list[tuple[dict[str, Any], str]],
    annotations: list[HumanAnnotation],
    *,
    matcher=None,
) -> dict[int, int]:
    """二分图最大匹配：一条平台问题最多命中一条人工批注。

    规则族匹配（同一 category 或 rule 前缀）会让一条问题同时"命中"多条批注，
    从而把 recall 刷高。这里要求命中一对一对齐，漏检才会真实拉低 recall。

    `matcher` 默认用宽松匹配；传入 `_matches_annotation_strictly` 可对严格口径
    做同样的单射匹配（strict_recall 与 recall 同口径，不会非单射虚高）。

    返回「批注索引 -> 问题索引」的配对表，匹配为空则为空字典。
    """
    _matcher = matcher or _matches_annotation_loosely

    issue_owner: dict[int, int] = {}
    matched: set[int] = set()

    def _adjacency(allow_rule_family: bool) -> list[list[int]]:
        return [
            [
                index
                for index, (issue, blob) in enumerate(issue_pairs)
                if _matcher(item, issue, blob, allow_rule_family=allow_rule_family)
            ]
            for item in annotations
        ]

    def _augment(annotation_index: int, visited: set[int], adjacency: list[list[int]]) -> bool:
        for issue_index in adjacency[annotation_index]:
            if issue_index in visited:
                continue
            visited.add(issue_index)
            owner = issue_owner.get(issue_index)
            if owner is None or _augment(owner, visited, adjacency):
                issue_owner[issue_index] = annotation_index
                return True
        return False

    for allow_rule_family in (False, True):
        adjacency = _adjacency(allow_rule_family)
        for annotation_index in range(len(annotations)):
            if annotation_index in matched:
                continue
            if _augment(annotation_index, set(), adjacency):
                matched.add(annotation_index)
    return {annotation_index: issue_index for issue_index, annotation_index in issue_owner.items()}


def _issue_needs_human_review(issue: dict[str, Any]) -> bool:
    """Read needs_human_review from the issue or its position JSON.

    ORM has no dedicated column; page-level visual issues store the flag in
    position meta. This is a count over the same issue pool as strict_precision,
    not a second matching channel.
    """
    if issue.get("needs_human_review"):
        return True
    position = issue.get("position")
    meta: Any = {}
    if isinstance(position, dict):
        meta = position
    elif isinstance(position, str) and position.strip().startswith("{"):
        try:
            meta = json.loads(position)
        except json.JSONDecodeError:
            meta = {}
    return bool(isinstance(meta, dict) and meta.get("needs_human_review"))


def evaluate_against_annotations(issues: list[dict[str, Any]], annotations: list[HumanAnnotation]) -> dict[str, Any]:
    issue_pairs = [(issue, _issue_blob(issue)) for issue in issues]

    hits = []
    misses = []
    strict_hits = []
    strict_misses = []
    # 宽松口径用展开后的虚拟 issue 配对：一条合并 issue 的多处原文各自可命中
    # 一条同族批注。单射匹配保证一条批注仍只被一条 issue 命中，不会刷高。
    # REVIEW_OCCURRENCE_EXPAND=0 可关闭展开做对照（默认开启）。
    loose_pairs = _match_annotations_injectively(
        _expand_issue_occurrences(issue_pairs)
        if os.getenv("REVIEW_OCCURRENCE_EXPAND", "1") != "0" else issue_pairs,
        annotations,
    )
    # strict 走同一套单射匹配，避免"一条问题命中多条批注"把 strict_recall 刷成 1.0。
    # strict 不展开——保持严格口径与历史可比，展开只服务宽松 recall 目标。
    strict_pairs = _match_annotations_injectively(
        issue_pairs, annotations, matcher=_matches_annotation_strictly
    )
    for index, item in enumerate(annotations):
        matched = index in loose_pairs
        strict_matched = index in strict_pairs
        record = asdict(item)
        if matched:
            hits.append(record)
        else:
            misses.append(record)
        if strict_matched:
            strict_hits.append(record)
        else:
            strict_misses.append(record)

    matched_issue_ids = {
        id(issue)
        for issue, blob in issue_pairs
        if any(_matches_annotation_loosely(item, issue, blob, allow_rule_family=False) for item in annotations)
    }
    strict_matched_issue_ids = {id(issue_pairs[issue_index][0]) for issue_index in strict_pairs.values()}
    # 同一份 strict 匹配结果的业务 id 视图（不能跨函数调用复用 id(issue)，
    # 那是内存地址）。用于评测脚本保护真阳性，防止 explicit_false_positives 误伤。
    strict_matched_business_ids = {
        issue_pairs[issue_index][0].get("id")
        for issue_index in strict_pairs.values()
        if issue_pairs[issue_index][0].get("id") is not None
    }
    issue_total = len(issues)
    recall = len(hits) / len(annotations) if annotations else 0
    precision = len(matched_issue_ids) / issue_total if issue_total else 0
    f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0
    strict_recall = len(strict_hits) / len(annotations) if annotations else 0
    strict_precision = len(strict_matched_issue_ids) / issue_total if issue_total else 0
    strict_f1 = (2 * strict_precision * strict_recall / (strict_precision + strict_recall)) if strict_precision + strict_recall else 0
    unmatched_issues = [issue for issue, _blob in issue_pairs if id(issue) not in matched_issue_ids]
    strict_unmatched_issues = [issue for issue, _blob in issue_pairs if id(issue) not in strict_matched_issue_ids]
    # 与 strict_precision 同一 issue 池计数，不得为 needs_human_review 另开匹配通道。
    manual_issue_count = sum(1 for issue, _blob in issue_pairs if _issue_needs_human_review(issue))
    manual_review_ratio = manual_issue_count / issue_total if issue_total else 0

    return {
        "human_total": len(annotations),
        "issue_total": issue_total,
        "matched": len(hits),
        "missed": len(misses),
        "match_rate": round(recall, 4),
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "f1": round(f1, 4),
        "matched_issue_count": len(matched_issue_ids),
        "unmatched_issue_count": len(unmatched_issues),
        "strict_matched": len(strict_hits),
        "strict_missed": len(strict_misses),
        "strict_match_rate": round(strict_recall, 4),
        "strict_recall": round(strict_recall, 4),
        "strict_precision": round(strict_precision, 4),
        "strict_f1": round(strict_f1, 4),
        "strict_matched_issue_count": len(strict_matched_issue_ids),
        "strict_unmatched_issue_count": len(strict_unmatched_issues),
        "manual_issue_count": manual_issue_count,
        "manual_review_ratio": round(manual_review_ratio, 4),
        "misses_by_category": summarize_annotations([HumanAnnotation(**item) for item in misses])["by_category"] if misses else {},
        "strict_misses_by_category": summarize_annotations([HumanAnnotation(**item) for item in strict_misses])["by_category"] if strict_misses else {},
        "unmatched_issues_by_category": _summarize_issue_categories(unmatched_issues),
        "strict_unmatched_issues_by_category": _summarize_issue_categories(strict_unmatched_issues),
        "misses": misses[:50],
        "strict_misses": strict_misses[:50],
        "unmatched_issues": unmatched_issues[:50],
        "strict_unmatched_issues": strict_unmatched_issues[:50],
        # 完整（不截断）的 strict 命中 issue 业务 id，供评测脚本做"真阳性保护"。
        # explicit_false_positives 若误伤这些 issue 会直接压低 strict_recall，
        # 必须能被准确识别出来并加以保护。
        "strict_matched_issue_ids": sorted(strict_matched_business_ids),
    }


def _summarize_issue_categories(issues: list[dict[str, Any]]) -> dict[str, int]:
    categories: dict[str, int] = {}
    for issue in issues:
        category = str(issue.get("category") or "-")
        categories[category] = categories.get(category, 0) + 1
    return dict(sorted(categories.items(), key=lambda pair: (-pair[1], pair[0])))
