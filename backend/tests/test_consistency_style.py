"""文档内体例一致性：词序颠倒 + 范围写法，多数即基准。"""

from app.review_engine.consistency_style import check_consistency_style


def test_word_order_reports_minority_only():
    text = (
        "Operators must be trained and qualified. "
        "Only trained and qualified staff may start the run. "
        "Keep trained and qualified personnel nearby. "
        "A qualified and trained engineer can replace the filter.\n"
    )
    issues = check_consistency_style(text)
    assert len(issues) == 1
    assert issues[0]["rule"] == "DET-CONSIST-ORDER-001"
    assert issues[0]["original_text"] == "qualified and trained"
    assert "trained and qualified" in issues[0]["suggestion"]


def test_word_order_tie_is_not_reported():
    text = (
        "Operators must be trained and qualified. "
        "A qualified and trained engineer can replace the filter.\n"
    )
    assert check_consistency_style(text) == []


def test_range_notation_reports_minority_only():
    text = (
        "Store at 20%~80% relative humidity. "
        "Keep 20%~80% humidity during transport. "
        "Operate at 20%~80% humidity. "
        "The chamber is 20 to 80 during idle.\n"
    )
    issues = check_consistency_style(text)
    assert len(issues) == 1
    assert issues[0]["rule"] == "DET-CONSIST-RANGE-001"
    assert "20 to 80" in issues[0]["original_text"]
    assert "20%~80%" in issues[0]["suggestion"]


def test_range_notation_tie_is_not_reported():
    text = "Store at 20%~80% relative humidity. The chamber is 20 to 80 during idle.\n"
    assert check_consistency_style(text) == []


def test_stopwords_and_same_word_are_skipped():
    text = (
        "Compare this and that. Compare that and this. "
        "Compare this and that. Compare that and this.\n"
    )
    assert check_consistency_style(text) == []


def test_plural_and_article_are_not_scanned():
    text = (
        "Select the sample type. Confirm the sample types. "
        "Provides the stable support. Provides a stable support.\n"
    )
    assert check_consistency_style(text) == []


def test_empty_or_unparsed_returns_nothing():
    assert check_consistency_style("") == []
    assert check_consistency_style("trained and qualified " * 3 + "qualified and trained", parsed=False) == []



def test_seed_rule_file_exists():
    from pathlib import Path
    seed = (
        Path(__file__).resolve().parents[1]
        / "seed/knowledge/写作规范/审核依据汇总/一致性体例规则_1426实测.md"
    )
    assert seed.is_file()
    body = seed.read_text(encoding="utf-8")
    assert "多数写法即基准" in body
    assert "无多数不报" in body
