"""P0-6 原文片段：整句优先、窗口兜底、字符保真与唯一性。"""

from app.api import review as review_api


def test_snippet_prefers_complete_sentence_and_preserves_source_characters():
    page_text = (
        "Intro: Note that the 5\u00a0\u00b5m bead is 3\u00ad mm \u00d7 4\u2011mm. "
        "Next sentence stays separate."
    )

    details = review_api._backfill_snippet_details("5 \u00b5m bead", page_text)

    assert details["status"] == "sentence"
    assert details["snippet"] == (
        "Intro: Note that the 5 \u00b5m bead is 3 mm \u00d7 4\u2011mm."
    )
    assert "\u00ad" not in details["snippet"]
    assert "\u00d7" in details["snippet"]
    assert "\u2011" in details["snippet"]
    assert details["occurrences"] == 1


def test_snippet_does_not_append_sentence_after_hit_already_ends_sentence():
    page_text = (
        "The device should be inspected carefully before use. "
        "Following sentence should not enter the snippet."
    )

    details = review_api._backfill_snippet_details(
        "The device should be inspected carefully before use.",
        page_text,
    )

    assert details["status"] == "sentence"
    assert details["snippet"] == (
        "The device should be inspected carefully before use."
    )
    assert "Following sentence" not in details["snippet"]


def test_snippet_keeps_wrapped_sentence_searchable_after_whitespace_compression():
    page_text = (
        "The flow cell drive\n"
        "fails to pop out fully\n"
        "or becomes stuck\n"
        "during operation."
    )

    details = review_api._backfill_snippet_details(
        "stuck",
        page_text,
        document_texts={1: page_text},
    )

    assert details["status"] == "sentence"
    assert details["snippet"] == (
        "The flow cell drive fails to pop out fully or becomes stuck "
        "during operation."
    )
    assert details["occurrences"] == 1
    assert review_api._snippet_lookup_key(details["snippet"]) in (
        review_api._snippet_lookup_key(page_text)
    )


def test_snippet_falls_back_to_word_aligned_window_and_marks_cut_sides():
    page_text = ("prefix words " * 20) + "target phrase" + (" suffix words" * 30)

    details = review_api._backfill_snippet_details("target phrase", page_text)

    assert details["status"] == "window"
    assert details["left_cut"] is True
    assert details["right_cut"] is True
    assert details["snippet"] in " ".join(page_text.split())
    before, hit, after = review_api._split_snippet_context(
        details["snippet"], "target phrase"
    )
    assert before.endswith(" ")
    assert not before.endswith("prefix ")
    assert hit == "target phrase"
    assert after.startswith(" ")
    assert len(before) - 60 < 12
    assert len(after) - 90 < 12
    assert len(details["snippet"]) <= review_api._SNIPPET_UNIQUE_MAX


def test_snippet_strips_private_use_bullet_and_soft_hyphen():
    page_text = "\uf097 The 5 \u00b5m bead is 3\u00ad mm wide."

    details = review_api._backfill_snippet_details("5 \u00b5m bead", page_text)

    assert "\uf097" not in details["snippet"]
    assert "\u00ad" not in details["snippet"]
    cleaned_page = " ".join(
        page_text.replace("\uf097", "").replace("\u00ad", "").split()
    )
    assert details["snippet"] in cleaned_page


def test_snippet_finds_hit_after_running_header():
    page_text = (
        "01\nSafety\n"
        "The device should be inspected carefully before use. "
        "Following sentence should stay outside the snippet."
    )

    details = review_api._backfill_snippet_details(
        "inspected carefully before use",
        page_text,
    )

    assert details["status"] == "sentence"
    assert details["snippet"] == (
        "The device should be inspected carefully before use."
    )
    assert "Following sentence" not in details["snippet"]


def test_snippet_expands_duplicate_until_unique_or_reports_count():
    duplicate_page = (
        "Different start. Alpha target phrase beta. "
        "Middle. Alpha target phrase beta. Other ending."
    )

    details = review_api._backfill_snippet_details(
        "target phrase",
        duplicate_page,
        document_texts={1: duplicate_page},
    )

    assert details["occurrences"] == 1
    assert details["snippet"] in duplicate_page


def test_snippet_unresolved_duplicate_reports_count_at_expansion_cap():
    page_text = "Alpha target phrase beta. " * 20

    details = review_api._backfill_snippet_details(
        "target phrase",
        page_text,
        document_texts={1: page_text},
    )

    assert details["occurrences"] > 1
    assert len(details["snippet"]) <= review_api._SNIPPET_UNIQUE_MAX
    assert len(details["search_text"]) > len(details["snippet"])
    assert details["search_text"] in " ".join(page_text.split())


def test_snippet_renderer_outputs_before_after_copyable_text():
    page_text = "Intro: The laboratory must meet the requirements of ISO 14644-1 Class 9."
    issue = {
        "page_number": 1,
        "original_text": "meet the requirements",
        "position": '{"page_kind": "body"}',
    }

    rendered = review_api._snippet_field_html(issue, {1: page_text})

    assert 'data-snippet-status="sentence"' in rendered
    assert '<span class="context-before">' in rendered
    assert '<mark class="problem-highlight">meet the requirements</mark>' in rendered
    assert '<span class="context-after">' in rendered
    assert 'data-copy-text="' in rendered
    assert page_text in rendered


def test_snippet_renderer_reports_unresolved_occurrences_and_search_string():
    page_text = "Alpha target phrase beta. " * 20
    issue = {
        "page_number": 1,
        "original_text": "target phrase",
        "position": '{"page_kind": "body"}',
    }

    rendered = review_api._snippet_field_html(issue, {1: page_text})

    assert "该片段在文中出现 " in rendered
    assert "次；可复制搜索串：" in rendered
    assert 'data-copy-text="' in rendered


def test_snippet_renderer_table_search_string_stays_cell_level():
    page_text = (
        "Manufacturer\n"
        "Indicates the medical device manufacture\n"
    )
    issue = {
        "page_number": 1,
        "original_text": "Indicates the medical device manufacture",
        "position": '{"page_kind": "table_heavy"}',
    }

    rendered = review_api._snippet_field_html(issue, {1: page_text})

    assert 'data-snippet-status="unreliable_region"' in rendered
    assert "Indicates the medical device manufacture" in rendered
    assert "单元格搜索串：" in rendered
    assert 'data-copy-text="Indicates the medical device manufacture"' in rendered
