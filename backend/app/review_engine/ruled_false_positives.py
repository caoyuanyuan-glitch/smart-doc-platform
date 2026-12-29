"""已裁定误报过滤器（跨多次实测复现，用户已逐项裁定不算问题）。

本模块只做一件事：把"人工反复裁定为误报"的类型写进过滤层，减少误报。
**不新增任何问题类型，不改变正常问题**——只返回 True 表示"这条应丢弃"。

纳入的 6 类（均有实测证据 + 用户裁定）：
  1. 标准警示模板句「如操作不当或不避免，则…伤害/生物风险」（中文，多次实测 4 条/文档）
  2. UI 图标提取伪影「tap/点击 后无控件名、按钮缺失」（✓/✗ 在渲染页可见，文本层缺失）
  3. 表格文本层拼接伪影（版本记录/故障表等表头被连成一句）
  4. 中文单位与中文连接（24 h内/24 h后）——单位与中文之间不加空格符合惯例
  5. UI 图注/界面标签当句子判语法（"Display the flow cell type" 等）
  6. AI 输出伪影原文（nonTips 等从未出现在文档中的字符串，AI 生成时截断产生）

设计约束：
- 匹配必须精确（整句模板 / 特定上下文），不得泛化到真实问题。
- 不碰用户明确要报的类型（确定性拼写、单位空格缺失、内容缺失等）。
"""

from __future__ import annotations

import os
import re
import difflib
from typing import Any


def _strict_ruled_fp_enabled() -> bool:
    """001423 专用严格过滤规则总开关。

    默认开启（1）：逐页泛评通道默认关闭后，strict 规则是清理剩余
    抽取伪影/体例争议的主要手段；若某类规则出现回归，可设
    REVIEW_RULED_FP_STRICT=0 回退。
    """
    return os.getenv("REVIEW_RULED_FP_STRICT", "1").strip().lower() not in {"0", "false", "off", "no"}


def _val(issue: Any, key: str) -> str:
    if isinstance(issue, dict):
        return str(issue.get(key, "") or "")
    return str(getattr(issue, key, "") or "")


_RULE_NO_RE = re.compile(r"^[A-Z][A-Z0-9_-]*\d+$|^[A-Z]+(?:-[A-Z0-9]+)+$")


def _is_rule_sourced(issue: Any) -> bool:
    """是否为确定性规则产出（规则号形态 + 规则来源）。

    注意：不能只看 rule 是否非空。AI 问题的 rule 字段在 canonicalize 之前
    常被污染成中文描述（如「信息不完整」），此时 rule 非空但仍是 AI 问题，
    若一律跳过会让过滤在持久化关口完全失效（实测 4 条图标伪影全部漏过）。
    """
    rule = _val(issue, "rule").strip()
    if not rule or not _RULE_NO_RE.match(rule.upper()):
        return False
    source = _val(issue, "source").strip().lower()
    return source in {"", "rule", "term", "spellcheck"}


# ── 1. 标准警示模板句 ──────────────────────────────────────────────
# 中文说明书危险/警告/注意/生物风险四档警示的统一句式，风格指南规定用法。
# 不用 ^ 锚定：AI 有时会把整行（含"提示操作者按照说明进行操作，"前缀）当原文截出，
# 锚定开头会让这类同源条目漏过（v5 实测 1 条）。
_WARNING_TEMPLATE = re.compile(
    r"如操作不当或不避免[，,]?\s*则(?:将会|可能)(?:导致|存在)"
    r"(?:死亡|严重伤害|轻微或中度伤害|潜在生物风险"
    r"|严重损失|轻微或中度损失|重大损失|财产损失)"
)


def is_ruled_warning_template(issue: Any) -> bool:
    original = _val(issue, "original_text").strip()
    return bool(_WARNING_TEMPLATE.search(original))


# ── 1b. 章节页码引用 ────────────────────────────────────────────────
# 用户裁定：中文说明书里的“第41页‘表格导入’步骤3”是章节起始页，
# 不是步骤精确页；PDF 文本层无法稳定反推步骤页码，该类差异不再上报。
_PAGE_REF_SHAPE = re.compile(r"第\s*\d+\s*页")
_PAGE_REF_HINT = re.compile(
    r"页码.*(?:实际|一致|章节|步骤)|引用.*页.*(?:实际|一致)"
    r"|步骤.*页码|页码.*引用"
)
_STEP_REF_SHAPE = re.compile(r"步骤\s*\d+")


def is_ruled_chapter_page_reference(issue: Any) -> bool:
    original = _val(issue, "original_text").strip()
    if not _PAGE_REF_SHAPE.search(original):
        return False
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    if not _PAGE_REF_HINT.search(blob):
        return False
    # 只有“页码 + 步骤”的争议才丢；单纯的章节页码引用仍保留原规则。
    return bool(_STEP_REF_SHAPE.search(original))


# ── 2. UI 图标提取伪影 ─────────────────────────────────────────────
# 渲染页有 ✓/✗ 内嵌图标，文本层丢失；AI 报"未指明按钮/控件名"。
# 仅在 original/context 出现"tap . / 点击 后空位"等空位特征时丢弃；
# 若原文明确写了按钮名（如 "tap OK"）则不丢弃，避免掩盖真问题。
_UI_EMPTY_SLOT = re.compile(
    r"\b(?:tap|click|press|select)\s+(?:on\s+)?[\.。、,，;；]|\b(?:tap|click)\s*$|"
    r"点击\s*[\.。、，]|(?:按钮|图标|控件)(?:名称)?(?:缺失|未显示|未指明)"
)
# 点击动词后若紧跟这些词，说明后面是目的/位置状语而非控件名（"tap to return"）。
_UI_STOPWORDS = frozenset({
    "to", "on", "again", "it", "here", "the", "a", "an", "this", "that", "these", "those",
    "and", "or", "until", "then", "once", "when", "if", "for", "in", "at", "into",
    "back", "now", "twice", "below", "above", "directly",
})
_UI_ACTION_WORD = re.compile(r"\b(?:tap|click|press|select)\b", re.IGNORECASE)
_UI_AFTER_ACTION = re.compile(
    r"\s+(?:the\s+)?([\"\[【]?)([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff _-]*)"
)


def _has_named_control(original: str) -> bool:
    """原文是否在点击动作后明确写了控件名（"tap OK" / 点击【查看】）。

    不能用一个宽松正则一把梭：早期写法把 "tap to return" 里的 to 当成控件名，
    导致 4 条 ✓/✗ 图标伪影在持久化关口全部漏过（v4 实测）。
    """
    for match in _UI_ACTION_WORD.finditer(original):
        tail = original[match.end():]
        after = _UI_AFTER_ACTION.match(tail)
        if not after:
            continue
        wrapped, word = after.group(1), after.group(2).strip()
        if wrapped:  # 引号/方括号包裹 → 明确命名
            return True
        first = re.split(r"\s+", word)[0]
        if not first:
            continue
        # "tap the Finish button" 里的 the 是冠词，控件名在后面
        if first.lower() == "the":
            rest = re.split(r"\s+", word, maxsplit=1)
            if len(rest) < 2:
                continue
            first = rest[1]
        if first.lower() in _UI_STOPWORDS:
            continue
        return True
    return False


