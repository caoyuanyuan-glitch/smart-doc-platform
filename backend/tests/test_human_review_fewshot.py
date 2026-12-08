"""真实原文 few-shot 实例层测试（按 chunk 命中筛选版）。

守护（园园 2026-12-01 / 2026-12-02 裁定）：
  1. 传 content 时只注入命中类别样例，且预算受控（不再全量撑大 prompt）；
  2. 每条实例带"历史样例非当前文档"约束 + 泛化边界；
  3. 抽象模式层仍不含具体错误原文（历史守护不动）；
  4. 2026-12-02 起默认关闭，本模块用 fixture 显式开启；证据约束已放松为"优先引用"。

注意：test_can_be_disabled 自行覆盖为 0，验证默认关闭路径。
"""
import pytest

from app.review_engine import human_review_fewshot as fs
from app.review_engine import human_review_patterns as fp


@pytest.fixture(autouse=True)
def _enable_fewshot_for_tests(monkeypatch):
    """裁定后默认关闭；被测函数统一显式开启，关闭路径由单独用例覆盖。"""
    monkeypatch.setenv("REVIEW_HUMAN_FEWSHOT", "1")


def test_full_section_compat_contains_real_examples():
    section = fs.build_fewshot_section()  # 不传 content = 兼容旧行为
    assert section is not None
    text = section["text"]
    assert "在 2℃ ~ 8℃" in text
    assert "charaters." in text


def test_filtered_by_content_only_injects_matching():
    # 单位空格 chunk 只应注入单位样例，不应带 typo 样例
    section = fs.build_fewshot_section(content="储存温度 2℃~8℃，体积 200μL")
    assert section is not None
    text = section["text"]
    assert "在 2℃ ~ 8℃" in text
    assert "charaters." not in text


def test_filtered_budget_is_bounded(monkeypatch):
    monkeypatch.setenv("REVIEW_HUMAN_FEWSHOT_BUDGET", "400")
    section = fs.build_fewshot_section(content="trademark 商标 ® trademark notice")
    text = section["text"] if section else ""
    assert len(text) <= 500  # header + 样例，明显小于全量 1174


def test_no_match_returns_none():
    section = fs.build_fewshot_section(content="完全无关的内容 xyz abc")
    assert section is None


def test_anti_copy_guard_present_in_filtered():
    text = fs.build_fewshot_section(content="单位前面加空格")["text"]
    assert "历史其他文档" in text
    assert "严禁当作当前文档证据" in text
    assert "优先引用【当前节选】原文" in text
    assert "严禁照搬样例原文" in text


def test_abstract_patterns_still_have_no_specific_error():
    for cat, pattern in fp.CATEGORY_PATTERNS.items():
        assert "在 2℃ ~ 8℃" not in pattern
        assert "charaters." not in pattern


def test_can_be_disabled(monkeypatch):
    monkeypatch.setenv("REVIEW_HUMAN_FEWSHOT", "0")
    assert fs.build_fewshot_section() is None
    assert fs.build_fewshot_section(content="单位 空格") is None


def test_default_is_off(monkeypatch):
    """2026-12-02 裁定：不设环境变量时默认关闭。"""
    monkeypatch.delenv("REVIEW_HUMAN_FEWSHOT", raising=False)
    assert fs.build_fewshot_section() is None
    assert fs.build_fewshot_section(content="单位 空格") is None
