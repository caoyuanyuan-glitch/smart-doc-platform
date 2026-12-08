"""知识库驱动资产（knowledge_rules / knowledge_typo_rules / knowledge_sync）的单测。

守护三件事：
  1. **解析纯净**：只认表头语义，不把术语统一表/免报词表/证据要求表当错词；
  2. **判定保守**：错词只在有据可依时报（词典否定 or 文档内共现）；
  3. **动态更新**：知识库内容变 → 资产指纹变 → 自动重解析并同步到运行时。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.review_engine import knowledge_rules as kr  # noqa: E402
from app.review_engine.knowledge_basis import BasisEntry  # noqa: E402


# ---------------------------------------------------------------------------
# 1. 解析：表头语义驱动
# ---------------------------------------------------------------------------

_TYPO_TABLE = """
| 错误写法 | 标准写法 | 来源 |
|---|---|---|
| Pirmer | Primer | cyy H-020-001370-00 p40 |
| 涡漩 | 涡旋 | ivy H-020-000876-00 p59 |
| 涡漩振 | 涡旋振荡 | joe H-020-000619-00 p26 |
"""

_TERM_TABLE = """
| 原写法 | 建议写法 | 说明 |
|---|---|---|
| for later | until use | 统一用词 |
| chip | flow cell | 统一用词 |
"""

_EXEMPT_WORD_TABLE = """
| 词 | 人工原话 |
|---|---|
| digestive | 「typo：digestive 这个是在平台的拼写检查查出来的~~~」→ 平台误报，不改 |
"""

_EXEMPT_TABLE = """
| # | 免报情形 | 人工先例（原文） | 条数 |
|---|---|---|---|
| 1 | 模板约定的加粗不加粗 | 「不要加粗」（×13，ZARC 文档） | 15 |
| 2 | 前文已写过的内容不需再描述 | 「无需再描述，前述步骤已写」 | 1 |
"""

# 反向清单：明确写着"不得当免报"
_NOT_EXEMPT_TABLE = """
| # | 应走待裁定 | 说明 | 条数 |
|---|---|---|---|
| 1 | 功能语义误用须改正而非不报 | 人工先例带必改动词 | 4 |
"""

_EVIDENCE_TABLE = """
| 项 | 内容 | 证据要求 |
|---|---|---|
| R-A1 | 数值与单位之间必须有空格 | 需渲染页核实 |
"""


def test_typo_table_parsed_and_sourced():
    typos = kr.parse_replacement_pairs(_TYPO_TABLE)
    pairs = {t.wrong: t for t in typos}
    assert "Pirmer" in pairs
    assert pairs["Pirmer"].correct == "Primer"
    assert pairs["Pirmer"].language == "en"
    assert "涡漩" in pairs
    assert pairs["涡漩"].language == "cn"
    # 无溯源的条目不进检测
    assert all(t.source for t in typos)


def test_typo_without_sourcing_is_rejected():
    table = """
| 错误写法 | 标准写法 | 来源 |
|---|---|---|
| Foo | Bar | — |
"""
    # "—" 不是划词证据 → 不收
    assert kr.parse_replacement_pairs(table) == []


def test_term_table_not_parsed_as_typo():
    """术语统一表（原写法|建议写法）不得被当成错词。"""
    typos = kr.parse_replacement_pairs(_TERM_TABLE)
    assert typos == []
    pairs = kr.parse_term_pairs(_TERM_TABLE)
    assert {p.original for p in pairs} == {"for later", "chip"}


def test_exempt_word_table_not_parsed_as_typo():
    """免报词表（词|人工原话）不得被当成错词。"""
    assert kr.parse_replacement_pairs(_EXEMPT_WORD_TABLE) == []
    words = kr.parse_exempt_words(_EXEMPT_WORD_TABLE)
    assert [w.word for w in words] == ["digestive"]


def test_evidence_table_not_parsed_as_typo():
    """13.x 证据要求表不得被当成错词。"""
    assert kr.parse_replacement_pairs(_EVIDENCE_TABLE) == []


def test_exemption_table_parsed():
    entries = kr.parse_exemptions(_EXEMPT_TABLE)
    labels = {e.label for e in entries}
    assert "模板约定的加粗不加粗" in labels
    entry = next(e for e in entries if e.label == "模板约定的加粗不加粗")
    assert entry.count == 15
    assert entry.precedent


def test_not_exempt_table_excluded():
    """「须改正而非不报」这类反向清单不得进免报。"""
    entries = kr.parse_exemptions(_NOT_EXEMPT_TABLE)
    assert all("而非不报" not in e.label for e in entries)


def test_rules_parsed_with_trigger_and_exception():
    text = """