def is_ruled_icon_artifact(issue: Any) -> bool:
    if _is_rule_sourced(issue):
        return False  # 确定性规则问题不动
    original = _val(issue, "original_text")
    blob = " ".join([original, _val(issue, "context")])
    suggestion = _val(issue, "suggestion")
    # 强信号：AI 明确要求"指明/命名要点击的控件"，而原文里点击动作没有命名对象。
    # 渲染页里 ✓/✗ 图标存在但未进文本层（用户已裁定这类提取伪影不算文档问题）。
    # 只认 suggestion 里的"指明控件"诉求，不用 description 里的泛化措辞——
    # description 的 "UI object missing" 在真缺控件名的场合也会出现，放宽会误删真问题。
    asks_name_control = bool(re.search(
        r"name\s+(?:the\s+)?(?:\w+[\s/]+){0,2}(?:control|button|icon)"
        r"|specify\s+(?:the\s+)?(?:\w+\s+){0,3}(?:control|button|icon)"
        r"|(?:control|button|icon)\s+(?:is\s+)?(?:not\s+named|unnamed)"
        r"|指明(?:按钮|控件|图标)|未指明(?:按钮|控件|图标)"
        r"|按钮对象缺失|操作对象缺失|控件对象缺失",
        suggestion, re.IGNORECASE,
    ))
    # AI 自己把原文的 tap 处标为占位符（如 "instead of the placeholder 'tap to return to...'"
    # —— p32 各分支的 ✓/✗ 图标在文本层缺失，实测同页 5 条同一根因）
    placeholder_tap = bool(
        re.search(r"placeholder", suggestion, re.IGNORECASE)
        and re.search(r"\b(?:tap|click)\b", original, re.IGNORECASE)
    )
    if placeholder_tap:
        asks_name_control = True
    ui_action = bool(re.search(r"\b(?:tap|click|press|select)\b|点击|轻触|长按", blob, re.IGNORECASE))
    if not (asks_name_control and ui_action):
        return False
    # 原文里已有命名控件（如 "tap OK" / "点击【查看】"）→ 可能是真问题，不丢
    if _has_named_control(original):
        return False
    if re.search(r"[【\[][^】\]]{1,12}[】\]]", original):
        return False
    return True


# ── 3. 表格文本层拼接伪影 ──────────────────────────────────────────
# "版本日期版本" = 版本记录表头 [版本][日期][版本] 拼接；
# "故障现象原因分析处理方法" = 故障处理表三列表头拼接。
#
# 同一串拼接文本，AI 可能报两种完全不同的问题，必须区分：
#   a) 伪影型：AI 把"表头被连成一句"本身当缺陷（"三列内容粘连，无法区分列归属"）——
#      渲染页三列表头本来分开，属提取伪影，丢。
#   b) 真缺陷型：AI 借这个拼接串指出表格结构问题（"表头列名重复且缺列"）——
#      渲染核实（MGIDL 中文 p3）：首列表头文字为白色字 + 白色底，视觉上不可见，
#      表头确实缺列名。这是真问题，**不能当伪影丢**。
# 早期版本只按字符串精确匹配，把 (b) 类真问题一并丢弃（中文首轮 12 条里的
# "版本日期版本" 就是被误删的真缺陷），本版按 AI 的描述语区分。
_TABLE_HEADER_CONCAT = {
    "版本日期版本",
    "故障现象原因分析处理方法",
}
# AI 描述指向"表格结构缺陷"→ 真问题
_TABLE_STRUCT_DEFECT = re.compile(
    r"缺列|列名缺失|缺少.{0,4}列|缺(?:少)?表头|表头缺失|结构不完整|列不完整"
)
# AI 描述只指向"文本粘连"本身 → 提取伪影
_TABLE_CONCAT_ONLY = re.compile(
    r"粘连|连成|拼接|无法区分列|无法判断列|合并成|连在一起|缺少分隔|缺失分隔|缺分隔"
    r"|无分隔|未分隔|应可区分|列名应可区分"
)
# AI 描述指向"单元格内容缺失/表格结构缺陷" → 真问题，必须保留
_TABLE_CONTENT_MISSING = re.compile(
    r"无任何数据|未提供|缺少.{0,24}(?:数据|数值|内容|列名|列内容)|仅有表头|只有表头"
)
# 疑似多列表头被拼成一句：无中文句读标点的中英文长串（渲染页本应是分列）
_HEADER_JOIN_PUNCT = re.compile(r"[，。、；：,.;:!？?]")
# 描述明确指向"表格中两列内容之间缺少分隔"（不要求原文形态）
_TABLE_COLUMN_SEP_HINT = re.compile(r"表格列|列与列|标题.{0,6}说明|符号.{0,6}标题")
# 术语条目名与解释之间缺分隔符：用户确认是真缺陷（GB 术语表要求），不得当表头伪影丢
_TERM_ENTRY_HINT = re.compile(r"术语条目|词条|条目名|条目与解释|术语表")
# 图注/示意图"编号 + 名称 + 说明"被文本层拼成一句（渲染页同一行，实为并列要素）
_CAPTION_HINT = re.compile(r"名称与说明.*(?:连写|分隔)|(?:连写|分隔).*名称与说明")
_CAPTION_SHAPE = re.compile(r"^\d{1,2}\s*[\u4e00-\u9fff]")
# 明确指出文件名/文件夹名与截图不一致、疑似漏字母 → 拼写真问题，不能当拼接伪影丢
# （Tina R02 p117：【Workpace】应为 Workspace）
_FILE_NAME_HINT = re.compile(r"文件夹名|文件名|少.{0,3}字母|漏字|拼写|截图为|截图写")


def _looks_like_joined_headers(text: str) -> bool:
    t = text.strip()
    if not (6 <= len(t) <= 40):
        return False
    if _HEADER_JOIN_PUNCT.search(t):
        return False
    return bool(re.search(r"[\u4e00-\u9fff]", t))


def is_ruled_table_header_concat(issue: Any) -> bool:
    original = _val(issue, "original_text").strip()
    # rule 字段可能携带规则/判定文本（description 为空时由 canonicalize 回填）
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion", "rule"))
    if _FILE_NAME_HINT.search(blob):
        return False  # 文件名拼写错误是真问题
    if _TERM_ENTRY_HINT.search(blob):
        return False  # 术语条目分隔符缺失是真问题
    # "缺少列分隔/缺少列间分隔"仍属粘连伪影，不能算结构缺陷
    struct_defect = bool(_TABLE_STRUCT_DEFECT.search(blob)) and not re.search(
        r"列(?:间)?的?分隔|列分隔", blob
    )
    # 原文是表头串、描述开头就指出粘连：后续"完整性受影响"属顺带表述，仍丢
    if _looks_like_joined_headers(original) and _TABLE_CONCAT_ONLY.search(blob[:24]):
        return True
    if struct_defect or _TABLE_CONTENT_MISSING.search(blob):
        return False  # 指出表格内容/结构缺陷 → 真问题，保留
    if not _TABLE_CONCAT_ONLY.search(blob):
        return False
    if original in _TABLE_HEADER_CONCAT or _looks_like_joined_headers(original):
        return True
    if _CAPTION_HINT.search(blob) and _CAPTION_SHAPE.match(original):
        return True
    return bool(_TABLE_COLUMN_SEP_HINT.search(blob))


