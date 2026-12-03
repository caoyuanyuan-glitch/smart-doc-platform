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

# 高频虚词/量词/方位词——它们可以自由跟在名词或动词后构成正常短语。
# 错词末字若是这些字，说明它很可能是**正常用法**（如 `表示该仪器`、
# `展示数据`、`连读现象`），不能当错别字报。
_CN_FUNCTION_CHARS = set(
    "该此这那每各某本该等种类项条个些位只把被让使给对从向到在於于为"
    "以与和或及並并且则即如若虽但却而其所以如若上下中内外前后时"
    "地得着了过吗呢吧啊呀哦嗯"
)


def _is_legal_chinese_word(word: str) -> bool:
    """该词是否是正常中文构词（可独立成词）。

    判据（两级）：
      1. jieba 能整词切出 → 正常构词；
      2. 被切碎但**末字是高频虚词** → 仍是正常短语
         （`表示该` = 表示 + 该、`展示数据` = 展示 + 数据）；
      3. 被切碎且末字是实词 → 形态上就是错的
         （`即刻置` = 即刻 + 置、`涡漩` = 涡 + 漩）。

    实测对照（知识库 15 条中文错词）：
      判为非正常构词（可直报）→ `涡漩` `即刻置` `包含序` `缀述` `表示如`
      判为正常构词（需溯源同文档）→ `表示该` `展示` `连读` `清洗液`
                                `操作平台` `总毒基` `线揽` `液枪取`
                                `传侍分` `户交户界`

    jieba 不可用时**保守返回 True**（视为合法词）——宁可漏报也不误报。
    """
    text = str(word or "").strip()
    if not text:
        return True
    if text in _CN_WORD_CACHE:
        return _CN_WORD_CACHE[text]
    try:
        import jieba
        pieces = [seg for seg in jieba.cut(text) if seg.strip()]
        if len(pieces) == 1:
            legal = True
        else:
            last_char = text[-1]
            legal = last_char in _CN_FUNCTION_CHARS
    except Exception:
        legal = True
    _CN_WORD_CACHE[text] = legal
    return legal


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
    if not doc_id:
        return False
    docs = getattr(entry, "source_docs", None) or []
    if not docs:
        return False
    return any(doc in doc_id for doc in docs)


def _check_en_typos(
    source: str,
    assets,
    document_language: str,
    doc_id: str = "",
) -> list[dict]:
    """英文错词检测。

    两层判据（按错词本身的词典合法性分层）：

    **第一层 · 非词典词**（如 `Pirmer` / `Mangement` / `teh`）
        词典里根本没有这个词，它在英文中不可能是正确写法。
        知识库又给出了划词证据 → **直接报**，不要求文档内共现。
        误报风险为零：判"错"的依据来自词典本身，不来自我的推断。

    **第二层 · 本身是合法词**（如 `includes` / `sing` / `waster`）
        这些词在英文里确有合法用法（如 `includes` 在"包含"义上完全正常），
        知识库里那条是**特定文档语境**下的裁定。
        只有当**正确写法也在同一文档出现**时，才说明该文档已确立基线，
        错词才是不一致 → 报。否则不报。

    知识库 22 条英文对照里，第一层 15 条、第二层 7 条。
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
        # 但「多/少一个字母」的形态关系本身就是拼写失误的强证据，
        # 配合「正确写法在本文档出现」的基线判据即可判定。
        derivative = _is_insertion_derivative(wrong, correct)

        if not non_word:
            if derivative:
                # 派生拼写层：正确写法必须在本文档出现（确立基线），
                # 且错词不能是技术术语/缩写（T-Regent 可能是产品型号）。
                # 再加「错词是少数派」：正确写法出现次数必须 ≥ 错词出现次数，
                # 否则本文档本来就在用那个变体（如 predication 变体），
                # 报了就是误报。实测 1409：waste×120 vs waster×2 → 稳过。
                if not correct_count:
                    continue
                if correct_count < len(hits):
                    continue
                if _is_technical_or_abbreviation(wrong):
                    continue
            else:
                # 第三层：仅溯源同一文档才报。
                # 跨文档套用会把一篇的用词习惯当另一篇的错误（实测：
                # `waster container` 在非溯源文档里报就是误报、
                # `The main unit includes ...` 是正常语法）。
                if not _same_source_document(entry, doc_id):
                    continue
                if not correct_count:
                    continue

        reported = 0
        for start, end, surface in hits:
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

        # 基线判据：正确写法必须在本文档也出现
        if correct not in source:
            continue

        hits = _find_cn_occurrences(source, wrong)
        if not hits:
            continue

        correct_count = source.count(correct)

        # 中文错别字采用**双条件**，两条都满足才报：
        #
        # ① **溯源文档绑定** 或 **形态非法**
        #    该对照是人工在某份具体文档里划词确认的。
        #    跨文档套用会把用词习惯当错误——实测 `表示该→表明` 溯源
        #    H-020-001181-00，在 H-020-001408-00 里"表示该仪器仅供科研使用"
        #    完全正常（该文档"表示"用了 51 次）；`展示→显示` 溯源
        #    H-020-001367-00，而 H-020-001408-00 的人工批注里
        #    "上表展示的是平均产出数据量" 人工并未判为错字。
        #    平台既有的 `learned_patch.check_learned_patches` 同样绑定来源文档。
        #
        #    **形态非法是第二条通路**：某些错别字在**任何**文档里都构不成词
        #    （`即刻置` 被 jieba 切碎成「即刻」+「置」，末字是实词 →
        #    它根本不是一个中文词，任何文档里的"即刻置"都是错的）。
        #    实测 1408：`即刻置`×4 而 `立即`×17 → 人工确认的真缺陷，
        #    但其溯源文档是 000876 而非 1408，只靠溯源绑定会漏掉。
        #
        # ② **文档内基线**：正确写法也在本文档出现，且出现次数不少于错词
        #    （文档自身已确立该写法，错词才是少数派不一致）。
        #    1408 实测：`立即` 17 次 vs `即刻置` 4 次 → 基线成立。
        #
        # 两条都过不了就不报——宁可漏，不可误报。误报是本项目最贵的成本。
        #
        # 注意 `操作平台→操作台` 虽形态非法（切碎成「操作」+「平台」），
        # 但它是**术语统一**问题而非错别字——「操作平台」本身在别的语境
        # 是正常词组（软件的操作平台）。故形态非法只放行**末字为实词**
        # 且**正确写法是文档中高频基线**的情况（基线判据已覆盖）。
        illegal_form = not _is_legal_chinese_word(wrong)
        if not illegal_form and not _same_source_document(entry, doc_id):
            continue
        if not correct_count:
            continue
        if correct_count < len(hits):
            continue

        reported = 0
        for start, end, surface in hits:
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
                    f"本文档中正确写法为「{correct}」（全文出现 {correct_count} 次）。"
                    f"建议修改为：「{correct}」。"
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
