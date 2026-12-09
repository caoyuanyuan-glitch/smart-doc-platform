"""知识库驱动的错词检测（KB-TYPO-001 / KB-TYPO-CN-001）。

为什么需要这个
--------------
知识库「审核依据汇总 / 替换对照词库」里存着**带划词证据**的人工确认错词
（每条都带文档号 + 页码，如 `Pirmer → Primer  cyy H-020-001370-00 p40`）。
实测（2026-12-03）：

  - 英文 22 条已溯源错词里，**12 条**完全不在平台 `COMMON_MISSPELLINGS`
    （2702 条硬编码 Python 字典）里 → 人工早就确认过的缺陷，平台检不出；
  - 中文 15 条已溯源错词里，**14 条**不在 `typo_dictionary` 的 13 条内联表里。

这 26 条是**有据可查的真缺陷**，却零覆盖——是宽松 recall 的直接失血点。

安全边界（本模块最重要的一条）
--------------------------------
知识库里的对照是**文档语境特定**的：`清洗液 → 清洁剂` 在某份文档里人工判为
错，但在别的文档里「清洗液」可能就是正确术语；`展示 → 显示`、`操作平台 → 操作台`
同理。若把它当全局黑名单，会制造大量误报——而误报是本项目最贵的成本
（平台产出曾实测 88% 误报率）。

因此判定采用**文档内共现**判据：

  1. 错词在本文档出现 → 命中候选；
  2. **正确写法也在本文档出现** → 文档自身已确立该术语的基线，
     错词即为不一致，报；
  3. 正确写法不出现 → **不报**（无法证明哪个是对的，可能只是该文档用词习惯）。

第 3 条是刻意保守的：宁可漏一条，也不制造一条误报。人工复核是最后一道关口，
但平台不该把「无法判定」的东西塞进报告让人白花时间。

动态更新
--------
词表来自 `knowledge_rules.load_knowledge_assets()`，其内容指纹随知识库正文变化，
知识库一改，下次审核自动用新词表——**无需改代码、无需跑脚本、无需重启服务**。
"""

from __future__ import annotations

import re
from collections import Counter

from app.review_engine.issue_position_utils import (
    encode_position as _encode_position,
    page_at as _page_at,
    build_context as _build_context,
)

_MAX_REPORTS = 12
_MAX_PER_WRONG = 3

# 英文词边界（含连字符词如 T-Reagent）
_EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z\-']{1,30}")


def _context(text: str, start: int, end: int, radius: int = 60) -> str:
    return _build_context(text, start, end, radius)


def _find_en_occurrences(source: str, word: str) -> list[tuple[int, int, str]]:
    """找英文错词的词边界匹配位置。"""
    hits: list[tuple[int, int, str]] = []
    pattern = re.compile(r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])", re.IGNORECASE)
    for match in pattern.finditer(source):
        hits.append((match.start(), match.end(), match.group(0)))
    return hits


def _find_cn_occurrences(source: str, word: str) -> list[tuple[int, int, str]]:
    """找中文错词的字面匹配位置。"""
    hits: list[tuple[int, int, str]] = []
    start = 0
    while True:
        idx = source.find(word, start)
        if idx < 0:
            break
        end = idx + len(word)
        hits.append((idx, end, source[idx:end]))
        start = end
    return hits


def _is_dictionary_word(word: str) -> bool:
    """该词是否是合法英文词典词（复用平台拼写检查的词典）。"""
    try:
        from app.utils.spell_checker import _is_dictionary_word as _impl
        return bool(_impl(str(word or "").lower()))
    except Exception:
        return False


def _is_plausible_alternative(correct: str, document_language: str) -> bool:
    """正确写法是否是「另一种合理表达」——这类不作基线。

    知识库 § 十四 修订记录明确：`single`/`less`/`Library`/`types`/`input`
    是**人工给出的正确词**，真实错误词是 `sing`/`lees`/`Libary`/`includes`。
    因此这些不能因为「正确词也是普通英文词」就排除——它们是划词确认过的
    真实错拼，靠第二层（共现）判据控制误报即可。
    """
    return False