# ── 4. 中文单位与中文连接 ──────────────────────────────────────────
# "24 h内"/"24 h后"：数字与单位间已有空格，单位与中文连接不加空格是惯例。
# 两种形态都要覆盖：
#   a) 切片带数字：`24 h后`
#   b) 切片只有单位+中文：`h后`（R025 命中时原文往往只截到这一段）
_UNIT = r"(?:h|min|s|mL|μL|ul|mg|ng|bp|kb|℃|°C|V|A|W|rpm)"
_ZH_CONNECT = r"(?:内|后|前|时|以上|以下|之间|左右)"
_UNIT_ZH_CONNECT_FULL = re.compile(
    rf"^\d+(?:\.\d+)?\s+{_UNIT}\s*{_ZH_CONNECT}$", re.IGNORECASE
)
_UNIT_ZH_CONNECT_BARE = re.compile(rf"^{_UNIT}\s*{_ZH_CONNECT}$", re.IGNORECASE)
# 上下文里"数字 + 空格 + 单位 + 中文"的完整写法，用于给裸切片（h后）做佐证
_NUM_UNIT_ZH_IN_CTX = re.compile(
    rf"\d+(?:\.\d+)?\s+{_UNIT}\s*{_ZH_CONNECT}", re.IGNORECASE
)


def is_ruled_unit_zh_connect(issue: Any) -> bool:
    original = _val(issue, "original_text").strip()
    hint = _val(issue, "suggestion") + _val(issue, "description")
    if "空格" not in hint:
        return False
    # a) 自带数字：只认"数字与单位间已有空格"的写法（无空格才是真问题，不能丢）
    if _UNIT_ZH_CONNECT_FULL.match(original):
        return True
    # b) 裸切片：必须能在上下文里找到"数字 + 空格 + 单位 + 中文"的完整写法
    if _UNIT_ZH_CONNECT_BARE.match(original):
        return bool(_NUM_UNIT_ZH_IN_CTX.search(_val(issue, "context")))
    return False


# ── 5. UI 图注/界面标签当句子判语法 ────────────────────────────────
# "Display the flow cell type." 是界面文字/标签，非描述句，用动词原形正确。
# 仅当建议是改成第三人称单数、且原文是短标签（≤6 词、无主语）时丢弃。
_UI_LABEL_CANDIDATE = re.compile(
    r"^(?:Display|Show|Select|Set|Enable|Disable|Reset|Enter|Exit|View|Open|Close|"
    r"Start|Stop|Confirm|Cancel|Clear|Load|Unload|Save|Delete|Add|Remove)\s+[A-Za-z][A-Za-z0-9 _-]{2,40}\.?$"
)


def is_ruled_ui_label_grammar(issue: Any) -> bool:
    original = _val(issue, "original_text").strip()
    if not _UI_LABEL_CANDIDATE.match(original):
        return False
    blob = (_val(issue, "suggestion") + " " + _val(issue, "description")).lower()
    return bool(re.search(r"third.person|subject.verb|displays|shows|selects|主谓", blob))


# ── 5b. 跨文档套用学习补丁（过拟合） ──────────────────────────────
# 学到的替换对绑定来源文档，套到别的文档就是把一篇的用词习惯当另一篇的错误。
# 这 3 对来自实测确认：Close→cover（动词误判）、power supply→mains supply（同义改写）。
_OVERFIT_LEARNED_PAIRS = (
    ("close", "cover"),
    ("power supply", "mains supply"),
    ("main power supply socket", "mains supply"),
    # 001423：amount of input / input amount of 两种语序均常见，不是错。
    ("amount of input", "input amount of"),
    ("input amount of", "amount of input"),
)


def is_ruled_learned_patch_overfit(issue: Any) -> bool:
    if _val(issue, "rule").upper() != "LEARN-PATCH-001":
        return False
    desc = _val(issue, "description").lower()
    suggestion = _val(issue, "suggestion").lower()
    blob = desc + " " + suggestion
    return any(a in blob and b in blob for a, b in _OVERFIT_LEARNED_PAIRS)


# ── 5c. UI 标识符/文件名中的空格 ───────────────────────────────────
# 用户裁定：sample_、SampleID_*、HIV_Drug_Resistance 等是跟随界面的字面量，
# 文本层在“_”后插入的空格不代表文档错误，不再上报。
_IDENTIFIER_SPACE_HINT = re.compile(
    r"extra\s+space\s+inside\s+(?:module\s+identifier|file\s+name|identifier)"
    r"|stray\s+space"
    r"|space.{0,24}(?:breaks|splits|inside).{0,24}(?:file\s*name|filename|identifier|module|name)"
    r"|(?:file\s*name|filename|token|identifier|module).{0,40}(?:continuous\s+token|internal\s+spaces?)"
    r"|(?:标识符|文件名|模块名).{0,12}(?:空格|空格差异)"
    r"|(?:空格).{0,12}(?:标识符|文件名|模块名)",
    re.IGNORECASE,
)
_IDENTIFIER_SPACE_SHAPE = re.compile(r"[A-Za-z0-9]+_\s+[A-Za-z0-9]|[A-Za-z0-9]\s+_[A-Za-z0-9]")


def is_ruled_ui_identifier_space(issue: Any) -> bool:
    if _val(issue, "source").strip().lower() != "ai":
        return False
    original = _val(issue, "original_text").strip()
    suggestion = _val(issue, "suggestion").strip()
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    if not _IDENTIFIER_SPACE_HINT.search(blob):
        return False
    if not _IDENTIFIER_SPACE_SHAPE.search(original):
        return False
    # 建议只能删空格，不能顺手改写标识符内容；否则保留原问题。
    compact_original = re.sub(r"\s+", "", original)
    compact_suggestion = re.sub(r"\s+", "", suggestion)
    return compact_original == compact_suggestion


# ── 6. AI 输出伪影原文 ─────────────────────────────────────────────
# AI 把两个词截断黏成新词（nonTips = non- + Tips），从未出现在文档中。
# 这里只识别"某个词被插入另一个完整英文词"的明显伪影，避免误伤真拼写错误。
_GLUED_WORD_ARTIFACT = re.compile(
    r"\b(?:non[A-Z][a-z]+|[A-Z][a-z]+[A-Z][a-z]{2,})\b"
)


def is_ruled_ai_glued_word(issue: Any, content: str = "") -> bool:
    if _val(issue, "source").lower() != "ai" or not content:
        return False
    original = _val(issue, "original_text").strip()
    match = _GLUED_WORD_ARTIFACT.search(original)
    if not match:
        return False
    token = match.group(0)
    # 文档里真实出现过 → 不是伪影
    if token.lower() in content.lower():
        return False
    # 拆分后两半都在文档里 → 确认是黏连伪影
    split = re.findall(r"[A-Z]?[a-z]+", token)
    if len(split) < 2:
        return False
    content_lower = content.lower()
    return all(part.lower() in content_lower for part in split if len(part) >= 2)


# ── 7. 操作步骤「请」等敬语 ────────────────────────────────────────
# 用户裁定：「请」「请勿」在中文说明书里是标准写法（「请勿」还表达禁止，
# 删掉会改语义），一律不报。旧规则「操作步骤不得添加请等敬语」已从提示词移除，
# 这里兜底拦截历史版本或模型自行产出的同类问题。
_POLITENESS_HINT = re.compile(
    r"敬语|不得添加[“\"'‘]?请|删除[“\"'‘]?请|不加[“\"'‘]?请|避免使用敬语"
)