### R-A1　数值与单位之间必须有空格　【必报·低】
| 触发条件 | 数字与其后紧跟的单位符号之间无空格字符 |
| 例外条件 | `℃` 与中文之间不加空格属既有写法 |
| 修改建议 | 补空格 |
"""
    rules = kr.parse_rules(text)
    assert len(rules) == 1
    rule = rules[0]
    assert rule.rule_no == "R-A1"
    assert rule.severity == "低"
    assert "无空格" in rule.trigger
    assert "℃" in rule.exception


def test_assets_summary_counts_all_kinds():
    text = _TYPO_TABLE + _TERM_TABLE + _EXEMPT_WORD_TABLE + _EXEMPT_TABLE
    assets = kr.KnowledgeAssets(
        typos=kr.parse_replacement_pairs(text),
        term_pairs=kr.parse_term_pairs(text),
        exempt_words=kr.parse_exempt_words(text),
        exemptions=kr.parse_exemptions(text),
    )
    summary = assets.summary()
    assert summary["typos"] == 3
    assert summary["term_pairs"] == 2
    assert summary["exempt_words"] == 1
    assert summary["exemptions"] == 2


# ---------------------------------------------------------------------------
# 2. 判定：保守性
# ---------------------------------------------------------------------------

def _assets_with(typos):
    return kr.KnowledgeAssets(typos=typos)


def test_non_dict_word_typo_reported_without_cooccurrence():
    """非词典词：词典本身已证明其错，不需要文档内共现。"""
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="Pirmer", correct="Primer", language="en",
                     source="cyy H-020-001370-00 p40"),
    ])
    issues = ktr._check_en_typos("Use Pirmer here.", assets, "en")
    assert len(issues) == 1
    assert issues[0]["original_text"] == "Pirmer"
    assert issues[0]["expected"] == "Primer"
    assert issues[0]["rule"] == "KB-TYPO-001"


def test_legal_word_typo_requires_same_source_document():
    """本身是合法词的错词：必须溯源自当前文档才报（跨文档套用=误报）。"""
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="includes", correct="types", language="en",
                     source="cyy H-020-001371-00 p73",
                     source_docs=["H-020-001371-00"]),
    ])
    # 非溯源文档 → 不报
    assert ktr._check_en_typos(
        "The kit includes 4 tubes. Check the types.", assets, "en",
        doc_id="H-020-001408-00 x.pdf",
    ) == []
    # 溯源文档 → 报
    issues = ktr._check_en_typos(
        "The kit includes 4 tubes. Check the types.", assets, "en",
        doc_id="H-020-001371-00 x.pdf",
    )
    assert len(issues) == 1


def test_cn_typo_requires_same_source_document():
    """中文错别字（形态合法时）：溯源绑定 + 文档内基线，两条都过才报。

    用 `展示`→`显示` 作例：`展示` 是正常构词，在别的语境（"上表展示的是
    平均产出数据量"）完全正确，只有人工明确指出该处上下文时才可替换。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="展示", correct="显示", language="cn",
                     source="joe H-020-001367-00 p11",
                     source_docs=["H-020-001367-00"]),
    ])
    # 非溯源文档 → 不报
    assert ktr._check_cn_typos(
        "上表展示的是平均产出数据量，随后显示结果。", assets,
        doc_id="H-020-001408-00 x.pdf",
    ) == []
    # 溯源文档但正确写法未出现 → 不报（无基线）
    assert ktr._check_cn_typos(
        "上表展示的是平均产出数据量。", assets, doc_id="H-020-001367-00 x.pdf",
    ) == []
    # 溯源文档 + 基线成立 → 报
    issues = ktr._check_cn_typos(
        "上表展示的是平均产出数据量，随后显示结果。", assets,
        doc_id="H-020-001367-00 x.pdf",
    )
    assert len(issues) == 1
    assert issues[0]["rule"] == "KB-TYPO-CN-001"