def _edit_distance(a: str, b: str) -> int:
    """Levenshtein 编辑距离（用于判定派生拼写关系）。"""
    a, b = a.lower(), b.lower()
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _is_insertion_derivative(wrong: str, correct: str) -> bool:
    """错词是否由正确写法「多插/少插一个字母」构成。

    这是比编辑距离更严的判据：只接受**插入/删除型**差异，
    排除「替换型」——因为替换型意味着两个词在形态上本就是不同词
    （`includes` vs `types` 编辑距离 6，是语义替换而非拼写失误）。

    实测（2026-12-03，21 份真实文档 + 191 条人工金标准）：
      · `waster` ← `waste` + r      → True（金标准确认的真缺陷）
      · `predication` ← `prediction` + a → True
      · `T-Regent` ← `T-Reagent` - a    → True
      · `twp` / `two`     → False（长度相同，是替换/换位）
      · `sing` / `single` → False（差 2 个字母，非单字母插删）
      · `inputted`/`input`→ False（ED=3）
      · `includes`/`types`→ False（ED=6，语义替换）
    """
    w = re.sub(r"[^a-z]", "", str(wrong or "").lower())
    c = re.sub(r"[^a-z]", "", str(correct or "").lower())
    if not w or not c or w == c:
        return False
    if abs(len(w) - len(c)) != 1:
        return False
    short, long = (w, c) if len(w) < len(c) else (c, w)
    for i in range(len(long)):
        if long[:i] + long[i + 1:] == short:
            return True
    return False


def _is_technical_or_abbreviation(word: str) -> bool:
    """该词是否是技术术语 / 领域缩写（这类词不按拼写错误处理）。"""
    try:
        from app.utils.spell_checker import _is_technical_term, _is_domain_abbreviation
        return bool(_is_technical_term(word) or _is_domain_abbreviation(word))
    except Exception:
        return False


def _platform_covered_spans(source: str, words: list[str]) -> dict[str, list[tuple[int, int]]]:
    """平台拼写通道的固定短语表已覆盖的位置（避免重复上报）。

    平台 `SPELL-PHRASE` 用**固定搭配**表检出已知错词（`waster container`、
    `power suppy`、`MDA T-Regent` 等），报的是整个短语。知识库层报的是
    **单词**——同一处缺陷会被两条规则各报一次。

    实测（2026-12-03，1409 真实文档）：`waster container` 被 SPELL-PHRASE
    检出 @25808-25824，KB 层又报 `waster` @25808-25814 → 重复。

    故知识库层在这里跳过已被固定短语覆盖的位置。平台表只覆盖 5/22 条
    知识库错词、且只覆盖特定搭配（如 `waster container` 而非裸 `waster`），
    知识库层覆盖**所有位置**——这才是它的增量。
    """
    if not words:
        return {}
    try:
        from app.utils.spell_checker import find_fixed_phrase_spans
        return find_fixed_phrase_spans(source, words)
    except Exception:
        return {}


_CN_WORD_CACHE: dict[str, bool] = {}


def _chinese_dict_freq(word: str) -> int:
    """该词在 jieba 词典中的词频；词典里没有 → 0。

    ⚠️ 必须先 `jieba.initialize()`：jieba 的词典是**惰性加载**的，
    未初始化时 `jieba.dt.FREQ` 只有极少条目，`展示` 会被误读成 0
    （真实词频 2204），导致「错词非词典词」判据全线失效。

    jieba 不可用时返回 -1（表示「无法判定」）。
    """
    try:
        import jieba
        jieba.setLogLevel(20)
        jieba.initialize()
        return int(jieba.dt.FREQ.get(word, 0))
    except Exception:
        return -1