def is_ruled_politeness(issue: Any) -> bool:
    if "请" not in _val(issue, "original_text"):
        return False
    hint = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    return bool(_POLITENESS_HINT.search(hint))


# ── 8. 纯排版空格/分隔体例（AI 自产出） ────────────────────────────
# 中文技术文档里「中文与英文缩写之间是否加空格」「乘号/等号前后空格」
# 「表格内同类条目的分隔体例」属排版风格。AI 常凭"正文别处有空格"反推
# 全文不一致，价值极低且易误判（T7+RS 中文实测 24 条）。
# 规则引擎（rule/term/spellcheck 来源）的显式单位规则保留，不进此过滤器。
_SPACING_HINT = re.compile(r"空格|间距|分隔符|标点符号")
# 出现这些词说明背后有实质缺陷，必须保留
_SPACING_SUBSTANCE = re.compile(
    r"错别字|拼写|错字|用词|语序|歧义|成分残缺|缺(?:少)?(?:主语|宾语|对象)"
    r"|无法确定|重复|冗余|赘余|含义"
)
# 人工审核明确要求上报的格式问题，按原文形态判定，避免误伤"原文已合规"的 AI 误报
# （Tina R02 批注：单位前面缺空格 / 括号前有多余空格）
_NUM_UNIT_TIGHT = re.compile(r"\d(?:GB|TB|MB|min|bp|mm|cm|kg|mg|mL|μL|℃|°C|rpm|VDC)")
_PAREN_SPACE_TIGHT = re.compile(r"[A-Za-z\u4e00-\u9fff]\s+（[^）]{1,8}）")
# 中文与数字/单位紧贴（工作液1.8 mL、个10/100）——人工明确按“单位前缺空格”上报，
# 不能当成中英文排版风格过滤。
_CJK_NUM_UNIT_EDGE = re.compile(
    r"[\u4e00-\u9fff][\d]|[\d][\u4e00-\u9fff]"
)
_UNIT_IN_TEXT = re.compile(r"mL|μL|℃|°C|GB|TB|MB|kg|mg|bp|mm|cm|rpm")
_SPACING_EDGE = re.compile(
    r"[\u4e00-\u9fff][A-Za-z0-9]|[A-Za-z0-9][\u4e00-\u9fff]|[=+×*/]\s*\d|\d\s*[=+×*/]"
)


def is_ruled_spacing_style(issue: Any) -> bool:
    if _is_rule_sourced(issue):
        return False
    # 关键：AI 问题的 rule 字段常是判定文本，description 可能为空
    # （canonicalize_issue_rule 会在落库前把 rule 文本回填进 description）。
    blob = " ".join(_val(issue, key) for key in ("description", "suggestion", "rule"))
    if not _SPACING_HINT.search(blob):
        return False
    if _SPACING_SUBSTANCE.search(blob):
        return False
    original = _val(issue, "original_text")
    suggestion = _val(issue, "suggestion")
    if _NUM_UNIT_TIGHT.search(original) or _PAREN_SPACE_TIGHT.search(original):
        return False  # 数字与单位空格、括号前空格：人工要求上报
    if re.search(r"[A-Za-z0-9\u4e00-\u9fff][ \t]+[,.;:)]", original):
        return False  # 标点前空格是真问题，不能整类当排版风格丢掉
    if (
        _UNIT_IN_TEXT.search(original) or _UNIT_IN_TEXT.search(suggestion)
    ) and _CJK_NUM_UNIT_EDGE.search(original):
        # 原文是“工作液1.8 mL”这类中文-数字紧贴，AI 建议加空格；
        # 属于人工口径的“单位前缺空格”，不能按排版风格过滤。
        return False
    # 中英文/数字边界、描述指向括号空格、或原文本身含空格
    return (
        bool(_SPACING_EDGE.search(original))
        or "括号" in blob
        or " " in original
    )


# ── 9. 无依据的"术语不统一"指控 ────────────────────────────────────
# AI 常在没有指出具体两种写法的情况下报"同一概念全文统一""术语混用"，
# 建议栏只重复原文（T7+RS 实测 5~7 条）。人工审核要求给出具体对照才算问题。
_TERM_CLAIM = re.compile(
    r"同一(?:概念|术语|对象|动作|缩写)"
    r"|术语(?:不统一|混用|不一致)"
    r"|名称(?:不统一|不一致)"
    r"|用词(?:混用|不统一)"
)
_TERM_CONCRETE = re.compile(r"→|->|应改为|应为|统一为|写成|改成")
_ASCII_TERM_PAIR = re.compile(
    r"([A-Za-z][A-Za-z0-9 ._+-]{1,30}?)\s*(?:与|和|/)\s*([A-Za-z][A-Za-z0-9 ._+-]{1,30})"
)
# 中文写法对照："振荡混匀与涡旋混匀""存储与储存"，两侧都是 ≥3 字实词才算
_CJK_TERM_PAIR = re.compile(
    r"([\u4e00-\u9fff]{3,8})\s*(?:与|和)\s*([\u4e00-\u9fff]{3,8})"
)
_QUOTED_TERM = re.compile(r"[“\"「『]([^”\"」』]{1,30})[”\"」』]")


def _norm_term(text: str) -> str:
    return re.sub(r"[\s_]+", "", text).lower()


def is_ruled_vague_term_claim(issue: Any) -> bool:
    if _is_rule_sourced(issue):
        return False
    blob = " ".join(_val(issue, key) for key in ("description", "suggestion", "rule"))
    if not _TERM_CLAIM.search(blob):
        return False
    if re.search(r"重复|冗余|赘余|精简|啰嗦", blob):
        return False  # 语言重复类缺陷是真问题
    if _TERM_CONCRETE.search(blob):
        return False
    quoted = _QUOTED_TERM.findall(blob)
    if len(quoted) >= 2:
        return False  # 引用了两种写法
    if any(re.search(r"[→/]|与|和", term) for term in quoted):
        return False  # 引号内直接给出对照
    for left, right in _ASCII_TERM_PAIR.findall(blob):
        # "DualBarcode 与 Dual Barcode" 是同一写法的大小写/空格差异，不算具体对照
        if _norm_term(left) != _norm_term(right):
            return False  # 指出了两种不同写法，是真问题
    for left, right in _CJK_TERM_PAIR.findall(blob):
        if left != right:
            return False  # 中文写法对照（"振荡混匀与涡旋混匀"）
    return True


# ── 10. AI 自认"没问题"却仍生成的结论 ─────────────────────────────
# 实测 "X 轴 Cycle 数：图表与正文描述一致" 被当成问题上报。
# 只认"X 与 Y 一致/相符"这种成对结论，避免把"术语一致性"这类分类标签当结论。
_POSITIVE_VERDICT = re.compile(
    r"(?:与|和)[^。；，,;]{0,14}?(?:一致|相符|吻合|无误|无问题)"
)
_POSITIVE_NEGATION = re.compile(
    r"不(?:一致|相符|吻合|正确|符合)|未发现问题|缺失|缺少|错误|重复|冗余"
    r"|建议|应(?:改|为|统一|补|核|与)|需(?:改|要|补|核|与|确)"
    r"|须(?:与|核)|必须|务必|无法|不清|待(?:确认|核)|混用|不统一"
    r"|[应需须]"
)