def test_cn_legal_phrase_not_reported_in_other_document():
    """合法短语被切碎 ≠ 错别字：跨文档不得报。

    实测 1408 原文：「用涡旋振荡器振荡混匀，迷你离心机离心5 s，即刻**置于**
    PCR 仪中」——「即刻」是副词、「置于」是动词+介词，语法完全正确。
    知识库里 `即刻置→立即` 是 joe 在 H-020-000876-00 p65 的划词先例，
    与 1408 无关。此前用「jieba 切碎 + 末字为实词」当形态判据，
    把这个正常短语当成错别字上报了 6 条纯误报。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="即刻置", correct="立即", language="cn",
                     source="joe H-020-000876-00 p65",
                     source_docs=["H-020-000876-00"]),
    ])
    content = ("立即" * 17) + ("用涡旋振荡器振荡混匀，即刻置于PCR 仪中，" * 4)
    assert ktr._check_cn_typos(content, assets, doc_id="H-020-001408-00 x.pdf") == []


def test_cn_typo_baseline_must_not_be_minority():
    """正确写法次数少于错词 → 无法证明哪个是基线 → 不报。

    用形态合法的 `展示`→`显示` 作例（`涡漩` 属强形态层，走另一条通路）。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="展示", correct="显示", language="cn",
                     source="joe H-020-001367-00 p11",
                     source_docs=["H-020-001367-00"]),
    ])
    # 错词 2 次、正确写法 1 次 → 不报
    issues = ktr._check_cn_typos(
        "展示 展示，随后显示结果。", assets, doc_id="H-020-001367-00 x.pdf"
    )
    assert issues == []


def test_typo_rule_reports_position_and_evidence():
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="Pirmer", correct="Primer", language="en",
                     source="cyy H-020-001370-00 p40"),
    ])
    issues = ktr._check_en_typos("Use Pirmer here.", assets, "en")
    issue = issues[0]
    assert issue["position"]
    assert "H-020-001370-00" in issue["description"]
    assert issue["audit_basis"]


# ---------------------------------------------------------------------------
# 3. 动态更新
# ---------------------------------------------------------------------------

def test_assets_cache_invalidated_by_fingerprint(monkeypatch):
    """知识库正文变了 → 指纹变 → 重新解析（不需重启、不需改代码）。"""
    kr.reset_assets_cache()

    fake_text = _TYPO_TABLE
    monkeypatch.setattr(
        kr, "load_review_basis",
        lambda db, **kwargs: {
            kr.ROLE_HUMAN_REVIEW_KB: BasisEntry(
                role=kr.ROLE_HUMAN_REVIEW_KB, text=fake_text
            )
        },
    )
    first = kr.load_knowledge_assets(force=True)
    assert len(first.typos) == 3

    # 同内容 → 命中缓存
    same = kr.load_knowledge_assets()
    assert same.fingerprint == first.fingerprint
    assert len(same.typos) == 3

    # 内容变了 → 指纹变 → 重新解析
    fake_text = _TYPO_TABLE + """
| 错误写法 | 标准写法 | 来源 |
|---|---|---|
| Mangement | Management | cyy H-020-000445-00 p47 |
"""
    changed = kr.load_knowledge_assets()
    assert changed.fingerprint != first.fingerprint
    assert len(changed.typos) == 4

    kr.reset_assets_cache()


def test_sync_adds_exempt_words_to_spell_whitelist(monkeypatch):
    """免报词自动进拼写白名单 → 平台不再把 digestive 报成拼写错误。"""
    from app.review_engine import knowledge_sync as ks
    from app.utils import spell_checker

    ks.reset_sync_state()
    monkeypatch.setattr(
        kr, "load_knowledge_assets",
        lambda db=None, **kwargs: kr.KnowledgeAssets(
            exempt_words=[kr.ExemptWord(word="zz_kb_probe_word", reason="测试")],
            fingerprint="probe-fp",
        ),
    )
    stats = ks.sync_knowledge_assets()
    assert stats["ok"] is True
    assert stats["changed"] is True
    assert "zz_kb_probe_word" in spell_checker.get_exact_whitelist_snapshot()

    # 幂等：再次调用无变化
    stats2 = ks.sync_knowledge_assets()
    assert stats2["changed"] is False

    ks.reset_sync_state()


