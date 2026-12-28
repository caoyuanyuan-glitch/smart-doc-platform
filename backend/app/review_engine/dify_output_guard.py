"""参考 dify-MCP v3.3.10 / SYSTEM 提示词 v5 的输出层硬门禁（降噪）。

与平台既有 `ruled_false_positives.py` / `false_positive_fingerprint.py` 的分工：
- 后者针对**具体规则族**逐条判定（精细、按规则）；
- 本模块是**输出层自洽 + 通用伪影/已裁定/风格三档分流**，在 AI 结果进入
  confirmed 问题表之前兜底，专门拦截 dify 25 份 4232 条实测里反复出现的
  「自述不报」「problem 无实质」「外部语料对照」「页眉拼接/图标视觉伪影」
  「风格偏好」等输出层噪声。

口径红线（与 dify hard_filter.py selftest 18 条一致）：
  标点前空格=真问题、词紧邻重复=真问题、℃单位前缺空格=真问题、规范引用大小写=真问题，
  一律 KEEP，不得按「空格/重复/大小写」关键词一刀切删除。

自包含，不依赖使用者工作区路径；可用 `--selftest` 跑 18 条诱饵探活。
"""
from __future__ import annotations

import collections
import re

# ---------------- 归一化 ----------------

def _norm_quote(s):
    return re.sub(r"[^\w一-鿿 ]", "", re.sub(r"\s+", " ", (s or "")).strip().lower())[:80]


def _blob(x):
    return " ".join([
        str(x.get("description") or ""),
        str(x.get("rule") or ""),
        str(x.get("audit_basis") or ""),
        str(x.get("suggestion") or ""),
        str(x.get("original_text") or ""),
    ])


# ---------------- 档 1：PDF 伪影 / 视觉（文本层取不到或页面上不这么显示） ----------------

ARTIFACT_PAT = [
    (r"章节标题在片段|标题在片段中重复|页眉.{0,8}(?:拼接|混入)|页脚.{0,8}(?:拼接|混入)", "页眉/页脚拼接"),
    (r"(?:缺少|缺).{0,6}(?:分隔线|框线)|表格.{0,8}(?:分隔|框线)|缺表头行", "表格框线/视觉"),
    (r"图标|按钮名|无法判断点击何物|缺少具体图标|点击何物", "图标/控件视觉"),
    (r"公式.{0,8}(?:排版|错位|混乱)|分数线|分母位置|缺少.{0,6}(?:除号|比值符号|运算符)", "公式排版"),
    (r"项目符号.{0,10}(?:显示为|缺|不可)|符号.{0,6}(?:显示为|为「)|私有区字符", "项目符号/私有区字符"),
    (r"文本层|提取伪影|ToUnicode", "文本层自述"),
    (r"每.{0,4}(?:两个)?字母.{0,6}空格|字间空格|字母间.{0,4}空格", "字间空格自述"),
]
SPACED_RE = re.compile(r"(?:\b[A-Za-z]\s){4,}")

# ---------------- 档 2：已裁定免报（精确到主张，不是提及） ----------------

CELS_SYMBOL = r"(?:℃|°C|摄氏度)"
CELS_CHOICE = r"(?:统一|混用|半角|全角|符号|字符|写法|而非|应使用|建议使用|不一致|规范)"
CELS_SPACE = (r"(?:℃|°C|温度符号|温度单位).{0,8}(?:前|后)?(?:缺|少|无|不统一|未).{0,6}空格|"
              r"(?:℃|°C).{0,20}(?:之间|前).{0,6}(?:有|多).{0,4}空格|"
              r"(?:数字|数值).{0,6}(?:与|和).{0,6}(?:℃|°C).{0,8}空格|"
              r"(?:前|后)空格不统一|℃\s*前缺空格")
RULED_PAT = [
    (r"contact\s+the\s+technical\s+support.{0,50}(?:专用写法|固定表达|公司固定|不改|保留)", "我方专用写法"),
    (r"\b\d,\d{3}\b.{0,28}(?:小数点|千分位|欧标|EN\s*/?\s*IEC)", "欧标逗号小数点"),
    (r"嵌套编号|1\.\s*(?:与|和)\s*1\)", "嵌套编号 1. 与 1)"),
    (r"flowcell.{0,14}(?:分开|空格|连写)", "flowcell 连写"),
    (r"®.{0,26}(?:重复|再次|不必|无需|不要求)", "商标 ® 不重复"),
    (r"\b\d+\s*[-–~]\s*\d+\s*V~|\b240\s*V~", "240 V~ 写法"),
    (r"使用期限.{0,14}环保使用期限|环保使用期限.{0,14}使用期限", "使用期限 ≠ 环保使用期限"),
    (r"(?:海外|英文).{0,10}(?:手册|说明书).{0,14}(?:只有?\s*Email|无电话|未写电话)", "海外手册无电话"),
    (r"(?:文件名|占位符).{0,10}拼接", "文件名/占位符拼接"),
]

# ---------------- 档 3：风格偏好（降级不删，进风格建议/HOLD） ----------------