def is_ruled_positive_verdict(issue: Any) -> bool:
    if _is_rule_sourced(issue):
        return False
    # 只处理"短结论句"（如"图表与正文描述一致"）；长描述多半在讲具体缺陷。
    # 长度只按判定文本算，suggestion 常附带改写建议（"X 轴 Barcode ID"），
    # 不能让它把短结论句挤出阈值。
    text = " ".join(_val(issue, key) for key in ("description", "rule")).strip()
    if len(text) > 24:
        return False
    blob = f"{text} {_val(issue, 'suggestion')}"
    return bool(_POSITIVE_VERDICT.search(text)) and not _POSITIVE_NEGATION.search(blob)


# ── 5d. 界面字面量字段 ─────────────────────────────────────────────
# 用户裁定：sample_、SampleID_* 等是跟随界面的字面量；同理，原文就是
# 【sample_dt】/【SampleID】这种完整字段名时，不把字段名本身当拼写/术语/
# 空格问题上报。只匹配“整段原文就是字段名”的短 token，避免放过整句问题。
_UI_LITERAL_FIELD = re.compile(r"^【([^】]{1,40})】$")
_UI_FIELD_TOKEN = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_UI_LITERAL_HINT = re.compile(
    r"拼写|错字|用词|术语|统一|一致|空格|大小写|typo|spelling|consisten|format",
    re.IGNORECASE,
)


def is_ruled_ui_literal_field(issue: Any) -> bool:
    if _val(issue, "source").strip().lower() not in {"ai", "spellcheck"}:
        return False
    original = _val(issue, "original_text").strip()
    match = _UI_LITERAL_FIELD.match(original)
    if not match or not _UI_FIELD_TOKEN.match(match.group(1)):
        return False
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    return bool(_UI_LITERAL_HINT.search(blob))


# ── 5e. 路径/文件名中的提取空格 ────────────────────────────────────
# PDF 文本层在路径、文件名中插入空格，AI 把它当“路径无效”。建议若只是
# 删除空格、不改变任何字符，则属于排版伪影，不再上报。
_PATH_SPACE_HINT = re.compile(
    r"stray\s+space|path|file\s*name|filename|路径|文件名|多余空格",
    re.IGNORECASE,
)
_PATH_SHAPE = re.compile(r"/|\\|\.(?:docx|doc|pdf|xlsx|xls|fa|fasta|gz|zip|html|csv)\b", re.IGNORECASE)


def is_ruled_path_space(issue: Any) -> bool:
    if _val(issue, "source").strip().lower() != "ai":
        return False
    original = _val(issue, "original_text").strip()
    suggestion = _val(issue, "suggestion").strip()
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    if not _PATH_SPACE_HINT.search(blob):
        return False
    if not _PATH_SHAPE.search(original):
        return False
    return re.sub(r"\s+", "", original) == re.sub(r"\s+", "", suggestion)


# ── 5f. AI 低信号建议 ─────────────────────────────────────────────
# AI 通道会把“可以更好/建议统一”的改稿建议当成问题，实测单册可到 200+
# 条，且多数不属于人工审核口径。这里只保留“可执行、有具体改法”的问题：
# - severity=suggestion 的整体降级，不进主报告；
# - 没有 suggestion 的空壳问题；
# - 术语一致性里只是增删空格/虚词、没有真实异形词证据的建议。
_TERM_NORMALIZE = re.compile(r"[\s：:，,。.、；;×]+")


def _is_typo_like_pair(original: str, suggestion: str) -> bool:
    left = _TERM_NORMALIZE.sub("", original or "")
    right = _TERM_NORMALIZE.sub("", suggestion or "")
    if not left or not right or left == right:
        return False
    ratio = difflib.SequenceMatcher(None, left, right).ratio()
    return ratio >= 0.75 and abs(len(left) - len(right)) <= 3


def is_ruled_ai_non_actionable(issue: Any) -> bool:
    if _val(issue, "source").strip().lower() != "ai":
        return False
    severity = _val(issue, "severity").strip().lower()
    if severity == "suggestion":
        return True
    suggestion = _val(issue, "suggestion").strip()
    if not suggestion:
        # 只有带 severity 的真实落库问题才按“空建议”丢弃；兼容只传
        # original_text/description 的规则级单测与中间对象。
        return bool(severity)
    if _val(issue, "category").strip() == "术语一致性":
        original = _val(issue, "original_text")
        if (
            (_UNIT_IN_TEXT.search(original) or _UNIT_IN_TEXT.search(suggestion))
            and _CJK_NUM_UNIT_EDGE.search(original)
        ):
            return False
        blob = " ".join(
            _val(issue, key) for key in ("description", "rule", "suggestion")
        )
        concrete = (
            _TERM_CONCRETE.search(blob)
            or _CJK_TERM_PAIR.search(blob)
            or _ASCII_TERM_PAIR.search(blob)
            or len(_QUOTED_TERM.findall(blob)) >= 2
        )
        if _is_typo_like_pair(original, suggestion) or concrete:
            return False
        return True
    return False


# ── 11. 001423 人工标注的文本层/体例误报 ─────────────────────────────
# 用户逐条裁定：PDF 文本层丢失表格列、步骤编号、括号、上下标后，模型会把
# 抽取伪影当成文档错误；另有一批字典拆词/大小写/商标符号类低价值建议。
# 这些类别只在“文本层无法自证”时丢弃；未来接入视觉 provider 后由视觉
# 复核接管，不再走本过滤器。
_WORD_SPLIT_HINT = re.compile(
    r"两个单词粘连|单词粘连|可拆为|split\s+into\s+two\s+words|glued\s+word",
    re.IGNORECASE,
)
_WORD_SPLIT_RULE = re.compile(r"^SPELL-JOIN$", re.IGNORECASE)


# 001423 被人工裁定为误报的是"字典把正确的化学名/品牌名拆成两个词"，
# 建议栏给出的是该专名的正确单一写法。真粘连（communicationport、timetemperature、
# Enzymefrom）建议栏是"在中间加空格"，两者必须区分——后者是人工明确要报的批注。
_CHEM_BRAND_SPLIT_HINT = re.compile(
    r"(?:tris.?hydroxymethyl|disodium|tetrahydrate|unphosphorylated|aminomethane|hydrochloride)",
    re.IGNORECASE,
)
_TRUE_GLUE_HINT = re.compile(
    r"missing\s+space|add\s+(?:a\s+)?space|space\s+between|should\s+be\s+separated|插入空格|加空格",
    re.IGNORECASE,
)


def is_ruled_word_split_artifact(issue: Any) -> bool:
    """只丢弃"正确专名被字典拆词"的误报，不碰真实单词粘连。

    回归：无条件按 SPELL-JOIN 规则号丢弃会把 1187/1409 的
    "单词粘连 / 两个单词之间缺少空格"真问题一起砍掉（宽松 recall 77.6%→64.3%）。
    """
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion", "rule"))
    original = _val(issue, "original_text").strip()
    # 真粘连：建议栏要求"在词间加空格" → 一定不是专名拆词误报，保留。
    if _TRUE_GLUE_HINT.search(blob):
        return False
    # 已知化学名/品牌名（含原始或建议栏）→ 专名被拆，是误报。
    if _CHEM_BRAND_SPLIT_HINT.search(blob) or _CHEM_BRAND_SPLIT_HINT.search(original):
        return True
    rule = _val(issue, "rule").strip().upper()
    is_split_rule = bool(_WORD_SPLIT_RULE.match(rule) or _WORD_SPLIT_HINT.search(blob))
    if not is_split_rule:
        return False
    # "可拆为 A 与 B" 是字典对单一 token 的专名拆词建议（误报）；
    # "缺少空格/加空格" 已在上面排除（真粘连，保留）。
    if re.search(r"可拆为|split\s+into", blob, re.IGNORECASE):
        return bool(re.fullmatch(r"[A-Za-z][A-Za-z()\-]{4,}", original))
    # 建议栏给出更长的单一英文 token（正确专名）也判误报。
    suggestion = _val(issue, "suggestion").strip()
    if suggestion and re.fullmatch(r"[A-Za-z][A-Za-z()\-]{4,}", suggestion):
        return True
    return False