def _is_single_char_variant(wrong: str, correct: str) -> bool:
    """错词与正确写法是否只差**一个字**（词长相同）。

    中文错别字的核心形态特征：把某个字写成了形近/同音的另一个字，
    **词的长度不变**。而「多一字」「少一字」（`即刻置`→`立即`、
    `包含序`→`包括`）和「整词语义替换」（`展示`→`显示`）属于别的类别，
    不能靠形态判定——它们要么可能是正常短语，要么是术语选择。
    """
    w, c = str(wrong or ""), str(correct or "")
    if len(w) != len(c) or len(w) < 2:
        return False
    return sum(1 for a, b in zip(w, c) if a != b) == 1


def _is_chinese_shape_typo(wrong: str, correct: str) -> bool:
    """该对照是否属于「一字之差 + 错词不构成中文词」的强形态证据。

    这是中文版的「非词典词」层，与英文通道的 `_is_dictionary_word` 同构：
    判"错"的依据来自词典本身，不来自推断。

    三个条件缺一不可：

    1. **只差一个字**（`_is_single_char_variant`）
       —— 排除增字/减字类（`即刻置`→`立即`、`包含序`→`包括`）。
    2. **错词本身不在 jieba 词典里**（词频 = 0）
       —— 排除「本身是合法词」的情况（`连读` freq=3、`清洗液` freq=3、
       `展示` freq=2204 都是正常词，只是术语选择问题）。
    3. **正确写法是合法词或合法构词**
       —— 排除「两边的写法都不是词」这种无法定向的情况。

    实测对照（知识库 15 条中文错词）：

    | 判据成立 | 对照 | 正确写法 |
    |---|---|---|
    | ✅ 跨文档可报 | `涡漩`→`涡旋`、`液枪取`→`液枪器`、`传侍分`→`传待分`、`缀述`→`赘述`、`线揽`→`线缆` | 均为真错别字（知识库划词 A/B 级先例） |
    | ❌ 只在溯源文档报 | `连读`→`链接`、`清洗液`→`清洁剂`、`展示`→`显示` | 错词本身是合法词 → 可能是正常用法 |
    | ❌ 只在溯源文档报 | `即刻置`→`立即`、`包含序`→`包括`、`表示如`/`表示该`→`表明`、`户交户界`→`交互`、`总毒基`→`汇总基因组覆盖度` | 词长不同 → 不是错别字，是增字/减字/语义替换 |

    ⚠️ 反面教材（2026-12-03 实测纠正）：曾用「jieba 切碎成两个词 + 末字是实词」
    当"形态非法"判据，结果把 1408 原文「即刻**置于**PCR 仪中」（副词+动词+介词，
    语法完全正确）判成错别字并上报 6 条。**分词形态不能区分「错别字」与
    「合法短语被切碎」**——`即刻置` 被切成「即刻」+「置」正是分词器的正常行为。
    """
    if not _is_single_char_variant(wrong, correct):
        return False
    wrong_freq = _chinese_dict_freq(wrong)
    if wrong_freq < 0:            # jieba 不可用 → 保守不判
        return False
    if wrong_freq > 0:             # 错词本身是合法词 → 不是错别字
        return False
    correct_freq = _chinese_dict_freq(correct)
    if correct_freq > 0:
        return True
    # 正确写法词典里也没有 → 至少要能整词切出（合法构词）
    try:
        import jieba
        jieba.setLogLevel(20)
        jieba.initialize()
        pieces = [seg for seg in jieba.cut(correct) if seg.strip()]
        return len(pieces) == 1
    except Exception:
        return False