# ---------------------------------------------------------------------------
# 4. 派生拼写层（2026-12-03）：把平台拼写通道查不出的合法词错词放出来
# ---------------------------------------------------------------------------


def test_insertion_derivative_recognises_only_single_letter_insertion():
    """派生判据只认「多/少一个字母」，替换型与多字母差异不算拼写失误。"""
    from app.review_engine.knowledge_typo_rules import _is_insertion_derivative

    # 单字母插入 → 是拼写失误
    assert _is_insertion_derivative("waster", "waste") is True
    assert _is_insertion_derivative("predication", "prediction") is True
    assert _is_insertion_derivative("T-Regent", "T-Reagent") is True
    # 替换型（长度相同）→ 不是
    assert _is_insertion_derivative("twp", "two") is False
    # 差 2 个及以上字母 → 不是
    assert _is_insertion_derivative("sing", "single") is False
    assert _is_insertion_derivative("inputted", "input") is False
    # 语义替换 → 不是
    assert _is_insertion_derivative("includes", "types") is False


def test_derivative_typo_reported_without_source_document_binding():
    """派生拼写：无需溯源绑定，但要求正确写法在本文档出现且占多数。

    实测 1409：`waster`（词典里的合法词，平台拼写通道查不出）×2
    而 `waste`×120 —— 人工金标准确认为真缺陷。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="waster", correct="waste", language="en",
                     source="cyy H-020-000445-00 p12",
                     source_docs=["H-020-000445-00"]),
    ])
    # 非溯源文档，但正确写法占多数 → 报
    issues = ktr._check_en_typos(
        "waste container " * 10 + "waster container waster container",
        assets, "en", doc_id="H-020-001409-00 x.pdf",
    )
    # 平台固定短语表已覆盖 `waster container` → 跳过，避免重复上报。
    # 这里用不带固定搭配的裸词验证派生层本身有效。
    issues = ktr._check_en_typos(
        "waste liquid " * 10 + "waster liquid waster liquid",
        assets, "en", doc_id="H-020-001409-00 x.pdf",
    )
    assert len(issues) == 2
    assert issues[0]["original_text"] == "waster"
    assert issues[0]["expected"] == "waste"


def test_derivative_typo_skipped_when_platform_fixed_phrase_covers_it():
    """平台固定短语已报的位置 → 知识库层跳过（不重复上报）。

    实测 1409：`waster container` 被 SPELL-PHRASE 检出（报整个短语），
    知识库层再报一次 `waster` 就是同一处缺陷报两遍。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="waster", correct="waste", language="en",
                     source="cyy H-020-000445-00 p12",
                     source_docs=["H-020-000445-00"]),
    ])
    issues = ktr._check_en_typos(
        "waste container " * 10 + "waster container waster container",
        assets, "en", doc_id="H-020-001409-00 x.pdf",
    )
    assert issues == []


def test_derivative_typo_not_reported_when_wrong_word_is_majority():
    """错词占多数 → 文档本来就在用那个变体 → 不报。"""
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="waster", correct="waste", language="en",
                     source="cyy H-020-000445-00 p12",
                     source_docs=["H-020-000445-00"]),
    ])
    issues = ktr._check_en_typos(
        "waster container waster container waster container waste container",
        assets, "en", doc_id="H-020-001409-00 x.pdf",
    )
    assert issues == []


def test_derivative_typo_not_reported_without_correct_form_in_document():
    """正确写法不在本文档 → 无法证明哪个是基线 → 不报。"""
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="waster", correct="waste", language="en",
                     source="cyy H-020-000445-00 p12",
                     source_docs=["H-020-000445-00"]),
    ])
    issues = ktr._check_en_typos(
        "waster container waster container", assets, "en",
        doc_id="H-020-001409-00 x.pdf",
    )
    assert issues == []


# ---------------------------------------------------------------------------
# 5. 中文强形态层（一字之差 + 错词非词典词）+ 上下文依赖词排除
# ---------------------------------------------------------------------------