_PAREN_SPACE_HINT = re.compile(
    r"括号.{0,20}空格|空格.{0,20}括号|左括号前应保留空格|parenthes.{0,20}space|space.{0,20}parenthes",
    re.IGNORECASE,
)
_PAREN_SPACE_RULES = {"DOC-FMT-003", "DOC-MICRO-001"}


def is_ruled_parenthesis_space_style(issue: Any) -> bool:
    """括号前空格体例：Tris(hydroxymethyl)、system ( 等标准写法被反判。"""
    rule = _val(issue, "rule").strip().upper()
    original = _val(issue, "original_text")
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion", "rule"))
    if rule in _PAREN_SPACE_RULES and ("(" in original or "（" in original):
        return True
    if not _PAREN_SPACE_HINT.search(blob):
        return False
    return bool("(" in original or "（" in original)


def is_ruled_micro_sign_variant(issue: Any) -> bool:
    """μ(U+03BC) 与 µ(U+00B5) 肉眼无差别，不按“单位写法不统一”上报。"""
    original = _val(issue, "original_text").strip()
    suggestion = _val(issue, "suggestion").strip()
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion"))
    if "μL" not in blob and "µL" not in blob:
        return False
    if "μ" not in (original + suggestion) or "µ" not in (original + suggestion):
        return False
    # 原文就是单位符号本身；suggestion 可能带“（全文出现 43 次）”说明，
    # 不能要求整串相等，只比较首个单位 token。
    if original in {"µL", "μL"}:
        return bool(re.match(r"(?:µL|μL)", suggestion))
    normalize = lambda text: text.replace("µ", "μ").replace(" ", "")
    return bool(original) and normalize(original) == normalize(suggestion)


_TABLE_TEXT_INFERENCE = re.compile(
    r"table\s+must\s+be\s+referenced\s+by\s+number|table\s+content\s+integrity"
    r"|rows?\s+for.{0,40}lack|lack\s+required\s+amount|table\s+cell\s+content"
    r"|the\s+following\s+table|the\s+table\s+below|table\s+is\s+(?:ambiguous|incomplete|truncated)"
    r"|未找到对应标题|引用\s*table|另外一列|未能识别pdf表格"
    r"|table\s+(?:column|row|header)\s+(?:missing|merged|truncated)"
    r"|product\s+model.{0,40}(?:casing|hyphen|consisten)"
    r"|产品型号.{0,20}(?:大小写|连字符|一致)"
    r"|missing\s+space\s+between\s+words.{0,30}(?:product|component)"
    r"|terminology\s+consistency\s*/\s*missing\s+space"
    r"|same\s+product\s+name.{0,30}inconsisten|product/component\s+name\s+spacing"
    r"|leading\s+sentence\s*\+\s*ordered\s+list|ordered\s+list|must\s+use\s+a\s+leading\s+sentence"
    r"|unit\s+spacing\s+and\s+terminology"
    r"|spacing/hyphenation.{0,40}same\s+table|within\s+the\s+same\s+table"
    r"|hyphenation/spacing\s+of\s+technical\s+terms|spacing\s+of\s+product/component\s+names"
    r"|missing\s+required\s+object/well\s+number|well\s+number\s+missing",
    re.IGNORECASE,
)


def is_ruled_table_text_inference(issue: Any) -> bool:
    """表格引用/列/行/表头只能靠版面判断，文本层压平后不能直接定错。"""
    blob = " ".join(
        _val(issue, k) for k in ("description", "suggestion", "rule", "original_text")
    )
    if _TABLE_TEXT_INFERENCE.search(blob):
        return True
    # REF-001 是“表号找不到对应标题”的确定性规则；PDF 抽取常丢标题。
    return _val(issue, "rule").strip().upper() == "REF-001"


_STEP_NUMBER_TEXT = re.compile(
    r"step\s+number|step\s+structure|numbering\s+continuity|missing\s+space\s+between\s+step"
    r"|ordered\s+list\s+numbering|list\s+numbering|first\s+action\s+unnumbered"
    r"|步骤编号|编号(?:缺失|未同步|不连续)|步骤号|序号.*(?:连续|缺失|不一致)",
    re.IGNORECASE,
)


def is_ruled_step_number_text_artifact(issue: Any) -> bool:
    """步骤编号/编号后空格是版面结构，PDF 文本层无法可靠还原。"""
    blob = " ".join(
        _val(issue, k) for k in ("description", "suggestion", "rule")
    )
    if _STEP_NUMBER_TEXT.search(blob):
        return True
    original = _val(issue, "original_text").strip()
    suggestion = _val(issue, "suggestion").strip()
    # 001423 p38：原文其实有步骤号，PDF 把“1.”放到另一列；AI 建议补回。
    if (
        re.match(r"^\d+\.\s", suggestion)
        and not re.match(r"^\d+\.", original)
        and re.search(r"全文共\s*\d+\s*处", _val(issue, "description"))
    ):
        return True
    return False


def is_ruled_punctuation_only_artifact(issue: Any) -> bool:
    """原文只剩一个逗号/句号却判“标点前有空格”，是文本层切片的伪影。"""
    original = _val(issue, "original_text").strip()
    if original not in {",", "，", ".", "。", ";", "；", ":", "："}:
        return False
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion"))
    return "空格" in blob or "space" in blob.lower()


def is_ruled_label_case_style(issue: Any) -> bool:
    """联系方式标签大小写属体例，不影响信息；HR013 整条停用。"""
    if _val(issue, "rule").strip().upper() == "HR013":
        return True
    return "联系方式标签建议统一大小写" in _val(issue, "description")


def is_ruled_trademark_symbol_requirement(issue: Any) -> bool:
    """商标声明页已覆盖时，正文不要求重复补 ™/®。"""
    blob = " ".join(
        _val(issue, k) for k in ("description", "suggestion", "audit_basis")
    ).lower()
    return bool(
        re.search(r"trademark\s+must\s+be\s+listed|商标.{0,12}(?:™|®|上标|标注)", blob)
    )


# 001423 人工裁定的"合法专业词被拼写器判错"清单。只有原文命中这些词时才丢；
# 其余"疑似错误词"候选（Async、IController 等）是真问题，必须保留。
_KNOWN_VALID_TERMS = re.compile(
    r"(?:vortexed|unphosphorylated|tetrahydrate|NaClO|disodium|"
    r"Tris.?hydroxymethyl|aminomethane|Sequenase|"
    # C5 2026-12-21 实测裁定：拼写器命中 ≠ 错拼。
    r"digestive|openssl|precisely|don['’]t)",
    re.IGNORECASE,
)