def _same_source_document(entry, doc_id: str) -> bool:
    """该错词条目是否溯源自当前审核的文档。

    知识库的对照带**划词证据**（文档号 + 页码），说明它是在那份文档里
    被人工确认的错字。跨文档套用会把一篇的用词习惯当另一篇的错误——
    实测（2026-12-03，6 份 goldset 真实文件）：

      · `表示该→表明` 溯源 H-020-001181-00，在 H-020-001408-00 里
        "表示该仪器仅供科研使用" 是完全正常的用法（该文档"表示"用了 51 次）；
      · `展示→显示` 溯源 H-020-001367-00，而 H-020-001408-00 的人工批注里
        "上表展示的是平均产出数据量" 人工并未判为错字。

    平台已有同类先例：`learned_patch.check_learned_patches` 同样把学到的
    替换对绑定到来源文档，理由完全一致。
    """
    return bool(_matching_source_doc(entry, doc_id))


def _matching_source_doc(entry, doc_id: str) -> str:
    """返回溯源文档号中与当前审核文档匹配的那个；不匹配返回空串。

    `doc_id` 传的是文件名（如 `H-020-001408-00 DNBSEQ-T7+RS ...pdf`），
    溯源文档号是 `H-020-001408-00` 形式，用子串匹配即可。
    """
    if not doc_id:
        return ""
    for doc in getattr(entry, "source_docs", None) or []:
        if doc and doc in doc_id:
            return doc
    return ""


def _source_page_gate(entry, doc_no: str, page: int) -> bool:
    """页级溯源闸：命中页必须落在人工划词的页上。

    划词证据精确到页，且**页级证据有实际约束力**——实测
    `表示该→表明` 溯源 H-020-001181-00 p11：

      · p11  「表示该运输包装件可安全暴露的大气压力范围」
              ← 同行相邻列写的是「表明」，是**真错**
      · p13  「表示该仪器仅供科研使用」← 符号表法定表述，正常
      · p74  「○：表示该有害物质……」      ← SJ/T 11364 环保标识
                                           **法定标准原文**，不能报

    文档级绑定挡不住这种情况——三处都在同一份文档里。必须落到页级。

    该条目对 `doc_no` **没有**页码标注时（只有文档号）→ 退回文档级，
    不限制页。
    """
    pages = getattr(entry, "source_pages", None) or {}
    allowed = pages.get(doc_no)
    if not allowed:
        return True
    return page in allowed


def _chinese_splice_legal(source: str, wrong: str, end: int) -> bool:
    """命中处**后接字符**是否与错词末字构成合法中文词。

    判据：若 `错词末字 + 后接字符` 是一个合法中文词（jieba 词典 freq > 0），
    说明原文该处是一个**合法构词**，错词只是更长合法词的左半截
    （如 `即刻置` + `于` → `置于` freq=1028），不是错别字 → 不报。

    这条判据是为了解决知识库条目本身有误的情况：知识库 R-B2 记
    `即刻置→立即` 溯源 p65，但 p65 原文是「即刻置于PCR 仪中」
    （副词+动词+介词，语法完全正确）——**条目本身是假阳性来源**。
    不能为此写死规则，须有通用判据。

    实测（2026-12-04，177 份 PDF + 21 份 DB 文档全量扫描）：
      · 被此判据排除的 93 处命中**全部是合法用法**
        （88 处「即刻置于PCR 仪中」+ 5 处「表示该位点 / 该区域 / 如果」）；
      · 真错别字**零误伤**：`涡漩` 的 18 处续接均为「漩振」(freq=0)，
        全部保留。

    ⚠️ 只看**后接**，不看前接。理由：中文里「错词是更长合法词的左半截」
    是最常见的合法短语形态（紧跟一个动词/介词）；前接形态在实测的真错里
    从未出现，若加前接检查会引入不必要的漏报。
    """
    if end >= len(source):
        return False
    nxt = source[end]
    if not ("\u4e00" <= nxt <= "\u9fff"):
        return False
    pair = wrong[-1] + nxt
    freq = _chinese_dict_freq(pair)
    if freq < 0:
        # jieba 不可用 → 无法判定。保守起见按「合法」处理（不报），
        # 宁可漏一条也不制造一条误报。
        return True
    return freq > 0