def test_cn_shape_typo_reported_without_source_document_binding():
    """一字之差 + 错词不在词典里 → 强形态证据，跨文档可报。

    知识库 15 条中文错词里实测成立的 5 条：`涡漩`→`涡旋`、
    `液枪取`→`液枪器`、`传侍分`→`传待分`、`缀述`→`赘述`、`线揽`→`线缆`。
    判据来自词典本身（错词 wordFreq=0，正确写法是合法词），
    不依赖推断，故跨文档成立。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="涡漩", correct="涡旋", language="cn",
                     source="ivy H-020-000876-00 p59",
                     source_docs=["H-020-000876-00"]),
    ])
    content = "涡漩振荡器，" * 3 + "使用涡旋振荡器完成混匀。" * 4
    issues = ktr._check_cn_typos(content, assets, doc_id="H-020-001408-00 x.pdf")
    assert len(issues) == ktr._MAX_PER_WRONG
    assert issues[0]["original_text"] == "涡漩"
    assert issues[0]["expected"] == "涡旋"


def test_cn_legal_word_typo_not_reported_across_documents():
    """错词本身是合法词（词频 > 0）→ 不是错别字，只在溯源文档才报。

    `连读`（freq=3）→`链接`（freq=735）：「连读」在别的语境完全正常，
    只能靠溯源绑定 + 文档内基线判定。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="连读", correct="链接", language="cn",
                     source="cyy H-020-001246-00 p27",
                     source_docs=["H-020-001246-00"]),
    ])
    content = "串口连读设置，请参考链接说明。"
    assert ktr._check_cn_typos(content, assets, doc_id="H-020-001408-00 x.pdf") == []
    issues = ktr._check_cn_typos(content, assets, doc_id="H-020-001246-00 x.pdf")
    assert len(issues) == 1


def test_cn_shape_typo_exempt_from_document_baseline():
    """强形态证据成立 → 豁免「文档内正确写法基线」。

    知识库 §R-B2 纪律「每条都须在目标文档中自行取证」，但那一条的前提是
    **形态不足以自证**（错词本身可能是合法词）。强形态层的判据来自词典本身
    （错词 wordFreq=0、正确写法是合法词），已能独立证明「错」。

    实测（2026-12-04，H-020-000876-00 全文）：
      · `涡漩` 出现 **18 次**（p50/58/59/61–69/90），全部为「涡漩振荡器」；
      · 正确写法 `涡旋` 出现 **0 次**。
    若仍要求文档内基线，这 18 处真错会被全部拦掉 → 强形态层必须豁免基线。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="涡漩", correct="涡旋", language="cn",
                     source="ivy H-020-000876-00 p59",
                     source_docs=["H-020-000876-00"],
                     source_pages={"H-020-000876-00": [59]}),
    ])
    issues = ktr._check_cn_typos(
        "涡漩振荡器完成混匀。", assets, doc_id="H-020-001408-00 x.pdf"
    )
    assert len(issues) == 1
    assert issues[0]["original_text"] == "涡漩"
    assert issues[0]["expected"] == "涡旋"


def test_cn_context_dependent_word_is_excluded_from_typo_channel():
    """知识库 §R-B2 标注的「上下文依赖（术语选择）」不进错别字通道。

    `操作平台`→`操作台` 是术语选择（不是错别字）；它在 jieba 里被切成
    「操作」+「平台」，形态判据会误认为它不是正常构词 → 若不排除就会
    把术语选择误报成错别字。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="操作平台", correct="操作台", language="cn",
                     source="ivy H-020-001337-00 p25",
                     source_docs=["H-020-001337-00"],
                     context_dependent=True),
    ])
    content = ("本系统由控制单元与操作台组成。操作台" * 5) + "操作平台" * 3
    assert ktr._check_cn_typos(content, assets, doc_id="H-020-001337-00 x.pdf") == []


def test_context_dependent_words_parsed_from_knowledge_base():
    """「上下文依赖（不可无条件替换）」清单能被解析出来。"""
    text = """
| 项 | 内容 |
|---|---|
| **上下文依赖（不可无条件替换）** | `展示`→`显示`、`清洗液`→`清洁剂`、`操作平台`→`操作台`、`试剂槽`/`试剂盒`、`耗材`/`试剂` —— 这些是**术语选择** |
"""
    words = kr.parse_context_dependent_words(text)
    assert "展示" in words
    assert "清洗液" in words
    assert "操作平台" in words
    assert "试剂槽" in words
    assert "试剂盒" in words