def is_ruled_uncertain_spellcheck(issue: Any) -> bool:
    """只丢弃"合法专业词被判错"，不砍所有疑似拼写候选。

    回归：无条件丢弃"疑似错误词"候选把 1187 的 Async/IController 等
    真拼写问题一起砍掉，是 recall 回退的第二大来源（19 条）。
    """
    original = _val(issue, "original_text")
    blob = " ".join(
        _val(issue, k) for k in ("description", "suggestion", "rule")
    )
    uncertain = "是否确定：疑似" in blob or (
        "疑似错误词" in blob and "建议修改词" in blob
    ) or "拼写" in _val(issue, "rule") or "spell" in _val(issue, "rule").lower()
    if not uncertain:
        return False
    # 只认原文片段里的词；suggestion 里是正确替换词，不能在 suggestion 上匹配
    # 白名单，否则真实错拼（Disgestive→Digestive）会被正确词误豁免。
    return bool(_KNOWN_VALID_TERMS.search(original))


def is_ruled_watermark_text(issue: Any) -> bool:
    """“内部资料”等页眉/水印文字不是正文缺陷。"""
    original = re.sub(r"\s+", "", _val(issue, "original_text"))
    marks = {"内部资料", "仅供内部使用", "机密", "受控文件", "受控副本", "请勿外传"}
    return original in marks or any(mark in original for mark in marks)


def is_ruled_fixed_regulatory_phrase(issue: Any) -> bool:
    """IVD 固定表述 for in vitro diagnostic purpose 不改单复数/不换语序。"""
    original = _val(issue, "original_text")
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion"))
    return (
        "in vitro diagnostic purpose" in original.lower()
        and re.search(
            r"singular/plural\s+noun\s+form|单复数|非标准表达|固定表达|purpose",
            blob,
            re.IGNORECASE,
        )
    )


def is_ruled_brand_case_reverse(issue: Any) -> bool:
    """建议把 Tween-20 改成小写 tween-20：品牌名大小写被反向改错。"""
    original = _val(issue, "original_text")
    suggestion = _val(issue, "suggestion")
    description = _val(issue, "description")
    if "Tween-20" not in original:
        return False
    if "tween-20" in suggestion:
        return True
    return bool(re.search(r"casing\s+consistency|大小写", description, re.IGNORECASE))


_ROMAN_NUMERAL_STYLE = re.compile(r"roman\s+numeral|罗马数字", re.IGNORECASE)


def is_ruled_roman_numeral_style(issue: Any) -> bool:
    """Ⅱ/II 的 Unicode 罗马数字差异属编码体例，不改变语义。"""
    original = _val(issue, "original_text")
    blob = " ".join(_val(issue, k) for k in ("description", "audit_basis"))
    return bool(_ROMAN_NUMERAL_STYLE.search(blob)) and any(
        ch in original for ch in "ⅠⅡⅢⅣⅤ"
    )


def is_ruled_pronoun_ambiguous(issue: Any) -> bool:
    """短步骤里的 it 指代整份混合物时，不按“单复数指代错误”上报。"""
    original = _val(issue, "original_text")
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion"))
    return bool(
        re.search(
            r"pronoun\s+antecedent|pronoun\s+number\s+agreement|pronoun\s+agreement"
            r"|pronoun\s+reference|指代.*(?:单复数|不一致)",
            blob,
            re.IGNORECASE,
        )
        and re.search(r"\b(it|they|them|its|their)\b", original, re.IGNORECASE)
    )


def is_ruled_quantity_phrasing(issue: Any) -> bool:
    """amount of input / input amount of 两种语序都常见，不算改错。"""
    original = _val(issue, "original_text").lower()
    blob = " ".join(
        _val(issue, k) for k in ("description", "suggestion")
    ).lower()
    return (
        "amount of input" in original
        and re.search(
            r"ambiguous\s+quantity|unclear\s+whether|语序|表达不准确"
            r"|amount.*mass|mass\s+vs\s+volume"
            r"|completeness.*substance|specify\s+the\s+substance",
            blob,
        )
    )


def is_ruled_future_revision_date(issue: Any) -> bool:
    """修订记录里预告未来版本日期是常规做法，不按“日期无效”上报。"""
    original = _val(issue, "original_text")
    blob = " ".join(_val(issue, k) for k in ("description", "audit_basis", "suggestion")).lower()
    if not re.search(r"revision\s+history|修订记录|release\s+date", blob):
        return False
    if not re.search(r"not\s+in\s+the\s+future|future\s+date|placeholder|日期.*(?:未来|无效|不一致)", blob):
        return False
    years = [int(y) for y in re.findall(r"((?:19|20)\d{2})", original)]
    return bool(years) and max(years) >= 2024


def is_ruled_unit_word_style(issue: Any) -> bool:
    """seconds vs s / minutes vs min 属体例，不影响操作执行。"""
    blob = " ".join(_val(issue, k) for k in ("description", "suggestion"))
    return bool(
        re.search(
            r"'seconds'\s+vs\s+'s'|'min'\s+vs\s+'minutes'|unit\s+abbreviation\s+consistency"
            r"|单位.*(?:缩写|全称).*(?:统一|一致)",
            blob,
            re.IGNORECASE,
        )
    )


# ── 9. 统计必然 / 电气规格 / 符号表释义（2026-12-21 基线 C1/C2/C3） ──
# 用户逐条裁定不算误报的三类：
#   C1 SD≈CV：CV=SD/mean×100%，mean≈100 时 CV%≈SD，是统计必然，不是"数据混淆"；
#   C2 电气规格型号串：250VAC10A / 250VAC, 10A fuse 是整体专有名，不按缺空格定级；
#   C3 符号表释义复现：General warning sign Signifies a general warning 的
#      sign/signifies、hazard 属符号表固定措辞，不按"语义冗余"上报。
_SPEC_TOKEN_RE = re.compile(r"\b(?:SD|CV|C\.V\.)\b", re.IGNORECASE)
_SPEC_CONFUSE_HINT = re.compile(
    r"混淆|混用|误用|混为|重复|冗余|不一致|confus|mix(?:ed|up)|misus",
    re.IGNORECASE,
)


def is_ruled_sd_cv_statistic(issue: Any) -> bool:
    """C1：CV=SD/mean×100% 的统计必然，不报数据混淆。"""
    original = _val(issue, "original_text").strip()
    if not original or not _SPEC_TOKEN_RE.search(original):
        return False
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    return bool(_SPEC_CONFUSE_HINT.search(blob))


# 电气规格：电压/电流/功率单位与保险丝、电源、插座等词连写或逗号并列，属专有名。
_ELEC_SPEC_TOKEN = re.compile(
    r"\d+(?:\.\d+)?\s*(?:kV|mV|VAC|VDC|V|mA|A|kVA|VA|kW|W|Hz)",
    re.IGNORECASE,
)
_ELEC_CONTEXT_HINT = re.compile(
    r"fuse|power\s*cord|power\s*supply|socket|plug|rated"
    r"|保险丝|电源|插头|插座|额定",
    re.IGNORECASE,
)
_SPACE_DEFECT_HINT = re.compile(
    r"空格|间距|连写|粘连|space|spacing",
    re.IGNORECASE,
)