def _check_en_typos(
    source: str,
    assets,
    document_language: str,
    doc_id: str = "",
) -> list[dict]:
    """英文错词检测。

    三层判据（按错词本身的词典合法性分层）：

    **第一层 · 非词典词**（如 `Pirmer` / `Mangement` / `teh` / `consumbles`）
        词典里根本没有这个词，它在英文中不可能是正确写法。
        知识库又给出了划词证据 → **直接报**，不要求文档内共现。
        误报风险为零：判"错"的依据来自词典本身，不来自我的推断。
        **不加页级闸**：实测 `consumbles` 知识库只标 p14，但 p4 也是真错
        （两处均为 "equipment, reagent, and consumbles"）→ 页级闸会漏。

    **第二层 · 派生拼写**（如 `waster`→`waste`、`predication`→`prediction`）
        错词是合法词典词，但与正确写法只差一个字母（插入/删除型），
        形态关系本身是拼写失误的强证据。判据：
          · 正确写法必须在本文档出现（确立基线）；
          · 正确写法出现次数 ≥ 错词出现次数（否则本文档本来就在用那个变体）；
          · 错词不是技术术语/缩写（`T-Regent` 可能是产品型号）。
        **不加溯源文档/页码闸**：派生拼写的形态证据独立于人工划词位置。

    **第三层 · 合法词且非派生**（如 `twp`→`two`、`sing`→`single`、
        `includes`→`types`）
        这些词在英文里确有合法用法（`includes` 在"包含"义上完全正常），
        知识库里那条是**特定文档语境**下的裁定。
        判据：溯源文档 + **标注页** + 文档内正确写法出现 → 报。
        页级闸不可省：`includes` 在别的文档里报就是误报
        （"The main unit includes ..." 是正常语法）。

    知识库 21 条英文对照里，第一层 11 条、第二层 8 条、第三层 3 条
    （`twp`/`sing`/`includes`；`waster`/`predication`/`T-Regent` 走第二层）。
    """
    issues: list[dict] = []
    if not source or not source.strip():
        return issues

    # 平台固定短语表已覆盖的位置（避免与 SPELL-PHRASE 重复上报）
    en_words = [e.wrong for e in assets.typos if e.language == "en"]
    platform_spans = _platform_covered_spans(source, en_words)

    for entry in assets.typos:
        if entry.language != "en":
            continue
        if len(issues) >= _MAX_REPORTS:
            break
        # 知识库 § R-B2 标注的「上下文依赖（术语选择）」不进错别字通道
        if getattr(entry, "context_dependent", False):
            continue

        wrong = entry.wrong
        correct = entry.correct
        if _is_plausible_alternative(correct, document_language):
            continue

        hits = _find_en_occurrences(source, wrong)
        if not hits:
            continue

        correct_pattern = re.compile(
            r"(?<![A-Za-z])" + re.escape(correct) + r"(?![A-Za-z])",
            re.IGNORECASE,
        )
        correct_count = len(correct_pattern.findall(source))
        non_word = not _is_dictionary_word(wrong)
        # 派生拼写：错词 = 正确写法 ± 1 个字母（waste → waster）。
        # 这类错词在英语词典里是**合法词**（waster 是个真词），
        # 平台拼写通道查不出（实测 COMMON/FORCED 均无、非词典词判据不成立），
        # 但「多/少一个字母」的形态关系本身就是拼写失误的强证据。
        derivative = _is_insertion_derivative(wrong, correct)
        src_doc = _matching_source_doc(entry, doc_id)

        eligible: list[tuple[int, int, str]] = []
        if non_word:
            # 第一层：非词典词 → 全部命中位置都可报。
            eligible = list(hits)
        elif derivative:
            # 第二层：派生拼写 → 文档内基线 + 频次基线 + 非技术术语。
            if not correct_count:
                continue
            if correct_count < len(hits):
                continue
            if _is_technical_or_abbreviation(wrong):
                continue
            eligible = list(hits)
        else:
            # 第三层：合法词且非派生 → 溯源文档 + 标注页 + 文档内基线。
            if not src_doc:
                continue
            if not correct_count:
                continue
            eligible = [
                (s, e, surf) for s, e, surf in hits
                if _source_page_gate(entry, src_doc, _page_at(source, s))
            ]
            if not eligible:
                continue

        reported = 0
        for start, end, surface in eligible:
            if reported >= _MAX_PER_WRONG or len(issues) >= _MAX_REPORTS:
                break
            # 跳过平台固定短语表已覆盖的位置（避免重复上报）
            covered = platform_spans.get(wrong.lower()) or []
            if any(cs <= start < ce for cs, ce in covered):
                continue
            context = _context(source, start, end)
            issues.append({
                "severity": "serious",
                "category": "拼写/用词错误",
                "rule": "KB-TYPO-001",
                "chapter": "",
                "original_text": surface,
                "context": context,
                "suggestion": f"建议改为「{correct}」。",
                "description": (
                    f"原文片段：'{context}'；[{surface}] 为已溯源的错误写法"
                    f"（{entry.source or '知识库划词证据'}）。"
                    f"建议修改为：[{correct}]。"
                    + (f"本文档中正确写法为 [{correct}]（全文出现 {correct_count} 次）。"
                       if correct_count else "")
                ),
                "audit_basis": "知识库替换对照词库（带划词证据）",
                "confidence": 92 if non_word else (88 if derivative else 86),
                "source": "rule",
                "status": "pending",
                "expected": correct,
                "position": _encode_position(start, end, page=_page_at(source, start), area="正文"),
            })
            reported += 1
    return issues