def test_context_dependent_flag_marks_parsed_typos():
    """被标注为上下文依赖的对照要带上 context_dependent 标记。"""
    text = _TYPO_TABLE + """
| 项 | 内容 |
|---|---|
| **上下文依赖（不可无条件替换）** | `涡漩`→`涡旋` —— 术语选择 |
"""
    words = kr.parse_context_dependent_words(text)
    typos = kr.parse_replacement_pairs(text, words)
    pairs = {t.wrong: t for t in typos}
    assert pairs["涡漩"].context_dependent is True
    assert pairs["Pirmer"].context_dependent is False


# ---------------------------------------------------------------------------
# 6. 溯源列解析 + 页级闸 + 分层闸门（2026-12-04）
# ---------------------------------------------------------------------------

# R-B2 权威表：溯源在**第 4 列**（第 3 列是证据等级「A」）。
_RB2_TABLE = """
| 错误写法 | 正确写法 | 证据等级 | 来源 |
|---|---|---|---|
| `涡漩` | `涡旋` | A | ivy H-020-000876-00 p59/p61；joe H-020-000619-00 p26 |
| `consumbles` | `consumes` | A | cyy H-020-001249-00 p14 |
"""


def test_sourcing_column_found_beyond_evidence_grade_column():
    """溯源列不在固定位置 → 必须扫描第 3 列之后的第一个带证据的列。

    ⚠️ 曾固定读 `cells[2]`，在 R-B2 权威表上读到的是证据等级「A」→
    `_has_sourcing` 判否 → **整张权威表被丢弃**，实际生效的只有附录表。
    后果：`涡漩` 的 p61 证据丢失。
    """
    typos = kr.parse_replacement_pairs(_RB2_TABLE)
    pairs = {t.wrong: t for t in typos}
    assert "涡漩" in pairs
    assert pairs["涡漩"].source_docs == ["H-020-000876-00", "H-020-000619-00"]
    assert pairs["涡漩"].source_pages == {
        "H-020-000876-00": [59, 61],
        "H-020-000619-00": [26],
    }
    assert pairs["consumbles"].source_pages == {"H-020-001249-00": [14]}


def test_duplicate_entries_merge_source_docs_and_pages():
    """权威表 + 附录表重复出现同一错词 → 溯源证据**合并**，不能首次出现胜出。

    实测：`涡漩` 在 R-B2 标 p59/p61（H-020-000876-00）+ p26（H-020-000619-00），
    附录表只标 p59（H-020-000876-00）。「首次出现胜出」会把 p61 与
    H-020-000619-00 整条丢掉。
    """
    table = _RB2_TABLE + """
| 错误写法 | 正确写法 | 来源 |
|---|---|---|
| 涡漩 | 涡旋 | ivy H-020-000876-00 p59 |
"""
    typos = kr.parse_replacement_pairs(table)
    pairs = {t.wrong: t for t in typos}
    assert len(pairs) == 2
    entry = pairs["涡漩"]
    assert entry.source_docs == ["H-020-000876-00", "H-020-000619-00"]
    assert entry.source_pages["H-020-000876-00"] == [59, 61]
    assert entry.source_pages["H-020-000619-00"] == [26]


