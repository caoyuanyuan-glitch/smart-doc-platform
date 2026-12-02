"""人工审核意见 few-shot 实例层（原文 + 人工意见 + 泛化边界）。

与 human_review_patterns.py（抽象模式清单）的分工：
  - patterns：抽象判定要点，回答"这类问题长什么样"（无具体原文）；
  - fewshot：真实历史配对，回答"人工实际怎么判、改到哪里"（含原文）。

2026-12-01 修正：初版全量注入 5 条（1174 字符）导致 prompt 稀释，
4 份验证宽松 recall 0.7959→0.7653。现改为**按当前 chunk 命中类别筛选注入**，
只注入相关样例，预算控制在 REVIEW_HUMAN_FEWSHOT_BUDGET 字符（默认 400）。

2026-12-02 裁定（园园，选项 3 再试 1）：两轮 4 份真实验证均稳定 −3 条，
证据不支持真实原文 few-shot 有净增益。默认关闭（REVIEW_HUMAN_FEWSHOT=1 才开启），
保留代码与筛选逻辑供 A/B；证据约束由"必须引用否则不得输出"降级为"优先引用"。
抽象模式层（human_review_patterns）不受影响，继续启用。

历史坑（commit 42733b2）：把具体错误原文塞进 prompt 导致模型照搬臆造。
本模块用三条硬约束规避：
  1. 每条实例显式标注【历史样例·非当前文档】，禁止把样例原文当当前文档错误；
  2. 每条实例附泛化边界（什么算同类、什么不算）；
  3. 输出要求：优先引用当前节选原文作为证据；无法直接引用须说明推断依据，
     不得照搬历史样例原文。

样本来源：0818 人工审核意见汇总.md（725 条带框选还原/附近正文/人工意见）。
只挑"原文清晰 + 意见明确 + 可泛化"的配对；PDF 提取碎片（如"切记不 珠"）一律不收。

开关：REVIEW_HUMAN_FEWSHOT=1 开启（默认关）；历史证据约束已放松。
"""

from __future__ import annotations

import os
import re

# (类别, 历史原文, 人工意见, 泛化边界, 触发信号列表)
# 原文均为 0818 批注的真实选中文本，只做长度截断，不改写。
# 触发信号用于按 chunk 内容筛选样例：命中才注入，避免全量撑大 prompt。
FEWSHOT_EXAMPLES: list[tuple[str, str, str, str, tuple[str, ...]]] = [
    (
        "单位/空格",
        "在 2℃ ~ 8℃",
        "单位前面加空格",
        "数值与单位间须半角空格；同类发散检查同表其他行、同章节其他参数的数值-单位写法。"
        "不发散到角度 60°、百分号 100% 和范围连接符 ~ 本身。",
        (r"\d\s*(?:℃|°C|mL|μl|μL|mg|ng|bp|min|s\b|h\b|V\b|A\b|W\b|GB|TB)", r"单位", r"空格"),
    ),
    (
        "表达与句式/拼写",
        "include at charaters.",
        "typo",
        "英文单词拼写错误；同类发散检查同句/同段其他英文单词拼写。"
        "词典外的技术专名、缩写、品牌名（如 zarc、fastq、DNBSEQ）不算错拼。",
        (r"\btypo\b", r"拼写", r"spelling", r"[a-z]{4,}(?:tion|ment|ness|able)\b"),
    ),
    (
        "表格/版式",
        "Ver 8.0",
        "多了竖线",
        "版本记录表出现多余竖线；同类发散检查同表其他行的竖线。"
        "须以渲染或框线集合为准，文本层碎片不作证据；表格线宽表头粗/数据细属正常不报。",
        (r"版本记录|revision history|version history", r"竖线|边框|table", r"\|\s*\|"),
    ),
    (
        "商标声明",
        "Ubuntu",
        "商标，加到扉页商标声明",
        "正文出现的商标须在扉页 Trademark notice 有声明；同类发散检查正文其他商标。"
        "正文商标不要求重复加 ®（声明页已标注即合规）——不报正文未重复标注 ®。",
        (r"trademark|商标|®|™|\bTM\b",),
    ),
    (
        "标点符号",
        "This device is intended for research use only",
        "缺句号",
        "句末缺句号；同类发散检查同段其他句子结尾。"
        "句号在闭引号外属英式风格不报；引号开闭方向颠倒（”xxx“）是真问题照报。",
        (r"句号|period|punctuation|标点", r"缺.{0,4}句号|missing.{0,8}period"),
    ),
]

HEADER_LINES = [
    "【人工审核意见 · 真实判定实例（历史样例，仅供学习判定方式）】",
    "⚠ 下列原文来自【历史其他文档】，不是当前文档的问题；严禁当作当前文档证据输出。",
    "优先引用【当前节选】原文做证据；无法直接引用时须说明推断依据，严禁照搬样例原文。",
    "泛化只限同类对象：不同标准体系、不同型号、不同配置项之间的差异不算问题。",
]


def _enabled() -> bool:
    return os.getenv("REVIEW_HUMAN_FEWSHOT", "0").strip().lower() not in {
        "0", "false", "no", "off"
    }


def _budget() -> int:
    try:
        return max(200, int(os.getenv("REVIEW_HUMAN_FEWSHOT_BUDGET", "400")))
    except ValueError:
        return 400


def _hits_content(content: str, signals: tuple[str, ...]) -> bool:
    """chunk 是否命中该样例的触发信号。"""
    text = str(content or "")
    if not text:
        return False
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in signals)


def _format_example(index: int, category: str, original: str, comment: str, boundary: str) -> str:
    return (
        f"【历史样例{index}｜{category}】\n"
        f"  历史原文（非当前）：{original}\n"
        f"  人工意见：{comment}\n"
        f"  判定边界：{boundary}"
    )


def build_fewshot_section(content: str | None = None) -> dict | None:
    """产出 few-shot section。

    - 传 content：只注入命中类别的样例，总量受 REVIEW_HUMAN_FEWSHOT_BUDGET 控制；
    - 不传 content：兼容旧调用，全量注入（仅用于测试/离线）。
    """
    if not _enabled() or not FEWSHOT_EXAMPLES:
        return None

    if content is None:
        examples = list(FEWSHOT_EXAMPLES)
        budget = 10 ** 9  # 兼容旧行为
    else:
        examples = [
            ex for ex in FEWSHOT_EXAMPLES
            if _hits_content(content, ex[4])
        ]
        if not examples:
            return None
        budget = _budget()

    lines = list(HEADER_LINES)
    used = sum(len(line) + 1 for line in lines)
    added = 0
    for category, original, comment, boundary, _signals in examples[:3]:
        block = _format_example(added + 1, category, original, comment, boundary)
        if used + len(block) + 1 > budget:
            break
        lines.append("")
        lines.append(block)
        used += len(block) + 2
        added += 1
    if added == 0:
        return None

    return {
        "label": "人工审核意见-真实判定实例",
        "text": "\n".join(lines).rstrip(),
        "priority": 4,
        "language": "both",
        "basis_type": "human_fewshot",
        "tags": ["human-review", "fewshot", "example"],
    }