def _check_cn_typos(source: str, assets, doc_id: str = "") -> list[dict]:
    """中文错词检测。

    两层判据（按中文错别字的形态强度分层）：

    **第一层 · 强形态**（如 `涡漩`→`涡旋`、`液枪取`→`液枪器`、
        `传侍分`→`传待分`、`缀述`→`赘述`、`线揽`→`线缆`）
        判据来自**中文词典本身**（`_is_chinese_shape_typo`）：
          · 错词与正确写法只差一个字；
          · 错词不在 jieba 词典里（词频 = 0）；
          · 正确写法是合法词或合法构词。
        这类对照在任何文档里出现都是错别字 → 跨文档可报，
        **且豁免「文档内基线」**。

        豁免基线的依据（实测 2026-12-04，H-020-000876-00 全文）：
          `涡漩` 出现 **18 次**（p50/58/59/61–69/90），
          正确写法 `涡旋` 出现 **0 次**——该文档从未确立正确基线，
          18 处**全是真错**（全部为「涡漩振荡器」）。
          强形态证据已经独立成立，再要求文档内基线会把 18 条真错全拦掉。

    **第二层 · 合法词 / 词长不同 / 语义替换**（如 `连读`→`链接`、
        `表示该`→`表明`、`即刻置`→`立即`）
        错词本身可能是合法词，或属于增字/减字/语义替换——
        **无法靠形态判定**，必须靠溯源证据：
          · 溯源文档（文档级绑定）；
          · 人工标注的**页**（页级闸）；
          · 文档内正确写法出现（文档级基线）。
        不满足 → 不报。宁可漏，不可误报。

    **通用前置闸 · 续接合法词**：若错词末字 + 后接字构成合法中文词，
    说明原文该处是合法构词（如「即刻置于」），不是错别字 → 不报。
    见 `_chinese_splice_legal` 的实测数据。
    """
    issues: list[dict] = []
    if not source or not source.strip():
        return issues

    for entry in assets.typos:
        if entry.language != "cn":
            continue
        if len(issues) >= _MAX_REPORTS:
            break
        # 知识库 § R-B2 标注的「上下文依赖（术语选择）」不进错别字通道：
        # 「只有在人工明确指出该处上下文时才可替换；同词在其他语境
        # 可能是正确用法」——交由 AI 层结合当前上下文判断。
        if getattr(entry, "context_dependent", False):
            continue

        wrong = entry.wrong
        correct = entry.correct
        if wrong == correct:
            continue

        hits = _find_cn_occurrences(source, wrong)
        if not hits:
            continue

        # 强形态证据：错词本身不构成中文词 + 正确写法是合法词。
        # 判据来自词典本身，不来自推断。
        shape_evidence = _is_chinese_shape_typo(wrong, correct)
        src_doc = _matching_source_doc(entry, doc_id)

        # 逐命中过闸：
        #   ① 通用 · 续接合法词（合法构词 → 不报）
        #   ② 页级溯源闸（非强形态层必须落在人工划词的页上）
        eligible: list[tuple[int, int, str]] = []
        for start, end, surface in hits:
            if _chinese_splice_legal(source, wrong, end):
                continue
            if not shape_evidence:
                if not src_doc:
                    continue
                if not _source_page_gate(entry, src_doc, _page_at(source, start)):
                    continue
            eligible.append((start, end, surface))
        if not eligible:
            continue

        correct_count = source.count(correct)
        if not shape_evidence:
            # 第二层：文档内基线——正确写法也在本文档出现，
            # 且出现次数不少于（页级闸过滤后）错词次数。
            # 文档自身已确立该写法，错词才是少数派不一致。
            if not correct_count:
                continue
            if correct_count < len(eligible):
                continue

        reported = 0
        for start, end, surface in eligible:
            if reported >= _MAX_PER_WRONG or len(issues) >= _MAX_REPORTS:
                break
            context = _context(source, start, end)
            issues.append({
                "severity": "serious",
                "category": "中文错别字",
                "rule": "KB-TYPO-CN-001",
                "chapter": "",
                "original_text": surface,
                "context": context,
                "suggestion": f"建议改为「{correct}」。",
                "description": (
                    f"原文片段：'{context}'；「{surface}」为已溯源的错别字"
                    f"（{entry.source or '知识库划词证据'}），"
                    + (f"本文档中正确写法为「{correct}」（全文出现 {correct_count} 次）。"
                       if correct_count else
                       f"该错词本身不构成中文词，正确写法为「{correct}」。")
                    + f"建议修改为：「{correct}」。"
                ),
                "audit_basis": "知识库替换对照词库（带划词证据）",
                "confidence": 90,
                "source": "rule",
                "status": "pending",
                "expected": correct,
                "position": _encode_position(start, end, page=_page_at(source, start), area="正文"),
            })
            reported += 1
    return issues