def test_cn_page_gate_reports_only_marked_page():
    """页级溯源闸：文档级绑定挡不住，必须落到人工划词的**页**。

    实测 `表示该→表明` 溯源 H-020-001181-00 p11：
      · p11  「表示该运输包装件可安全暴露的大气压力范围」← 真错
      · p13  「表示该仪器仅供科研使用」← 正常
      · p74  「○：表示该有害物质……」← SJ/T 11364 环保标识**法定原文**，
            不能报。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="表示该", correct="表明", language="cn",
                     source="cyy H-020-001181-00 p11",
                     source_docs=["H-020-001181-00"],
                     source_pages={"H-020-001181-00": [11]}),
    ])
    # 造 11 页：错误落在 p11（标注页），正常用法落在 p12
    head = "\f" * 10
    content = (head + "表示该运输包装件可安全暴露的大气压力范围，表明如下。"
               + "\f表示该仪器仅供科研使用。")
    issues = ktr._check_cn_typos(content, assets, doc_id="H-020-001181-00 x.pdf")
    assert len(issues) == 1
    assert "表示该运输包装件" in issues[0]["context"]
    # 错误只出现在非标注页 → 不报
    only_normal = "表示该仪器仅供科研使用。"
    assert ktr._check_cn_typos(
        only_normal, assets, doc_id="H-020-001181-00 x.pdf"
    ) == []


def test_en_non_dict_word_reported_on_all_pages():
    """英文非词典层**不加页级闸** → 标注页之外的真错也报。

    实测 `consumbles` 知识库只标 p14，但 p4 也是真错
    （两处均为 "equipment, reagent, and consumbles"）→ 加页闸会漏掉 p4。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="consumbles", correct="consumes", language="en",
                     source="cyy H-020-001249-00 p14",
                     source_docs=["H-020-001249-00"],
                     source_pages={"H-020-001249-00": [14]}),
    ])
    content = "equipment, reagent, and consumbles.\fconsumbles again here."
    issues = ktr._check_en_typos(content, assets, "en", doc_id="H-020-001249-00 x.pdf")
    assert len(issues) == 2


def test_en_derivative_layer_ignores_source_doc_and_page():
    """英文派生层不受溯源文档/页码限制（形态证据独立于人工划词位置）。"""
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="waster", correct="waste", language="en",
                     source="cyy H-020-000445-00 p12",
                     source_docs=["H-020-000445-00"],
                     source_pages={"H-020-000445-00": [12]}),
    ])
    # 非溯源文档、非标注页 → 仍应报
    content = "waste liquid " * 10 + "waster liquid"
    issues = ktr._check_en_typos(content, assets, "en", doc_id="H-020-001409-00 x.pdf")
    assert len(issues) == 1
    assert issues[0]["original_text"] == "waster"


def test_cn_splice_legal_word_not_reported():
    """通用续接闸：错词末字 + 后接字构成合法中文词 → 合法构词，不报。

    知识库 `即刻置→立即` 溯源 p65，但 p65 原文是「即刻置于PCR 仪中」
    （副词 + 动词 + 介词，语法完全正确）→ 条目本身是假阳性来源。
    不能为此写死单词规则，须有通用判据。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="即刻置", correct="立即", language="cn",
                     source="joe H-020-000876-00 p65",
                     source_docs=["H-020-000876-00"],
                     source_pages={"H-020-000876-00": [65]}),
    ])
    content = "用涡旋振荡器振荡混匀，即刻置于PCR 仪中，" * 3
    assert ktr._check_cn_typos(content, assets, doc_id="H-020-000876-00 x.pdf") == []


def test_cn_splice_gate_does_not_hide_real_shape_typo():
    """续接闸不得误伤真错别字：`涡漩` + `振` → `漩振` 非合法词 → 保留。"""
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="涡漩", correct="涡旋", language="cn",
                     source="ivy H-020-000876-00 p59",
                     source_docs=["H-020-000876-00"],
                     source_pages={"H-020-000876-00": [59, 61]}),
    ])
    content = "涡漩振荡器完成混匀。"
    issues = ktr._check_cn_typos(content, assets, doc_id="H-020-000876-00 x.pdf")
    assert len(issues) == 1
    assert issues[0]["original_text"] == "涡漩"


def test_cn_shape_typo_reported_without_correct_form_in_document():
    """强形态层豁免「文档内正确写法基线」：正确写法 0 次也应报。

    实测 H-020-000876-00：`涡漩` 18 次全错，`涡旋` 0 次。
    """
    from app.review_engine import knowledge_typo_rules as ktr

    assets = _assets_with([
        kr.TypoEntry(wrong="涡漩", correct="涡旋", language="cn",
                     source="ivy H-020-000876-00 p59",
                     source_docs=["H-020-000876-00"]),
    ])
    issues = ktr._check_cn_typos("涡漩振荡器完成混匀。", assets,
                                 doc_id="H-020-001408-00 x.pdf")
    assert len(issues) == 1