def is_ruled_electrical_spec_string(issue: Any) -> bool:
    """C2：250VAC10A / 250VAC, 10A fuse 整体专有名，不按缺空格定级。"""
    original = _val(issue, "original_text").strip()
    if not original:
        return False
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    if not (_SPACE_DEFECT_HINT.search(blob) or _ELEC_CONTEXT_HINT.search(blob)):
        return False
    return len(_ELEC_SPEC_TOKEN.findall(original)) >= 2


# 符号表标准释义：载体词 + 规范释义词（signifies/warns/indicates/represents…）。
_SYMBOL_DESC_VERB = re.compile(
    r"\b(?:signifies|warns|indicates|represents|denotes|means|alerts)\b"
    r"|释义|表示|指示",
    re.IGNORECASE,
)
# 符号表标准释义的动词首字母大写（Signifies / Warns …），正文句子多为小写，
# 用它把「符号名 + 释义动词」的表格行与正文同义反复区分开。
_SYMBOL_DESC_VERB_CAP = re.compile(
    r"\b(?:Signifies|Warns|Indicates|Represents|Denotes|Means|Alerts)\b"
)
_SYMBOL_REDUNC_HINT = re.compile(
    r"重复|冗余|同义反复|语义重复|赘余|redundan|duplicat|repetition|tautolog",
    re.IGNORECASE,
)


def is_ruled_symbol_table_definition(issue: Any) -> bool:
    """C3：符号表 / 图例表的「符号名 + 标准释义」措辞，不报冗余。"""
    original = _val(issue, "original_text").strip()
    if not original or not _SYMBOL_DESC_VERB.search(original):
        return False
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "rule")
    )
    if not _SYMBOL_REDUNC_HINT.search(blob):
        return False
    if re.search(r"符号表|图例|legend|symbol", blob, re.IGNORECASE):
        return True
    return bool(_SYMBOL_DESC_VERB_CAP.search(original))


# C6 跨语料对照隔离：不得拿其他料号/其他型号/知识库规格当作本册基准。
# 只认"对照来源词"，且不认本册原文中本来就存在的描述，避免把正常的
# 本册内前后不一致误伤掉。
_EXTERNAL_CORPUS_TERMS = (
    "中文版", "中文册", "中文说明书", "知识库", "历史批注", "人工批注",
    "锚点原文", "历史报告", "其他料号", "另一料号", "其他型号", "另一型号",
    "其他市场", "另一市场", "其他版本", "另一版本", "其他文件",
    "其他文档", "相近文档", "同系列文档", "另一产品", "其他产品",
)
_EXTERNAL_CORPUS_EN = re.compile(
    r"\b(?:other\s+(?:model|version|market|document|product)"
    r"|another\s+(?:model|version|market|document|product)"
    r"|compared\s+with\s+the\s+chinese\s+version"
    r"|chinese\s+version|knowledge\s*base|other\s+part\s+number)\b",
    re.IGNORECASE,
)


def is_ruled_external_corpus_reference(issue: Any) -> bool:
    """C6：AI 依据/建议引用非本册语料时降级，不作为本册缺陷定级。

    只作用于 AI 输出；规则来源的 audit_basis 常写「知识库术语库」等合法
    依据，不能按字面误伤。本册原文里本就出现的词不算外部引用。
    """
    if _val(issue, "source").strip().lower() != "ai":
        return False
    original = _val(issue, "original_text")
    blob = " ".join(
        _val(issue, key) for key in ("description", "suggestion", "audit_basis")
    )
    if not blob:
        return False
    if _EXTERNAL_CORPUS_EN.search(blob):
        return True
    return any(term in blob and term not in original for term in _EXTERNAL_CORPUS_TERMS)


# ── 总入口 ─────────────────────────────────────────────────────────
# 第 11 节：001423 专用新增规则（REVIEW_RULED_FP_STRICT 控制，默认开启）。
# 这批规则只针对 PDF 抽取伪影/体例争议，实测可能误伤 goldset 的单位空格、
# 标点类真问题，故提供总开关以便 A/B 归因。
_STRICT_ONLY_RULES = (
    is_ruled_word_split_artifact,
    is_ruled_parenthesis_space_style,
    is_ruled_micro_sign_variant,
    is_ruled_table_text_inference,
    is_ruled_step_number_text_artifact,
    is_ruled_punctuation_only_artifact,
    is_ruled_label_case_style,
    is_ruled_trademark_symbol_requirement,
    is_ruled_uncertain_spellcheck,
    is_ruled_watermark_text,
    is_ruled_fixed_regulatory_phrase,
    is_ruled_brand_case_reverse,
    is_ruled_roman_numeral_style,
    is_ruled_pronoun_ambiguous,
    is_ruled_quantity_phrasing,
    is_ruled_future_revision_date,
    is_ruled_unit_word_style,
)


def should_drop_ruled_fp(issue: Any, content: str = "") -> bool:
    base = (
        is_ruled_warning_template(issue)
        or is_ruled_chapter_page_reference(issue)
        or is_ruled_icon_artifact(issue)
        or is_ruled_table_header_concat(issue)
        or is_ruled_unit_zh_connect(issue)
        or is_ruled_ui_label_grammar(issue)
        or is_ruled_ui_identifier_space(issue)
        or is_ruled_ui_literal_field(issue)
        or is_ruled_path_space(issue)
        or is_ruled_ai_non_actionable(issue)
        or is_ruled_learned_patch_overfit(issue)
        or is_ruled_politeness(issue)
        or is_ruled_spacing_style(issue)
        or is_ruled_vague_term_claim(issue)
        or is_ruled_positive_verdict(issue)
        or is_ruled_ai_glued_word(issue, content)
        or is_ruled_sd_cv_statistic(issue)
        or is_ruled_electrical_spec_string(issue)
        or is_ruled_symbol_table_definition(issue)
        or is_ruled_uncertain_spellcheck(issue)
        or is_ruled_external_corpus_reference(issue)
    )
    if base:
        return True
    if not _strict_ruled_fp_enabled():
        return False
    return any(rule(issue) for rule in _STRICT_ONLY_RULES)


def should_force_drop_ruled_fp(issue: Any) -> bool:
    """人工已反复标注为误报的类型：即使命中 spacing/term 软过滤也必须硬删。

    软过滤原本是为了保留中文 HIV 项目里真实存在的空格/术语争议；但
    001423 这类 PDF 说明书中，表格/步骤/括号/品牌/代词等已经被人工
    逐条确认为抽取伪影，继续转 HOLD 只会让报告继续显示误报。
    """
    if not _strict_ruled_fp_enabled():
        return False
    return any(rule(issue) for rule in _STRICT_ONLY_RULES)


def should_hold_ruled_fp(issue: Any) -> bool:
    """软过滤：不应硬删、但证据不足以直接确认的问题降级为 HOLD。

    回归背景：中文 HIV-GenomePro 实测 158 条在持久化关口被
    `should_drop_ruled_fp` 硬删到 80 条，其中大量是真实空格/术语问题
    （`Hiv_trace` 大小写、`HIV_Drug_ Resistance`、`input_ files`）。
    这些类型属于“风格/一致性”争议，不应静默消失；保留为 HOLD，
    由人工在待裁定表中裁定，既保召回又不污染 confirmed。
    """
    return is_ruled_spacing_style(issue) or is_ruled_vague_term_claim(issue)