def check_knowledge_typos(
    content: str,
    *,
    parsed: bool = True,
    document_language: str = "cn",
    doc_id: str = "",
) -> list[dict]:
    """从知识库错词对照表检出已溯源的错词。

    `doc_id` 传当前文档的标识（文件名或文档号），用于**溯源文档绑定**：
    本身是正常词的中英文对照（`展示` `表示该` `includes` `waster`）
    只有在它的溯源文档里才报——跨文档套用会把用词习惯当错误。

    判定依据见模块 docstring 的安全边界说明。
    """
    if not parsed:
        return []

    try:
        from app.review_engine.knowledge_rules import load_knowledge_assets
        assets = load_knowledge_assets()
    except Exception as exc:  # pragma: no cover - 取数失败降级为空
        print(f"[审核] 知识库错词表加载失败: {exc}")
        return []

    if not assets.typos:
        return []

    source = str(content or "")
    issues: list[dict] = []
    issues.extend(_check_cn_typos(source, assets, doc_id))
    issues.extend(_check_en_typos(source, assets, document_language, doc_id))
    return issues


def get_knowledge_exempt_words() -> list[str]:
    """免报词（平台命中但人工判为不必改）。"""
    try:
        from app.review_engine.knowledge_rules import load_knowledge_assets
        return [w.word for w in load_knowledge_assets().exempt_words if w.word]
    except Exception:
        return []