STYLE_PAT = [
    (r"建议改为|建议使用|建议统一|建议调整|建议补充|建议增加|建议删|可简化|可优化", "建议型措辞"),
    (r"表述生硬|表述模糊|表述别扭|口语化|语义不清|表意不清|指代不明|语序别扭|不够自然|不自然|表达不地道", "主观措辞"),
    (r"冗余|多余|不必要|可省略|累赘", "冗余判断"),
    (r"结构不一致|格式不一致|前后不统一|风格不统一|不一致$|不一致。", "不一致声明"),
    (r"不够严谨|衔接不够|可读性|不够清晰|可更好|可更明确", "程度判断"),
]

# ---------------- 档 4：输出层自洽（最硬，不依赖对错判断） ----------------

SELFDENY_RE = re.compile(
    r"不构成.{0,8}(?:问题|不一致)|不报[。，,；;]?\s*$|不报[。，,；;]|属正常|无需修改|不需修改|"
    r"不视为问题|可忽略|非问题|撤回该条|删除该条|应删除本条|按规范保留|保留观察"
)
VAGUE_PROBLEM = {
    "格式", "统一格式", "格式问题", "表述问题", "建议修改", "建议核实", "需核实", "待确认",
    "不一致", "不统一", "需确认", "请核实", "建议调整", "有误", "错误", "不规范",
    "同上", "同前", "同上。", "同前。", "拼写错误", "标题格式",
}
HAS_FIX_RE = re.compile(r"改为|应为|应改|补充|删除|统一为|调整|建议|核实|确认|加空格|去空格")
PUNCT_SPACE_RE = re.compile(r"\s+[,.;:!?)]")
PUNCT_SPACE_CLAIM = re.compile(r"(?:逗号|句号|标点|分号).{0,6}(?:前|后)?(?:有|多|缺|少).{0,4}空格|前有多余空格|之间多余空格")

# ---------------- G1：外部语料对照（串入门禁） ----------------

EXT_TERMS = ["中文版", "中文册", "中文说明书", "知识库", "批注", "历史报告",
             "历史批注", "锚点", "另一型号", "其他型号", "另一市场", "其他市场",
             "joe", "tina", "lancymiao", "shaolijuan"]


def external_reference(x):
    """problem/suggestion 引用外部语料，但该词不在本条原文引文中 → 串入。"""
    q = str(x.get("original_text") or "")
    for field in ("description", "suggestion", "audit_basis"):
        text = str(x.get(field) or "")
        for term in EXT_TERMS:
            if term.lower() in text.lower() and term.lower() not in q.lower():
                return "G1 外部语料「%s」" % term
    return None


def triage(x):
    """返回 (档位, 依据, 说明)。优先级：自洽 > 伪影 > 免报 > 风格 > 保留。"""
    b = _blob(x)
    p = str(x.get("description") or x.get("rule") or "").strip()
    s = str(x.get("suggestion") or "").strip()
    q = str(x.get("original_text") or "")

    # 档 4 先跑：输出自相矛盾最确定
    if SELFDENY_RE.search(p):
        return "DROP_ARTIFACT", "自述不报却输出", "problem 含自我否决表述"
    if p in VAGUE_PROBLEM or len(p) <= 4:
        return "DROP_ARTIFACT", "problem 无实质内容", "problem=%r" % p
    ext = external_reference(x)
    if ext:
        return "DROP_ARTIFACT", ext, ""

    for pat, why in ARTIFACT_PAT:
        if re.search(pat, b):
            return "DROP_ARTIFACT", why, ""
    if SPACED_RE.search(q):
        return "DROP_ARTIFACT", "字间空格实样", "连续单字母被空格分隔"

    # ℃ 先判「缺空格」（真）再判「符号之争」（免）
    if re.search(CELS_SPACE, b):
        return "KEEP", "", "℃ 单位空格类"
    if re.search(CELS_SYMBOL, b) and re.search(CELS_CHOICE, b):
        return "DROP_RULED", "℃ 符号选择之争", ""

    if re.search(r"contact\s+the\s+technical\s+support", b) and re.search(
        r"专用写法|固定表达|公司固定|保留不报|按规范保留", b
    ):
        return "DROP_RULED", "我方专用写法", ""

    for pat, why in RULED_PAT:
        if re.search(pat, b):
            return "DROP_RULED", why, ""

    if not s and not HAS_FIX_RE.search(p):
        return "DROP_ARTIFACT", "无改法不可执行", "suggestion 空且 problem 无具体改法"

    # 标点前空格=真问题：必须抢在 STYLE_PAT「多余/冗余」之前
    if PUNCT_SPACE_CLAIM.search(p) and PUNCT_SPACE_RE.search(q):
        return "KEEP", "", "标点前空格=真"

    for pat, why in STYLE_PAT:
        if re.search(pat, b):
            return "DOWNGRADE", why, ""

    return "KEEP", "", ""


def dedup(rows):
    """同 doc + 同归一化引文 → 合并一条，记 merged_count。"""
    groups = collections.OrderedDict()
    for r in rows:
        key = _norm_quote(str(r.get("original_text") or ""))
        if not key:
            continue
        groups.setdefault(key, []).append(r)
    out, merged = [], 0
    for g in groups.values():
        g.sort(key=lambda r: -len(str(r.get("suggestion") or "")))
        rep = dict(g[0])
        rep["merged_count"] = len(g)
        if len(g) > 1:
            merged += len(g) - 1
        out.append(rep)
    return out, merged


def apply_dify_output_guard(issues, mark_hold=None, mark_suppressed=None):
    """对 AI issue 应用输出层门禁。确定性规则来源不动。

    返回 (issues, stats)：
      - DROP_ARTIFACT / DROP_RULED → suppressed（留痕，不进问题表）
      - DOWNGRADE → hold（风格偏好，不进 confirmed 问题表）
      - KEEP → 原样
    """
    stats = collections.Counter()
    why_stat = collections.defaultdict(collections.Counter)
    if not issues:
        return issues, dict(stats)
    for issue in issues:
        src = str(issue.get("source", "") or "").lower()
        if src != "ai":
            stats["skip_deterministic"] += 1
            continue
        p = str(issue.get("publish_state") or "confirmed")
        if p in ("suppressed", "hidden"):
            stats["already_suppressed"] += 1
            continue
        tier, why, note = triage(issue)
        stats[tier] += 1
        if why:
            why_stat[tier][why] += 1
        if tier in ("DROP_ARTIFACT", "DROP_RULED"):
            if mark_suppressed:
                mark_suppressed(issue, "dify_guard:%s" % (why or tier))
            else:
                issue["publish_state"] = "suppressed"
                issue["suppressed_reason"] = "dify_guard:%s" % (why or tier)
        elif tier == "DOWNGRADE":
            if mark_hold:
                mark_hold(issue, "dify_style:%s" % (why or "风格偏好"))
            else:
                issue["publish_state"] = "hold"
                issue["hold_reason"] = "dify_style:%s" % (why or "风格偏好")
    return issues, {
        "tiers": dict(stats),
        "reasons": {k: dict(v) for k, v in why_stat.items()},
    }


SELFTEST_CASES = [
    ("DROP_ARTIFACT", "多余定冠词 the，但属我方专用写法保留不报。", "", "contact the technical support", "自述不报"),
    ("DROP_ARTIFACT", "格式", "统一格式", "71474-1L", "无实质 problem"),
    ("DROP_ARTIFACT", "项目符号与文本间缺少空格", "符号后加空格", "18 Megohms (MΩ) water", "项目符号伪影"),
    ("DROP_ARTIFACT", "标题在片段中重复出现两次", "", "FCC statement", "页眉拼接"),
    ("DROP_ARTIFACT", "每两个字母之间有空格", "删除多余空格", "E n s u re  t h a t  t h e re  a re", "字间空格"),
    ("DROP_ARTIFACT", "公式排版混乱，缺少分数线", "改为分式", "Vn = Data output required", "公式伪影"),
    ("DROP_ARTIFACT", "与中文版本相比温度范围不一致", "改为 15℃~30℃", "Operate at 2℃~8℃", "G1 外部语料"),
    ("DROP_RULED", "℃ 符号使用全角字符，与文档其他温度单位格式不一致", "统一为 °C", "Validity period 1 month at 4 ℃", "℃ 符号选择"),
    ("DROP_RULED", "多余定冠词 the，属我方专用写法", "", "contact the technical support in advance", "我方专用写法"),
    ("DROP_RULED", "编号体系混用，出现 1. 与 1) 嵌套编号", "统一编号", "1. Prepare 1) Add water", "嵌套编号"),
    ("DOWNGRADE", "建议改为 the relevant reagent kit user manual", "建议改为…", "reagent kit user manual", "建议型"),
    ("DOWNGRADE", "表述冗余，可简化为 shorter version", "可简化", "that are used for the purpose of", "冗余"),
    ("DOWNGRADE", "与前文格式不一致", "统一格式", "Table 3", "不一致声明"),
    ("KEEP", "逗号前有多余空格", '改为 "Shut down, and"', "Select > Shut down , and select Shut down > Yes", "标点前空格=真"),
    ("KEEP", "For 重复出现两次，多一个 For", '改为 "For Research Use Only"', "For For Research Use Only. Not for use in diagnostic procedures.", "词重复=真"),
    ("KEEP", "part 首字母未大写，标准法规引用应为 Part 15", '改为 "Part 15"', "part 15 of the FCC rules", "规范引用大小写=真"),
    ("KEEP", "温度符号前缺空格，应为 -20 ℃", '改为 "-20 ℃"', "置于-20℃预冷的甲醇中", "℃ 单位空格=真"),
    ("KEEP", "cross contamination 缺连字符", '改为 "cross-contamination"', "may result in waste leakage and cross contamination", "术语=真"),
]


def selftest():
    fails = []
    for want, prob, sug, quote, label in SELFTEST_CASES:
        x = {"description": prob, "suggestion": sug, "original_text": quote,
             "rule": "AI", "audit_basis": ""}
        got, why, _ = triage(x)
        ok = got == want
        if not ok:
            fails.append((label, want, got, why))
    if fails:
        return False, fails
    return True, []
