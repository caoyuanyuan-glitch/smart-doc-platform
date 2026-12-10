import sys
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api.convert import (  # noqa: E402
    _append_bookmap_topics,
    _append_root_container_xml,
    _build_topic_hierarchy,
    _clean_title,
    _content_to_dita_xml,
    _infer_docx_heading_level,
    _extract_template_frontmatter_subset,
    _parse_special_requirements,
    _template_reuse_options,
    _drop_reused_source_sections,
    _template_topic_title,
    _keep_reused_template_file,
    _docx_to_markdown,
    _docx_numbered_run_continues,
    _docx_table_to_markdown,
    _looks_like_docx_heading_text,
    _docx_numbered_heading_level,
    _parse_md_sections,
    _parse_content,
    _normalize_native_markdown,
    _postprocess_section_tree,
    _reshape_docx_sections,
    _should_emit_docx_list_marker,
    _section_dita_type,
    _generated_topic_code,
    _copy_docx_media_to_output,
    _prepare_docx_pipeline_source,
    _figure_number_from_asset_name,
    _download_images_for_output,
    _extract_images_md,
    _prune_unreferenced_output_images,
    _rewrite_dita_image_hrefs,
    _topic_placeholder,
    _rewrite_template_frontmatter,
    _topic_kind_for_section,
    _idml_to_markdown,
    _idml_table_to_markdown,
    _idml_walk,
    _idml_cell_markdown,
    _idml_normalize_image_stem,
    _idml_find_link_target,
    _resolve_idml_source,
    _merge_external_assets_into_idml,
    _flatten_sections,
    _markdown_to_lossless_csv,
    _csv_to_markdown,
    _extract_cover_fields,
    _is_cover_topic_xml,
    _patch_template_cover_fields,
    _patch_template_about_product,
    _english_ime_display_title,
    _patch_english_topic_titles,
    _patch_english_map_titles,
    _apply_english_ime_titles,
    _is_frontmatter_title,
    _is_appendix_section_title,
    _english_sentence_style_title,
    _transpose_version_column_table,
    _apply_dita_image_page_widths,
    _docx_cover_text_blob,
    _is_page_furniture_line,
    _apply_dita_placed_image_sizes,
    _apply_dita_overflow_image_widths,
    _idml_frame_size_mm,
    _idml_callout_note_type,
    _idml_insert_precautions_heading,
    _idml_flatten_svg_embedded_raster,
    _idml_cell_text_items,
    _idml_export_native_cell_svg,
    _idml_crop_tall_flow_svg,
    _apply_dita_flow_and_symbol_sizes,
    _split_about_manual_paragraphs,
    _wrap_standalone_dita_images_in_fig,
    _wrap_noteish_top_level_lists,
    _wrap_operation_precaution_paragraphs,
    _apply_dita_inline_icon_widths,
    _cap_dita_inline_icon_widths,
    _pair_adjacent_dita_figures,
    _idml_index_marker,
    _build_xref_map,
    _postprocess_dita_topics,
    _idml_xref_marker,
    _idml_svg_path_d,
    _idml_collect_paragraph_destination_titles,
    _idml_collect_hyperlink_source_destinations,
    _is_system_guide_source,
    _should_limit_dita_image_widths,
    _unwrap_italic_punct_after_xref,
    _idml_paint_hex,
    _markup_docx_cross_refs,
    _source_format_for_extension,
    )

TOOLS_ROOT = BACKEND_ROOT / "tools"
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from verify_word_to_dita_package import _parse_dita_package  # noqa: E402


class GeneratedTopicCodeTest(unittest.TestCase):
    def test_cover_uses_ctt_prefix(self):
        self.assertTrue(_generated_topic_code(1, "cover").startswith("CTT"))

    def test_root_chapter_uses_cto_prefix(self):
        self.assertTrue(_generated_topic_code(2, "chapter").startswith("CTO"))

    def test_concept_uses_dto_prefix(self):
        self.assertTrue(_generated_topic_code(3, "concept").startswith("DTO"))

    def test_task_uses_dto_prefix(self):
        self.assertTrue(_generated_topic_code(4, "task").startswith("DTO"))

    def test_subsection_without_steps_uses_task_kind(self):
        kind = _topic_kind_for_section({"level": 2, "dita_type": "concept"}, "Parameter description")
        self.assertEqual(kind, "task")
        self.assertTrue(_generated_topic_code(10, kind).startswith("DTO"))


class SourceFormatRoutingTest(unittest.TestCase):
    def test_docx_and_wps_both_use_docx_pipeline(self):
        self.assertEqual(_source_format_for_extension(".docx"), "docx")
        self.assertEqual(_source_format_for_extension(".WPS"), "docx")

    def test_legacy_doc_is_rejected(self):
        self.assertIsNone(_source_format_for_extension(".doc"))

    def test_other_sources_keep_their_pipeline(self):
        self.assertEqual(_source_format_for_extension(".md"), "md")
        self.assertEqual(_source_format_for_extension(".markdown"), "md")
        self.assertEqual(_source_format_for_extension(".csv"), "csv")
        self.assertEqual(_source_format_for_extension(".idml"), "idml")
        self.assertEqual(_source_format_for_extension(".zip"), "idml")


class TopicPlaceholderTest(unittest.TestCase):
    def test_placeholder_uses_filename_stem(self):
        self.assertEqual(_topic_placeholder({"filename": "DTC041002.dita"}), "DTC041002")


class ContentGenerationTest(unittest.TestCase):
    def test_chapter_topics_use_concept_shell(self):
        xml = _content_to_dita_xml(
            "测序",
            "第一段\n- 条目",
            "concept",
            "CTO041001",
            "zh-CN",
            topic_kind="chapter",
        )
        self.assertIn("<concept ", xml)
        self.assertIn("<conbody ", xml)
        self.assertIn('cms:imesofttype="chapterTopic"', xml)
        self.assertIn('id="concept-CTO041001"', xml)

    def test_empty_topic_body_keeps_openable_paragraph(self):
        xml = _content_to_dita_xml(
            "Product Information",
            "",
            "concept",
            "CTO041002",
            "en-US",
            topic_kind="chapter",
        )
        self.assertIn("<conbody ", xml)
        self.assertIn("<p></p>", xml)
        self.assertNotRegex(xml, r"<conbody[^>]*>\s*</conbody>")

    def test_task_topics_use_topic_shell(self):
        xml = _content_to_dita_xml(
            "进行磁珠分选",
            "1. 步骤一",
            "task",
            "DTO041002",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn("<topic ", xml)
        self.assertIn("<body ", xml)
        self.assertIn('cms:imesofttype="sDitaTopic"', xml)
        self.assertIn('id="topic-DTO041002"', xml)

    def test_concept_topics_use_sdita_topic_shell(self):
        xml = _content_to_dita_xml(
            "产品概述",
            "ZARC 用于基因数据压缩。",
            "concept",
            "DTC041002",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn("<topic ", xml)
        self.assertIn("<body ", xml)
        self.assertIn('cms:imesofttype="sDitaTopic"', xml)
        self.assertIn('id="topic-DTC041002"', xml)
        self.assertNotIn("<concept ", xml)
        self.assertNotIn("sDitaConcept", xml)

    def test_cover_topics_use_cover_metadata(self):
        xml = _content_to_dita_xml(
            "封面CN",
            "编号",
            "concept",
            "CTT041003",
            "zh-CN",
            topic_kind="cover",
        )
        self.assertIn('outputclass="cover A4"', xml)
        self.assertIn('cms:imesofttype="sCoverTopic"', xml)

    def test_title_quotes_are_escaped_in_attributes(self):
        xml = _content_to_dita_xml(
            '末端修复产物纯化和加 "A" 尾',
            '正文',
            'concept',
            'DTC041206',
            'zh-CN',
            topic_kind='concept',
        )
        self.assertIn('cms:title="末端修复产物纯化和加 &quot;A&quot; 尾"', xml)

    def test_warning_paragraphs_become_note(self):
        xml = _content_to_dita_xml(
            "连接产物纯化",
            "警告：吸取上清并丢弃。\n请勿触碰磁珠。",
            "concept",
            "DTC041200",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="warning"><p>吸取上清并丢弃。</p></note>', xml)
        self.assertIn('<p>请勿触碰磁珠。</p>', xml)
        self.assertEqual(xml.count("<note "), 1)

    def test_bold_attention_label_becomes_caution_note(self):
        xml = _content_to_dita_xml(
            "细胞计数",
            "[[B]]注意：[[/B]]建议细胞浓度计数时计数活细胞的浓度。",
            "concept",
            "DTC041200",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn(
            '<note type="caution"><p>建议细胞浓度计数时计数活细胞的浓度。</p></note>', xml
        )
        self.assertNotIn("<b>注意", xml)

    def test_fully_bold_note_line_keeps_emphasis(self):
        xml = _content_to_dita_xml(
            "样本加载",
            "[[B]]注意：请先进行样本加载，再进行试剂加载[[/B]]",
            "concept",
            "DTC041200",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn(
            '<note type="caution"><p>请先进行样本加载，再进行试剂加载</p></note>', xml
        )
        self.assertNotIn("<b>", xml)

    def test_label_only_note_groups_following_enumerated_items(self):
        xml = _content_to_dita_xml(
            "细胞计数",
            "[[B]]注意：[[/B]]\n\n【1】推荐使用阔口吸头。\n\n【2】计数务必准确。",
            "concept",
            "DTC041200",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="caution">', xml)
        self.assertIn("<li><p>推荐使用阔口吸头。</p></li>", xml)
        self.assertIn("<li><p>计数务必准确。</p></li>", xml)
        note_start = xml.index('<note type="caution">')
        self.assertLess(xml.index("推荐使用阔口吸头。"), xml.index("</note>", note_start))
        self.assertLess(xml.index("推荐使用阔口吸头。"), xml.index("计数务必准确。"))

    def test_inline_enumerated_note_items_group_into_bullet_list(self):
        xml = _content_to_dita_xml(
            "试剂装载",
            "[[B]]注意：[[/B]]【1】运行8个样本，可直接取1管新试剂。\n\n【2】黑色单圆圈表示用2.0冻存管。\n\n【3】装载完成后盖上盖板。",
            "concept",
            "DTC041201",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="caution">', xml)
        self.assertIn("<ul>", xml)
        self.assertIn("<li><p>运行8个样本，可直接取1管新试剂。</p></li>", xml)
        self.assertIn("<li><p>黑色单圆圈表示用2.0冻存管。</p></li>", xml)
        self.assertIn("<li><p>装载完成后盖上盖板。</p></li>", xml)
        self.assertEqual(xml.count("<note "), 1)

    def test_bold_wrapped_enumerated_note_items_group_into_list(self):
        xml = _content_to_dita_xml(
            "试剂及耗材准备",
            "[[B]]注意：[[/B]]\n\n[[B]]【1】提前将P100 Oil取出，室温平衡至少30 min。[[/B]]\n\n"
            "[[B]]【2】本章涉及到的实验步骤需使用低吸附管。[[/B]]\n\n4.1.1 涡旋混匀。",
            "concept",
            "DTO041021",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertEqual(xml.count("<note "), 1)
        self.assertIn('<note type="caution">', xml)
        self.assertIn("<li><p>提前将P100 Oil取出，室温平衡至少30 min。</p></li>", xml)
        self.assertIn("<li><p>本章涉及到的实验步骤需使用低吸附管。</p></li>", xml)
        self.assertIn("<p>4.1.1 涡旋混匀。</p>", xml)
        self.assertLess(xml.index("</note>"), xml.index("4.1.1 涡旋混匀。"))
        self.assertNotIn("<p><b></b></p>", xml)

    def test_empty_bold_note_label_does_not_emit_empty_caution(self):
        xml = _content_to_dita_xml(
            "试剂及耗材准备",
            "[[B]]注意：[[/B]][[B]][[/B]]\n\n[[B]]【1】提前将P100 Oil取出。[[/B]]\n\n[[B]]【2】使用低吸附管。[[/B]]",
            "concept",
            "DTO041026",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertEqual(xml.count("<note "), 1)
        self.assertNotIn('<note type="caution"><p><b></b></p></note>', xml)
        self.assertIn("<li><p>提前将P100 Oil取出。</p></li>", xml)
        self.assertIn("<li><p>使用低吸附管。</p></li>", xml)

    def test_standalone_enumerated_items_become_one_caution_list(self):
        xml = _content_to_dita_xml(
            "cDNA产物纯化",
            "[[B]]【1】提前将DNA Clean Beads取出。[[/B]]\n\n[[B]]【2】操作前请仔细阅读附录A。[[/B]]\n\n5.1 将产物离心。",
            "concept",
            "DTO041034",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertEqual(xml.count("<note "), 1)
        self.assertIn("<ul>", xml)
        self.assertIn("<li><p>提前将DNA Clean Beads取出。</p></li>", xml)
        self.assertIn("<li><p>操作前请仔细阅读附录A。</p></li>", xml)
        self.assertIn("<p>5.1 将产物离心。</p>", xml)
        self.assertLess(xml.index("</note>"), xml.index("5.1 将产物离心。"))

    def test_chinese_stop_point_list_item_becomes_tip_note(self):
        xml = _content_to_dita_xml(
            "解交联",
            "- [[B]]停止点：此步可放置50℃过夜反应。[[/B]]",
            "concept",
            "DTO041031",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="stoppoint"><p>此步可放置50℃过夜反应。</p></note>', xml)
        self.assertNotIn("<li>", xml)
        self.assertNotIn("<b>", xml)

    def test_preparation_list_table_is_extra_wide(self):
        xml = _content_to_dita_xml(
            "试剂及耗材准备",
            "表 4-1 准备清单\n| 试剂 | 规格 | 数量 | 备注 |\n| :--- | :--- | :--- |\n| P100 Oil | 1.5 mL | 1 | / |",
            "concept",
            "DTO041021",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<table outputclass="180 mm">', xml)
        self.assertIn("<title>准备清单</title>", xml)

    def test_english_label_only_note_groups_bracket_items(self):
        xml = _content_to_dita_xml(
            "Cell counting",
            "Note:\n\n[1] Use wide-bore pipette tips.\n\n[2] Count at least three times.",
            "concept",
            "DTC041230",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertIn("<ul>", xml)
        self.assertIn("<li><p>Use wide-bore pipette tips.</p></li>", xml)
        self.assertIn("<li><p>Count at least three times.</p></li>", xml)
        self.assertEqual(xml.count("<note "), 1)
        self.assertNotIn("<p>[2]", xml)

    def test_english_inline_note_bracket_items_group_into_bullet_list(self):
        xml = _content_to_dita_xml(
            "Reagent loading",
            "Note: [1] Retrieve DNA Clean Beads in advance.\n\n[2] A single black circle indicates a 2.0 mL cryovial.\n\n[3] Place the low temperature cover plate.",
            "concept",
            "DTC041231",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertIn("<ul>", xml)
        self.assertIn("<li><p>Retrieve DNA Clean Beads in advance.</p></li>", xml)
        self.assertIn("<li><p>A single black circle indicates a 2.0 mL cryovial.</p></li>", xml)
        self.assertIn("<li><p>Place the low temperature cover plate.</p></li>", xml)
        self.assertEqual(xml.count("<note "), 1)
        self.assertNotIn("<p>[2]", xml)

    def test_table_before_note_stays_outside_note(self):
        xml = _content_to_dita_xml(
            "试剂准备",
            "| 组分 | 体积 |\n| :--- | :--- |\n| Fe (II) Solution | 1 μL |\n\n[[B]]注意：[[/B]]【1】将DNA Clean Beads提前取出。\n\n【2】提前将Lysis Buffer-V3取出。",
            "concept",
            "DTC041226",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="caution">', xml)
        # The table must be emitted before the note, not nested inside it.
        self.assertLess(xml.index('<table>'), xml.index('<note type="caution">'))
        self.assertNotIn('<table>\n', xml[xml.index('<note'):])
        self.assertIn('<li><p>将DNA Clean Beads提前取出。</p></li>', xml)

    def test_table_heading_becomes_table_title(self):
        xml = _content_to_dita_xml(
            "表 30 Fe (II) 稀释液配置",
            "表 30 Fe (II) 稀释液配置\n| 组分 | 体积 |\n| :--- | :--- |\n| Fe (II) Solution | 1 μL |",
            "task",
            "DTO041201",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('<table>\n          <title>Fe (II) 稀释液配置</title>', xml)

    def test_table_has_one_colspec_per_column(self):
        """IME resizes columns via <colspec>; a table without them has fixed widths."""
        xml = _content_to_dita_xml(
            "组分清单",
            "| 组分 | 体积 | 备注 |\n| :--- | :--- | :--- |\n| A | 1 μL | 无 |",
            "concept",
            "DTC041202",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<tgroup cols="3">', xml)
        self.assertEqual(xml.count("<colspec "), 3)
        self.assertIn('<colspec colname="COLSPEC0" colwidth="1.00*"/>', xml)
        self.assertIn('<colspec colname="COLSPEC2" colwidth="1.00*"/>', xml)
        # colspec must precede the row groups.
        self.assertLess(xml.index("<colspec "), xml.index("<tbody>"))

    def test_colw_marker_sets_relative_colspec_widths(self):
        xml = _content_to_dita_xml(
            "组分清单",
            "[[COLW:0.30*,0.70*]]\n| 组分 | 体积 |\n| :--- | :--- |\n| A | 1 μL |",
            "concept",
            "DTC041202",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<colspec colname="COLSPEC0" colwidth="0.30*"/>', xml)
        self.assertIn('<colspec colname="COLSPEC1" colwidth="0.70*"/>', xml)
        self.assertNotIn("[[COLW:", xml)

    def test_empty_header_single_cell_callout_defaults_to_tip(self):
        """IDML tip boxes surface as a 1-column table with an empty header; they
        must render as <note type="tip"> instead of a title-less table."""
        xml = _content_to_dita_xml(
            "移除载片",
            "1. 移除载片和试剂槽。\n\n|  |\n| :--- |\n| 请勿将手置于仓门和仪器外壳之间，以防夹手。 |",
            "task",
            "DTO041203",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertNotIn("<table>", xml)
        # The note stays inside the step so numbering keeps flowing.
        self.assertLess(xml.index("<li>"), xml.index('<note type="tip">'))
        self.assertLess(xml.index('<note type="tip">'), xml.index("</ol>"))

    def test_callout_marker_selects_warning_type(self):
        xml = _content_to_dita_xml(
            "生物危害",
            "| [[NOTE:warning]] |\n| :--- |\n| 请按医疗废弃物标准处理。 |",
            "concept",
            "DTC041205",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="warning">', xml)
        self.assertNotIn("<table>", xml)

    def test_adjacent_empty_header_callouts_stay_separate_notes(self):
        xml = _content_to_dita_xml(
            "自检",
            "1. 点击自检。\n\n|  |\n| :--- |\n| 请勿将手置于仓门之间。 |\n\n|  |\n| :--- |\n| 测序开始前，切勿手动关闭仓门。 |",
            "task",
            "DTO041206",
            "zh-CN",
            topic_kind="task",
        )
        self.assertEqual(xml.count('<note type="tip">'), 2)
        self.assertNotIn("<table>", xml)

    def test_empty_header_callout_after_steps_is_tip(self):
        xml = _content_to_dita_xml(
            "加样",
            "|  |\n| :--- |\n| 为避免产生气泡，缓慢注入样本。 |",
            "concept",
            "DTC041204",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertNotIn("<table>", xml)

    def test_adjacent_tables_keep_their_own_titles(self):
        xml = _content_to_dita_xml(
            "连续表格",
            "表 11 试剂准备\n| 试剂名称 | 要求 |\n| :--- | :--- |\n| TE Buffer | 室温暂存 |\n\n表 12 样本准备\n| 样本名称 | 用途 |\n| :--- | :--- |\n| DNA | 待检测 |",
            "concept",
            "DTC041205",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<title>试剂准备</title>', xml)
        self.assertIn('<title>样本准备</title>', xml)

    def test_table_number_and_following_line_form_title(self):
        xml = _content_to_dita_xml(
            "Components",
            "Table 2\nMGIEasy Whole Genome Methylation Sequencing Library Prep Kit (16 RXN) (Cat. No.: 940-001530-00)\n| Item | Component |\n| :--- | :--- |\n| A | B |",
            "concept",
            "DTC041212",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<title>MGIEasy Whole Genome Methylation Sequencing Library Prep Kit (16 RXN) (Cat. No.: 940-001530-00)</title>', xml)

    def test_table_caption_without_table_body_is_preserved_as_paragraph(self):
        xml = _content_to_dita_xml(
            "Annealing",
            "Table 58 Annealing reaction mix\n1. Place the conditions.",
            "task",
            "DTO041213",
            "en-US",
            topic_kind="task",
        )
        self.assertIn('<p>Table 58 Annealing reaction mix</p>', xml)
        self.assertNotIn('<table>', xml)

    def test_embedded_table_caption_row_splits_into_next_table(self):
        xml = _content_to_dita_xml(
            "Barcode using guide",
            "Table 73 Perfect balanced 8 barcode Pooling strategy (8 barcode from one entire column)\n| Sample 1 | A | G |\n| :--- | :--- | :--- |\n| Signal % | 25.0 | 25.0 |\n| Table 74 Unbalanced 9 barcode Poolin |  | g strategy (barcode from different columns) |\n| Sample 1 | A | T |\n| A signal % | 33.3 | 0 |",
            "concept",
            "DTC041222",
            "en-US",
            topic_kind="concept",
        )
        self.assertEqual(xml.count('<table>'), 2)
        self.assertIn('<title>Perfect balanced 8 barcode Pooling strategy (8 barcode from one entire column)</title>', xml)
        self.assertIn('<title>Unbalanced 9 barcode Pooling strategy (barcode from different columns)</title>', xml)

    def test_embedded_span_caption_row_strips_merge_markers(self):
        xml = _content_to_dita_xml(
            "试剂准备",
            "| 表2-2  10% BSA配制方法 [[SPAN:2,1]] | [[SPANC]] |\n"
            "| :--- | :--- |\n"
            "| 试剂名称 | 用量 |\n"
            "| BSA粉末 | 1 g |",
            "concept",
            "DTO041017",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn("<title>10% BSA配制方法</title>", xml)
        self.assertNotIn("[[SPAN", xml)
        self.assertNotIn("SPANC", xml)

    def test_word_see_table_and_chapter_refs_become_empty_xrefs(self):
        marked = _markup_docx_cross_refs(
            "客户自配，配制方法见表2-3。详见“第九章 测序”。",
            {"表2-3": "3X SSC Buffer配制方法"},
        )
        self.assertIn("见[[XREF:3X SSC Buffer配制方法]]", marked)
        self.assertIn("详见[[XREF:测序]]", marked)
        xml = _content_to_dita_xml(
            "试剂准备",
            marked,
            "concept",
            "DTO041017",
            "zh-CN",
            topic_kind="concept",
            xref_map={"测序": "DTO041064", "DTO041064": "测序"},
        )
        self.assertIn(
            '<xref href="DTO041064.dita" cms:title="测序"/>',
            xml,
        )
        self.assertIn('<xref cms:title="3X SSC Buffer配制方法"/>', xml)
        self.assertNotIn("见表2-3", xml)
        self.assertNotIn("第九章", xml)

    def test_word_see_figure_pair_becomes_xrefs(self):
        marked = _markup_docx_cross_refs(
            "文库结构如图9-1及9-2所示。",
            {
                "图9-1": "cDNA文库结构",
                "图9-2": "Oligo文库结构",
            },
        )
        self.assertEqual(
            marked,
            "文库结构如[[XREF:cDNA文库结构]]及[[XREF:Oligo文库结构]]所示。",
        )

    def test_word_see_figure_ref_survives_split_bold_runs(self):
        marked = _markup_docx_cross_refs(
            "参考值：cDNA产物浓度大于10 ng/ μL（[[B]]如图[[/B]][[B]]6[[/B]][[B]]-1）。[[/B]]",
            {"图6-1": "cDNA产物片段分布图（使用2100片段分析仪检测参考图）"},
        )
        self.assertIn(
            "如[[XREF:cDNA产物片段分布图（使用2100片段分析仪检测参考图）]]",
            marked,
        )
        self.assertNotIn("如图6-1", marked)

    def test_markdown_lists_map_to_ol_and_ul(self):
        xml = _content_to_dita_xml(
            "准备",
            "1. 第一步\n2. 第二步\n\n- 提示一\n- 提示二",
            "task",
            "DTO041202",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('<ol>', xml)
        self.assertIn('<ul>', xml)

    def test_note_with_unordered_list_stays_inside_note(self):
        xml = _content_to_dita_xml(
            "准备",
            "注意事项：\n- 提示一\n- 提示二",
            "concept",
            "DTC041225",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertIn('<ul>', xml)
        self.assertIn('提示一', xml)
        self.assertIn('提示二', xml)
        self.assertIn('<note type="tip">\n        <ul>', xml)

    def test_figure_caption_wraps_pending_image(self):
        xml = _content_to_dita_xml(
            "图片示例",
            "![docx_image_001.png](image/docx_image_001.png)\n图 1 示例图片",
            "concept",
            "DTC041203",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<fig><title>示例图片</title><image href="image/docx_image_001.png"></image></fig>', xml)
        self.assertNotIn('<alt>', xml)

    def test_english_figure_caption_drops_number_prefix(self):
        xml = _content_to_dita_xml(
            "Figure demo",
            "![docx_image_001.png](image/docx_image_001.png)\nFigure 7 PCR BC Primer-96 layout",
            "concept",
            "DTC041217",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<fig><title>PCR BC Primer-96 layout</title><image href="image/docx_image_001.png"></image></fig>', xml)
        self.assertNotIn('Figure 7', xml)

    def test_bold_figure_number_placeholder_still_drops_prefix(self):
        xml = _content_to_dita_xml(
            "Powering on",
            "Figure [[B]]3[[/B]] User Login Screen\n![docx_image_023.jpeg](image/docx_image_023.jpeg)",
            "concept",
            "DTO041012",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<fig><title>User Login Screen</title><image href="image/docx_image_023.jpeg"></image></fig>', xml)
        self.assertNotIn("Figure 3", xml)
        self.assertNotIn("<p>Figure", xml)

    def test_blank_page_and_dropped_running_header_are_omitted(self):
        xml = _content_to_dita_xml(
            "Manufacturer information",
            "- - - This Page Intentionally Left Blank - - -\n\n[[B]]Hazardous Substances Table[[/B]] [[B]]Manual[[/B]]\n\nManufacturer body.",
            "concept",
            "CTO041017",
            "en-US",
            topic_kind="chapter",
        )
        self.assertNotIn("Intentionally Left Blank", xml)
        self.assertNotIn("Hazardous Substances Table", xml)
        self.assertIn("Manufacturer body.", xml)

    def test_manufacturer_information_manual_header_is_omitted(self):
        self.assertTrue(_is_page_furniture_line("Manufacturer Information Manual"))
        self.assertTrue(_is_page_furniture_line("Manual"))
        self.assertFalse(_is_page_furniture_line("Product Manual"))
        self.assertFalse(_is_page_furniture_line("User Manual"))
        self.assertFalse(_is_page_furniture_line("Hazardous Substances Table"))
        self.assertTrue(_is_page_furniture_line("Hazardous Substances Table Manual"))
        xml = _content_to_dita_xml(
            "Technical specifications",
            "Manufacturer Information Manual\n\nRated power 550 W.",
            "concept",
            "CTO041018",
            "en-US",
            topic_kind="chapter",
        )
        self.assertNotIn("Manufacturer Information Manual", xml)
        self.assertIn("Rated power 550 W.", xml)

    def test_hazardous_substances_section_is_dropped_from_docx(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "manual.docx")
            doc = Document()
            doc.add_paragraph("Manufacturer Information", style="Heading 2")
            table = doc.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "Manufacturer"
            table.cell(0, 1).text = "Shenzhen MGI Biological Electronic Technology Co., Ltd."
            doc.add_paragraph("Hazardous Substances Table", style="Heading 2")
            hz = doc.add_table(rows=2, cols=2)
            hz.cell(0, 0).text = "Part"
            hz.cell(0, 1).text = "Lead (Pb)"
            hz.cell(1, 0).text = "Server"
            hz.cell(1, 1).text = "X"
            doc.add_paragraph("Index", style="Heading 2")
            doc.save(path)
            markdown = _docx_to_markdown(path)
        self.assertIn("Manufacturer Information", markdown)
        self.assertIn("Shenzhen MGI Biological Electronic Technology Co., Ltd.", markdown)
        self.assertNotIn("Hazardous Substances Table", markdown)
        self.assertNotIn("Lead (Pb)", markdown)
        sections = _postprocess_section_tree(_parse_md_sections(markdown))
        titles = [section["title"] for section in sections]
        self.assertNotIn("Hazardous Substances Table", titles)

    def test_figure_caption_written_before_image_binds_to_following_image(self):
        xml = _content_to_dita_xml(
            "封面示例",
            "图1 前置图题\n![docx_image_001.png](image/docx_image_001.png)",
            "concept",
            "DTC041204",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<fig><title>前置图题</title><image href="image/docx_image_001.png"></image></fig>', xml)
        self.assertNotIn('<p>图1 前置图题</p>', xml)

    def test_caption_with_two_following_images_stays_in_one_fig(self):
        xml = _content_to_dita_xml(
            "Consumables Loading",
            "Figure 3-5 Schematic Diagram of Slide Loading\n"
            "![image_008.png](image/image_008.png)\n"
            "![image_009.jpeg](image/image_009.jpeg)",
            "task",
            "DTO041029",
            "en-US",
            topic_kind="task",
        )
        self.assertIn(
            '<fig><title>Schematic Diagram of Slide Loading</title>'
            '<image href="image/image_008.png"></image>'
            '<image href="image/image_009.jpeg"></image></fig>',
            xml,
        )
        self.assertNotIn('<image href="image/image_009.jpeg"></image>\n', xml.split("</fig>")[-1])

    def test_consecutive_figures_keep_separate_images(self):
        xml = _content_to_dita_xml(
            "Sequencing",
            "![image_021.png](image/image_021.png)\n"
            "Figure 4-1 cDNA Library Structure\n"
            "![image_022.png](image/image_022.png)\n"
            "Figure 4-2 Oligo Library Structure\n",
            "concept",
            "CTO041037",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn(
            '<fig><title>cDNA Library Structure</title>'
            '<image href="image/image_021.png"></image></fig>',
            xml,
        )
        self.assertIn(
            '<fig><title>Oligo Library Structure</title>'
            '<image href="image/image_022.png"></image></fig>',
            xml,
        )

    def test_image_followed_by_unnumbered_caption_becomes_fig(self):
        xml = _content_to_dita_xml(
            "Silicone Pad for Replacing the PCR Cover Plate",
            "1. Press below the latch of the PCR module top cover plate.\n"
            "![image_026.png](image/image_026.png)\n"
            "PCR module top cover plate latch position\n",
            "task",
            "DTO041052",
            "en-US",
            topic_kind="task",
        )
        self.assertIn(
            '<fig><title>PCR module top cover plate latch position</title>'
            '<image href="image/image_026.png"></image></fig>',
            xml,
        )
        self.assertNotIn("<p>PCR module top cover plate latch position</p>", xml)

    def test_unmatched_figure_caption_becomes_fig_title(self):
        xml = _content_to_dita_xml(
            "无图示例",
            "图1 孤立图题\n\n正文段落",
            "concept",
            "DTC041205",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<fig><title>孤立图题</title></fig>', xml)
        self.assertNotIn('图1', xml)

    def test_inline_sup_markup_becomes_sup_tag(self):
        xml = _content_to_dita_xml(
            "About",
            "Agilent[[SUP]]®[[/SUP]] and Thermo Fisher[[SUP]]™[[/SUP]] are trademarks.",
            "concept",
            "DTC041223",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<p>Agilent<sup>®</sup> and Thermo Fisher<sup>™</sup> are trademarks.</p>', xml)

    def test_inline_bold_markup_becomes_b_tag(self):
        xml = _content_to_dita_xml(
            "Purity",
            "It is strongly recommended to use [[B]]high quality DNA[[/B]] for library preparation.",
            "concept",
            "DTC041224",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<p>It is strongly recommended to use <b>high quality DNA</b> for library preparation.</p>', xml)

    def test_ordered_list_keeps_embedded_blocks_in_same_ol(self):
        xml = _content_to_dita_xml(
            "步骤示例",
            "1. 第一步\n![docx_image_001.png](image/docx_image_001.png)\n图 1 示例图片\n警告：保持低温。\n表 1 参数\n| 名称 | 值 |\n| :--- | :--- |\n| 温度 | 4℃ |\n2. 第二步",
            "task",
            "DTO041210",
            "zh-CN",
            topic_kind="task",
        )
        self.assertEqual(xml.count('<ol>'), 1)
        self.assertIn('<li><p>第一步</p>', xml)
        self.assertIn('<fig><title>示例图片</title><image href="image/docx_image_001.png"></image></fig>', xml)
        self.assertIn('<note type="warning"><p>保持低温。</p></note>', xml)
        self.assertIn('<table>\n          <title>参数</title>', xml)
        self.assertIn('<li><p>第二步</p></li>', xml)

    def test_plain_list_items_wrap_text_in_p(self):
        xml = _content_to_dita_xml(
            "适用场景",
            "- 大规模归档\n- 降低存储成本",
            "concept",
            "DTC041240",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn("<li><p>大规模归档</p></li>", xml)
        self.assertIn("<li><p>降低存储成本</p></li>", xml)

    def test_table_cell_text_wraps_in_p(self):
        xml = _content_to_dita_xml(
            "参数",
            "| 参数 | 说明 |\n| :--- | :--- |\n| -c | 压缩 |",
            "concept",
            "DTC041241",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn("<entry><p>参数</p></entry>", xml)
        self.assertIn("<entry><p>-c</p></entry>", xml)

    def test_standalone_image_has_no_alt_tag(self):
        xml = _content_to_dita_xml(
            "图片示例",
            "![docx_image_003.png](image/docx_image_003.png)",
            "concept",
            "DTC041211",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<image href="image/docx_image_003.png"></image>', xml)
        self.assertIn('<fig><image href="image/docx_image_003.png"></image></fig>', xml)
        self.assertNotIn('<alt>', xml)
        self.assertNotIn('placement="break"', xml)

    def test_note_icon_image_is_skipped_when_adjacent_to_warning_text(self):
        xml = _content_to_dita_xml(
            "连接产物纯化",
            "- 添加试剂、转移上清时请勿触碰、吸取磁珠。\n![docx_image_002.png](image/docx_image_002.png)",
            "concept",
            "DTC041204",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<li><p>添加试剂、转移上清时请勿触碰、吸取磁珠。</p>', xml)
        self.assertNotIn("<note", xml)

    def test_english_warning_paragraph_becomes_note(self):
        xml = _content_to_dita_xml(
            "Cleanup",
            "WARNING: Keep the tube on ice.",
            "concept",
            "DTC041214",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="warning"><p>Keep the tube on ice.</p></note>', xml)

    def test_english_note_label_becomes_tip_note(self):
        xml = _content_to_dita_xml(
            "Login",
            "Note: Do not click [Login] repeatedly.",
            "concept",
            "DTC041230",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertIn("<uicontrol>Login</uicontrol>", xml)
        self.assertNotIn("<p>Note:", xml)

    def test_unmatched_bold_close_in_english_note_is_not_uicontrol(self):
        xml = _content_to_dita_xml(
            "Login",
            "Note: [[/B]]Please ensure that the sample carrier is pushed in.",
            "concept",
            "DTC041232",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertNotIn("<uicontrol>/B</uicontrol>", xml)
        self.assertIn("Please ensure that the sample carrier is pushed in.", xml)

    def test_note_label_prefixed_by_bold_space_still_becomes_note(self):
        xml = _content_to_dita_xml(
            "试剂准备",
            "[[B]] [[/B]][[B]]注意：[[/B]]【1】将DNA Clean Beads提前取出。\n\n【2】提前将Lysis Buffer-V3取出。",
            "concept",
            "DTC041225",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="caution">', xml)
        self.assertIn('<ul>', xml)
        self.assertIn('将DNA Clean Beads提前取出', xml)
        self.assertNotIn('<p><b> </b><b>注意：</b>', xml)

    def test_stoppoint_paragraph_becomes_note(self):
        xml = _content_to_dita_xml(
            "Cleanup",
            "StopPoint: Store at -20C for up to 24 h.",
            "concept",
            "DTC041216",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="stoppoint"><p>Store at -20C for up to 24 h.</p></note>', xml)

    def test_multiline_english_note_uses_icon_line_and_following_text(self):
        xml = _content_to_dita_xml(
            "Cleanup",
            "Stop point.\n![docx_image_016.png](/workspace/H-940-001530-00-01 MGIEasy Whole Genome Methylation Sequencing Library Prep Kit User Manual 3.0-2503_media/docx_image_016.png)\nProduct(s) can be stored at -20 C.",
            "concept",
            "DTC041218",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="stoppoint">', xml)
        self.assertIn('<p>Product(s) can be stored at -20 C.</p>', xml)
        self.assertNotIn('docx_image_016.png', xml)

    def test_warning_text_with_icon_becomes_warning_note(self):
        xml = _content_to_dita_xml(
            "QC",
            "Do not perform multi-sample pooling with PCR product.\n![docx_image_109.png](/workspace/H-940-001530-00-01 MGIEasy Whole Genome Methylation Sequencing Library Prep Kit User Manual 3.0-2503_media/docx_image_109.png)",
            "concept",
            "DTC041219",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="warning"><p>Do not perform multi-sample pooling with PCR product.</p></note>', xml)
        self.assertNotIn('docx_image_109.png', xml)

    def test_stop_point_with_only_page_number_tail_is_dropped(self):
        xml = _content_to_dita_xml(
            "Workflow",
            "- Stop point.\n![docx_image_016.png](/workspace/H-940-001530-00-01 MGIEasy Whole Genome Methylation Sequencing Library Prep Kit User Manual 3.0-2503_media/docx_image_016.png)\n9",
            "concept",
            "DTC041220",
            "en-US",
            topic_kind="concept",
        )
        self.assertNotIn('<note type="tip"><p>Stop point</p></note>', xml)
        self.assertNotIn('<p>9</p>', xml)

    def test_plain_page_number_paragraph_is_dropped(self):
        xml = _content_to_dita_xml(
            "Appendix",
            "正文段落\n\n12",
            "concept",
            "DTC041221",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<p>正文段落</p>', xml)
        self.assertNotIn('<p>12</p>', xml)

    def test_page_reference_in_sentence_is_removed(self):
        xml = _content_to_dita_xml(
            "Barcode using guide (96 RXN)",
            "1. For sample numbers < 8 with the same data volume, refer to Appendix on page 51 to select barcodes.",
            "concept",
            "DTC041226",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('refer to Appendix to select barcodes.', xml)
        self.assertNotIn('page 51', xml)

    def test_duplicate_table_header_row_is_removed(self):
        xml = _content_to_dita_xml(
            "Workflow",
            "Table 1 Workflow\n| Section | Workflow | Hands-on time | Total time |\n| :--- | :--- | :--- | :--- |\n| 2.1 | Sample shearing | 2 min | 10 min |\n| Section | Workflow | Hands-on time | Total time |\n| 2.2 | Cleanup | 5 min | 20 min |",
            "concept",
            "DTC041227",
            "en-US",
            topic_kind="concept",
        )
        self.assertEqual(xml.count('<entry><p>Section</p></entry>'), 1)
        self.assertIn('<entry><p>2.2</p></entry>', xml)

    def test_repeated_grouped_first_column_is_collapsed_in_table_body(self):
        xml = _content_to_dita_xml(
            "Components",
            "Table 2 Components\n| Item & Cat. No. | Component | Spec |\n| :--- | :--- | :--- |\n| Module A | Buffer | 10 uL |\n| Module A | Enzyme | 20 uL |",
            "concept",
            "DTC041228",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<entry><p>Module A</p></entry>', xml)
        self.assertIn('<entry></entry>\n                <entry><p>Enzyme</p></entry>', xml)

    def test_first_body_row_that_only_repeats_header_prefix_is_removed(self):
        xml = _content_to_dita_xml(
            "Shearing condition",
            """Table 68 Conditions
| S220 | Vessel | microTUBE |
| :--- | :--- | :--- |
| S220 | Vessel | |
|  | Sample Volume | 55 μL |""",
            "concept",
            "DTC041229",
            "en-US",
            topic_kind="concept",
        )
        self.assertEqual(xml.count('<entry><p>S220</p></entry>'), 1)
        self.assertIn('<entry><p>Sample Volume</p></entry>', xml)

    def test_do_not_sentence_stays_paragraph(self):
        xml = _content_to_dita_xml(
            "Cleanup",
            "Do not touch the magnetic beads.",
            "concept",
            "DTC041215",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<p>Do not touch the magnetic beads.</p>', xml)
        self.assertNotIn('<note type="warning">', xml)


class DocxHeadingDetectionTest(unittest.TestCase):
    def test_numbered_short_title_is_recognized_as_heading(self):
        self.assertTrue(_looks_like_docx_heading_text('6.2.3 Sample Barcode 使⽤规则 (96 RXN)'))

    def test_chinese_chapter_title_is_recognized_as_heading(self):
        self.assertTrue(_looks_like_docx_heading_text('第三章 细胞固定与预标记'))
        self.assertEqual(_docx_numbered_heading_level('第三章 细胞固定与预标记'), 1)
        self.assertEqual(_docx_numbered_heading_level('第八章 cDNA文库构建操作流程'), 1)
        self.assertEqual(
            _infer_docx_heading_level(object(), '第三章 细胞固定与预标记', None, 'Normal'),
            1,
        )

    def test_latin_cjk_numbered_title_is_recognized_as_heading(self):
        self.assertTrue(_looks_like_docx_heading_text('6.2 cDNA扩增操作流程'))
        self.assertEqual(_docx_numbered_heading_level('6.2 cDNA扩增操作流程'), 2)
        self.assertEqual(_docx_numbered_heading_level('6.3 cDNA产物纯化'), 2)
        self.assertEqual(_docx_numbered_heading_level('5. 连接产物回收'), 2)
        self.assertEqual(_docx_numbered_heading_level('5.模板转换'), 2)
        self.assertEqual(_docx_numbered_heading_level('2.0 mL'), 0)

    def test_numbered_procedure_sentence_is_not_a_heading(self):
        self.assertFalse(
            _looks_like_docx_heading_text(
                '7.2.1 取新的0.2 mL PCR管，取3 μL Oligo产物进行文库构建。体系如下：'
            )
        )
        self.assertEqual(
            _docx_numbered_heading_level(
                '7.2.1 取新的0.2 mL PCR管，取3 μL Oligo产物进行文库构建。体系如下：'
            ),
            0,
        )

    def test_parenthesized_short_title_is_recognized_as_heading(self):
        self.assertTrue(_looks_like_docx_heading_text('DNB 加载 (StandardMPS 2.0)'))

    def test_formula_line_is_not_recognized_as_heading(self):
        self.assertFalse(_looks_like_docx_heading_text('Formula 1 Conversion between 1 pmol of PCR product and mass in ng'))
        self.assertFalse(_looks_like_docx_heading_text('Sample mass (ng) = Sample concentration (ng/μL) × Sample volume (μL)'))

    def test_bold_table_caption_is_not_recognized_as_heading(self):
        self.assertFalse(_looks_like_docx_heading_text('[[B]]Table[[/B]][[B]] [[/B]][[B]]10[[/B]][[B]] [[/B]][[B]]Workflow[[/B]]'))

    def test_letter_numbered_table_caption_is_not_recognized_as_heading(self):
        self.assertFalse(_looks_like_docx_heading_text('表B-1  Barcode Primer使用规则'))

    def test_product_line_with_two_parentheticals_is_not_recognized_as_heading(self):
        self.assertFalse(
            _looks_like_docx_heading_text('MGISEQ-2000RS 高通量测序试剂套装(FCL PE100) (Cat. No. 1000012554)')
        )

    def test_bold_label_above_table_is_not_inferred_as_heading(self):
        class StubRun:
            def __init__(self, text, bold):
                self.text = text
                self.bold = bold

        class StubParagraph:
            def __init__(self, runs):
                self.runs = runs

        class StubTable:
            rows = [["试剂名称", "1RXN"]]

        bold_label = StubParagraph([StubRun("常温试剂", True)])
        self.assertEqual(_infer_docx_heading_level(bold_label, "常温试剂", StubTable(), "Normal"), 0)

        phase_label = StubParagraph([StubRun("Cell phase (1.13×)", True)])
        self.assertEqual(
            _infer_docx_heading_level(phase_label, "Cell phase (1.13×)", StubTable(), "Normal"),
            0,
        )

        numbered_headline = StubParagraph([StubRun("3.8.1将试剂转移到制备卡的特定孔位。", None)])
        self.assertEqual(
            _infer_docx_heading_level(numbered_headline, "3.8.1将试剂转移到制备卡的特定孔位。", StubTable(), "3级正文"),
            0,
        )

    def test_numbered_short_list_item_is_not_inferred_as_heading(self):
        from unittest import mock

        paragraph = object()
        with mock.patch("app.api.convert._get_docx_numbering_format", return_value=("decimal", 0)):
            self.assertEqual(
                _infer_docx_heading_level(paragraph, "cDNA产物扩增循环数参考", None, "List Paragraph"),
                0,
            )
            self.assertEqual(
                _infer_docx_heading_level(
                    paragraph, "6.2.3 Sample Barcode 使⽤规则 (96 RXN)", None, "List Paragraph"
                ),
                1,
            )

    def test_short_numbered_list_item_keeps_its_marker(self):
        from unittest import mock

        paragraph = object()
        neighbour = object()
        with mock.patch(
            "app.api.convert._docx_numbering_id",
            side_effect=lambda item: 9 if item in (paragraph, neighbour) else None,
        ), mock.patch("app.api.convert._get_docx_numbering_format", return_value=("decimal", 0)):
            self.assertTrue(_docx_numbered_run_continues(paragraph, neighbour, None))
            self.assertTrue(
                _should_emit_docx_list_marker(paragraph, "cDNA产物扩增循环数参考", neighbour, None)
            )
        with mock.patch("app.api.convert._docx_numbering_id", return_value=None):
            self.assertFalse(_docx_numbered_run_continues(paragraph, neighbour, None))

    def test_clean_title_drops_manual_chapter_section_numbering(self):
        self.assertEqual(_clean_title("第一章 产品信息"), "产品信息")
        self.assertEqual(_clean_title("2.1 注意事项及实验前准备工作"), "注意事项及实验前准备工作")
        self.assertEqual(_clean_title("3.1.1 机器准备"), "机器准备")
        self.assertEqual(_clean_title("4.1 MGISEQ-2000RS测序平台实验流程"), "MGISEQ-2000RS测序平台实验流程")
        self.assertEqual(_clean_title("1. 产品概述"), "产品概述")
        self.assertEqual(_clean_title("1. Product Overview"), "Product Overview")
        self.assertEqual(_clean_title("附录A DNA Clean Beads使用前注意事项"), "DNA Clean Beads使用前注意事项")
        self.assertEqual(_clean_title("附录"), "附录")
        self.assertEqual(_clean_title("4.1.1 仪器、试剂和耗材准备："), "仪器、试剂和耗材准备")
        self.assertEqual(_clean_title("6.2 cDNA扩增操作流程"), "cDNA扩增操作流程")
        self.assertEqual(_clean_title("5.模板转换"), "模板转换")
        self.assertEqual(_clean_title("8. rRNA去除试剂准备"), "rRNA去除试剂准备")

    def test_clean_title_keeps_numbers_that_are_content(self):
        self.assertEqual(_clean_title("3'RNA自动化标准流程"), "3'RNA自动化标准流程")
        self.assertEqual(_clean_title("细胞相（1.13×）"), "细胞相（1.13×）")
        self.assertEqual(_clean_title("2.0 mL"), "2.0 mL")

    def test_clean_title_drops_broken_double_dot_numbering(self):
        self.assertEqual(_clean_title("9..4 测序参数"), "测序参数")

    def test_numbering_only_line_before_table_is_not_heading(self):
        class StubTable:
            rows = [["试剂", "体积"]]

        class StubRun:
            def __init__(self, text, bold=None):
                self.text = text
                self.bold = bold

        class StubParagraph:
            def __init__(self, text):
                self.runs = [StubRun(text)]

        paragraph = StubParagraph("9.2.2")
        self.assertEqual(_infer_docx_heading_level(paragraph, "9.2.2", StubTable(), "Normal"), 0)
        self.assertEqual(_infer_docx_heading_level(paragraph, "9..2", StubTable(), "Normal"), 0)
        self.assertFalse(_looks_like_docx_heading_text("9.2.2"))

    def test_broken_numbering_sequencing_params_is_child_heading(self):
        class StubTable:
            rows = [["文库类型", "cDNA"]]

        class StubRun:
            def __init__(self, text, bold):
                self.text = text
                self.bold = bold

        class StubParagraph:
            def __init__(self, runs):
                self.runs = runs

        bold_params = StubParagraph([StubRun("9..4 测序参数", True)])
        self.assertEqual(
            _infer_docx_heading_level(bold_params, "9..4 测序参数", StubTable(), "Normal"),
            3,
        )
        self.assertEqual(_infer_docx_heading_level(object(), "测序参数", None, "Normal"), 3)

    def test_beads_precautions_are_appendix_child_headings(self):
        self.assertEqual(
            _infer_docx_heading_level(object(), "DNA Clean Beads使用前注意事项", None, "Normal"),
            3,
        )
        self.assertEqual(
            _infer_docx_heading_level(object(), "DNA Clean Beads操作注意事项", None, "Normal"),
            3,
        )
        self.assertTrue(_looks_like_docx_heading_text("DNA Clean Beads使用前注意事项"))

    def test_reshape_keeps_numbered_docx_heading_as_separate_topic(self):
        markdown = "# Barcode 引物使⽤注意\n\n1. 规则 A\n\n### 6.2.3 Sample Barcode 使⽤规则 (96 RXN)\n\n1. 规则 B\n"
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        child_titles = [child.get('title') for child in root.get('sections', [])]
        self.assertIn('6.2.3 Sample Barcode 使⽤规则 (96 RXN)', child_titles)

    def test_reshape_keeps_index_letter_as_body(self):
        markdown = "# 索引\n\nB\n\nBackground 101, 110\n\nC\n\n操作区 16\n"
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        self.assertEqual(root["title"], "索引")
        self.assertEqual(root.get("sections") or [], [])
        self.assertTrue(root["content"].lstrip().startswith("B"))
        self.assertIn("Background 101, 110", root["content"])

    def test_reshape_keeps_caution_label_and_wrapped_sentence_as_body(self):
        markdown = (
            "# 附录A 关于DNA Clean Beads及纯化\n\n"
            "DNA Clean Beads使用前注意事项\n\n"
            "磁珠需平衡至室温。\n"
        )
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        self.assertEqual(_clean_title(root["title"]), "关于DNA Clean Beads及纯化")
        self.assertEqual(root.get("sections") or [], [])
        self.assertIn("DNA Clean Beads使用前注意事项", root["content"])

        markdown = (
            "# B-1 使用规则\n\n"
            "基于碱基平衡的设计原则，需将成组使用或单个使用，其中\n\n"
            "第一组：-1 ~ 4为1组碱基平衡Barcode;\n"
        )
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        self.assertEqual(root.get("sections") or [], [])
        self.assertIn("基于碱基平衡的设计原则", root["content"])

    def test_beads_precautions_headings_become_appendix_children(self):
        markdown = (
            "# 附录A 关于DNA Clean Beads及纯化\n\n"
            "### DNA Clean Beads使用前注意事项\n\n"
            "磁珠需平衡至室温。\n\n"
            "### DNA Clean Beads操作注意事项\n\n"
            "请于溶液彻底澄清后再吸取上清。\n"
        )
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        self.assertEqual(_clean_title(root["title"]), "关于DNA Clean Beads及纯化")
        child_titles = [_clean_title(child["title"]) for child in root.get("sections", [])]
        self.assertEqual(
            child_titles,
            ["DNA Clean Beads使用前注意事项", "DNA Clean Beads操作注意事项"],
        )

    def test_usage_rules_merge_into_appendix_body(self):
        markdown = (
            "# 附录B 关于 Barcode Primer（1 ~ 16）使用\n\n"
            "本试剂套装。\n\n"
            "### B-1 使用规则\n\n"
            "基于碱基平衡的设计原则，需将成组使用或单个使用。\n"
        )
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        self.assertEqual(_clean_title(root["title"]), "关于 Barcode Primer（1 ~ 16）使用")
        self.assertEqual(root.get("sections") or [], [])
        self.assertIn("本试剂套装。", root["content"])
        self.assertIn("基于碱基平衡的设计原则", root["content"])

    def test_parenthesized_docx_heading_becomes_separate_section(self):
        markdown = "# MGISEQ-2000RS DNB 加载\n\n### DNB 加载 (StandardMPS)\n\n#### 准备\n\n试剂说明\n"
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        root = sections[0]
        child_titles = [child.get('title') for child in root.get('sections', [])]
        self.assertIn('DNB 加载 (StandardMPS)', child_titles)

    def test_cover_keeps_version_history_as_child_topic(self):
        sections = [{
            "title": "Cover",
            "content": "DNBelab C-Yellow 16",
            "sections": [{
                "title": "Version History",
                "content": "| Version | Date |\n| --- | --- |\n| V1.0 | March 10, 2026 |\n\nTips: Please download the latest IFU.",
                "sections": [],
            }],
        }]
        processed = _postprocess_section_tree(sections)
        cover = processed[0]
        self.assertEqual([child["title"] for child in cover["sections"]], ["Version History"])
        self.assertIn("DNBelab C-Yellow 16", cover["content"])
        self.assertNotIn("Version History", cover["content"])
        self.assertIn("March 10, 2026", cover["sections"][0]["content"])

    def test_version_history_table_stays_with_version_history_heading(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "version_history.docx")
            doc = Document()
            doc.add_paragraph("Version History")
            table = doc.add_table(rows=2, cols=3)
            table.cell(0, 0).text = "Automated Version"
            table.cell(0, 1).text = "Revision Date"
            table.cell(0, 2).text = "Revised Summary"
            table.cell(1, 0).text = "V1.0"
            table.cell(1, 1).text = "March 10, 2026"
            table.cell(1, 2).text = "First release"
            doc.add_paragraph("Tips: Please download the latest version of the Manual.")
            doc.save(path)
            markdown = _docx_to_markdown(path)

        self.assertIn("Version History", markdown)
        self.assertIn("Automated Version", markdown)
        self.assertLess(markdown.index("Version History"), markdown.index("Automated Version"))
        self.assertNotIn("# Cover", markdown)
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        version_history = next(
            section for section in sections
            if "version history" in (section.get("title") or "").lower()
        )
        self.assertIn("Automated Version", version_history["content"])
        self.assertIn("First release", version_history["content"])

    def test_table_intro_sentence_stays_body_not_heading(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "table_intro.docx")
            doc = Document()
            doc.add_heading("准备建库试剂", level=4)
            intro = doc.add_paragraph("将Box1&Box2中的试剂按照如下表格加入到对应标记管中：")
            intro.style = doc.styles["Normal"]
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "试剂名称"
            table.cell(0, 1).text = "加样体积"
            table.cell(1, 0).text = "A57-WGS-BE"
            table.cell(1, 1).text = "68 μL"
            doc.add_heading("准备测序试剂", level=4)
            doc.save(path)
            markdown = _docx_to_markdown(path)

        self.assertNotIn("## 将Box1&Box2中的试剂按照如下表格加入到对应标记管中", markdown)
        self.assertIn("将Box1&Box2中的试剂按照如下表格加入到对应标记管中：", markdown)
        self.assertLess(
            markdown.index("将Box1&Box2中的试剂按照如下表格加入到对应标记管中："),
            markdown.index("A57-WGS-BE"),
        )

    def test_real_docx_markdown_contains_expected_split_headings(self):
        markdown = _docx_to_markdown('/workspace/.monkeycode-tmp-files/8a916735-H-940-001530-00 MGIEasy 全基因组甲基化建库试剂盒使用说明书 3.0 -250317-1.docx')
        self.assertIn('## Barcode 引物使⽤注意', markdown)

    def test_real_docx_markdown_merges_wrapped_sentence_fragments(self):
        markdown = _docx_to_markdown('/workspace/.monkeycode-tmp-files/8a916735-H-940-001530-00 MGIEasy 全基因组甲基化建库试剂盒使用说明书 3.0 -250317-1.docx')
        self.assertIn('1. 将样本管瞬时离心，再置于磁力架上静置 2~5 min 至液体澄清，小心吸取上清并丢弃。', markdown)
        self.assertNotIn('将样本管瞬时离心，再置于磁力架上静置 2~5 min 至液体澄清，\n\n小心吸取上清并丢弃。', markdown)
        self.assertNotIn('将样本管瞬时离心，再置于磁力架上静置 2~5 min 至液体澄清，\n小心吸取上清并丢弃。', markdown)

    def test_real_docx_markdown_preserves_superscript_placeholders(self):
        markdown = _docx_to_markdown('/workspace/H-940-001530-00-01 MGIEasy Whole Genome Methylation Sequencing Library Prep Kit User Manual 3.0-2503.docx')
        self.assertIn('Agilent[[SUP]]®[[/SUP]]', markdown)

    def test_real_docx_markdown_preserves_bold_placeholders(self):
        markdown = _docx_to_markdown('/workspace/H-940-001530-00-01 MGIEasy Whole Genome Methylation Sequencing Library Prep Kit User Manual 3.0-2503.docx')
        self.assertIn('[[B]]Revision[[/B]][[B]] [[/B]][[B]]history[[/B]]', markdown)

    def test_topic_title_attribute_strips_inline_bold_placeholders(self):
        xml = _content_to_dita_xml(
            '[[B]]Table[[/B]][[B]] [[/B]][[B]]10[[/B]][[B]] [[/B]][[B]]Workflow[[/B]]',
            '',
            'concept',
            'DTC999999',
            'en-US',
            topic_kind='concept',
        )
        self.assertIn('cms:title="Table 10 Workflow"', xml)
        self.assertIn('<title id="title_DTC999999">Table 10 Workflow</title>', xml)

    def test_wrapped_sentence_keeps_independent_explanation_line(self):
        from app.api.convert import _merge_docx_wrapped_paragraphs

        lines = [
            '1. 将样本管从磁力架上取下，加入 32 μL TE Buffer 进行 DNA 洗脱',
            '',
            '也可根据实际需求，适当减少洗脱体积。',
        ]
        self.assertEqual(_merge_docx_wrapped_paragraphs(lines), lines)

    def test_layout_breaks_merge_across_comma_and_split_words(self):
        from app.api.convert import _merge_docx_wrapped_paragraphs

        lines = [
            '本说明书及其包含的信息为公司专有保密信息，',
            '',
            '未经书面许可，任何个人或组织不得复制或传播。',
            '',
            '公司对遗漏不承担责任，并保留任何对',
            '',
            '本说明书和产品进行改进的权利。',
            '',
            '公司已采取措施确保准确性，包括商业性和合理性的隐含保',
            '',
            '证。公司保留对产品进行改进的权利。',
        ]
        merged = _merge_docx_wrapped_paragraphs(lines)
        paragraphs = [line for line in merged if line.strip()]

        self.assertEqual(len(paragraphs), 3)
        self.assertIn('专有保密信息，未经书面许可', paragraphs[0])
        self.assertIn('任何对本说明书和产品进行改进的权利。', paragraphs[1])
        self.assertIn('隐含保证。公司保留对产品进行改进的权利。', paragraphs[2])

    def test_layout_break_merge_is_idempotent_for_complete_paragraphs(self):
        from app.api.convert import _merge_docx_wrapped_paragraphs

        lines = [
            '第一段已经完整。',
            '',
            '第二段也已经完整。',
        ]
        self.assertEqual(_merge_docx_wrapped_paragraphs(lines), lines)


class SectionPostprocessTest(unittest.TestCase):
    def test_same_named_bold_table_section_copies_content_to_parent(self):
        sections = _postprocess_section_tree([
            {
                "title": "Workflow",
                "content": "",
                "sections": [
                    {
                        "title": "[[B]]Table[[/B]][[B]] [[/B]][[B]]10[[/B]][[B]] [[/B]][[B]]Workflow[[/B]]",
                        "content": "| Section | Workflow |",
                        "sections": [],
                    }
                ],
            }
        ])
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["title"], "Workflow")
        self.assertIn('| Section | Workflow |', sections[0]["content"])
        self.assertEqual(len(sections[0]["sections"]), 1)
        self.assertEqual(sections[0]["sections"][0]["title"], '[[B]]Table[[/B]][[B]] [[/B]][[B]]10[[/B]][[B]] [[/B]][[B]]Workflow[[/B]]')

    def test_empty_appendix_wrapper_promotes_children(self):
        sections = _postprocess_section_tree([
            {
                "title": "Appendix",
                "content": "",
                "sections": [
                    {
                        "title": "Precautions Before Using DNA Clean Beads",
                        "content": "Equilibrate beads to room temperature.",
                        "sections": [],
                    },
                    {
                        "title": "Rules for the Use of Barcode Primer",
                        "content": "",
                        "sections": [
                            {
                                "title": "Barcode Primer Use Rules",
                                "content": "Use unique barcodes.",
                                "sections": [],
                            }
                        ],
                    },
                ],
            }
        ])
        self.assertEqual(
            [sec["title"] for sec in sections],
            [
                "Precautions Before Using DNA Clean Beads",
                "Rules for the Use of Barcode Primer",
            ],
        )
        self.assertTrue(all(sec.get("is_appendix") for sec in sections))
        self.assertEqual(
            [child["title"] for child in sections[1]["sections"]],
            ["Barcode Primer Use Rules"],
        )

    def test_empty_chinese_appendix_wrapper_promotes_children(self):
        sections = _postprocess_section_tree([
            {
                "title": "附录",
                "content": "",
                "sections": [
                    {
                        "title": "DNA Clean Beads使用前注意事项",
                        "content": "磁珠需平衡至室温。",
                        "sections": [],
                    }
                ],
            }
        ])
        self.assertEqual([sec["title"] for sec in sections], ["DNA Clean Beads使用前注意事项"])
        self.assertTrue(sections[0].get("is_appendix"))

    def test_appendix_with_body_stays_as_parent(self):
        sections = _postprocess_section_tree([
            {
                "title": "Appendix",
                "content": "See the following items.",
                "sections": [
                    {"title": "Notes", "content": "Keep dry.", "sections": []},
                ],
            }
        ])
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["title"], "Appendix")
        self.assertFalse(sections[0].get("is_appendix"))
        self.assertEqual([child["title"] for child in sections[0]["sections"]], ["Notes"])

    def test_operation_stays_sibling_of_product_overview(self):
        markdown = (
            "# Product Overview\n\n"
            "Overview body.\n\n"
            "### Product Functions\n\n"
            "Functions.\n\n"
            "# Operation\n\n"
            "### Powering On\n\n"
            "Turn on.\n\n"
            "## Technical Specifications\n\n"
            "Specs.\n\n"
            "## Manufacturer Information\n\n"
            "MGI.\n\n"
            "## Hazardous Substances Table\n\n"
            "Pb.\n\n"
            "## Index\n\n"
            "### E\n\n"
            "Ethernet 12\n"
        )
        sections = _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(markdown)))
        titles = [sec["title"] for sec in sections]
        self.assertEqual(
            titles,
            [
                "Product Overview",
                "Operation",
                "Technical Specifications",
                "Manufacturer Information",
                "Index",
            ],
        )
        self.assertEqual(
            [child["title"] for child in sections[0]["sections"]],
            ["Product Functions"],
        )
        self.assertEqual(
            [child["title"] for child in sections[1]["sections"]],
            ["Powering On"],
        )
        self.assertTrue(sections[2].get("is_appendix"))
        self.assertTrue(sections[3].get("is_appendix"))
        self.assertEqual(sections[4].get("sections") or [], [])

    def test_english_sentence_style_title_keeps_product_names(self):
        self.assertEqual(
            _english_sentence_style_title("Product Overview", "en-US"),
            "Product overview",
        )
        self.assertEqual(
            _english_sentence_style_title("Technical Specifications", "en-US"),
            "Technical specifications",
        )
        self.assertEqual(
            _english_sentence_style_title("Scenario 1: BioXpert Standalone", "en-US"),
            "Scenario 1: BioXpert standalone",
        )
        self.assertEqual(
            _english_sentence_style_title("Model/Agent Overview", "en-US"),
            "Model/agent overview",
        )
        self.assertEqual(
            _english_sentence_style_title("(Optional) Powering Off", "en-US"),
            "(Optional) powering off",
        )
        self.assertEqual(_english_sentence_style_title("产品概述", "zh-CN"), "产品概述")

    def test_manufacturer_is_appendix_not_frontmatter(self):
        self.assertTrue(_is_appendix_section_title("Manufacturer Information"))
        self.assertTrue(_is_appendix_section_title("Technical Specifications"))
        self.assertFalse(_is_frontmatter_title("Manufacturer Information"))


class BookmapTreeTest(unittest.TestCase):
    def test_nested_topics_keep_filenames_and_templates(self):
        lines = []
        node = {
            "topic": {
                "title": "产品信息",
                "filename": "CTO041001.dita",
                "id": "CTO041001",
                "topic_kind": "chapter",
            },
            "children": [
                {
                    "topic": {
                        "title": "实验前准备",
                        "filename": "DTC041002.dita",
                        "id": "DTC041002",
                        "topic_kind": "concept",
                    },
                    "children": [
                        {
                            "topic": {
                                "title": "准备试剂",
                                "filename": "DTO041003.dita",
                                "id": "DTO041003",
                                "topic_kind": "task",
                            },
                            "children": [],
                        }
                    ],
                }
            ],
        }

        _append_root_container_xml(
            lines,
            node,
            iter(range(1, 2)),
            iter(range(1, 10)),
            "  ",
            1,
            "20260811_090000",
            "zh-CN",
        )

        output = "\n".join(lines)
        self.assertIn('href="CTO041001.dita"', output)
        self.assertIn('cms:template="chapterTopic"', output)
        self.assertIn('href="DTC041002.dita"', output)
        self.assertNotIn('sDitaConcept', output)
        self.assertIn('href="DTO041003.dita"', output)
        self.assertEqual(output.count('cms:template="sDitaTopic"'), 2)

    def test_topic_hierarchy_uses_levels_for_nesting(self):
        topics = [
            {"title": "Cover", "filename": "CTT041001.dita", "id": "CTT041001", "topic_kind": "cover", "level": 1},
            {"title": "About the user manual", "filename": "CTO041002.dita", "id": "CTO041002", "topic_kind": "chapter", "level": 2},
            {"title": "Manufacturer information", "filename": "DTC041003.dita", "id": "DTC041003", "topic_kind": "concept", "level": 2},
            {"title": "Contact information", "filename": "DTC041004.dita", "id": "DTC041004", "topic_kind": "concept", "level": 3},
        ]

        roots = _build_topic_hierarchy(topics, set())
        self.assertEqual([node["topic"]["title"] for node in roots], ["Cover"])
        self.assertEqual([node["topic"]["title"] for node in roots[0]["children"]], ["About the user manual", "Manufacturer information"])
        self.assertEqual([node["topic"]["title"] for node in roots[0]["children"][1]["children"]], ["Contact information"])

    def test_frontmatter_topics_after_cover_attach_under_cover(self):
        import re

        lines = []
        topic_roots = [
            {"topic": {"title": "Cover", "filename": "CTT041001.dita", "id": "CTT041001", "topic_kind": "cover"}, "children": []},
            {"topic": {"title": "About the user manual", "filename": "DTC041002.dita", "id": "DTC041002", "topic_kind": "concept"}, "children": []},
            {"topic": {"title": "Manufacturer information", "filename": "DTC041003.dita", "id": "DTC041003", "topic_kind": "concept"}, "children": []},
            {"topic": {"title": "Revision history", "filename": "DTC041004.dita", "id": "DTC041004", "topic_kind": "concept"}, "children": []},
            {"topic": {"title": "Product overview", "filename": "CTO041005.dita", "id": "CTO041005", "topic_kind": "chapter"}, "children": []},
        ]

        _append_bookmap_topics(lines, topic_roots, "20260813_120000", "en-US")
        output = "\n".join(lines)

        self.assertEqual(output.count('navtitle="About the user manual"'), 1)
        self.assertEqual(output.count('navtitle="Revision history"'), 1)
        cover_block = re.search(r'<frontmatter[\s\S]*?</frontmatter>', output)
        self.assertIsNotNone(cover_block)
        frontmatter_xml = cover_block.group(0)
        self.assertIn('navtitle="About the user manual"', frontmatter_xml)
        self.assertIn('navtitle="Revision history"', frontmatter_xml)
        self.assertNotIn('navtitle="Manufacturer information"', frontmatter_xml)
        self.assertIn('<appendix navtitle="Manufacturer information"', output)
        self.assertIn('<chapter navtitle="Product overview"', output)

    def test_each_appendix_emits_independent_container_and_chapter_topic(self):
        processed = _postprocess_section_tree([
            {
                "title": "Appendix",
                "content": "",
                "sections": [
                    {
                        "title": "Precautions Before Using DNA Clean Beads",
                        "content": "Equilibrate beads.",
                        "sections": [],
                    },
                    {
                        "title": "Rules for the Use of Barcode Primer",
                        "content": "",
                        "sections": [
                            {
                                "title": "Barcode Primer Use Rules",
                                "content": "Use unique barcodes.",
                                "sections": [],
                            }
                        ],
                    },
                ],
            }
        ])
        flat = _flatten_sections(processed)
        topics = []
        for index, section in enumerate(flat, start=1):
            kind = "chapter" if int(section.get("level", 1) or 1) <= 1 else "concept"
            topics.append({
                "title": section["title"],
                "filename": f"T{index:03d}.dita",
                "id": f"T{index:03d}",
                "topic_kind": kind,
                "level": section["level"],
                "is_appendix": section.get("is_appendix", False),
            })
        roots = _build_topic_hierarchy(topics, set())
        lines = []
        _append_bookmap_topics(lines, roots, "20261020_120000", "en-US")
        output = "\n".join(lines)

        self.assertEqual(output.count("<appendix "), 2)
        self.assertNotIn('navtitle="Appendix"', output)
        self.assertIn('<appendix navtitle="Precautions Before Using DNA Clean Beads"', output)
        self.assertIn('<appendix navtitle="Rules for the Use of Barcode Primer"', output)
        self.assertIn('cms:template="chapterTopic"', output)
        self.assertIn('navtitle="Barcode Primer Use Rules"', output)
        self.assertLess(
            output.index('<appendix navtitle="Rules for the Use of Barcode Primer"'),
            output.index('navtitle="Barcode Primer Use Rules"'),
        )


class TemplateSubsetTest(unittest.TestCase):
    def test_frontmatter_subset_keeps_cover_and_about_but_drops_version_history(self):
        xml = '''<frontmatter navtitle="Preface">
  <topicref navtitle="封面CN" href="cover.dita"/>
  <topicref navtitle="关于说明书" href="about.dita"/>
  <topicref navtitle="版本记录" href="revision.dita"/>
  <booklists><toc/></booklists>
</frontmatter>'''
        subset = _extract_template_frontmatter_subset(xml)
        self.assertIn('href="cover.dita"', subset)
        self.assertIn('href="about.dita"', subset)
        self.assertIn('<booklists><toc/></booklists>', subset)
        # The source document supplies its own version history.
        self.assertNotIn('href="revision.dita"', subset)

    def test_rewrite_frontmatter_injects_version_history_before_booklists(self):
        xml = '<frontmatter><topicref navtitle="封面CN" href="cover.dita" keys="OLD" cms:title="封面CN" cms:placeHolder="cover"/><booklists><toc/></booklists></frontmatter>'
        topics = [
            {"title": "版本历史", "filename": "DTC041004.dita", "id": "DTC041004", "topic_kind": "concept", "level": 2},
        ]
        rewritten, used_files = _rewrite_template_frontmatter(xml, topics)
        self.assertIn('href="cover.dita"', rewritten)
        self.assertIn('href="DTC041004.dita"', rewritten)
        self.assertIn('navtitle="版本历史"', rewritten)
        self.assertLess(rewritten.index('href="DTC041004.dita"'), rewritten.index("<booklists"))
        self.assertEqual(used_files, {"cover.dita", "DTC041004.dita"})

    def test_rewrite_frontmatter_injects_english_version_history(self):
        xml = (
            '<frontmatter>'
            '<topicref navtitle="Cover" href="cover.dita"/>'
            '<topicref navtitle="About the instructions for use" href="about.dita"/>'
            '<booklists><toc/></booklists>'
            '</frontmatter>'
        )
        topics = [
            {"title": "Version History", "filename": "DTC041004.dita", "id": "DTC041004", "topic_kind": "concept", "level": 2},
        ]
        rewritten, used_files = _rewrite_template_frontmatter(xml, topics)
        self.assertIn('navtitle="Version History"', rewritten)
        self.assertLess(rewritten.index('href="DTC041004.dita"'), rewritten.index("<booklists"))
        self.assertIn("cover.dita", used_files)
        self.assertIn("DTC041004.dita", used_files)

    def test_rewrite_frontmatter_retargets_about_manual_to_source_guide(self):
        xml = (
            '<frontmatter>'
            '<topicref navtitle="封面CN" href="cover.dita" keys="OLDCOVER"/>'
            '<topicref navtitle="关于说明书" href="about.dita" keys="OLDABOUT" cms:title="关于说明书" cms:placeHolder="DTC041001"/>'
            '<booklists><toc/></booklists>'
            '</frontmatter>'
        )
        topics = [
            {"title": "关于指南", "filename": "CTO041001.dita", "id": "CTO041001", "topic_kind": "chapter", "level": 1},
            {"title": "版本记录", "filename": "DTO041002.dita", "id": "DTO041002", "topic_kind": "concept", "level": 2},
        ]
        rewritten, used_files = _rewrite_template_frontmatter(xml, topics)
        self.assertIn('navtitle="关于指南"', rewritten)
        self.assertIn('href="CTO041001.dita"', rewritten)
        self.assertNotIn('navtitle="关于说明书"', rewritten)
        self.assertNotIn("about.dita", rewritten)
        self.assertIn("CTO041001.dita", used_files)
        self.assertTrue(_is_frontmatter_title("关于指南"))

    def test_frontmatter_subset_keeps_version_history_when_requested(self):
        xml = '''<frontmatter navtitle="Preface">
  <topicref navtitle="Cover" href="cover.dita"/>
  <topicref navtitle="About the guide" href="about.dita"/>
  <topicref navtitle="Revision history" href="revision.dita"/>
  <booklists><toc/></booklists>
</frontmatter>'''
        subset = _extract_template_frontmatter_subset(xml, keep_version_history=True)
        self.assertIn('href="cover.dita"', subset)
        self.assertIn('href="about.dita"', subset)
        self.assertIn('href="revision.dita"', subset)
        self.assertIn("<booklists><toc/></booklists>", subset)

    def test_parse_special_requirements_reuses_template_frontmatter(self):
        parsed = _parse_special_requirements("直接复用参考包的扉页")
        self.assertTrue(parsed["reuse_about"])
        self.assertTrue(parsed["reuse_revision_history"])
        self.assertTrue(parsed["reuse_safety"])
        self.assertEqual(_template_reuse_options(parsed), {"about", "revision", "safety"})

    def test_rewrite_frontmatter_keeps_template_about_when_reused(self):
        xml = (
            '<frontmatter>'
            '<topicref navtitle="Cover" href="cover.dita" keys="OLDCOVER"/>'
            '<topicref navtitle="About the guide" href="about.dita" keys="OLDABOUT" cms:title="About the guide"/>'
            '<booklists><toc/></booklists>'
            '</frontmatter>'
        )
        topics = [
            {"title": "About This Manual", "filename": "CTO041001.dita", "id": "CTO041001", "topic_kind": "chapter", "level": 1},
            {"title": "Revision History", "filename": "DTO041002.dita", "id": "DTO041002", "topic_kind": "concept", "level": 2},
        ]
        rewritten, used_files = _rewrite_template_frontmatter(xml, topics, {"about", "revision"})
        self.assertIn('href="about.dita"', rewritten)
        self.assertIn('navtitle="About the instructions for use"', rewritten)
        self.assertIn('cms:title="About the instructions for use"', rewritten)
        self.assertNotIn("CTO041001.dita", rewritten)
        self.assertNotIn("DTO041002.dita", rewritten)
        self.assertEqual("About the guide", _template_topic_title('<concept cms:title="About the guide"><title>About the guide</title></concept>'))

    def test_drop_reused_source_sections_skips_about_revision_and_safety_tree(self):
        sections = [
            {"title": "About This Manual", "level": 2, "content": "source about"},
            {"title": "Revision History", "level": 2, "content": "source revision"},
            {"title": "Safety", "level": 1, "content": "source safety"},
            {"title": "General safety", "level": 2, "content": "child"},
            {"title": "Introduction", "level": 1, "content": "keep"},
        ]
        kept = _drop_reused_source_sections(sections, {"about", "revision", "safety"})
        self.assertEqual([section["title"] for section in kept], ["Introduction"])

    def test_keep_reused_template_file_skips_cover_and_keeps_about(self):
        about = '<topic cms:title="About the guide"><title>About the guide</title></topic>'
        cover = '<concept outputclass="cover" cms:imesofttype="sCoverTopic"><title>Cover</title></concept>'
        self.assertTrue(_keep_reused_template_file("DTO020647.dita", about, {"about"}))
        self.assertFalse(_keep_reused_template_file("CTT020646.dita", cover, {"about"}))
        self.assertTrue(_keep_reused_template_file("DTO020650.dita", "<topic/>", {"safety"}, {"DTO020650.dita"}))


class CoverFieldPatchTest(unittest.TestCase):
    COVER_XML = '''<concept outputclass="cover" cms:imesofttype="sCoverTopic">
  <title>Cover</title>
  <conbody>
    <table>
      <tgroup cols="2">
        <tbody>
          <row>
            <entry><p>Part No.</p></entry>
            <entry><p id="p4c1ad437">H-020-000897-00</p></entry>
          </row>
          <row>
            <entry><p>手册名称</p></entry>
            <entry><p id="p82765932"> Instructions for Use</p></entry>
          </row>
          <row>
            <entry><p>产品名称 可以为空，默认为 PLM 项目名称</p></entry>
            <entry><p id="p0538a1a2">DNBelab C Series High-throughput Single-cell RNA Library Preparation Set V3.0</p></entry>
          </row>
        </tbody>
      </tgroup>
    </table>
  </conbody>
</concept>'''

    def test_extracts_e25_fields_from_about_text(self):
        fields = _extract_cover_fields(
            "H-020-000618-00 DNBSEQ-E25RS CE RUO kit IFU.idml",
            "This instructions for use is applicable to DNBSEQ-E25RS High-throughput Sequencing set. The version of the instructions for use is 8.0.",
            "en-US",
        )
        self.assertEqual(fields["part_no"], "H-020-000618-00")
        self.assertEqual(fields["manual_name"], "Instructions for Use")
        self.assertEqual(fields["product_name"], "DNBSEQ-E25RS High-throughput Sequencing Set")
        self.assertEqual(fields["version"], "8.0")
        self.assertEqual(fields["product_model"], "E25RS")

    def test_extracts_part_no_from_resolved_idml_filename(self):
        fields = _extract_cover_fields(
            "static/uploads/idml_123_H-020-000618-00 DNBSEQ-E25RS CE RUO kit IFU.idml",
            "This instructions for use is applicable to DNBSEQ-E25RS High-throughput Sequencing set.",
            "en-US",
        )
        self.assertEqual(fields["part_no"], "H-020-000618-00")

    def test_extracts_chinese_guide_product_name(self):
        fields = _extract_cover_fields(
            "H-020-000876-00 G99RS.idml",
            "本指南适用于基因测序仪（DNBSEQ-G99RS与DNBSEQ-G99ARS）和DNBSEQ-G99RS高通量测序试剂套装。",
            "zh-CN",
        )
        self.assertEqual(fields["part_no"], "H-020-000876-00")
        self.assertEqual(fields["manual_name"], "使用说明书")
        self.assertEqual(
            fields["product_name"],
            "基因测序仪（DNBSEQ-G99RS与DNBSEQ-G99ARS）和DNBSEQ-G99RS高通量测序试剂套装",
        )

    def test_patches_template_cover_values_and_keeps_ids(self):
        self.assertTrue(_is_cover_topic_xml(self.COVER_XML))
        patched = _patch_template_cover_fields(self.COVER_XML, {
            "part_no": "H-020-000618-00",
            "manual_name": "Instructions for Use",
            "product_name": "DNBSEQ-E25RS High-throughput Sequencing Set",
        })
        self.assertIn(">H-020-000618-00</p>", patched)
        self.assertIn('id="p4c1ad437"', patched)
        self.assertIn(">Instructions for Use</p>", patched)
        self.assertIn(">DNBSEQ-E25RS High-throughput Sequencing Set</p>", patched)
        self.assertNotIn("H-020-000897-00", patched)
        self.assertNotIn("DNBelab C Series", patched)

    def test_patches_all_chinese_company_names(self):
        fields = _extract_cover_fields(
            "H-940-001530-00 说明书.docx",
            "本说明书及其包含的信息为深圳华大智造科技股份有限公司"
            "（以下简称华大智造）的专有保密信息。",
            "zh-CN",
        )
        self.assertEqual(fields["company"], "深圳华大智造科技股份有限公司")
        xml = (
            '<concept cms:imesofttype="sCoverTopic"><body>'
            '<p outputclass="company">青岛华大智造科技有限责任公司</p>'
            '<p>武汉华大智造科技有限公司</p>'
            '</body></concept>'
        )
        patched = _patch_template_cover_fields(xml, {"company": fields["company"]})
        self.assertNotIn("青岛华大智造", patched)
        self.assertNotIn("武汉华大智造", patched)
        self.assertEqual(patched.count("深圳华大智造科技股份有限公司"), 2)

    def test_fills_empty_self_closing_cover_value(self):
        xml = (
            '<concept cms:imesofttype="sCoverTopic">'
            "<row><entry><p>Part No.</p></entry><entry><p id=\"pempty\"/></entry></row>"
            "</concept>"
        )
        patched = _patch_template_cover_fields(xml, {"part_no": "H-020-000618-00"})
        self.assertIn('<p id="pempty">H-020-000618-00</p>', patched)

    def test_patches_chinese_cover_number_label(self):
        xml = (
            '<concept cms:imesofttype="sCoverTopic">'
            "<row><entry><p>编号</p></entry><entry><p id=\"pnum\">H-020-000898-00</p></entry></row>"
            "</concept>"
        )
        patched = _patch_template_cover_fields(xml, {"part_no": "H-020-000876-00"})
        self.assertIn('<p id="pnum">H-020-000876-00</p>', patched)
        self.assertNotIn("H-020-000898-00", patched)

    def test_extracts_user_manual_version_and_model(self):
        fields = _extract_cover_fields(
            "H-020-000094-00 DNBSEQ-G400RS Genetic Sequencer User Manual_English_RUO_WH.idml",
            "This user manual is applicable to DNBSEQ-G400RS Genetic Sequencer. The manual version is 9.0 and the software version is V1 and above.",
            "en-US",
        )
        self.assertEqual(fields["part_no"], "H-020-000094-00")
        self.assertEqual(fields["manual_name"], "User Manual")
        self.assertEqual(fields["product_name"], "DNBSEQ-G400RS Genetic Sequencer")
        self.assertEqual(fields["version"], "9.0")
        self.assertEqual(fields["product_model"], "G400RS")

    def test_patches_serial_item_version_and_model(self):
        xml = (
            '<concept cms:imesofttype="sCoverTopic">'
            '<row><entry><p>Serial number</p></entry><entry><p id="psn">H-020-001143-00</p></entry></row>'
            '<row><entry><p>Item</p></entry><entry><p id="pitem">System Guide</p></entry></row>'
            '<row><entry><p>Version</p></entry><entry><p id="pver">1.0</p></entry></row>'
            '<row><entry><p>Product model</p></entry><entry><p id="pmodel">DNBSEQ-T7+RS</p></entry></row>'
            "</concept>"
        )
        patched = _patch_template_cover_fields(xml, {
            "part_no": "H-020-000094-00",
            "manual_name": "User Manual",
            "version": "9.0",
            "product_model": "G400RS",
        })
        self.assertIn('<p id="psn">H-020-000094-00</p>', patched)
        self.assertIn('<p id="pitem">User Manual</p>', patched)
        self.assertIn('<p id="pver">9.0</p>', patched)
        self.assertIn('<p id="pmodel">G400RS</p>', patched)
        self.assertNotIn("H-020-001143-00", patched)
        self.assertNotIn("System Guide", patched)
        self.assertNotIn("DNBSEQ-T7+RS", patched)

    def test_c6_filename_strips_upload_noise_and_reads_version(self):
        fields = _extract_cover_fields(
            "src_1794300896542_e8e9d70a-DNBelab C系列单细胞C6 RNA文库制备试剂盒套装 V1使用说明书-20261030-1.docx",
            "## 版本历史\n\n"
            "| 说明书 版本 | 试剂盒 版本 | 修订 日期 | 修订内容摘要 |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| 1.0 | V1.0 | 2026年9月 | 初版发布 |\n\n"
            "表1-1 DNBelab C系列单细胞C6 RNA文库制备试剂盒套装 （货号： ）\n",
            "zh-CN",
        )
        self.assertEqual(fields["part_no"], "")
        self.assertEqual(fields["manual_name"], "使用说明书")
        self.assertEqual(fields["product_name"], "DNBelab C系列单细胞C6 RNA文库制备试剂盒套装")
        self.assertEqual(fields["version"], "1.0")

    def test_clears_template_part_no_and_rewrites_version(self):
        xml = (
            '<concept cms:imesofttype="sCoverTopic">'
            '<row><entry><p>编号</p></entry><entry><p id="pnum">H-020-000898-00</p></entry></row>'
            '<row><entry><p>版本</p></entry>'
            '<entry><p><cms:rev type="1" id="rev1">3.0</cms:rev></p></entry></row>'
            '</concept>'
        )
        patched = _patch_template_cover_fields(xml, {
            "part_no": "",
            "version": "1.0",
            "product_name": "DNBelab C系列单细胞C6 RNA文库制备试剂盒套装",
        })
        self.assertNotIn("H-020-000898-00", patched)
        self.assertIn(">1.0</cms:rev>", patched)
        self.assertNotIn(">3.0</cms:rev>", patched)

    def test_patches_about_manual_product_sentence(self):
        xml = (
            '<concept><title>关于说明书</title>'
            '<p>本说明书适用于DNBelab C系列高通量单细胞RNA文库制备试剂盒套装V3.0。说明书版本3.0。</p>'
            '</concept>'
        )
        patched = _patch_template_about_product(xml, {
            "product_name": "DNBelab C系列单细胞C6 RNA文库制备试剂盒套装 V1.0",
            "version": "1.0",
        })
        self.assertIn(
            "本说明书适用于DNBelab C系列单细胞C6 RNA文库制备试剂盒套装 V1.0。说明书版本1.0。",
            patched,
        )
        self.assertNotIn("V3.0", patched)

    def test_patches_about_manual_cms_title_from_visible_title(self):
        xml = (
            '<concept cms:title="新的sDitaConcept">'
            '<title>关于说明书</title>'
            '<p>本说明书适用于DNBelab C系列高通量单细胞RNA文库制备试剂盒套装V3.0。说明书版本3.0。</p>'
            '</concept>'
        )
        patched = _patch_template_about_product(xml, {
            "product_name": "DNBelab C系列单细胞C6 RNA文库制备试剂盒套装",
            "version": "1.0",
        })
        self.assertIn('cms:title="关于说明书"', patched)
        self.assertNotIn("新的sDitaConcept", patched)

    def test_patches_about_manual_copyright_year(self):
        xml = (
            '<concept cms:title="关于说明书">'
            '<title>关于说明书</title>'
            "<p>©2024-2026青岛华大智造科技有限责任公司 版权所有。</p>"
            "</concept>"
        )
        patched = _patch_template_about_product(xml, {
            "product_name": "DNBelab C系列单细胞C6 RNA文库制备试剂盒套装",
        })
        self.assertIn("©2026青岛华大智造科技有限责任公司 版权所有。", patched)
        self.assertNotIn("©2024-2026", patched)

    def test_extracts_product_manual_cover_fields(self):
        blob = (
            "αCube BioXpert\n"
            "Ver. 1.0\n"
            "This manual applies to the αCube BioXpert Bioinformatics AI Inference Appliance "
            "(hereinafter referred to as the device). Manual version 1.0.\n"
            "No. H-020-001284-00\n"
            "Product Manual\n"
            "Shenzhen MGI Biological Electronic Technology Co., Ltd.\n"
        )
        fields = _extract_cover_fields(
            "alphaCube_BioXpert_Product_Manual_EN.docx",
            blob,
            "en-US",
        )
        self.assertEqual(fields["part_no"], "H-020-001284-00")
        self.assertEqual(fields["manual_name"], "Product Manual")
        self.assertEqual(
            fields["product_name"],
            "αCube BioXpert Bioinformatics AI Inference Appliance",
        )
        self.assertEqual(fields["version"], "1.0")
        self.assertEqual(fields["product_model"], "αCube BioXpert")
        self.assertEqual(
            fields["company"],
            "Shenzhen MGI Biological Electronic Technology Co., Ltd.",
        )

    def test_patches_cover_company_outputclass(self):
        xml = (
            '<concept cms:imesofttype="sCoverTopic">'
            '<p outputclass="company">Wuhan MGI Tech Co., Ltd.</p>'
            "</concept>"
        )
        patched = _patch_template_cover_fields(xml, {
            "company": "Shenzhen MGI Biological Electronic Technology Co., Ltd.",
        })
        self.assertIn(
            '<p outputclass="company">Shenzhen MGI Biological Electronic Technology Co., Ltd.</p>',
            patched,
        )
        self.assertNotIn("Wuhan MGI Tech Co., Ltd.", patched)

    def test_patches_about_guide_title_and_company(self):
        xml = (
            '<concept cms:title="关于说明书">'
            "<title>About the guide</title>"
            "<p>Wuhan MGI Tech Co., Ltd. wrote this guide.</p>"
            "</concept>"
        )
        patched = _patch_template_about_product(xml, {
            "company": "Shenzhen MGI Biological Electronic Technology Co., Ltd.",
        })
        self.assertIn("<title>About the instructions for use</title>", patched)
        self.assertIn('cms:title="About the instructions for use"', patched)
        self.assertIn("Shenzhen MGI Biological Electronic Technology Co., Ltd.", patched)
        self.assertNotIn("Wuhan MGI Tech Co., Ltd.", patched)
        self.assertNotIn("About the guide", patched)

    def test_docx_cover_text_blob_reads_textboxes(self):
        import tempfile
        from docx import Document
        from docx.oxml import OxmlElement

        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "cover.docx")
            doc = Document()
            doc.add_paragraph("Product Manual")
            txbx = OxmlElement("w:txbxContent")
            para = OxmlElement("w:p")
            run = OxmlElement("w:r")
            text = OxmlElement("w:t")
            text.text = "No. H-020-001284-00"
            run.append(text)
            para.append(run)
            txbx.append(para)
            doc.element.body.append(txbx)
            doc.save(path)
            blob = _docx_cover_text_blob(path)
        self.assertIn("Product Manual", blob)
        self.assertIn("No. H-020-001284-00", blob)


class EnglishImeTitleTest(unittest.TestCase):
    def test_maps_chinese_and_template_titles(self):
        self.assertEqual(_english_ime_display_title("通用安全"), "General safety")
        self.assertEqual(_english_ime_display_title("配件安全"), "Components safety")
        self.assertEqual(_english_ime_display_title("Component safety"), "Components safety")
        self.assertEqual(_english_ime_display_title("封面_EN-RUO"), "Cover")
        self.assertEqual(_english_ime_display_title("Cover_EN-RUO"), "Cover")
        self.assertEqual(_english_ime_display_title("Guide"), "System guide")
        self.assertEqual(
            _english_ime_display_title("Conventions used in this manual"),
            "Conventions used in this guide",
        )
        self.assertEqual(
            _english_ime_display_title("General safety", "通用安全"),
            "General safety",
        )

    def test_syncs_topic_cms_title_to_english_visible_title(self):
        xml = (
            '<topic cms:title="通用安全">'
            "<title>General safety</title>"
            "<body><p>Keep the reused safety body.</p></body>"
            "</topic>"
        )
        patched = _patch_english_topic_titles(xml)
        self.assertIn("<title>General safety</title>", patched)
        self.assertIn('cms:title="General safety"', patched)
        self.assertNotIn("通用安全", patched)

    def test_rewrites_component_and_guide_titles(self):
        xml = (
            '<topic cms:title="配件安全">'
            "<title>Component safety</title>"
            "</topic>"
        )
        patched = _patch_english_topic_titles(xml)
        self.assertIn("<title>Components safety</title>", patched)
        self.assertIn('cms:title="Components safety"', patched)

        guide = (
            '<topic cms:title="说明书">'
            "<title>Guide</title>"
            "</topic>"
        )
        patched_guide = _patch_english_topic_titles(guide)
        self.assertIn("<title>System guide</title>", patched_guide)
        self.assertIn('cms:title="System guide"', patched_guide)

    def test_rewrites_ditamap_nav_and_cms_titles(self):
        xml = (
            '<topicref navtitle="Cover_EN-RUO" href="CTT020646.dita" cms:title="封面_EN-RUO"/>'
            '<topicref navtitle="Component safety" href="DTO020653.dita" cms:title="配件安全"/>'
            '<topicref navtitle="Guide" href="DTO020658.dita" cms:title="说明书"/>'
        )
        patched = _patch_english_map_titles(xml)
        self.assertIn('navtitle="Cover"', patched)
        self.assertIn('cms:title="Cover"', patched)
        self.assertIn('navtitle="Components safety"', patched)
        self.assertIn('cms:title="Components safety"', patched)
        self.assertIn('navtitle="System guide"', patched)
        self.assertIn('cms:title="System guide"', patched)
        self.assertNotIn("封面", patched)
        self.assertNotIn("配件安全", patched)

    def test_skips_non_english_language(self):
        xml = '<topic cms:title="通用安全"><title>General safety</title></topic>'
        self.assertEqual(_patch_english_topic_titles(xml, "zh-CN"), xml)

    def test_apply_english_ime_titles_updates_files(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            topic_path = Path(tmpdir) / "DTO020650.dita"
            map_path = Path(tmpdir) / "book.ditamap"
            topic_path.write_text(
                '<topic cms:title="通用安全"><title>General safety</title></topic>',
                encoding="utf-8",
            )
            map_path.write_text(
                '<topicref navtitle="Cover_EN-RUO" cms:title="封面_EN-RUO"/>',
                encoding="utf-8",
            )
            updated = _apply_english_ime_titles(tmpdir, "en-US")
            self.assertEqual(updated, 2)
            self.assertIn('cms:title="General safety"', topic_path.read_text(encoding="utf-8"))
            self.assertIn('navtitle="Cover"', map_path.read_text(encoding="utf-8"))


class DocxTableMarkdownTest(unittest.TestCase):
    def test_repeated_merged_cell_values_are_collapsed(self):
        tc_objects = {}

        class Cell:
            def __init__(self, text, tc_id):
                self.text = text
                self._tc = tc_objects.setdefault(tc_id, object())

        class Row:
            def __init__(self, cells):
                self.cells = [Cell(text, tc_id) for text, tc_id in cells]

        class Table:
            def __init__(self, rows):
                self.rows = [Row(row) for row in rows]

        table = Table([
            [["Component", 1], ["Volume", 2]],
            [["Buffer", 3], ["10 uL", 4]],
            [["Buffer", 3], ["20 uL", 5]],
        ])

        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[2], '| Buffer | 10 uL |')
        self.assertEqual(lines[3], '| Buffer | 20 uL |')

    def test_merged_cell_does_not_clear_nonmerged_neighbor_content(self):
        tc_objects = {}

        class Cell:
            def __init__(self, text, tc_id):
                self.text = text
                self._tc = tc_objects.setdefault(tc_id, object())

        class Row:
            def __init__(self, cells):
                self.cells = [Cell(text, tc_id) for text, tc_id in cells]

        class Table:
            def __init__(self, rows):
                self.rows = [Row(row) for row in rows]

        table = Table([
            [["A", 1], ["B", 2], ["C", 3]],
            [["A", 4], ["Merged", 5], ["Tail 1", 6]],
            [["D", 7], ["Merged", 5], ["Tail 2", 8]],
        ])

        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[2], '| A | Merged | Tail 1 |')
        self.assertEqual(lines[3], '| D | Merged | Tail 2 |')

    def test_identical_text_without_shared_cell_object_is_preserved(self):
        class Cell:
            def __init__(self, text):
                self.text = text
                self._tc = object()

        class Row:
            def __init__(self, cells):
                self.cells = [Cell(text) for text in cells]

        class Table:
            def __init__(self, rows):
                self.rows = [Row(row) for row in rows]

        table = Table([
            ["Component", "Volume"],
            ["Buffer", "10 uL"],
            ["Buffer", "20 uL"],
        ])

        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[2], '| Buffer | 10 uL |')
        self.assertEqual(lines[3], '| Buffer | 20 uL |')

    def _real_table(self, rows, cols, fill, merges=None, header_rows=0, heading=""):
        from docx import Document
        from docx.oxml import OxmlElement

        doc = Document()
        table = doc.add_table(rows=rows, cols=cols)
        for (r, c), text in fill.items():
            table.cell(r, c).text = text
        for (r1, c1), (r2, c2) in merges or []:
            table.cell(r1, c1).merge(table.cell(r2, c2))
        for row_index in range(header_rows):
            tr_pr = table.rows[row_index]._tr.get_or_add_trPr()
            tr_pr.append(OxmlElement("w:tblHeader"))
        table._convert_heading = heading
        return table

    def test_vmerge_without_tblheader_has_no_thead(self):
        table = self._real_table(
            3,
            3,
            {
                (0, 0): "Kit type",
                (0, 1): "Kit A",
                (0, 2): "Cat. 1",
                (1, 1): "Kit B",
                (1, 2): "Cat. 2",
                (2, 1): "Kit C",
                (2, 2): "Cat. 3",
            },
            merges=[((0, 0), (2, 0))],
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:0]]")
        self.assertIn("[[ROWHEADER:firstcol]]", lines)
        self.assertIn("[[SPAN:1,3]]", "\n".join(lines))
        xml = _content_to_dita_xml(
            "Applicable Reagent Kits",
            "\n".join(lines),
            "concept",
            "DTC041006",
            "en-US",
            topic_kind="concept",
        )
        self.assertNotIn("<thead>", xml)
        self.assertIn('morerows="2"', xml)
        self.assertEqual(xml.count("Kit type"), 1)
        self.assertIn('rowheader="firstcol"', xml)

    def test_label_first_row_without_merge_becomes_thead(self):
        table = self._real_table(
            2,
            4,
            {
                (0, 0): "Workbench Position",
                (0, 1): "Plate Position Description",
                (0, 2): "Official Name",
                (0, 3): "Displayed Name",
                (1, 0): "POS11",
                (1, 1): "PCR Instrument Module",
                (1, 2): "/",
                (1, 3): "/",
            },
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:1]]")

    def test_all_rows_marked_header_keeps_two_real_header_rows(self):
        table = self._real_table(
            4,
            5,
            {
                (0, 0): "试剂盒种类",
                (0, 1): "组分信息",
                (0, 2): "管盖颜色",
                (0, 3): "规格及数量",
                (1, 0): "试剂盒种类",
                (1, 1): "组分信息",
                (1, 2): "管盖颜色",
                (1, 3): "16RXN",
                (1, 4): "4RXN",
                (2, 0): "盒1",
                (2, 1): "Breakage Reagent",
                (2, 2): "棕色",
                (2, 3): "800 μL/管*2管",
                (2, 4): "400 μL/管*1管",
                (3, 0): "盒1",
                (3, 1): "DNA Clean Beads",
                (3, 2): "本色",
                (3, 3): "8.352 mL/瓶*2瓶",
                (3, 4): "4.175 mL/瓶*1瓶",
            },
            merges=[((0, 3), (0, 4))],
            header_rows=4,
        )

        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:2]]")
        xml = _content_to_dita_xml(
            "本章需要用到的试剂",
            "\n".join(lines),
            "concept",
            "DTO041029",
            "zh-CN",
            topic_kind="concept",
        )
        thead = xml.split("<thead>", 1)[1].split("</thead>", 1)[0]
        self.assertIn("16RXN", thead)
        self.assertIn("4RXN", thead)
        self.assertNotIn("Breakage Reagent", thead)

    def test_light_header_fill_is_omitted_from_thead(self):
        lines = [
            "[[THEAD:1]]",
            "| [[BG:#F1F1F1]]试剂盒种类 | [[BG:#F2F2F2]]组分信息 |",
            "| :--- | :--- |",
            "| [[BG:#F1F1F1]]盒1 | Cell Beads-FL |",
        ]
        xml = _content_to_dita_xml(
            "试剂盒组分",
            "\n".join(lines),
            "concept",
            "DTO041007",
            "zh-CN",
            topic_kind="concept",
        )
        thead = xml.split("<thead>", 1)[1].split("</thead>", 1)[0]
        self.assertNotIn("vf:bgcolor", thead)
        tbody = xml.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        self.assertIn('vf:bgcolor="#F1F1F1"', tbody)

    def test_light_stub_column_fill_is_omitted(self):
        lines = [
            "[[THEAD:0]]",
            "[[ROWHEADER:firstcol]]",
            "| [[BG:#F1F1F1]]仪器 | 单细胞液滴生成仪 |",
            "| :--- | :--- |",
            "| [[BG:#F1F1F1]]试剂 | DNA-OFF SOLUTION |",
        ]
        xml = _content_to_dita_xml(
            "客户自备物料清单",
            "\n".join(lines),
            "concept",
            "DTO041009",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('rowheader="firstcol"', xml)
        self.assertNotIn("vf:bgcolor", xml)

    def test_two_column_key_value_table_has_no_thead(self):
        table = self._real_table(
            4,
            2,
            {
                (0, 0): "Manufacturer",
                (0, 1): "Wuhan MGI Tech Co., Ltd.",
                (1, 0): "Address",
                (1, 1): "23rd Floor, Intelligent Building",
                (2, 0): "Technical support",
                (2, 1): "Wuhan MGI Tech Co., Ltd.",
                (3, 0): "Technical support E-mail",
                (3, 1): "MGI-service@mgi-tech.com",
            },
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:0]]")
        xml = _content_to_dita_xml(
            "Manufacturer information",
            "\n".join(lines),
            "concept",
            "DTC041015",
            "en-US",
            topic_kind="concept",
        )
        self.assertNotIn("<thead>", xml)
        self.assertIn("Manufacturer", xml)

    def _set_cell_fill(self, cell, fill):
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), fill)
        tc_pr.append(shd)

    def test_header_column_same_fill_as_header_row_emits_rowheader(self):
        table = self._real_table(
            2,
            3,
            {
                (0, 0): "",
                (0, 1): "Atlas 32G Standard",
                (0, 2): "Atlas 64G High-End",
                (1, 0): "Hardware Configuration",
                (1, 1): "CPU x 4",
                (1, 2): "CPU x 4",
            },
        )
        self._set_cell_fill(table.cell(0, 1), "A7A9AC")
        self._set_cell_fill(table.cell(0, 2), "A7A9AC")
        self._set_cell_fill(table.cell(1, 0), "A7A9AC")
        self._set_cell_fill(table.cell(1, 1), "EBEBEC")
        self._set_cell_fill(table.cell(1, 2), "EBEBEC")
        lines = _docx_table_to_markdown(table)
        self.assertIn("[[ROWHEADER:firstcol]]", lines)
        xml = _content_to_dita_xml(
            "Configuration requirements",
            "\n".join(lines),
            "concept",
            "DTO041006",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('rowheader="firstcol"', xml)

    def test_rowheader_first_column_header_cells_stay_unshaded(self):
        table = self._real_table(
            2,
            3,
            {
                (0, 0): "",
                (0, 1): "Atlas 32G Standard",
                (0, 2): "Atlas 64G High-End",
                (1, 0): "Hardware Configuration",
                (1, 1): "CPU x 4",
                (1, 2): "CPU x 4",
            },
        )
        self._set_cell_fill(table.cell(0, 1), "A7A9AC")
        self._set_cell_fill(table.cell(0, 2), "A7A9AC")
        self._set_cell_fill(table.cell(1, 0), "A7A9AC")
        lines = _docx_table_to_markdown(table)
        xml = _content_to_dita_xml(
            "Configuration requirements",
            "\n".join(lines),
            "concept",
            "DTO041006",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('rowheader="firstcol"', xml)
        self.assertNotIn("vf:bgcolor", xml)

    def test_data_colored_first_column_does_not_emit_rowheader(self):
        table = self._real_table(
            2,
            2,
            {
                (0, 0): "Item",
                (0, 1): "Description",
                (1, 0): "Rated Power",
                (1, 1): "5.2 kW",
            },
        )
        self._set_cell_fill(table.cell(0, 0), "A7A9AC")
        self._set_cell_fill(table.cell(0, 1), "A7A9AC")
        self._set_cell_fill(table.cell(1, 0), "EBEBEC")
        self._set_cell_fill(table.cell(1, 1), "EBEBEC")
        lines = _docx_table_to_markdown(table)
        self.assertNotIn("[[ROWHEADER:firstcol]]", lines)

    def test_light_grey_body_fill_is_not_emitted(self):
        table = self._real_table(
            2,
            2,
            {
                (0, 0): "Item",
                (0, 1): "Description",
                (1, 0): "Rated Power",
                (1, 1): "5.2 kW",
            },
        )
        self._set_cell_fill(table.cell(0, 0), "A7A9AC")
        self._set_cell_fill(table.cell(0, 1), "A7A9AC")
        self._set_cell_fill(table.cell(1, 0), "EBEBEC")
        self._set_cell_fill(table.cell(1, 1), "EBEBEC")
        lines = _docx_table_to_markdown(table)
        self.assertNotIn("[[BG:#EBEBEC]]", "\n".join(lines))
        self.assertIn("[[BG:#A7A9AC]]", "\n".join(lines))

    def test_stub_column_with_header_labels_becomes_thead(self):
        table = self._real_table(
            3,
            4,
            {
                (0, 0): "Performance requirement",
                (0, 1): "Experiment",
                (0, 2): "Accuracy rate",
                (0, 3): "Precision rate",
                (1, 1): "Accuracy: Based on the default operation",
                (1, 2): "99.77%",
                (1, 3): "0.06%",
                (2, 1): "Repetition: In at least 3 times experiments",
            },
            merges=[((0, 0), (2, 0))],
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:0]]")
        xml = _content_to_dita_xml(
            "Performance specifications",
            "\n".join(lines),
            "concept",
            "DTC041016",
            "en-US",
            topic_kind="concept",
        )
        self.assertNotIn("<thead>", xml)
        self.assertIn("Experiment", xml)
        self.assertIn("Accuracy rate", xml)
        self.assertIn('morerows="2"', xml)
        self.assertNotIn("vf:bgcolor", xml)

    def test_two_column_label_header_row_becomes_thead(self):
        table = self._real_table(
            2,
            2,
            {
                (0, 0): "试剂名称",
                (0, 1): "加样体积",
                (1, 0): "A57-WGS-BE",
                (1, 1): "68 μL",
            },
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:1]]")

    def test_all_tblheader_rows_keep_single_thead(self):
        table = self._real_table(
            2,
            5,
            {
                (0, 0): "Target Input Cell Count (cells)",
                (0, 1): "5000",
                (0, 2): "10000",
                (0, 3): "20000",
                (0, 4): "30000",
                (1, 0): "Recommended Concentration (cells/μL)",
                (1, 1): "272 <N<1000",
                (1, 2): "544 <N<2000",
                (1, 3): "1087 <N<2000",
                (1, 4): "1631 <N<2000",
            },
            header_rows=2,
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:1]]")
        xml = _content_to_dita_xml(
            "Total Cell Count and Concentration Requirement",
            "Table 2-1 Recommended Cell Input\n" + "\n".join(lines),
            "concept",
            "DTC041014",
            "en-US",
            topic_kind="concept",
        )
        thead = xml.split("<thead>")[1].split("</thead>")[0]
        tbody = xml.split("<tbody>")[1].split("</tbody>")[0]
        self.assertIn("Target Input Cell Count", thead)
        self.assertNotIn("Recommended Concentration", thead)
        self.assertIn("Recommended Concentration", tbody)

    def test_horizontal_merge_last_row_emits_namest(self):
        table = self._real_table(
            2,
            7,
            {
                (0, 0): "Sample size/lane",
                (0, 1): "Method 1",
                (0, 2): "Method 2",
                (0, 3): "Method 3",
                (0, 4): "Method 4",
                (0, 5): "Method 5",
                (0, 6): "Method 6",
                (1, 0): "8",
                (1, 1): "Choose any 2 out of 4 sets of barcode primers.",
                (1, 5): "17~24",
                (1, 6): "25~32",
            },
            merges=[((1, 1), (1, 4))],
        )
        lines = _docx_table_to_markdown(table)
        self.assertIn("[[TWIDE:180mm]]", lines)
        self.assertIn("[[SPAN:4,1]]", "\n".join(lines))
        xml = _content_to_dita_xml(
            "Barcode Primer Use Rules",
            "\n".join(lines),
            "concept",
            "DTC041047",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<table outputclass="180 mm">', xml)
        self.assertIn('namest="COLSPEC1" nameend="COLSPEC4"', xml)

    def test_merged_caption_row_title_drops_span_markers(self):
        table = self._real_table(
            3,
            2,
            {
                (0, 0): "表2-2  10% BSA配制方法",
                (1, 0): "试剂名称",
                (1, 1): "用量",
                (2, 0): "BSA粉末",
                (2, 1): "1 g",
            },
            merges=[((0, 0), (0, 1))],
        )
        xml = _content_to_dita_xml(
            "试剂准备",
            "\n".join(_docx_table_to_markdown(table)),
            "concept",
            "DTO041017",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn("<title>10% BSA配制方法</title>", xml)
        self.assertNotIn("[[SPAN", xml)
        self.assertNotIn("SPANC", xml)
        self.assertIn("BSA粉末", xml)

    def test_horizontal_span_placeholders_do_not_shift_later_columns(self):
        table = self._real_table(
            2,
            9,
            {
                (0, 0): "Consumable Name",
                (0, 1): "1RXN",
                (0, 2): "2RXN",
                (0, 3): "3RXN",
                (0, 4): "4RXN",
                (0, 5): "5RXN",
                (0, 6): "6RXN",
                (0, 7): "7RXN",
                (0, 8): "8RXN",
                (1, 0): "M8 slide (each)",
                (1, 1): "1",
                (1, 3): "2",
                (1, 5): "3",
                (1, 7): "4",
            },
            merges=[
                ((1, 1), (1, 2)),
                ((1, 3), (1, 4)),
                ((1, 5), (1, 6)),
                ((1, 7), (1, 8)),
            ],
        )
        xml = _content_to_dita_xml(
            "Reference Table of Consumable Usage for 1-8 Throughputs in the Entire Workflow",
            "\n".join(_docx_table_to_markdown(table)),
            "concept",
            "CTO041050",
            "en-US",
            topic_kind="chapter",
        )
        self.assertIn('namest="COLSPEC1" nameend="COLSPEC2"', xml)
        self.assertIn('namest="COLSPEC3" nameend="COLSPEC4"', xml)
        self.assertIn('namest="COLSPEC5" nameend="COLSPEC6"', xml)
        self.assertIn('namest="COLSPEC7" nameend="COLSPEC8"', xml)
        self.assertNotIn("COLSPEC10", xml)
        self.assertNotIn("COLSPEC11", xml)
        self.assertIn("<p>1</p>", xml)
        self.assertIn("<p>4</p>", xml)

    def test_sequencing_parameters_table_is_extra_wide(self):
        xml = _content_to_dita_xml(
            "Sequencing Parameters",
            "| Library Type | cDNA | Oligo |\n| :--- | :--- | :--- |\n| Reads 1 | 47 | 32 |",
            "concept",
            "DTC041040",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<table outputclass="180 mm">', xml)

    def test_pcr_module_vmerge_keeps_single_description(self):
        table = self._real_table(
            3,
            4,
            {
                (0, 0): "Workbench Position",
                (0, 1): "Plate Position Description",
                (0, 2): "Official Name",
                (0, 3): "Displayed Name",
                (1, 0): "POS11",
                (1, 1): "PCR Instrument Module",
                (1, 2): "/",
                (1, 3): "/",
                (2, 0): "POS12",
                (2, 2): "0.2 mL PCR plate",
                (2, 3): "PCR Plate",
            },
            merges=[((1, 1), (2, 1))],
        )
        xml = _content_to_dita_xml(
            "Consumables Loading",
            "\n".join(_docx_table_to_markdown(table)),
            "task",
            "DTO041029",
            "en-US",
            topic_kind="task",
        )
        self.assertEqual(xml.count("PCR Instrument Module"), 1)
        self.assertIn('morerows="1"', xml)


class DocxMediaCopyTest(unittest.TestCase):
    def test_docx_media_is_copied_to_output_image_dir(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = Path(tmpdir) / "sample.docx"
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr("word/media/image1.png", b"abc")
                zf.writestr("word/media/image2.jpg", b"def")

            output_base = Path(tmpdir) / "out"
            output_base.mkdir()

            copied = _copy_docx_media_to_output(str(docx_path), str(output_base))

            self.assertEqual(copied, {"image/docx_media_001.png", "image/docx_media_002.jpg"})
            self.assertTrue((output_base / "image" / "docx_media_001.png").exists())
            self.assertTrue((output_base / "image" / "docx_media_002.jpg").exists())


class DocxExternalFigurePackTest(unittest.TestCase):
    def test_figure_number_from_asset_name(self):
        self.assertEqual(_figure_number_from_asset_name("图10  cDNA产物.jpg"), 10)
        self.assertEqual(_figure_number_from_asset_name("pics/图2 液滴生成仪.png"), 2)
        self.assertIsNone(_figure_number_from_asset_name("logo.png"))

    def test_prepare_docx_replaces_figures_and_keeps_source_names(self):
        import io
        import json
        import tempfile
        import zipfile
        from unittest import mock
        from PIL import Image

        def image_bytes(size, color):
            buffer = io.BytesIO()
            Image.new("RGB", size, color).save(buffer, format="PNG")
            return buffer.getvalue()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            docx_path = tmp / "source.docx"
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr("word/media/image1.png", image_bytes((100, 100), "white"))
                zf.writestr("word/media/image2.png", image_bytes((600, 200), "red"))
                zf.writestr("word/media/image3.png", image_bytes((600, 200), "blue"))

            asset_path = tmp / "figures.zip"
            with zipfile.ZipFile(asset_path, "w") as zf:
                zf.writestr("pics/图1 载片.jpg", b"figure-one")
                zf.writestr("pics/图2 液滴.jpg", b"figure-two")

            with mock.patch("app.api.convert.UPLOAD_DIR", str(tmp / "uploads")):
                prepared = _prepare_docx_pipeline_source(str(docx_path), [str(asset_path)])

            self.assertNotEqual(prepared, str(docx_path))
            with zipfile.ZipFile(prepared) as zf:
                self.assertEqual(zf.read("word/media/image2.png"), b"figure-one")
                self.assertEqual(zf.read("word/media/image3.png"), b"figure-two")
                self.assertEqual(
                    zf.read("word/media/image1.png"),
                    image_bytes((100, 100), "white"),
                )

            sidecar = Path(prepared[:-5] + "_image_names.json")
            with open(sidecar, encoding="utf-8") as handle:
                names = json.load(handle)
            self.assertEqual(names["/word/media/image2.png"], "图1 载片.jpg")
            self.assertEqual(names["/word/media/image3.png"], "图2 液滴.jpg")

    def test_docx_markdown_uses_source_image_name_from_sidecar(self):
        import json
        import tempfile
        import zipfile
        from docx import Document
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            figure_path = tmp / "figure.png"
            Image.new("RGB", (600, 200), "green").save(figure_path)

            docx_path = tmp / "sample.docx"
            document = Document()
            document.add_paragraph("正文")
            document.add_picture(str(figure_path))
            document.add_paragraph("图1 测试图")
            document.save(docx_path)

            with zipfile.ZipFile(docx_path) as zf:
                media_name = next(
                    name for name in zf.namelist() if name.startswith("word/media/")
                )
            sidecar = tmp / (docx_path.stem + "_image_names.json")
            sidecar.write_text(
                json.dumps({f"/{media_name}": "图1 原始图.jpg"}, ensure_ascii=False),
                encoding="utf-8",
            )

            markdown = _docx_to_markdown(str(docx_path))

            self.assertIn("图1 原始图.jpg", markdown)
            self.assertTrue(
                (tmp / (docx_path.stem + "_media") / "图1 原始图.jpg").exists()
            )


class DocxFalseHeadingTest(unittest.TestCase):
    def test_lead_in_sentence_stays_in_parent_topic(self):
        sections = _parse_md_sections(
            "## 8.1 文库结构\n\n"
            "cDNA文库结构如下图所示\n\n"
            "![图11](image/figure.jpg)\n\n"
            "## 8.2 下一节\n\n"
            "正文\n"
        )

        reshaped = _reshape_docx_sections(sections)
        titles = [
            section.get("title")
            for section in _flatten_sections(reshaped)
        ]

        self.assertNotIn("cDNA文库结构如下图所示", titles)
        self.assertIn("8.1 文库结构", titles)

    def test_table_caption_label_and_catalog_line_stay_out_of_topics(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = Path(tmpdir) / "captions.docx"
            document = Document()
            document.add_paragraph(
                "1. 单反应取 400 ng 纯化后 cDNA产物进行末端修复。",
                style="List Paragraph",
            )
            document.add_paragraph("表 建库起始量及试剂用量")
            table = document.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "内容"
            document.add_paragraph("表1 测试表")
            document.add_paragraph("（货号：940-005333-00）")
            table = document.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "内容"
            document.save(docx_path)

            markdown = _docx_to_markdown(str(docx_path))

        self.assertNotIn("## 表 建库起始量及试剂用量", markdown)
        self.assertNotIn("## （货号：940-005333-00）", markdown)
        self.assertIn("\n表 建库起始量及试剂用量\n", markdown)
        self.assertNotIn("纯化后 cDNA产物进行末端修复。 表 建库起始量及试剂用量", markdown)

    def test_equipment_bullets_stay_in_list_not_topics(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = Path(tmpdir) / "equipment-list.docx"
            document = Document()
            document.add_paragraph("8.2 G400-ER测序平台实验流程", style="Heading 2")
            document.add_paragraph("8.1.1 仪器、试剂和耗材准备：")
            for item in (
                "测序仪：G400-ER",
                "CycloneSEQ 通用文库试剂制备套装S1（Cat. No.H940-000107）",
                "CycloneSEQ G400-ER测序试剂盒 (Cat. No. H940-000055)",
                "CycloneSEQ G400-ER测序芯片S1 (Cat. No. H930-000025 )",
                "CycloneSEQ G400-ER芯片清洗试剂盒 (Cat. No. H940-000056 )",
            ):
                document.add_paragraph(item, style="List Bullet")
            document.save(docx_path)

            markdown = _docx_to_markdown(str(docx_path))

        self.assertNotIn("#### CycloneSEQ G400-ER测序试剂盒", markdown)
        self.assertNotIn("#### CycloneSEQ G400-ER测序芯片", markdown)
        self.assertIn("- CycloneSEQ G400-ER测序试剂盒 (Cat. No. H940-000055)", markdown)


class DocxWatermarkHighlightTest(unittest.TestCase):
    def test_header_watermark_is_ignored_and_yellow_highlight_is_plain_text(self):
        import tempfile
        from docx import Document
        from docx.enum.text import WD_COLOR_INDEX

        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = Path(tmpdir) / "watermark.docx"
            document = Document()
            document.sections[0].header.paragraphs[0].text = "测试版水印"
            paragraph = document.add_paragraph()
            highlighted = paragraph.add_run("黄色高亮正文")
            highlighted.font.highlight_color = WD_COLOR_INDEX.YELLOW
            document.add_paragraph("普通正文")
            document.save(docx_path)

            markdown = _docx_to_markdown(str(docx_path))

        self.assertNotIn("测试版水印", markdown)
        self.assertIn("黄色高亮正文", markdown)
        self.assertNotIn("<w:highlight", markdown)


class LabelOnlyNoteOrderingTest(unittest.TestCase):
    def test_label_only_tip_owns_following_list_not_preceding_step(self):
        content = (
            "1. 将第二章中准备好的细胞（核）样本用移液器轻轻吹吸混匀。\n\n"
            "表10 样本相悬浮液体系的配制\n\n"
            "[[THEAD:1]]\n"
            "[[COLW:0.5*,0.5*]]\n"
            "| 组分 | 体积 |\n"
            "| :--- | :--- |\n"
            "| Cell Solution-V3 | 17.7 |\n\n"
            "- 提示：\n\n"
            "- 条目一\n\n"
            "- 条目二\n"
        )

        xml = _content_to_dita_xml(
            "样本相悬浮液准备",
            content,
            "concept",
            "DTO041023",
            "zh-CN",
            topic_kind="concept",
        )

        note_start = xml.find("<note")
        note_end = xml.find("</note>")
        self.assertGreater(note_start, xml.find("将第二章"))
        self.assertGreater(note_start, xml.find("样本相悬浮液体系的配制"))
        note_xml = xml[note_start:note_end]
        self.assertIn("条目一", note_xml)
        self.assertIn("条目二", note_xml)
        self.assertNotIn("将第二章", note_xml)

    def test_trailing_table_caption_attaches_to_table_not_following_note(self):
        content = (
            "| 组分 | 体积 |\n"
            "| :--- | :--- |\n"
            "| Cell Solution-V3 | 17.7 |\n\n"
            "表9 准备清单\n\n"
            "- 注意：\n\n"
            "【1】条目一\n\n"
            "【2】条目二\n"
        )

        xml = _content_to_dita_xml(
            "试剂及耗材准备",
            content,
            "concept",
            "DTO041022",
            "zh-CN",
            topic_kind="concept",
        )

        table_xml = xml[xml.find("<table"):xml.find("</table>")]
        self.assertIn("<title>准备清单</title>", table_xml)
        note_xml = xml[xml.find("<note"):xml.find("</note>")]
        self.assertIn("条目一", note_xml)
        self.assertIn("条目二", note_xml)
        self.assertNotIn("表9 准备清单", note_xml)


class ImageDownloadReuseTest(unittest.TestCase):
    def test_download_reuses_existing_output_image(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            output_base = Path(tmpdir) / "out"
            image_dir = output_base / "image"
            image_dir.mkdir(parents=True)
            existing = image_dir / "docx_media_001.png"
            existing.write_bytes(b"abc")

            mapping = _download_images_for_output([
                {"alt": "x", "path": str(existing)}
            ], str(output_base))

            self.assertEqual(mapping[str(existing)], "image/docx_media_001.png")

    def test_preserve_names_keeps_original_image_names(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "flow sequencing flow.svg"
            src.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
            output_base = Path(tmpdir) / "out"

            mapping = _download_images_for_output(
                [{"alt": "x", "path": str(src)}],
                str(output_base),
                preserve_names=True,
            )

            self.assertEqual(mapping[str(src)], "image/flow sequencing flow.svg")
            self.assertTrue((output_base / "image" / "flow sequencing flow.svg").exists())

    def test_extract_images_keeps_parentheses_and_ampersand(self):
        tube = "/tmp/media/Micro Tube 0.5 mL (Empty)(本色）.svg"
        barcode = "/tmp/media/image_barcode App&CG-SB-PE-B1 i7.svg"
        content = (
            f"![Micro Tube 0.5 mL (Empty)(本色）.svg](<{tube}>)\n\n"
            f"![image_barcode App&CG-SB-PE-B1 i7.svg](<{barcode}>)\n"
        )
        images = _extract_images_md(content)
        self.assertEqual([img["path"] for img in images], [tube, barcode])

    def test_dita_href_keeps_parentheses_and_single_amp_escape(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            tube_name = "Micro Tube 0.5 mL (Empty)(本色）.svg"
            barcode_name = "image_barcode App&CG-SB-PE-B1 i7.svg"
            tube = Path(tmpdir) / tube_name
            barcode = Path(tmpdir) / barcode_name
            tube.write_text("<svg/>", encoding="utf-8")
            barcode.write_text("<svg/>", encoding="utf-8")
            xml = _content_to_dita_xml(
                "测序试剂套装组分清单",
                f"![{tube_name}](<{tube}>)\n\n![{barcode_name}](<{barcode}>)\n",
                "concept",
                "DTO041046",
                "zh-CN",
                topic_kind="concept",
                source_format="idml",
            )
            self.assertIn(f'href="{tube}"', xml)
            self.assertIn('href="' + str(barcode).replace("&", "&amp;") + '"', xml)
            self.assertNotIn("&amp;amp;", xml)
            mapped = _rewrite_dita_image_hrefs(xml, {
                str(tube): f"image/{tube_name}",
                str(barcode): f"image/{barcode_name}",
            })
            self.assertIn(f'href="image/{tube_name}"', mapped)
            self.assertIn('href="image/image_barcode App&amp;CG-SB-PE-B1 i7.svg"', mapped)
            self.assertNotIn("&amp;amp;", mapped)
            self.assertNotIn("static/uploads", mapped)

    def test_preserve_names_copies_ampersand_and_parenthesis_files(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            src_dir = Path(tmpdir)
            tube = src_dir / "Micro Tube 0.5 mL (Empty)(本色）.svg"
            barcode = src_dir / "image_barcode App&CG-DB-PE.svg"
            tube.write_bytes(b"<svg/>")
            barcode.write_bytes(b"<svg/>")
            output_base = src_dir / "out"
            mapping = _download_images_for_output(
                [{"alt": "t", "path": str(tube)}, {"alt": "b", "path": str(barcode)}],
                str(output_base),
                preserve_names=True,
            )
            self.assertEqual(mapping[str(tube)], "image/Micro Tube 0.5 mL (Empty)(本色）.svg")
            self.assertEqual(mapping[str(barcode)], "image/image_barcode App&CG-DB-PE.svg")
            self.assertTrue((output_base / "image" / tube.name).exists())
            self.assertTrue((output_base / "image" / barcode.name).exists())

    def test_prune_keeps_ampersand_image_referenced_in_dita(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            output = Path(tmpdir)
            image_dir = output / "image"
            image_dir.mkdir()
            keep = image_dir / "image_barcode App&CG-DB-PE.svg"
            drop = image_dir / "unused.svg"
            keep.write_bytes(b"<svg/>")
            drop.write_bytes(b"<svg/>")
            (output / "DTO041158.dita").write_text(
                '<image href="image/image_barcode App&amp;CG-DB-PE.svg"></image>\n',
                encoding="utf-8",
            )
            _prune_unreferenced_output_images(str(output))
            self.assertTrue(keep.exists())
            self.assertFalse(drop.exists())


class DitaPackageTitleFilterTest(unittest.TestCase):
    def test_frontmatter_titles_are_filtered(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / "sample.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("sample.ditamap", '<topicref navtitle="封面CN" href="a.dita"/><topicref navtitle="正文" href="b.dita"/>')
                zf.writestr("a.dita", '<topic><title>A</title></topic>')
                zf.writestr("b.dita", '<topic><title>B</title></topic>')

            metrics = _parse_dita_package(zip_path)
            self.assertNotIn("封面CN", metrics["title_counts"])


IDML_PKG_NS = "http://ns.adobe.com/AdobeInDesign/idml/1.0/packaging"


class LosslessCsvRoundTripTest(unittest.TestCase):
    def _round_trip(self, content):
        return _csv_to_markdown(_markdown_to_lossless_csv(content))

    def test_trailing_newline_is_preserved(self):
        content = "# Title\n\nbody\n"
        self.assertEqual(self._round_trip(content), content)

    def test_no_trailing_newline_is_preserved(self):
        content = "# Title\n\nbody"
        self.assertEqual(self._round_trip(content), content)

    def test_empty_content(self):
        self.assertEqual(self._round_trip(""), "")

    def test_blank_lines_and_multiple_trailing_newlines(self):
        content = "a\n\nb\n\n\n"
        self.assertEqual(self._round_trip(content), content)

    def test_crlf_line_endings(self):
        content = "a\r\nb\r\n"
        self.assertEqual(self._round_trip(content), content)

    def test_single_line_without_newline(self):
        content = "单行无换行"
        self.assertEqual(self._round_trip(content), content)


def _write_idml_package(path, *, story_files, spread_bodies, styles_body=None):
    """Build a minimal IDML package. story_files: {filename: xml_body}."""
    import zipfile

    designmap_entries = "\n".join(
        f'  <idPkg:Spread src="Spreads/Spread_u1.xml"/>' for _ in [0]
    )
    story_entries = "\n".join(
        f'  <idPkg:Story src="Stories/{name}"/>' for name in story_files
    )
    designmap = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<Document DOMVersion="17.0" xmlns:idPkg="{IDML_PKG_NS}">\n'
        f"{designmap_entries}\n{story_entries}\n</Document>"
    )
    spread = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<idPkg:Spread DOMVersion="17.0" xmlns:idPkg="{IDML_PKG_NS}">\n'
        "  <Spread Self=\"sp1\">\n"
        f"{spread_bodies}\n"
        "  </Spread>\n</idPkg:Spread>"
    )
    if styles_body is None:
        styles_body = (
            '    <ParagraphStyle Self="ParagraphStyle/Heading1" Name="Heading 1"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Heading2" Name="Heading 2"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Body" Name="Body Text"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/StepsList" Name="Steps List">\n'
            "      <Properties><BulletsAndNumberingListType>NumberedList</BulletsAndNumberingListType></Properties>\n"
            "    </ParagraphStyle>\n"
        )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<idPkg:Styles DOMVersion="17.0" xmlns:idPkg="{IDML_PKG_NS}">\n'
        '  <RootParagraphStyleGroup Self="root">\n'
        f"{styles_body}"
        "  </RootParagraphStyleGroup>\n</idPkg:Styles>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/vnd.adobe.indesign-idml-package")
        zf.writestr("designmap.xml", designmap)
        zf.writestr("Spreads/Spread_u1.xml", spread)
        for name, body in story_files.items():
            zf.writestr(f"Stories/{name}", body)
        zf.writestr("Resources/Styles.xml", styles)


def _idml_story(body, self_id="s"):
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<idPkg:Story DOMVersion="17.0" xmlns:idPkg="{IDML_PKG_NS}">\n'
        f'  <Story Self="{self_id}">{body}</Story>\n</idPkg:Story>'
    )


class IdmlConversionTest(unittest.TestCase):
    def test_paragraph_styles_map_to_heading_levels(self):
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            '<CharacterStyleRange><Content>产品信息</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            '<CharacterStyleRange><Content>本节介绍产品。</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="Story/u1" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("# 产品信息", md)
            self.assertIn("本节介绍产品。", md)
            sections = _flatten_sections(
                _postprocess_section_tree(_reshape_docx_sections(_parse_md_sections(md)))
            )
            titles = [s["title"] for s in sections]
            self.assertIn("产品信息", titles)

    def test_reading_order_follows_story_ids_not_filenames(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "order.idml"
            # Self ids differ from filenames: filename sort (aaa before zzz)
            # would yield AAA first, but the spread references sid1 (ZZZ) first.
            files = {
                "Story_aaa.xml": _idml_story(
                    self_id="sid2",
                    body='<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                    '<CharacterStyleRange><Content>AAA</Content></CharacterStyleRange>'
                    "</ParagraphStyleRange>",
                ),
                "Story_zzz.xml": _idml_story(
                    self_id="sid1",
                    body='<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                    '<CharacterStyleRange><Content>ZZZ</Content></CharacterStyleRange>'
                    "</ParagraphStyleRange>",
                ),
            }
            _write_idml_package(
                idml_path,
                story_files=files,
                spread_bodies=(
                    '    <TextFrame Self="tf2" ParentStory="sid1"/>\n'
                    '    <TextFrame Self="tf1" ParentStory="sid2"/>'
                ),
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertLess(md.index("ZZZ"), md.index("AAA"))

    def test_container_zip_prefers_idml_over_indd(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            inner = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                inner,
                story_files={
                    "Story_u1.xml": _idml_story(
                        '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                        '<CharacterStyleRange><Content>内容</Content></CharacterStyleRange>'
                        "</ParagraphStyleRange>"
                    )
                },
                spread_bodies='    <TextFrame Self="tf1" ParentStory="Story/u1" ItemTransform="1 0 0 1 20 60"/>',
            )
            container = Path(tmpdir) / "package.zip"
            with zipfile.ZipFile(container, "w") as zf:
                zf.writestr("manual.idml", inner.read_bytes())
                zf.writestr("manual.indd", b"\x00binary-indd\x00")
            resolved = _resolve_idml_source(str(container))
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved.lower().endswith(".idml"))

    def test_container_zip_without_idml_returns_none(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = Path(tmpdir) / "package.zip"
            with zipfile.ZipFile(container, "w") as zf:
                zf.writestr("manual.indd", b"\x00binary-indd\x00")
            self.assertIsNone(_resolve_idml_source(str(container)))

    def _build_idml_with_external_link(self, tmpdir, prefix=""):
        """Container holds only an .idml plus a sibling Links/ image folder."""
        import zipfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            '<CharacterStyleRange><Content>封面标题</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        inner = Path(tmpdir) / "manual.idml"
        _write_idml_package(
            inner,
            story_files={"Story_u1.xml": _idml_story(body)},
            spread_bodies=(
                '<Rectangle Self="r1"><Image Self="i1">'
                '<Link Self="l1" LinkResourceURI="file:Links/image1.png"/></Image></Rectangle>'
                '<TextFrame Self="tf1" ParentStory="s"/>'
            ),
        )
        container = Path(tmpdir) / "user_upload.zip"
        with zipfile.ZipFile(container, "w") as zf:
            zf.writestr(f"{prefix}manual.idml", inner.read_bytes())
            zf.writestr(f"{prefix}Links/image1.png", b"\x89PNG\r\n\x1a\nREALIMAGE")
        return str(container)

    def test_container_merges_sibling_links_folder(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = self._build_idml_with_external_link(tmpdir)
            resolved = _resolve_idml_source(container)
            self.assertIsNotNone(resolved)
            md = _idml_to_markdown(resolved)
            self.assertIn("image1.png", md)
            media_dir = Path(resolved).with_name(Path(resolved).stem + "_idml_media")
            self.assertTrue((media_dir / "image1.png").exists())

    def test_container_merges_links_folder_under_prefix_dir(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = self._build_idml_with_external_link(tmpdir, prefix="package/")
            resolved = _resolve_idml_source(container)
            md = _idml_to_markdown(resolved)
            self.assertIn("image1.png", md)

    def test_separate_svg_zip_merges_into_idml(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                '<CharacterStyleRange><Content>封面标题</Content></CharacterStyleRange>'
                "</ParagraphStyleRange>"
            )
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies=(
                    '<Rectangle Self="r1"><Image Self="i1">'
                    '<Link Self="l1" LinkResourceURI="file:Links/image1.svg"/></Image></Rectangle>'
                    '<TextFrame Self="tf1" ParentStory="s"/>'
                ),
            )
            svg_zip = Path(tmpdir) / "svgs.zip"
            with zipfile.ZipFile(svg_zip, "w") as zf:
                zf.writestr("image1.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>")
            merged = _merge_external_assets_into_idml(str(idml_path), [str(svg_zip)])
            names = zipfile.ZipFile(merged).namelist()
            self.assertTrue(any(n.endswith("image1.svg") for n in names))
            md = _idml_to_markdown(merged)
            self.assertIn("image1.svg", md)

    def test_container_skips_unreferenced_resources(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                '<CharacterStyleRange><Content>正文</Content></CharacterStyleRange>'
                "</ParagraphStyleRange>"
            )
            inner = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                inner,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies=(
                    '<Rectangle Self="r1"><Image Self="i1">'
                    '<Link Self="l1" LinkResourceURI="file:Links/used.png"/></Image></Rectangle>'
                    '<TextFrame Self="tf1" ParentStory="s"/>'
                ),
            )
            container = Path(tmpdir) / "user_upload.zip"
            with zipfile.ZipFile(container, "w") as zf:
                zf.writestr("manual.idml", inner.read_bytes())
                zf.writestr("Links/used.png", b"\x89PNG\r\n\x1a\nUSED")
                zf.writestr("Links/unused.psd", b"\x00" + b"x" * (2 * 1024 * 1024))
            resolved = _resolve_idml_source(str(container))
            names = zipfile.ZipFile(resolved).namelist()
            self.assertTrue(any(n.endswith("used.png") for n in names))
            self.assertFalse(any(n.endswith("unused.psd") for n in names))

    def test_deferred_image_formats_are_skipped(self):
        """Formats needing AI->SVG first (e.g. .ai) are not carried or emitted."""
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                '<CharacterStyleRange><Content>正文</Content></CharacterStyleRange>'
                "</ParagraphStyleRange>"
            )
            inner = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                inner,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies=(
                    '<Rectangle Self="r1"><Image Self="i1">'
                    '<Link Self="l1" LinkResourceURI="file:Links/diagram.ai"/></Image></Rectangle>'
                    '<Rectangle Self="r2"><Image Self="i2">'
                    '<Link Self="l2" LinkResourceURI="file:Links/shot.png"/></Image></Rectangle>'
                    '<TextFrame Self="tf1" ParentStory="s"/>'
                ),
            )
            container = Path(tmpdir) / "user_upload.zip"
            with zipfile.ZipFile(container, "w") as zf:
                zf.writestr("manual.idml", inner.read_bytes())
                zf.writestr("Links/diagram.ai", b"%PDF fake-ai")
                zf.writestr("Links/shot.png", b"\x89PNG\r\n\x1a\nPNG")
            resolved = _resolve_idml_source(str(container))
            names = zipfile.ZipFile(resolved).namelist()
            self.assertFalse(any(n.endswith(".ai") for n in names))
            md = _idml_to_markdown(resolved)
            self.assertNotIn("diagram.ai", md)
            self.assertIn("shot.png", md)

    def _idml_referencing_ai(self, tmpdir, extra_links):
        import zipfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            '<CharacterStyleRange><Content>正文</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        inner = Path(tmpdir) / "manual.idml"
        _write_idml_package(
            inner,
            story_files={"Story_u1.xml": _idml_story(body)},
            spread_bodies=(
                '<Rectangle Self="r1"><Image Self="i1">'
                '<Link Self="l1" LinkResourceURI="file:Links/logo.ai"/></Image></Rectangle>'
                '<TextFrame Self="tf1" ParentStory="s"/>'
            ),
        )
        container = Path(tmpdir) / "user_upload.zip"
        with zipfile.ZipFile(container, "w") as zf:
            zf.writestr("manual.idml", inner.read_bytes())
            for name, data in extra_links.items():
                zf.writestr(name, data)
        return str(container)

    def test_ai_reference_uses_converted_svg_sibling(self):
        """A .ai link is served by the same-stem .svg the user converted."""
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = self._idml_referencing_ai(
                tmpdir, {"Links/logo.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>"}
            )
            resolved = _resolve_idml_source(container)
            names = zipfile.ZipFile(resolved).namelist()
            self.assertTrue(any(n.endswith("logo.svg") for n in names))
            md = _idml_to_markdown(resolved)
            self.assertIn("logo.svg", md)

    def test_percent_encoded_link_resolves_sibling_with_spaces(self):
        """InDesign percent-encodes spaces in link URIs; the sibling must still match."""
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                '<CharacterStyleRange><Content>正文</Content></CharacterStyleRange>'
                "</ParagraphStyleRange>"
            )
            inner = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                inner,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies=(
                    '<Rectangle Self="r1"><Image Self="i1">'
                    '<Link Self="l1" LinkResourceURI="file:Links/flow%20workflow.ai"/>'
                    "</Image></Rectangle>"
                    '<TextFrame Self="tf1" ParentStory="s"/>'
                ),
            )
            container = Path(tmpdir) / "user_upload.zip"
            with zipfile.ZipFile(container, "w") as zf:
                zf.writestr("manual.idml", inner.read_bytes())
                zf.writestr(
                    "Links/flow workflow.svg",
                    b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                )
            resolved = _resolve_idml_source(container)
            names = zipfile.ZipFile(resolved).namelist()
            self.assertTrue(any(n.endswith("flow workflow.svg") for n in names))
            md = _idml_to_markdown(resolved)
            # The image package's own name (space included) is preserved.
            self.assertIn("flow workflow.svg", md)

    def test_ai_reference_prefers_svg_over_ai(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = self._idml_referencing_ai(
                tmpdir,
                {
                    "Links/logo.ai": b"%PDF fake-ai",
                    "Links/logo.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                },
            )
            resolved = _resolve_idml_source(container)
            names = zipfile.ZipFile(resolved).namelist()
            self.assertFalse(any(n.endswith(".ai") for n in names))
            md = _idml_to_markdown(resolved)
            self.assertIn("logo.svg", md)

    def test_ai_reference_without_svg_is_skipped(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = self._idml_referencing_ai(tmpdir, {"Links/logo.ai": b"%PDF fake-ai"})
            resolved = _resolve_idml_source(container)
            md = _idml_to_markdown(resolved)
            self.assertNotIn(".ai", md)
            self.assertNotIn("logo", md)

    def test_ai_reference_falls_back_to_jpg(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            container = self._idml_referencing_ai(
                tmpdir, {"Links/logo.jpg": b"\xff\xd8\xff fake-jpeg"}
            )
            resolved = _resolve_idml_source(container)
            names = zipfile.ZipFile(resolved).namelist()
            self.assertTrue(any(n.endswith("logo.jpg") for n in names))
            md = _idml_to_markdown(resolved)
            self.assertIn("logo.jpg", md)

    def test_leading_image_forms_cover(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            body = (
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                '<CharacterStyleRange><Content>正文</Content></CharacterStyleRange>'
                "</ParagraphStyleRange>"
            )
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies=(
                    '    <Rectangle Self="rect1" ItemTransform="1 0 0 1 20 10">'
                    '<Image Self="img1"><Link Self="lnk1" LinkResourceURI="file:Links/cover.png"/></Image>'
                    "</Rectangle>\n"
                    '    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>'
                ),
            )
            with zipfile.ZipFile(idml_path, "a") as zf:
                zf.writestr("Links/cover.png", b"\x89PNG\r\n\x1a\nfake")
            md = _idml_to_markdown(str(idml_path))
            # Cover must be a single leading section, not inserted mid-document.
            self.assertTrue(md.startswith("# Cover"))
            self.assertIn("cover.png", md)
            self.assertLess(md.index("cover.png"), md.index("正文"))
            self.assertEqual(md.count("# Cover"), 1)

    def test_real_world_title_l_styles_map_to_heading_levels(self):
        """MGI/DNBSEQ manuals name headings "<group>:Title-L<n>-<lang>"."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Title-L1-with number-CN"'
            ' Name="For reagent kit only:Title-L1-with number-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Title-L2-with number-CN"'
            ' Name="For reagent kit only:Title-L2-with number-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Text:L2-CN" Name="Text:L2-CN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Title-L1-with number-CN">'
            "<CharacterStyleRange><Content>介绍</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Title-L2-with number-CN">'
            "<CharacterStyleRange><Content>预期用途</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
            "<CharacterStyleRange><Content>正文内容。</Content></CharacterStyleRange></ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("# 介绍", md)
            self.assertIn("## 预期用途", md)
            # The heading style contains the word "number"; it must not be
            # mistaken for an ordered-list item.
            self.assertNotIn("1. 介绍", md)
            self.assertNotIn("1. 预期用途", md)

    def test_colon_title_styles_map_to_headings_captions_and_appendix(self):
        """Operation-guide IDML uses Title:L<n>-CN / Figure:Title / Table:Title."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/Title:L1-CN" Name="Title:L1-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Title:L2-CN" Name="Title:L2-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Title:Appen.-L1-CN" Name="Title:Appen.-L1-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Figure:Title-CN" Name="Figure:Title-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Table:Title-CN" Name="Table:Title-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Text:L2-CN" Name="Text:L2-CN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:L1-CN">'
            "<CharacterStyleRange><Content>安全</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:L2-CN">'
            "<CharacterStyleRange><Content>图形符号说明</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
            "<CharacterStyleRange><Content>正文内容。</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Figure:Title-CN">'
            "<CharacterStyleRange><Content>仪器前视图</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Title-CN">'
            "<CharacterStyleRange><Content>图形符号</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:Appen.-L1-CN">'
            "<CharacterStyleRange><Content>制造商信息</Content></CharacterStyleRange></ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("# 安全", md)
            self.assertIn("## 图形符号说明", md)
            self.assertIn("正文内容。", md)
            self.assertIn("[[FIGCAP]]仪器前视图", md)
            self.assertIn("[[TABCAP]]图形符号", md)
            self.assertIn("# [[APPENDIX]] 制造商信息", md)
            self.assertNotIn("1. 安全", md)

    def test_idml_title_br_splits_into_sibling_headings(self):
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/Title:L4-CN" Name="Title:L4-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Title:L5-CN" Name="Title:L5-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Text:L2-CN" Name="Text:L2-CN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:L4-CN">'
            "<CharacterStyleRange><Content>制备G99 FCL SE400读长DNB</Content><Br/></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:L5-CN">'
            "<CharacterStyleRange><Content>STR扩增子文库DNB</Content><Br/>"
            "<Content>准备DNB制备试剂</Content><Br/></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
            "<CharacterStyleRange><Content>操作步骤如下：</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("#### 制备G99 FCL SE400读长DNB", md)
            self.assertIn("##### STR扩增子文库DNB", md)
            self.assertIn("##### 准备DNB制备试剂", md)
            self.assertNotIn("STR扩增子文库DNB 准备DNB制备试剂", md)
            self.assertIn("操作步骤如下：", md)

    def test_idml_title_br_sentence_stays_body(self):
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/Title:L4-CN" Name="Title:L4-CN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:L4-CN">'
            "<CharacterStyleRange><Content>制备G99 App-D FCL SE100读长的DNB</Content><Br/>"
            "<Content>App DNB制备缓冲液可同时用于MGI和App文库的DNB制备。</Content><Br/>"
            "</CharacterStyleRange></ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("#### 制备G99 App-D FCL SE100读长的DNB", md)
            self.assertIn("App DNB制备缓冲液可同时用于MGI和App文库的DNB制备。", md)
            self.assertNotIn("#### App DNB制备缓冲液可同时用于MGI和App文库的DNB制备。", md)
            self.assertNotIn("制备G99 App-D FCL SE100读长的DNB App DNB", md)

    def test_table_of_contents_styles_are_dropped(self):
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/Contents :Level 1-CN" Name="Contents :Level 1-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Heading1" Name="Heading 1"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            "<CharacterStyleRange><Content>介绍</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Contents :Level 1-CN">'
            "<CharacterStyleRange><Content>第1章 介绍1</Content></CharacterStyleRange></ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("# 介绍", md)
            self.assertNotIn("第1章", md)

    def _callout_table(self, icon_name, body_text):
        """Build an IDML callout box: single column, icon-only header cell."""
        link = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Symbols-CN">'
            f'<CharacterStyleRange><Link LinkResourceURI="file:C:/doc/Links/{icon_name}" />'
            "</CharacterStyleRange></ParagraphStyleRange>"
        )
        return (
            '<Table Self="t1">'
            '<Row Self="r0" Name="0"/><Row Self="r1" Name="1"/>'
            '<Column Self="co0" Name="0"/>'
            f'<Cell Self="c0" Name="0:0" RowSpan="1" ColumnSpan="1">{link}</Cell>'
            '<Cell Self="c1" Name="1:0" RowSpan="1" ColumnSpan="1">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence-CN">'
            f"<CharacterStyleRange><Content>{body_text}</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            "</Table>"
        )

    def test_callout_icon_selects_note_type(self):
        cases = {
            "label000081_Warning.ai": "warning",
            "label000018_Danger.ai": "danger",
            "label000008_Caution.ai": "caution",
            "label000073_Tips.ai": "tip",
            "icon_noteEN.ai": "tip",
            "icon_biological risk.svg": "biological_risk",
        }
        for icon_name, expected in cases.items():
            with self.subTest(icon=icon_name):
                table = self._callout_table(icon_name, "示例内容")
                lines = _idml_table_to_markdown(
                    __import__("xml.etree.ElementTree", fromlist=["ET"]).fromstring(table)
                )
                self.assertEqual(lines[0], f"| [[NOTE:{expected}]] |")

    def test_callout_marker_selects_caution_type(self):
        xml = _content_to_dita_xml(
            "注意",
            "| [[NOTE:caution]] |\n| :--- |\n| 握住载片时避免触碰小孔。 |",
            "concept",
            "DTC041207",
            "zh-CN",
            topic_kind="concept",
        )
        self.assertIn('<note type="caution">', xml)
        self.assertIn("握住载片时避免触碰小孔。", xml)

    def test_two_column_icon_callout_becomes_note(self):
        """A real IDML callout is a 2-column table: an icon column plus a body
        column. It must surface as a <note>, typed from the icon, not a table."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="1" ColumnCount="2">'
            '<Row Self="r0" Name="0"/>'
            '<Column Self="co0" Name="0"/><Column Self="co1" Name="1"/>'
            '<Cell Self="c0" Name="0:0" RowSpan="1" ColumnSpan="1">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Symbols-CN">'
            '<CharacterStyleRange><Link LinkResourceURI="file:C:/doc/Links/label000081_Warning.ai"/></CharacterStyleRange>'
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0" RowSpan="1" ColumnSpan="1">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence-CN">'
            "<CharacterStyleRange><Content>请勿将手置于仓门之间。</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertEqual(lines[0], "| [[NOTE:warning]] |")
        self.assertIn("请勿将手置于仓门之间。", "\n".join(lines))

    def test_two_column_filled_icon_callout_still_becomes_note(self):
        """A 2-column warning box stays a note even when both cells are filled red."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c0" Name="0:0" FillColor="Color/C=0 M=100 Y=100 K=0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Symbols-CN">'
            '<CharacterStyleRange><Link LinkResourceURI="file:C:/doc/Links/label000081_Warning.ai"/>'
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0" FillColor="Color/C=0 M=100 Y=100 K=0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence-CN">'
            "<CharacterStyleRange><Content>"
            "This product is intended only for scientific research."
            "</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertEqual(lines[0], "| [[NOTE:warning]] |")
        self.assertNotIn("[[BG:", "\n".join(lines))
        self.assertIn("scientific research", "\n".join(lines))

    def test_numbered_list_br_runs_become_separate_steps(self):
        """<Br/> inside one InDesign numbered-list paragraph separates steps."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/StepsList">'
            "<CharacterStyleRange><Content>第一步。</Content><Br/>"
            "<Content>第二步。</Content><Br/>"
            "<Content>第三步。</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("1. 第一步。", md)
        self.assertIn("1. 第二步。", md)
        self.assertIn("1. 第三步。", md)
        xml = _content_to_dita_xml("步骤", md, "task", "DTO041212", "zh-CN", topic_kind="task")
        self.assertEqual(xml.count("<li>"), 3)

    def test_trailing_step_icon_stays_inside_last_list_item(self):
        """An inline button icon on the final step must not escape after </ol>."""
        md = (
            "操作步骤如下：\n\n"
            "1. 第一步。\n\n"
            "1. 第二步，点击按钮。\n\n"
            "![icon_nextstep.svg](image/icon_nextstep.svg)\n"
        )
        xml = _content_to_dita_xml("装载", md, "task", "DTO041214", "zh-CN", topic_kind="task")
        self.assertIn("icon_nextstep.svg", xml)
        self.assertLess(xml.index("icon_nextstep.svg"), xml.rindex("</li>"))
        self.assertLess(xml.index("icon_nextstep.svg"), xml.index("</ol>"))

    def test_inline_icon_before_note_keeps_its_position(self):
        """An inline icon queued before a callout stays ahead of the note."""
        md = (
            "如在方案选择界面点击，界面出现提示信息。\n\n"
            "![icon_laststep.svg](image/icon_laststep.svg)\n\n"
            "| [[NOTE:warning]] |\n| :--- |\n| 点击确定后将退出测序。 |\n"
        )
        xml = _content_to_dita_xml("回顾参数", md, "task", "DTO041215", "zh-CN", topic_kind="task")
        self.assertIn('<note type="warning">', xml)
        self.assertLess(xml.index("icon_laststep.svg"), xml.index('<note type="warning">'))

    def test_bracket_control_names_become_uicontrol(self):
        """Chinese 【】 control names map to <uicontrol> without the brackets."""
        md = "1. 在【测序类型】右侧选择测序类型，如【PE150APPC】。\n\n1. 点击【确定】。\n"
        xml = _content_to_dita_xml("选择测序方案", md, "task", "DTO041216", "zh-CN", topic_kind="task")
        self.assertIn("<uicontrol>测序类型</uicontrol>", xml)
        self.assertIn("<uicontrol>PE150APPC</uicontrol>", xml)
        self.assertIn("<uicontrol>确定</uicontrol>", xml)
        self.assertNotIn("【", xml)

    def test_numeric_bracket_marker_is_not_a_uicontrol(self):
        """【1】 is a note enumeration marker, not a UI control name."""
        md = "注意：\n\n【1】提前取出DNA Clean Beads。\n\n【2】提前取出Lysis Buffer。\n"
        xml = _content_to_dita_xml("试剂准备", md, "concept", "DTC041217", "zh-CN", topic_kind="concept")
        self.assertIn("<li><p>提前取出DNA Clean Beads。</p></li>", xml)
        self.assertNotIn("<uicontrol>1</uicontrol>", xml)

    def test_bold_split_numeric_brackets_stay_well_formed(self):
        """Word often bolds 【, the number, and 】 in separate runs."""
        md = (
            "[[B]]【[[/B]][[B]]1[[/B]][[B]]】本章涉及到的实验步骤需使用低吸附管。[[/B]]\n"
        )
        xml = _content_to_dita_xml(
            "试剂及耗材准备", md, "topic", "DTO041021", "zh-CN", topic_kind="topic",
        )
        self.assertNotIn("<uicontrol>", xml)
        self.assertIn("<li><p>本章涉及到的实验步骤需使用低吸附管。</p></li>", xml)
        import re
        from xml.etree import ElementTree as ET
        ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", xml))

    def test_english_step_bold_becomes_uicontrol(self):
        """Bold in an English operation step names a UI control."""
        md = "1. Click [[B]]OK[[/B]] to continue.\n"
        xml = _content_to_dita_xml("Run", md, "task", "DTO041218", "en-US", topic_kind="task")
        self.assertIn("<uicontrol>OK</uicontrol>", xml)
        self.assertNotIn("<b>OK</b>", xml)

    def test_english_prose_bold_stays_bold(self):
        """Bold outside a step (prose) is not a UI control in English."""
        md = "This section is [[B]]important[[/B]].\n"
        xml = _content_to_dita_xml("Notes", md, "concept", "DTC041219", "en-US", topic_kind="concept")
        self.assertIn("<b>important</b>", xml)

    def test_english_square_bracket_label_becomes_uicontrol(self):
        xml = _content_to_dita_xml(
            "Software login",
            "Double-click to open [DNBelabC-YellowR16]. Password is [123456]. See note [1].",
            "task",
            "DTO041231",
            "en-US",
            topic_kind="task",
        )
        self.assertIn("<uicontrol>DNBelabC-YellowR16</uicontrol>", xml)
        self.assertIn("<uicontrol>123456</uicontrol>", xml)
        self.assertNotIn("<uicontrol>1</uicontrol>", xml)

    def test_list_close_marker_is_not_a_uicontrol(self):
        xml = _content_to_dita_xml(
            "Specifications",
            "Relative humidity:[[UL]]20% to 80%[[LI]]non-condensing[[/UL]]",
            "concept",
            "DTO041233",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertNotIn("<uicontrol>UL</uicontrol>", xml)
        self.assertNotIn("<uicontrol>/UL</uicontrol>", xml)
        self.assertNotIn("<uicontrol>LI</uicontrol>", xml)

    def test_chapter_warning_icon_and_list_become_note(self):
        md = (
            "![icon_warning.svg](image/icon_warning.svg)\n\n"
            "- Do not place the instrument on an uneven surface.\n\n"
            "- Do not use the instrument in a wet location.\n\n"
            "![icon_caution.svg](image/icon_caution.svg)\n\n"
            "- Disconnect the power cord before cleaning.\n"
        )
        xml = _content_to_dita_xml(
            "Safety", md, "concept", "DTO041234", "en-US",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn('<note type="warning">', xml)
        self.assertIn('<note type="caution">', xml)
        warning = xml.split('<note type="warning">', 1)[1].split("</note>", 1)[0]
        self.assertIn("<ul>", warning)
        self.assertIn("uneven surface", warning)
        self.assertIn("wet location", warning)
        self.assertNotIn("icon_warning", xml)
        self.assertNotIn("icon_caution", xml)
        self.assertNotIn("<fig>", xml)

    def test_idml_bullet_with_warning_keyword_stays_a_list_item(self):
        """IDML warnings are callout tables; a bulleted item must not be
        promoted to a note and folded into the previous item."""
        md = (
            "- 本产品仅用于科学研究，使用前请仔细阅读产品说明书。\n\n"
            "- 实验前请熟悉和掌握需使用的各种仪器的操作方法和注意事项。\n\n"
            "- 所有样本及试剂应避免直接接触皮肤和眼睛，切勿吞咽。\n\n"
            "- 所有样本和各种废弃物均应按相关法规规定进行污染物处理。\n"
        )
        xml = _content_to_dita_xml(
            "注意事项", md, "concept", "DTC041220", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        self.assertEqual(xml.count("<li>"), 4)
        self.assertNotIn("<note", xml)

    def test_idml_silk_screen_run_becomes_uicontrol(self):
        """English on-screen text uses a "Silk screen" character style (which
        renders bold); it maps to <uicontrol> like the Chinese 【】 convention."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/StepsList" Name="Numbered list:Level 2-EN">\n'
            "      <Properties><BulletsAndNumberingListType>NumberedList</BulletsAndNumberingListType></Properties>\n"
            "    </ParagraphStyle>\n"
            '    <CharacterStyle Self="CharacterStyle/Silk screen-EN" Name="Silk screen-EN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/StepsList">'
            '<CharacterStyleRange><Content>Tap </Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Silk screen-EN">'
            "<Content>Login</Content></CharacterStyleRange>"
            '<CharacterStyleRange><Content> to continue.</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_en.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[UI]]Login[[/UI]]", md)
        xml = _content_to_dita_xml("Run", md, "task", "DTO041221", "en-US", topic_kind="task")
        self.assertIn("<uicontrol>Login</uicontrol>", xml)
        self.assertNotIn("[[UI]]", xml)

    def test_idml_hyphenated_silk_screen_run_becomes_uicontrol(self):
        """G400 uses Silk-screen-in para.-EN, not only 'Silk screen-EN'."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/StepsList" Name="Numbered list:Level 2-EN">\n'
            "      <Properties><BulletsAndNumberingListType>NumberedList</BulletsAndNumberingListType></Properties>\n"
            "    </ParagraphStyle>\n"
            '    <CharacterStyle Self="CharacterStyle/Silk-screen-in para.-EN" Name="Silk-screen-in para.-EN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/StepsList">'
            '<CharacterStyleRange><Content>Tap </Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Silk-screen-in para.-EN">'
            "<Content>Log</Content></CharacterStyleRange>"
            '<CharacterStyleRange><Content>, select </Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Silk-screen-in para.-EN">'
            "<Content>Maintenance &gt; Self-test</Content></CharacterStyleRange>"
            '<CharacterStyleRange><Content>.</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_en_hyphen.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[UI]]Log[[/UI]]", md)
        self.assertIn("[[UI]]Maintenance > Self-test[[/UI]]", md)
        xml = _content_to_dita_xml("Run", md, "task", "DTO041222", "en-US", topic_kind="task")
        self.assertIn("<uicontrol>Log</uicontrol>", xml)
        self.assertIn("<uicontrol>Maintenance &gt; Self-test</uicontrol>", xml)

    def test_idml_italic_character_style_becomes_i(self):
        """Cross reference character styles (N/c/V, book titles) become <i>."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            '<CharacterStyleRange><Content>其中，</Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Cross reference">'
            "<Content>N</Content></CharacterStyleRange>"
            '<CharacterStyleRange><Content>为长度，</Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Cross reference-in para.-CN">'
            "<Content>c</Content></CharacterStyleRange>"
            '<CharacterStyleRange><Content>为浓度。</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_italic.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[I]]N[[/I]]", md)
        self.assertIn("[[I]]c[[/I]]", md)
        xml = _content_to_dita_xml(
            "文库定量", md, "concept", "DTC041240", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn("<i>N</i>为长度", xml)
        self.assertIn("<i>c</i>为浓度", xml)

    def test_idml_icon_stays_inline_between_text(self):
        """An inline button icon keeps its position inside the step text."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/StepsList">'
            '<CharacterStyleRange><Content>点击</Content>'
            '<Rectangle Self="re1"><PDF Self="pdf1">'
            '<Link LinkResourceURI="file:C:/doc/Links/icon_nextstep.ai"/>'
            "</PDF></Rectangle>"
            "<Content>，托盘将自动收回至仪器内。</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_icon.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        # The icon reference resolves to nothing (not packaged), so the step
        # text simply stays intact with no stray icon escaping it.
        self.assertIn("1. 点击，托盘将自动收回至仪器内。", md)
        xml = _content_to_dita_xml("装载", md, "task", "DTO041222", "zh-CN", topic_kind="task")
        self.assertEqual(xml.count("<li>"), 1)

    def test_idml_cross_reference_becomes_xref(self):
        """An InDesign cross-reference parses to [[XREF:title#page]]; DITA
        emits an empty xref and leaves page text to IME."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            "<CharacterStyleRange><Content>具体操作可参考</Content></CharacterStyleRange>"
            '<CrossReferenceSource Self="xref1" AppliedFormat="uda6">'
            "<CharacterStyleRange><Content>第</Content></CharacterStyleRange>"
            '<CharacterStyleRange PageNumberType="TextVariable">'
            '<TextVariableInstance Name="TV XRefPageNumber" ResultText="12"/>'
            "</CharacterStyleRange>"
            "<CharacterStyleRange><Content>页“准备测序试剂槽”</Content></CharacterStyleRange>"
            "</CrossReferenceSource>"
            '<CharacterStyleRange><Content>。</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_xref.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("具体操作可参考[[XREF:准备测序试剂槽#12]]。", md)
        self.assertNotIn("第页", md)

        xml = _content_to_dita_xml(
            "试剂盒暂存", md, "concept", "DTC041230", "zh-CN",
            topic_kind="concept", source_format="idml",
            xref_map={"准备测序试剂槽": "DTO041031"},
        )
        self.assertIn(
            '<xref href="DTO041031.dita" cms:title="准备测序试剂槽"/>',
            xml,
        )
        self.assertNotIn("第12 页准备测序试剂槽", xml)
        self.assertNotIn("[[XREF:", xml)

    def test_unresolved_cross_reference_falls_back_to_title_text(self):
        """Unresolved xrefs stay empty; IME fills page text from cms:title."""
        md = "参考[[XREF:不存在的章节]]。\n"
        xml = _content_to_dita_xml(
            "正文", md, "concept", "DTC041231", "zh-CN",
            topic_kind="concept", source_format="idml", xref_map={},
        )
        self.assertIn('<xref cms:title="不存在的章节"/>', xml)
        self.assertNotIn("“不存在的章节”", xml)
        self.assertNotIn("[[XREF:", xml)

    def test_unresolved_table_xref_keeps_idml_page_form(self):
        md = "计算出的文库体积V填入[[XREF:表 25#53]]。\n"
        xml = _content_to_dita_xml(
            "计算ssDNA文库所需量", md, "concept", "DTO041064", "zh-CN",
            topic_kind="task", source_format="idml", xref_map={},
        )
        self.assertIn(
            '<xref cms:title="表 25"/>',
            xml,
        )
        self.assertNotIn("第53 页", xml)
        self.assertNotIn("[[XREF:", xml)

    def test_xref_inside_table_cell_keeps_page_number(self):
        """Page-bearing xref markers stay in one table cell as an empty xref."""
        md = (
            "| 说明 |\n| :--- |\n"
            "| 具体操作可参考[[XREF:试剂槽底部胶塞歪斜或脱落#30]]。 |\n"
        )
        xml = _content_to_dita_xml(
            "装载载片", md, "task", "DTO041027", "zh-CN",
            topic_kind="task", source_format="idml",
            xref_map={"试剂槽底部胶塞歪斜或脱落": "DTC041040"},
        )
        self.assertIn(
            '<xref href="DTC041040.dita" cms:title="试剂槽底部胶塞歪斜或脱落"/>',
            xml,
        )
        self.assertNotIn("第30 页", xml)
        self.assertNotIn("[[XREF:", xml)

    def test_english_cross_reference_on_page_becomes_xref(self):
        """English InDesign xrefs read '<title> on Page' plus ResultText."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            "<CharacterStyleRange><Content>Otherwise, refer to </Content></CharacterStyleRange>"
            '<CrossReferenceSource Self="xref1" AppliedFormat="uda6">'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Cross reference-EN">'
            "<Content>Quantifying DNBs on Page </Content></CharacterStyleRange>"
            '<CharacterStyleRange PageNumberType="TextVariable">'
            '<TextVariableInstance Name="TV XRefPageNumber" ResultText="15"/>'
            "</CharacterStyleRange>"
            "</CrossReferenceSource>"
            '<CharacterStyleRange><Content>.</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_xref_en.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("Otherwise, refer to [[XREF:Quantifying DNBs#15]].", md)
        self.assertNotIn("on Page", md)

        xml = _content_to_dita_xml(
            "Make DNB", md, "task", "DTO041250", "en-US",
            topic_kind="task", source_format="idml",
            xref_map={"Quantifying DNBs": "DTO041015"},
        )
        self.assertIn(
            '<xref href="DTO041015.dita" cms:title="Quantifying DNBs"/>',
            xml,
        )
        self.assertNotIn("on Page", xml)
        self.assertNotIn("[[XREF:", xml)

    def test_reagent_name_character_style_becomes_term(self):
        """Blue reagent names (Reagent name_EN) map to <term>."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            "<CharacterStyleRange><Content>Add </Content></CharacterStyleRange>"
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Reagent name_EN">'
            "<Content>Conversion Enzyme</Content></CharacterStyleRange>"
            "<CharacterStyleRange><Content> to the mixture.</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_term.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[TERM]]Conversion Enzyme[[/TERM]]", md)
        xml = _content_to_dita_xml(
            "Make DNB", md, "task", "DTO041251", "en-US",
            topic_kind="task", source_format="idml",
        )
        self.assertIn("<term>Conversion Enzyme</term>", xml)
        self.assertNotIn("[[TERM]]", xml)

    def test_table_title_wide_style_marks_180mm(self):
        """Table-title-EN-Wide captions emit [[TWIDE:180mm]] for kit tables."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Title-L1-with number-EN"'
            ' Name="For reagent kit only:Title-L1-with number-EN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Table-title-EN-Wide"'
            ' Name="For reagent kit only:Table-title-EN-Wide"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Title-L1-with number-EN">'
            "<CharacterStyleRange><Content>Introduction</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Table-title-EN-Wide">'
            "<CharacterStyleRange><Content>DNBSEQ-E25RS High-throughput Sequencing Set "
            "(FCL SE100) Cat. No.: 940-000573-00</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Column Self="co0" Name="0" SingleColumnWidth="100"/>'
            '<Column Self="co1" Name="1" SingleColumnWidth="100"/>'
            '<Cell Self="c0" Name="0:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Kit name</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Component</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="0:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>A</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="1:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>B</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            "</Table>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_wide.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[TWIDE:180mm]]", md)
        self.assertIn("[[TABCAP]]DNBSEQ-E25RS High-throughput Sequencing Set", md)
        xml = _content_to_dita_xml(
            "Introduction", md, "concept", "CTO041252", "en-US",
            topic_kind="chapter", source_format="idml",
        )
        self.assertIn('<table outputclass="180 mm">', xml)

    def test_idml_table_width_marks_user_supplied_180mm(self):
        """IDML tables laid out at ~180 mm get width=180mm without a Wide title style."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Title-L1-with number-EN"'
            ' Name="For reagent kit only:Title-L1-with number-EN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Table-title-EN"'
            ' Name="For reagent kit only:Table-title-EN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Title-L1-with number-EN">'
            "<CharacterStyleRange><Content>Introduction</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Table-title-EN">'
            "<CharacterStyleRange><Content>User-supplied equipment, reagent and consumables</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="4">'
            '<Column Self="co0" Name="0" SingleColumnWidth="85.17"/>'
            '<Column Self="co1" Name="1" SingleColumnWidth="180.14"/>'
            '<Column Self="co2" Name="2" SingleColumnWidth="143.80"/>'
            '<Column Self="co3" Name="3" SingleColumnWidth="103.23"/>'
            '<Cell Self="c0" Name="0:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Type</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Name</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="2:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Specification</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="3:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Qty</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c4" Name="0:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Equipment</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c5" Name="1:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Pipette</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c6" Name="2:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>1 mL</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c7" Name="3:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>1</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            "</Table>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_user_supplied.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[TWIDE:180mm]]", md)
        xml = _content_to_dita_xml(
            "Introduction", md, "concept", "CTO041253", "en-US",
            topic_kind="chapter", source_format="idml",
        )
        self.assertIn('<table outputclass="180 mm">', xml)
        self.assertIn("User-supplied equipment, reagent and consumables", xml)

    def test_idml_xmp_thumbnail_fills_missing_inline_icon(self):
        """A PDF icon without Links/ still inlines from its XMP JPEG preview."""
        import base64
        import tempfile

        jpeg = base64.b64decode(
            "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
        )
        b64 = base64.b64encode(jpeg).decode("ascii")
        xmp = (
            "<?xpacket begin=\"\ufeff\" id=\"W5M0MpCehiHzreSzNTczkc9d\"?>"
            "<x:xmpmeta xmlns:x=\"adobe:ns:meta/\"><rdf:RDF xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">"
            "<rdf:Description xmlns:dc=\"http://purl.org/dc/elements/1.1/\" "
            "xmlns:xmpGImg=\"http://ns.adobe.com/xap/1.0/g/img/\">"
            "<dc:title><rdf:Alt><rdf:li xml:lang=\"x-default\">icon_status sequencing</rdf:li></rdf:Alt></dc:title>"
            f"<xmpGImg:image>{b64}</xmpGImg:image>"
            "</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"r\"?>"
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/StepsList">'
            "<CharacterStyleRange><Content>Tap</Content>"
            '<Rectangle ContentType="GraphicType">'
            "<PDF>"
            "<MetadataPacketPreference><Properties>"
            f"<Contents><![CDATA[{xmp}]]></Contents>"
            "</Properties></MetadataPacketPreference>"
            "</PDF></Rectangle>"
            "<Content>. The self-check of the device starts.</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_xmp_icon.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("icon_status sequencing.jpg", md)
        self.assertIn("Tap", md)
        self.assertIn("self-check of the device starts", md)
        xml = _content_to_dita_xml(
            "Selecting a recipe", md, "task", "DTO041254", "en-US",
            topic_kind="task", source_format="idml",
        )
        self.assertIn("icon_status sequencing.jpg", xml)
        self.assertIn("<image href=", xml)
        self.assertIn("Tap", xml)

    def test_idml_xmp_thumbnail_fills_missing_figure(self):
        """A missing .ai figure still emits the XMP JPEG preview as the image."""
        import base64
        import tempfile

        jpeg = base64.b64decode(
            "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
        )
        b64 = base64.b64encode(jpeg).decode("ascii")
        xmp = (
            "<?xpacket begin=\"\ufeff\" id=\"W5M0MpCehiHzreSzNTczkc9d\"?>"
            "<x:xmpmeta xmlns:x=\"adobe:ns:meta/\"><rdf:RDF xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">"
            "<rdf:Description xmlns:dc=\"http://purl.org/dc/elements/1.1/\" "
            "xmlns:xmpGImg=\"http://ns.adobe.com/xap/1.0/g/img/\">"
            "<dc:title><rdf:Alt><rdf:li xml:lang=\"x-default\">image_installliquidwastebox</rdf:li></rdf:Alt></dc:title>"
            f"<xmpGImg:image>{b64}</xmpGImg:image>"
            "</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"r\"?>"
        )
        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Figure-title-EN"'
            ' Name="For reagent kit only:Figure-title-EN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/Body" Name="Body Text"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            "<CharacterStyleRange>"
            '<Rectangle ContentType="GraphicType"><PDF>'
            '<Link LinkResourceURI="file:C:/doc/Links/image_installliquidwastebox.ai"/>'
            "<MetadataPacketPreference><Properties>"
            f"<Contents><![CDATA[{xmp}]]></Contents>"
            "</Properties></MetadataPacketPreference>"
            "</PDF></Rectangle>"
            "</CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Figure-title-EN">'
            "<CharacterStyleRange><Content>Placing the waste container</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_xmp_fig.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("image_installliquidwastebox.jpg", md)
        self.assertIn("[[FIGCAP]]Placing the waste container", md)
        xml = _content_to_dita_xml(
            "Loading", md, "task", "DTO041255", "en-US",
            topic_kind="task", source_format="idml",
        )
        self.assertIn("image_installliquidwastebox.jpg", xml)
        self.assertIn("<fig>", xml)
        self.assertIn("Placing the waste container", xml)

    def test_embedded_pdf_without_xmp_is_rasterized(self):
        """Device-symbol PDFs have Contents=%PDF and no Link/XMP thumbnail."""
        import base64
        import tempfile

        import fitz

        doc = fitz.open()
        page = doc.new_page(width=40, height=40)
        page.draw_rect(page.rect, color=(1, 0, 0), fill=(1, 0, 0))
        pdf_b64 = base64.b64encode(doc.tobytes()).decode("ascii")
        doc.close()
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            "<CharacterStyleRange>"
            '<Rectangle Self="rect1" ContentType="GraphicType">'
            f'<PDF Self="pdf_symbol"><Properties><Contents>{pdf_b64}</Contents></Properties></PDF>'
            "</Rectangle>"
            "</CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_pdf_symbol.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("pdf_symbol.jpg", md)
        self.assertRegex(md, r"!\[[^\]]*\]\(<[^>]*pdf_symbol\.jpg>\)|!\[[^\]]*\]\([^)]*pdf_symbol\.jpg\)")

    def test_nested_warning_table_in_cell_becomes_note(self):
        """A warning callout nested in a table cell becomes <note type="warning">."""
        import xml.etree.ElementTree as ET

        nested = (
            '<Table Self="warn" HeaderRowCount="0" FooterRowCount="0" '
            'BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="w0" Name="0:0">'
            "<ParagraphStyleRange>"
            "<CharacterStyleRange>"
            '<Rectangle><PDF><Link LinkResourceURI="file:C:/Links/label000082_Warning_EN.ai"/>'
            "</PDF></Rectangle>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="w1" Name="1:0">'
            "<ParagraphStyleRange>"
            "<CharacterStyleRange>"
            "<Content>Sequencing cannot be resumed after ending. Please operate with care.</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c0" Name="0:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Item</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Description</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="0:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>Stop</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="1:1">'
            "<ParagraphStyleRange><CharacterStyleRange>"
            "<Content>Tap to end sequencing in advance.</Content>"
            "</CharacterStyleRange></ParagraphStyleRange>"
            f"{nested}"
            "</Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        joined = "\n".join(lines)
        self.assertIn("[[NOTE:warning]]", joined)
        self.assertIn("Sequencing cannot be resumed after ending", joined)
        xml = _content_to_dita_xml(
            "Sequencing", "\n".join(lines), "task", "DTO041253", "en-US",
            topic_kind="task", source_format="idml",
        )
        self.assertIn('<note type="warning">', xml)
        self.assertIn("Tap to end sequencing in advance.", xml)
        self.assertIn("Sequencing cannot be resumed after ending. Please operate with care.", xml)

    def test_nested_sentence_list_in_cell_becomes_note_ul(self):
        """A nested tip callout with sentence-list items becomes note/ul in the cell."""
        import xml.etree.ElementTree as ET

        nested = (
            '<Table Self="tip" HeaderRowCount="0" FooterRowCount="0" '
            'BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="t0" Name="0:0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Symbols-CN">'
            '<CharacterStyleRange>'
            '<Rectangle><PDF><Link LinkResourceURI="file:C:/Links/label000073_Tips.ai"/>'
            "</PDF></Rectangle>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="t1" Name="1:0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence list-CN">'
            "<CharacterStyleRange>"
            "<Content>仅DNBSEQ-G99ARS配置生信服务器及相关功能。</Content><Br/>"
            "<Content>不同型号的生信服务器外观和部署的位置将有差异。</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c0" Name="0:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>名称</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>说明</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="0:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>生信服务器</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="1:1">'
            "<ParagraphStyleRange><CharacterStyleRange>"
            "<Content>进行数据分析。</Content>"
            "</CharacterStyleRange></ParagraphStyleRange>"
            f"{nested}"
            "</Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        joined = "\n".join(lines)
        self.assertIn("[[NOTE:tip]]", joined)
        self.assertIn("[[UL]]", joined)
        xml = _content_to_dita_xml(
            "前视图", joined, "task", "DTO041020", "zh-CN",
            topic_kind="task", source_format="idml",
        )
        self.assertIn("进行数据分析。", xml)
        note = xml.split('<note type="tip">', 1)[1].split("</note>", 1)[0]
        self.assertIn("<ul>", note)
        self.assertEqual(note.count("<li>"), 2)
        self.assertIn("仅DNBSEQ-G99ARS配置生信服务器及相关功能。", note)
        self.assertIn("不同型号的生信服务器外观和部署的位置将有差异。", note)

    def test_mixed_prose_and_bulleted_list_in_cell_becomes_p_then_ul(self):
        """Single-sentence intro plus Table:Bulleted list in one cell becomes p then ul."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c0" Name="0:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>名称</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>说明</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="0:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>电源开关</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="1:1">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Single sentence-CN">'
            "<CharacterStyleRange><Content>接通或断开仪器电源：</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Bulleted list-L1-CN">'
            "<CharacterStyleRange>"
            "<Content>拨至 I 位置时接通电源。</Content><Br/>"
            "<Content>拨至 O 位置时断开电源。</Content>"
            "</CharacterStyleRange></ParagraphStyleRange>"
            "</Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        joined = "\n".join(lines)
        self.assertIn("接通或断开仪器电源：", joined)
        self.assertIn("[[UL]]", joined)
        xml = _content_to_dita_xml(
            "右视图", joined, "task", "DTO041023", "zh-CN",
            topic_kind="task", source_format="idml",
        )
        self.assertIn("<p>接通或断开仪器电源：</p>", xml)
        self.assertIn("<ul>", xml)
        self.assertEqual(xml.count("<li>"), 2)
        self.assertIn("拨至 I 位置时接通电源。", xml)
        self.assertIn("拨至 O 位置时断开电源。", xml)
        after_intro = xml.split("<p>接通或断开仪器电源：</p>", 1)[1]
        self.assertIn("<ul>", after_intro)

    def test_about_the_sequencing_set_is_frontmatter(self):
        self.assertTrue(_is_frontmatter_title("About the sequencing set"))

    def test_idml_table_column_widths_become_colspec(self):
        """IDML Column/@SingleColumnWidth maps to relative CALS colwidth."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Row Self="r0" Name="0"/><Row Self="r1" Name="1"/>'
            '<Column Self="co0" Name="0" SingleColumnWidth="87.37"/>'
            '<Column Self="co1" Name="1" SingleColumnWidth="203.86"/>'
            '<Cell Self="c0" Name="0:0" RowSpan="1" ColumnSpan="1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>组分</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0" RowSpan="1" ColumnSpan="1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>体积</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="0:1" RowSpan="1" ColumnSpan="1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>A</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="1:1" RowSpan="1" ColumnSpan="1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>1 μL</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertEqual(lines[0], "[[COLW:0.30*,0.70*]]")
        xml = _content_to_dita_xml(
            "组分", "\n".join(lines), "concept", "DTC041241", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn('<colspec colname="COLSPEC0" colwidth="0.30*"/>', xml)
        self.assertIn('<colspec colname="COLSPEC1" colwidth="0.70*"/>', xml)

    def test_figure_title_style_marks_caption_and_wraps_image(self):
        """A Figure-title paragraph becomes a <fig><title> bound to its image."""
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Figure-title-CN"'
            ' Name="For reagent kit only:Figure-title-CN"/>\n'
            '    <ParagraphStyle Self="ParagraphStyle/For reagent kit only:Title-L1-with number-CN"'
            ' Name="For reagent kit only:Title-L1-with number-CN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Title-L1-with number-CN">'
            "<CharacterStyleRange><Content>准备测序试剂槽</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/For reagent kit only:Figure-title-CN">'
            "<CharacterStyleRange><Content>竖直放置试剂槽</Content></CharacterStyleRange></ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("[[FIGCAP]]竖直放置试剂槽", md)

        xml = _content_to_dita_xml(
            "准备测序试剂槽",
            "![试剂槽.svg](image/试剂槽.svg)\n[[FIGCAP]]竖直放置试剂槽",
            "task",
            "DTO041023",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn(
            '<fig><title>竖直放置试剂槽</title><image href="image/试剂槽.svg"></image></fig>',
            xml,
        )

    def test_table_cells_are_placed_by_name_attribute(self):
        """IDML stores cells as direct children positioned by Name="col:row"."""
        import tempfile

        def _cell(name, text):
            return (
                f'<Cell Self="c{name}" Name="{name}" RowSpan="1" ColumnSpan="1">'
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
                f"<CharacterStyleRange><Content>{text}</Content></CharacterStyleRange>"
                "</ParagraphStyleRange></Cell>"
            )

        table = (
            '<Table Self="t1">'
            '<Row Self="r0" Name="0"/><Row Self="r1" Name="1"/>'
            '<Column Self="co0" Name="0"/><Column Self="co1" Name="1"/>'
            + _cell("0:0", "版本") + _cell("1:0", "4.0")
            + _cell("0:1", "发布日期") + _cell("1:1", "2026年10月9日")
            + "</Table>"
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            "<CharacterStyleRange><Content>版本记录</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
            f"<CharacterStyleRange>{table}</CharacterStyleRange></ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=(
                    '    <ParagraphStyle Self="ParagraphStyle/Heading1" Name="Heading 1"/>\n'
                    '    <ParagraphStyle Self="ParagraphStyle/Text:L2-CN" Name="Text:L2-CN"/>\n'
                ),
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("| 版本 | 4.0 |", md)
            self.assertIn("| 发布日期 | 2026年10月9日 |", md)

    def test_paragraph_with_anchored_table_keeps_its_own_text(self):
        """A callout table anchored inside a paragraph must not swallow the
        paragraph's own text."""
        import tempfile

        def _cell(name, text):
            return (
                f'<Cell Self="c{name}" Name="{name}" RowSpan="1" ColumnSpan="1">'
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
                f"<CharacterStyleRange><Content>{text}</Content></CharacterStyleRange>"
                "</ParagraphStyleRange></Cell>"
            )

        table = (
            '<Table Self="t1">'
            '<Row Self="r0" Name="0"/><Row Self="r1" Name="1"/>'
            '<Column Self="co0" Name="0"/><Column Self="co1" Name="1"/>'
            + _cell("0:0", "危害") + _cell("1:0", "说明")
            + _cell("0:1", "夹手") + _cell("1:1", "请勿将手置于仓门之间。")
            + "</Table>"
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            "<CharacterStyleRange><Content>操作</Content></CharacterStyleRange></ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L2-CN">'
            "<CharacterStyleRange><Content>此时，试剂仓中的托盘进行初始化。</Content><Br/></CharacterStyleRange>"
            f"<CharacterStyleRange>{table}</CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=(
                    '    <ParagraphStyle Self="ParagraphStyle/Heading1" Name="Heading 1"/>\n'
                    '    <ParagraphStyle Self="ParagraphStyle/Text:L2-CN" Name="Text:L2-CN"/>\n'
                ),
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("此时，试剂仓中的托盘进行初始化。", md)
            self.assertIn("| 危害 | 说明 |", md)

    def test_first_page_body_br_becomes_separate_paragraphs(self):
        """关于说明书 uses one paragraph style with <Br/> between logical paras."""
        import tempfile

        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Title:Title in first page-CN">'
            "<CharacterStyleRange><Content>关于说明书</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Text in first page-CN">'
            "<CharacterStyleRange><Content>本说明书适用于DNBSEQ-E25RS高通量测序试剂套装。</Content></CharacterStyleRange>"
            "<Br/>"
            "<CharacterStyleRange><Content>本说明书的读者为终端用户。</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=(
                    '    <ParagraphStyle Self="ParagraphStyle/Title:Title in first page-CN" Name="Title:Title in first page-CN"/>\n'
                    '    <ParagraphStyle Self="ParagraphStyle/Text:Text in first page-CN" Name="Text:Text in first page-CN"/>\n'
                ),
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("本说明书适用于DNBSEQ-E25RS高通量测序试剂套装。", md)
        self.assertIn("本说明书的读者为终端用户。", md)
        self.assertNotIn(
            "本说明书适用于DNBSEQ-E25RS高通量测序试剂套装。 本说明书的读者为终端用户。",
            md,
        )
        xml = _content_to_dita_xml(
            "关于说明书", md.split("# 关于说明书", 1)[-1], "concept", "DTC041001", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn("<p>本说明书适用于DNBSEQ-E25RS高通量测序试剂套装。</p>", xml)
        self.assertIn("<p>本说明书的读者为终端用户。</p>", xml)

    def test_table_cell_bulleted_list_becomes_ul(self):
        """版本记录修订摘要 uses Table:Bulleted list with <Br/> between items."""
        import tempfile

        def _cell(name, style, *runs):
            inner = "".join(
                f"<CharacterStyleRange><Content>{text}</Content></CharacterStyleRange>"
                if text != "<Br/>"
                else "<Br/>"
                for text in runs
            )
            return (
                f'<Cell Self="c{name}" Name="{name}" RowSpan="1" ColumnSpan="1">'
                f'<ParagraphStyleRange AppliedParagraphStyle="{style}">'
                f"{inner}</ParagraphStyleRange></Cell>"
            )

        table = (
            '<Table Self="t1" HeaderRowCount="1">'
            '<Row Self="r0" Name="0"/><Row Self="r1" Name="1"/>'
            '<Column Self="co0" Name="0"/><Column Self="co1" Name="1"/><Column Self="co2" Name="2"/>'
            + _cell("0:0", "ParagraphStyle/Table:Table heading-CN", "版本")
            + _cell("1:0", "ParagraphStyle/Table:Table heading-CN", "发布日期")
            + _cell("2:0", "ParagraphStyle/Table:Table heading-CN", "修订内容摘要")
            + _cell("0:1", "ParagraphStyle/Table:Single sentence-CN", "8.0")
            + _cell("1:1", "ParagraphStyle/Table:Single sentence-CN", "2026年10月9日")
            + _cell(
                "2:1",
                "ParagraphStyle/Table:Bulleted list-L1-CN",
                "载片运输温度由10 ℃~25 ℃ 改为2 ℃~25 ℃",
                "<Br/>",
                "仪器操作描述优化",
            )
            + "</Table>"
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
            "<CharacterStyleRange><Content>版本记录</Content></CharacterStyleRange></ParagraphStyleRange>"
            + table
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=(
                    '    <ParagraphStyle Self="ParagraphStyle/Heading1" Name="Heading 1"/>\n'
                    '    <ParagraphStyle Self="ParagraphStyle/Table:Table heading-CN" Name="Table:Table heading-CN"/>\n'
                    '    <ParagraphStyle Self="ParagraphStyle/Table:Single sentence-CN" Name="Table:Single sentence-CN"/>\n'
                    '    <ParagraphStyle Self="ParagraphStyle/Table:Bulleted list-L1-CN" Name="Table:Bulleted list-L1-CN">\n'
                    "      <Properties><BulletsAndNumberingListType>BulletList</BulletsAndNumberingListType></Properties>\n"
                    "    </ParagraphStyle>\n"
                ),
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn(
            "[[UL]]载片运输温度由10 ℃~25 ℃ 改为2 ℃~25 ℃[[LI]]仪器操作描述优化[[/UL]]",
            md,
        )
        xml = _content_to_dita_xml(
            "版本记录", md.split("# 版本记录", 1)[-1], "concept", "DTC041002", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn(
            "<entry><ul><li><p>载片运输温度由10 ℃~25 ℃ 改为2 ℃~25 ℃</p></li><li><p>仪器操作描述优化</p></li></ul></entry>",
            xml,
        )

    def test_running_header_only_story_is_dropped(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual.idml"
            _write_idml_package(
                idml_path,
                story_files={
                    "Story_body.xml": _idml_story(
                        '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Heading1">'
                        "<CharacterStyleRange><Content>介绍</Content></CharacterStyleRange>"
                        "</ParagraphStyleRange>",
                        self_id="body",
                    ),
                    "Story_head.xml": _idml_story(
                        '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/$ID/NormalParagraphStyle">'
                        "<CharacterStyleRange><Content>内部资料</Content></CharacterStyleRange>"
                        "</ParagraphStyleRange>",
                        self_id="head",
                    ),
                },
                spread_bodies=(
                    '    <TextFrame Self="tf1" ParentStory="body" ItemTransform="1 0 0 1 20 60"/>\n'
                    '    <TextFrame Self="tf2" ParentStory="head" ItemTransform="1 0 0 1 20 10"/>'
                ),
            )
            md = _idml_to_markdown(str(idml_path))
            self.assertIn("# 介绍", md)
            self.assertNotIn("内部资料", md)

    def test_two_row_table_header_stays_in_thead(self):
        """HeaderRowCount=2 must keep both rows in <thead>, not leak row 1."""
        import xml.etree.ElementTree as ET

        def cell(name, text, rowspan=1, colspan=1):
            return (
                f'<Cell Name="{name}" RowSpan="{rowspan}" ColumnSpan="{colspan}">'
                '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table body">'
                f"<CharacterStyleRange><Content>{text}</Content></CharacterStyleRange>"
                "</ParagraphStyleRange></Cell>"
            )

        table = (
            '<Table Self="t1" HeaderRowCount="2" BodyRowCount="1" ColumnCount="3">'
            + cell("0:0", "型号", rowspan=2)
            + cell("1:0", "解冻方式", colspan=2)
            + cell("1:1", "2 ℃~8 ℃冰箱（h）")
            + cell("2:1", "15 ℃~25 ℃室温（h）")
            + cell("0:2", "FCL SE100")
            + cell("1:2", "6")
            + cell("2:2", "3.5~4.5")
            + "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertEqual(lines[0], "[[THEAD:2]]")
        xml = _content_to_dita_xml(
            "试剂槽解冻时间",
            "\n".join(lines),
            "concept",
            "DTC041230",
            "zh-CN",
            topic_kind="concept",
        )
        thead = xml.split("<thead>", 1)[1].split("</thead>", 1)[0]
        tbody = xml.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        self.assertEqual(thead.count("<row>"), 2)
        self.assertIn('morerows="1"', thead)
        self.assertIn("2 ℃~8 ℃冰箱", thead)
        self.assertNotIn("2 ℃~8 ℃冰箱", tbody)

    def _idml_table_cell(self, name, text, rowspan=1, colspan=1):
        return (
            f'<Cell Name="{name}" RowSpan="{rowspan}" ColumnSpan="{colspan}">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table body">'
            f"<CharacterStyleRange><Content>{text}</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
        )

    def test_idml_key_value_table_without_headerrowcount_has_no_thead(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="2" ColumnCount="2">'
            + self._idml_table_cell("0:0", "Name")
            + self._idml_table_cell("1:0", "Latvia MGI Tech, SIA")
            + self._idml_table_cell("0:1", "Address")
            + self._idml_table_cell("1:1", "Lidostas parks, Marupes nov., LV-2167")
            + "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertIn("[[THEAD:0]]", "\n".join(lines))
        xml = _content_to_dita_xml(
            "European representative information",
            "\n".join(lines),
            "concept",
            "DTC041017",
            "en-US",
            topic_kind="concept",
        )
        self.assertNotIn("<thead>", xml)

    def test_idml_unmarked_column_header_row_becomes_thead(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="3" ColumnCount="4">'
            + self._idml_table_cell("0:0", "Performance requirement", rowspan=3)
            + self._idml_table_cell("1:0", "Experiment")
            + self._idml_table_cell("2:0", "Accuracy rate")
            + self._idml_table_cell("3:0", "Precision rate")
            + self._idml_table_cell("1:1", "Accuracy: Based on the default operation")
            + self._idml_table_cell("2:1", "99.77%")
            + self._idml_table_cell("3:1", "0.06%")
            + self._idml_table_cell("1:2", "Repetition: In at least 3 times experiments")
            + "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertIn("[[THEAD:0]]", "\n".join(lines))
        xml = _content_to_dita_xml(
            "Performance specifications",
            "\n".join(lines),
            "concept",
            "DTC041018",
            "en-US",
            topic_kind="concept",
        )
        self.assertNotIn("<thead>", xml)
        self.assertIn("Experiment", xml)
        self.assertIn("Accuracy rate", xml)
        self.assertIn('morerows="2"', xml)
        self.assertIn('vf:bgcolor="#C0C0C0"', xml)

    def test_idml_two_column_label_header_without_headerrowcount_becomes_thead(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="2" ColumnCount="2">'
            + self._idml_table_cell("0:0", "Item")
            + self._idml_table_cell("1:0", "Description")
            + self._idml_table_cell("0:1", "Buffer")
            + self._idml_table_cell("1:1", "10 uL")
            + "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertNotIn("[[THEAD:0]]", "\n".join(lines))
        xml = _content_to_dita_xml(
            "Reagents",
            "\n".join(lines),
            "concept",
            "DTC041019",
            "en-US",
            topic_kind="concept",
        )
        thead = xml.split("<thead>")[1].split("</thead>")[0]
        self.assertIn("Item", thead)
        self.assertIn("Description", thead)

    def test_table_cell_icon_keeps_inline_position(self):
        """An icon inside a table cell must not disappear during conversion."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Cell Name="0:0"><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table heading">'
            "<CharacterStyleRange><Content>项目</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="1:0"><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table heading">'
            "<CharacterStyleRange><Content>说明</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="0:1"><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table body">'
            "<CharacterStyleRange><Content>点击</Content>"
            '<Link LinkResourceURI="file:C:/doc/Links/icon_emergencystop.ai"/>'
            "<Content>可提前终止测序。</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="1:1"><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table body">'
            "<CharacterStyleRange><Content>说明文字</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        resolver = lambda uri: "image/icon_emergencystop.svg"
        lines = _idml_table_to_markdown(ET.fromstring(table), None, resolver)
        self.assertIn(
            "![icon_emergencystop.svg](<image/icon_emergencystop.svg>)",
            "\n".join(lines),
        )
        xml = _content_to_dita_xml(
            "测序",
            "\n".join(lines),
            "concept",
            "DTC041031",
            "zh-CN",
            topic_kind="concept",
        )
        entry = xml.split("点击", 1)[1]
        self.assertTrue(
            entry.startswith(
                '<image href="image/icon_emergencystop.svg"></image>可提前终止测序。'
            )
        )

    def test_sentence_list_callout_becomes_note_ul(self):
        """A "sentence list" callout body is a ul inside the note."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="1" ColumnCount="2">'
            '<Cell Name="0:0"><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Symbols-CN">'
            '<CharacterStyleRange><Link LinkResourceURI="file:C:/doc/Links/icon_noteCH.ai"/>'
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="1:0"><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence list-CN">'
            "<CharacterStyleRange><Content>第一条提示。</Content><Br/>"
            "<Content>第二条提示。</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        self.assertIn("| - 第一条提示。 |", lines)
        self.assertIn("| - 第二条提示。 |", lines)
        xml = _content_to_dita_xml(
            "提示",
            "\n".join(lines),
            "concept",
            "DTC041231",
            "zh-CN",
            topic_kind="concept",
        )
        note = xml.split('<note type="tip">', 1)[1].split("</note>", 1)[0]
        self.assertEqual(note.count("<li>"), 2)
        self.assertIn("<ul>", note)

    def test_nested_list_levels_are_preserved(self):
        """Level 3 bullets and level 4 steps nest under the parent step."""
        md = (
            "操作步骤如下：\n\n"
            "[[LVL:2]]1. 确认方案无误后，点击进入下一步。\n\n"
            "[[LVL:3]]- 如需退出测序，执行如下操作：\n\n"
            "[[LVL:4]]1. 点击确定。\n\n"
            "[[LVL:4]]1. 点击下一步。\n\n"
            "[[LVL:3]]- 如需继续测序，点击取消。\n"
        )
        xml = _content_to_dita_xml(
            "选择测序方案", md, "task", "DTO041232", "zh-CN", topic_kind="task"
        )
        step_start = xml.index("确认方案无误后")
        sub_bullet = xml.index("<ul>", step_start)
        sub_step = xml.index("<ol>", sub_bullet)
        next_bullet = xml.index("如需继续测序", sub_bullet)
        self.assertLess(step_start, sub_bullet)
        self.assertLess(sub_bullet, sub_step)
        self.assertLess(sub_step, next_bullet)
        self.assertEqual(xml.count("</ol>"), 2)
        self.assertEqual(xml.count("</ul>"), 1)

    def test_non_list_status_icon_stays_inline(self):
        """A status icon inside a prose paragraph stays in its sentence."""
        import xml.etree.ElementTree as ET

        body = (
            '<Story><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L3-CN">'
            '<CharacterStyleRange><Content>如自检失败，点击</Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/icon width">'
            '<Link LinkResourceURI="file:C:/doc/Links/icon_status sequencing_1_1.ai"/>'
            "</CharacterStyleRange>"
            '<CharacterStyleRange><Content>重试。多次自检失败，请联系技术支持。</Content>'
            "</CharacterStyleRange></ParagraphStyleRange></Story>"
        )
        blocks = []
        _idml_walk(
            ET.fromstring(body),
            {},
            {},
            blocks,
            image_resolver=lambda uri: "image/icon_status_sequencing_1_1.svg",
        )
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["kind"], "para")
        self.assertIn(
            "点击![icon_status_sequencing_1_1.svg](<image/icon_status_sequencing_1_1.svg>)重试。",
            blocks[0]["text"],
        )

    def test_level_marker_does_not_hide_numbered_steps(self):
        """A [[LVL:n]] prefix must still let the section be typed as a task."""
        content = "操作步骤如下：\n\n[[LVL:2]]1. 点击确定。\n\n[[LVL:2]]1. 点击下一步。\n"
        self.assertEqual(_section_dita_type("选择测序方案", content), "task")

    def test_list_body_paragraph_stays_inside_parent_item(self):
        """A formula paragraph after nested bullets hangs on the parent li."""
        md = (
            "[[LVL:2]]- 文库浓度要求\n\n"
            "[[LVL:3]]- 对于MGI接头文库，要求初始dsDNA文库浓度不小于2 fmol/µL。\n\n"
            "ng与fmol换算公式如下：\n\n"
            "![formula.svg](image/formula.svg)\n\n"
            "330为碱基平均分子量。\n\n"
            "[[LVL:2]]- 文库量要求\n"
        )
        xml = _content_to_dita_xml(
            "文库浓度及所需量的要求", md, "concept", "DTC041016", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        conc_li = xml.split("文库浓度要求", 1)[1].split("文库量要求", 1)[0]
        self.assertIn("<ul>", conc_li)
        self.assertIn("对于MGI接头文库", conc_li)
        self.assertIn("<p>ng与fmol换算公式如下：</p>", conc_li)
        self.assertIn('<image href="image/formula.svg"', conc_li)
        self.assertIn("<p>330为碱基平均分子量。</p>", conc_li)
        formula_pos = conc_li.index("ng与fmol换算公式如下")
        nested_close = conc_li.index("</ul>")
        self.assertLess(nested_close, formula_pos)
        self.assertNotIn("ng与fmol换算公式如下", xml.rsplit("</ul>", 1)[-1])

    def test_xref_link_text_omits_section_number(self):
        """Resolved xref is empty; cms:title drops 9.1 numbering."""
        xml = _content_to_dita_xml(
            "测定DNB浓度",
            "否则，参考[[XREF:9.1DNB浓度不合格#30]]。\n",
            "concept",
            "DTC041021",
            "zh-CN",
            topic_kind="concept",
            source_format="idml",
            xref_map={"DNB浓度不合格": "DTO041034"},
        )
        self.assertIn(
            '<xref href="DTO041034.dita" cms:title="DNB浓度不合格"/>',
            xml,
        )
        self.assertNotIn("9.1", xml)
        self.assertNotIn("第30 页", xml)

    def test_xref_link_text_spaces_alnum_before_cjk(self):
        """cms:title keeps the compact title; unresolved xrefs stay empty."""
        xml = _content_to_dita_xml(
            "DNB浓度不合格",
            "当DNB浓度不符合[[XREF:测定DNB浓度#12]]的要求时。\n",
            "task",
            "DTO041034",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
            xref_map={"测定DNB浓度": "DTC041021"},
        )
        self.assertIn(
            '<xref href="DTC041021.dita" cms:title="测定DNB浓度"/>',
            xml,
        )
        self.assertNotIn("第12 页测定DNB 浓度", xml)

        unresolved = _content_to_dita_xml(
            "DNB浓度不合格",
            "当DNB浓度不符合[[XREF:测定DNB浓度#12]]的要求时。\n",
            "task",
            "DTO041034",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
            xref_map={},
        )
        self.assertIn(
            '<xref cms:title="测定DNB浓度"/>',
            unresolved,
        )
        self.assertNotIn("第12 页", unresolved)

    def test_list_body_paragraph_stays_before_note_and_figure(self):
        """A step continuation paragraph stays ahead of the following note/fig."""
        md = (
            "[[LVL:2]]1. 用扫码枪扫描测序载片塑料包装上的二维码。\n\n"
            "如扫码失败，可点击文本框，用弹出的软键盘手动输入信息。\n\n"
            "| [[NOTE:warning]] |\n| :--- |\n| 载片装载完成后，请及时进行测序。 |\n\n"
            "![screen.svg](image/screen.svg)\n\n"
            "[[LVL:2]]1. 下一步。\n"
        )
        xml = _content_to_dita_xml(
            "装载载片", md, "task", "DTO041027", "zh-CN",
            topic_kind="task", source_format="idml",
        )
        first_li = xml.split("<li>", 1)[1].split("</li>", 1)[0]
        para_pos = first_li.index("如扫码失败")
        note_pos = first_li.index('<note type="warning">')
        fig_pos = first_li.index("screen.svg")
        self.assertLess(para_pos, note_pos)
        self.assertLess(note_pos, fig_pos)

    def test_list_body_paragraph_stays_before_nested_list(self):
        """A continuation paragraph before nested bullets stays ahead of them."""
        md = (
            "[[LVL:2]]1. 确认方案无误后，点击进入下一步。\n\n"
            "如点击图标，界面出现提示信息。\n\n"
            "[[LVL:3]]- 如需退出测序，执行如下操作：\n\n"
            "[[LVL:3]]- 如需继续测序，点击取消。\n"
        )
        xml = _content_to_dita_xml(
            "回顾参数", md, "task", "DTO041026", "zh-CN",
            topic_kind="task", source_format="idml",
        )
        first_li = xml.split("<li>", 1)[1].rsplit("</li>", 1)[0]
        self.assertLess(first_li.index("如点击图标"), first_li.index("<ul>"))

    def test_note_after_parent_continuation_stays_on_parent(self):
        """Notes after a parent-level paragraph hang on the parent, not the nested li."""
        md = (
            "[[LVL:2]]- 若未生成报告，请根据提示信息处理。\n\n"
            "[[LVL:3]]- 若为设备问题，请联系技术支持。\n\n"
            "[[LVL:3]]- 若因用户操作不当，请重新测序。\n\n"
            "如下界面显示后，测序完成。\n\n"
            "| [[NOTE:warning]] |\n| :--- |\n| 请勿将手伸入仓门。 |\n"
        )
        xml = _content_to_dita_xml(
            "测序完成", md, "concept", "DTC041030", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        parent = xml.split("若未生成报告", 1)[1]
        nested_li = parent.split("若因用户操作不当", 1)[1].split("</li>", 1)[0]
        self.assertNotIn('<note type="warning">', nested_li)
        self.assertLess(parent.index("</ul>"), parent.index("如下界面显示后"))
        self.assertLess(parent.index("如下界面显示后"), parent.index('<note type="warning">'))

    def test_idml_body_level_paragraph_hangs_on_nearest_item(self):
        """Text:L4 intro and the following figure stay on the nested L3 item."""
        md = (
            "[[LVL:2]]1. 填写DNB样本信息。\n\n"
            "可通过以下方式录入样本信息：\n\n"
            "[[LVL:3]]- 自动生成样本编号\n\n"
            "[[LVL:4]][[KEEP]]执行如下操作：\n\n"
            "[[LVL:4]]1. 选择自动生成样本编号，点击新建弹出对话框。\n\n"
            "![screen.svg](image/screen.svg)\n\n"
            "[[FIGCAP]]选择自动生成样本编号\n\n"
            "[[LVL:3]]- 表格导入样本编号\n"
        )
        xml = _content_to_dita_xml(
            "录入样本信息", md, "task", "DTO041088", "zh-CN",
            topic_kind="task", source_format="idml",
        )
        auto = xml.split("自动生成样本编号", 1)[1].split("表格导入样本编号", 1)[0]
        self.assertIn("执行如下操作", auto)
        self.assertLess(auto.index("执行如下操作"), auto.index("<ol>"))
        first_step = auto.split("<ol>", 1)[1].split("</li>", 1)[0]
        self.assertIn("screen.svg", first_step)
        self.assertIn("选择自动生成样本编号", first_step)
        after_nested = xml.split("表格导入样本编号", 1)[1]
        self.assertNotIn("执行如下操作", after_nested)

    def test_levelled_body_after_nested_list_hangs_on_parent(self):
        """Text:L3 after Level 3 bullets belongs after the nested ul."""
        md = (
            "[[LVL:2]]1. Perform one of the following operations:\n\n"
            "[[LVL:3]]- Tap Log, select Maintenance > Self-test.\n\n"
            "[[LVL:3]]- Tap Log, select Shut down > Restart.\n\n"
            "[[LVL:3]]If the problems still persist, contact the technical support for help.\n"
        )
        xml = _content_to_dita_xml(
            "Self-test", md, "task", "DTO041235", "en-US",
            topic_kind="task", source_format="idml",
        )
        parent = xml.split("Perform one of the following", 1)[1]
        nested_last = parent.split("Shut down", 1)[1].split("</li>", 1)[0]
        self.assertNotIn("If the problems still persist", nested_last)
        self.assertLess(parent.index("</ul>"), parent.index("If the problems still persist"))

    def test_idml_superscript_character_style_becomes_sup(self):
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/Body" Name="Body Text"/>\n'
            '    <CharacterStyle Self="CharacterStyle/Superscript" Name="Superscript"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Body">'
            '<CharacterStyleRange><Content>Qubit </Content></CharacterStyleRange>'
            '<CharacterStyleRange AppliedCharacterStyle="CharacterStyle/Superscript">'
            "<Content>TM</Content></CharacterStyleRange>"
            '<CharacterStyleRange><Content> kit.</Content></CharacterStyleRange>'
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_sup.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[SUP]]TM[[/SUP]]", md)
        xml = _content_to_dita_xml("Kit", md, "concept", "DTO041401", "en-US", topic_kind="concept")
        self.assertIn("Qubit <sup>TM</sup> kit.", xml)

    def test_idml_list_parent_is_not_promoted_to_heading(self):
        markdown = (
            "# Required concentration and volume of library\n\n"
            "[[LVL:2]]- Required concentration\n\n"
            "[[LVL:3]]- For the library with MGI adapter, keep 2 fmol/μL.\n\n"
            "[[LVL:2]]- Required volume of library\n"
        )
        sections = _postprocess_section_tree(
            _reshape_docx_sections(_parse_md_sections(markdown))
        )
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["title"], "Required concentration and volume of library")
        self.assertEqual(sections[0]["sections"], [])
        xml = _content_to_dita_xml(
            sections[0]["title"], sections[0]["content"], "concept", "DTO041402",
            "en-US", topic_kind="concept", source_format="idml",
        )
        self.assertIn("<li><p>Required concentration</p>", xml)
        self.assertIn("<li><p>Required volume of library</p>", xml)
        self.assertNotIn("<title id=\"title_DTO041402\">- Required concentration</title>", xml)

    def test_idml_cell_fill_colors_become_bgcolor(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c0" Name="0:0" '
            'AppliedCellStyle="CellStyle/Table heading-with frames-vertical">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>Component</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0" '
            'AppliedCellStyle="CellStyle/Table heading-with frames-vertical">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>Volume</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c2" Name="0:1" '
            'AppliedCellStyle="CellStyle/Table heading-with frames-vertical">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>Total volume</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c3" Name="1:1" FillColor="Color/C=0 M=100 Y=100 K=0">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>100 μL</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        joined = "\n".join(lines)
        self.assertIn("[[BG:#C0C0C0]]Total volume", joined)
        self.assertIn("[[BG:#FF0000]]100 μL", joined)
        self.assertNotIn("[[BG:#C0C0C0]]Component", joined)
        self.assertNotIn("[[BG:#C0C0C0]]Volume", joined)
        xml = _content_to_dita_xml(
            "Mix", "\n".join(lines), "concept", "DTO041403", "en-US",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn('vf:bgcolor="#C0C0C0"', xml)
        self.assertIn('vf:bgcolor="#FF0000"', xml)
        self.assertIn("Total volume", xml)
        thead = xml.split("<thead>")[1].split("</thead>")[0]
        self.assertNotIn("vf:bgcolor", thead)

    def test_inferred_header_row_drops_bgcolor(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="2" ColumnCount="3">'
            '<Cell Name="0:0" AppliedCellStyle="CellStyle/Table heading-with frames-vertical">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>Experiment</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="1:0" AppliedCellStyle="CellStyle/Table heading-with frames-vertical">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>Accuracy rate</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="2:0" AppliedCellStyle="CellStyle/Table heading-with frames-vertical">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>Precision rate</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="0:1"><ParagraphStyleRange><CharacterStyleRange>'
            "<Content>Accuracy: Based on the default operation</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="1:1"><ParagraphStyleRange><CharacterStyleRange>'
            "<Content>99.77%</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Name="2:1"><ParagraphStyleRange><CharacterStyleRange>'
            "<Content>0.06%</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        joined = "\n".join(lines)
        self.assertNotIn("[[BG:#C0C0C0]]Experiment", joined)
        xml = _content_to_dita_xml(
            "Performance specifications",
            "\n".join(lines),
            "concept",
            "DTO041236",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        thead = xml.split("<thead>")[1].split("</thead>")[0]
        self.assertIn("Experiment", thead)
        self.assertNotIn("vf:bgcolor", thead)

    def test_cell_list_continuation_joins_previous_item(self):
        md = _idml_cell_markdown([
            ("20% to 80%", "ul"),
            ("(no condensation)", None),
            ("Non-condensing", "ul"),
        ])
        self.assertTrue(md.startswith("[[UL]]"))
        self.assertTrue(md.endswith("[[/UL]]"))
        self.assertIn("20% to 80% (no condensation)", md)
        self.assertIn("[[LI]]Non-condensing", md)

    def test_idml_filled_single_sentence_stays_table(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="1" ColumnCount="1">'
            '<Cell Self="c0" Name="0:0" FillColor="Color/C=0 M=100 Y=100 K=0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Single sentence-EN-RUO">'
            "<CharacterStyleRange><Content>"
            "MGI intends to provide this product solely for research use."
            "</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        joined = "\n".join(lines)
        self.assertNotIn("[[NOTE:", joined)
        self.assertIn("[[BG:#FF0000]]", joined)
        xml = _content_to_dita_xml(
            "About", "\n".join(lines), "concept", "DTO041404", "en-US",
            topic_kind="concept", source_format="idml",
        )
        self.assertNotIn("<note", xml)
        self.assertIn('vf:bgcolor="#FF0000"', xml)
        self.assertIn("solely for research use", xml)

    def test_idml_ruo_bar_without_cell_fillcolor_stays_table(self):
        """618 RUO bar: cell style is None; red fill lives on the table style."""
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="1" ColumnCount="1" '
            'AppliedTableStyle="TableStyle/Research use only">'
            '<Cell Self="c0" Name="0:0" AppliedCellStyle="CellStyle/$ID/[None]">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Single sentence-EN-RUO">'
            "<CharacterStyleRange><Content>"
            "MGI intends to provide this product solely for research use."
            "</Content></CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        cell_fills = {
            "Warning icon-RUO": "Color/C=0 M=100 Y=100 K=0",
            "Warning text-RUO": "Color/C=0 M=100 Y=100 K=0",
        }
        table_styles = {
            "Research use only": {
                "left": "Warning icon-RUO",
                "right": "Warning text-RUO",
                "body": "",
            }
        }
        lines = _idml_table_to_markdown(
            ET.fromstring(table), cell_fills=cell_fills, table_styles=table_styles
        )
        joined = "\n".join(lines)
        self.assertNotIn("[[NOTE:", joined)
        self.assertIn("[[BG:#FF0000]]", joined)
        xml = _content_to_dita_xml(
            "About", "\n".join(lines), "concept", "DTO041406", "en-US",
            topic_kind="concept", source_format="idml",
        )
        self.assertNotIn("<note", xml)
        self.assertIn('vf:bgcolor="#FF0000"', xml)
        self.assertIn("solely for research use", xml)

    def test_uicontrol_adjacent_spaces_are_stripped(self):
        xml = _content_to_dita_xml(
            "Run",
            "Tap [[UI]]Login[[/UI]] to continue.",
            "task",
            "DTO041405",
            "en-US",
            topic_kind="task",
            source_format="idml",
        )
        self.assertIn("Tap<uicontrol>Login</uicontrol>to continue.", xml)

    def test_english_word_uicontrol_keeps_adjacent_spaces(self):
        xml = _content_to_dita_xml(
            "Run",
            "Tap [[UI]]Login[[/UI]] to continue.",
            "task",
            "DTO041406",
            "en-US",
            topic_kind="task",
            source_format="docx",
        )
        self.assertIn("Tap <uicontrol>Login</uicontrol> to continue.", xml)

    def test_idml_introductory_sentence_gets_keep_outputclass(self):
        import tempfile

        styles = (
            '    <ParagraphStyle Self="ParagraphStyle/Intro" '
            'Name="Text:Introductory sentence in chap. 1st-EN"/>\n'
        )
        body = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Intro">'
            "<CharacterStyleRange><Content>"
            "This chapter describes library loading."
            "</Content></CharacterStyleRange>"
            "</ParagraphStyleRange>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            idml_path = Path(tmpdir) / "manual_keep.idml"
            _write_idml_package(
                idml_path,
                story_files={"Story_u1.xml": _idml_story(body)},
                spread_bodies='    <TextFrame Self="tf1" ParentStory="s" ItemTransform="1 0 0 1 20 60"/>',
                styles_body=styles,
            )
            md = _idml_to_markdown(str(idml_path))
        self.assertIn("[[KEEP]]This chapter describes library loading.", md)
        xml = _content_to_dita_xml(
            "Loading", md, "concept", "DTO041406", "en-US", topic_kind="concept"
        )
        self.assertIn(
            '<p outputclass="keep">This chapter describes library loading.</p>',
            xml,
        )


class NativeMarkdownToDitaTest(unittest.TestCase):
    def test_headingless_markdown_becomes_one_section(self):
        sections = _parse_content("md", None, "试剂使用前请平衡至室温。\n\n请勿反复冻融。")
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["title"], "文档")
        self.assertIn("试剂使用前请平衡至室温。", sections[0]["content"])

    def test_preamble_before_first_heading_is_kept(self):
        md = "本手册说明仪器操作。\n\n# 装载试剂\n\n将试剂取出。\n"
        sections = _parse_content("md", None, md)
        self.assertEqual(sections[0]["title"], "正文")
        self.assertIn("本手册说明仪器操作。", sections[0]["content"])
        self.assertEqual(sections[1]["title"], "装载试剂")

    def test_setext_and_yaml_title(self):
        md = "---\ntitle: Yellow 16 用户手册\n---\n\n操作说明\n======\n\n第一步。\n"
        sections = _parse_content("md", None, md)
        self.assertEqual(sections[0]["title"], "操作说明")
        self.assertIn("第一步。", sections[0]["content"])

    def test_yaml_title_used_when_document_has_no_heading(self):
        md = "---\ntitle: 产品简介\n---\n\n这是正文。\n"
        sections = _parse_content("md", None, md)
        self.assertEqual(sections[0]["title"], "产品简介")
        self.assertIn("这是正文。", sections[0]["content"])

    def test_native_bold_italic_code_and_link(self):
        md = "点击 **确定** 后查看 *结果*，命令为 `dnb seq`，详见 [手册](https://example.com/manual)。"
        xml = _content_to_dita_xml(
            "操作", md, "concept", "DTC041301", "zh-CN",
            topic_kind="concept", source_format="md",
        )
        self.assertIn("<b>确定</b>", xml)
        self.assertIn("<i>结果</i>", xml)
        self.assertIn("dnb seq", xml)
        self.assertNotIn("<codeph>", xml)
        self.assertIn(
            '<xref href="https://example.com/manual" scope="external" format="html">手册</xref>',
            xml,
        )

    def test_file_format_inline_code_becomes_italic(self):
        md = "输入支持 `.fq` 或 `.fq.gz`，输出为 `.arc`，命令为 `zarc -c`。"
        xml = _content_to_dita_xml(
            "压缩", md, "concept", "DTC041320", "zh-CN",
            topic_kind="concept", source_format="md",
        )
        self.assertIn("<i>.fq</i>", xml)
        self.assertIn("<i>.fq.gz</i>", xml)
        self.assertIn("<i>.arc</i>", xml)
        self.assertIn("zarc -c", xml)
        self.assertNotIn("<codeph>", xml)

    def test_plain_file_format_token_becomes_italic(self):
        xml = _content_to_dita_xml(
            "参数", "输出文件名称（.arc后缀）\n", "concept", "DTC041321", "zh-CN",
            topic_kind="concept", source_format="md",
        )
        self.assertIn("<i>.arc</i>后缀", xml)
        self.assertNotIn("<codeph>", xml)

    def test_blockquote_note_becomes_caution(self):
        xml = _content_to_dita_xml(
            "准备",
            "> **注意：** 请先平衡试剂。\n",
            "concept",
            "DTC041302",
            "zh-CN",
            topic_kind="concept",
            source_format="md",
        )
        self.assertIn('<note type="caution">', xml)
        self.assertIn("请先平衡试剂。", xml)

    def test_fenced_code_becomes_codeblock(self):
        md = "示例：\n\n```python\nprint(1)\nprint(2)\n```\n"
        xml = _content_to_dita_xml(
            "示例", md, "concept", "DTC041303", "zh-CN",
            topic_kind="concept", source_format="md",
        )
        self.assertIn('<codeblock outputclass="python" xml:space="preserve">', xml)
        self.assertIn("print(1)", xml)
        self.assertIn("print(2)", xml)
        self.assertNotIn("<b>", xml.split("<codeblock", 1)[1].split("</codeblock>", 1)[0])

    def test_indented_nested_list_stays_nested(self):
        md = (
            "1. 确认方案。\n"
            "   - 如需退出，点击取消。\n"
            "   - 如需继续，点击确定。\n"
            "2. 开始测序。\n"
        )
        xml = _content_to_dita_xml(
            "回顾参数", md, "task", "DTO041304", "zh-CN",
            topic_kind="task", source_format="md",
        )
        self.assertIn("<ul>", xml)
        self.assertLess(xml.index("<ol>"), xml.index("<ul>"))
        self.assertLess(xml.index("如需退出"), xml.index("</ol>"))
        self.assertGreater(xml.index("</ul>"), xml.index("如需退出"))
        self.assertLess(xml.index("</ul>"), xml.rindex("</ol>"))
        self.assertLess(xml.index("如需退出"), xml.index("开始测序。"))

    def test_horizontal_rule_is_dropped(self):
        xml = _content_to_dita_xml(
            "说明",
            "上一段。\n\n---\n\n下一段。\n",
            "concept",
            "DTC041305",
            "zh-CN",
            topic_kind="concept",
            source_format="md",
        )
        self.assertIn("上一段。", xml)
        self.assertIn("下一段。", xml)
        self.assertNotIn("<p>---</p>", xml)

    def test_normalize_skips_fenced_bold(self):
        md = "```\n**not bold**\n```\n"
        normalized = _normalize_native_markdown(md)
        self.assertIn("**not bold**", normalized)
        self.assertNotIn("[[B]]", normalized)

    def test_indented_fenced_code_stays_codeblock(self):
        md = (
            "1. 执行安装命令\n"
            "   ```bash\n"
            "   cd /path/to/script_dir\n"
            "   bash zarc_install.sh -P /opt/\n"
            "   ```\n"
        )
        xml = _content_to_dita_xml(
            "安装步骤", md, "task", "DTO041306", "zh-CN",
            topic_kind="task", source_format="md",
        )
        self.assertIn('<codeblock outputclass="bash" xml:space="preserve">', xml)
        self.assertIn("bash zarc_install.sh -P /opt/", xml)
        self.assertNotIn("<p>cd /path/to/script_dir</p>", xml)
        self.assertNotIn("[[B]]", _normalize_native_markdown("   ```\n   **not bold**\n   ```\n"))

    def test_hash_comments_inside_fence_are_not_headings(self):
        md = (
            "## 压缩示例\n\n"
            "**使用自定义参考基因组**\n"
            "```bash\n"
            "# 先为自定义参考基因组建索引\n"
            "zarc -i -r /path/to/hg19.fa\n"
            "\n"
            "# 再进行压缩\n"
            "zarc -c -t 16 -1 sample.fq -r /path/to/hg19.fa -o sample.arc\n"
            "```\n"
        )
        sections = _parse_content("md", None, md)
        titles = [sec["title"] for sec in sections]
        self.assertEqual(titles, ["压缩示例"])
        xml = _content_to_dita_xml(
            "压缩示例", sections[0]["content"], "concept", "DTC041307", "zh-CN",
            topic_kind="concept", source_format="md",
        )
        self.assertIn("# 先为自定义参考基因组建索引", xml)
        self.assertIn("zarc -i -r /path/to/hg19.fa", xml)
        self.assertIn("zarc -c -t 16 -1 sample.fq", xml)

    def test_english_markdown_bold_stays_bold_in_steps(self):
        xml = _content_to_dita_xml(
            "Installation Steps",
            "1. **Place the installation script**\n   Copy `zarc_install.sh`.\n",
            "task",
            "DTO041308",
            "en-US",
            topic_kind="task",
            source_format="md",
        )
        self.assertIn("<b>Place the installation script</b>", xml)
        self.assertNotIn("<uicontrol>Place the installation script</uicontrol>", xml)

    def test_unindented_paragraph_closes_native_markdown_list(self):
        md = (
            "试用版限制如下：\n"
            "- 上限 15 TB\n"
            "- 有效期 90 天\n"
            "\n"
            "若已购买正式授权，请按以下步骤激活：\n"
            "\n"
            "1. 申请许可证文件\n"
        )
        xml = _content_to_dita_xml(
            "软件激活", md, "task", "DTO041309", "zh-CN",
            topic_kind="task", source_format="md",
        )
        last_li = xml.split("<ul>", 1)[1].split("</ul>", 1)[0]
        self.assertNotIn("若已购买正式授权", last_li)
        self.assertLess(xml.index("</ul>"), xml.index("若已购买正式授权"))
        self.assertLess(xml.index("若已购买正式授权"), xml.index("<ol>"))

    def test_indented_paragraph_stays_inside_native_markdown_list_item(self):
        md = (
            "1. **申请许可证文件**\n"
            "   联系技术支持。\n"
        )
        xml = _content_to_dita_xml(
            "软件激活", md, "task", "DTO041310", "zh-CN",
            topic_kind="task", source_format="md",
        )
        first_li = xml.split("<li>", 1)[1].split("</li>", 1)[0]
        self.assertIn("申请许可证文件", first_li)
        self.assertIn("联系技术支持。", first_li)

    def test_markdown_section_reference_becomes_xref(self):
        xml = _content_to_dita_xml(
            "常见问题",
            "手动安装对应依赖包（参见 3.2 节第 5 点）。\n",
            "concept",
            "DTC041311",
            "zh-CN",
            topic_kind="concept",
            source_format="md",
            xref_map={"3.2": "DTO041007", "DTO041007": "安装步骤"},
        )
        self.assertIn(
            '<xref href="DTO041007.dita" cms:title="安装步骤">安装步骤</xref>',
            xml,
        )
        self.assertIn("第 5 点", xml)

    def test_english_section_reference_becomes_xref(self):
        xml = _content_to_dita_xml(
            "FAQ",
            "Manually install the packages (see Section 3.2, step 5).\n",
            "concept",
            "DTC041312",
            "en-US",
            topic_kind="concept",
            source_format="md",
            xref_map={"3.2": "DTO041007", "DTO041007": "Installation steps"},
        )
        self.assertIn(
            '<xref href="DTO041007.dita" cms:title="Installation steps">Installation steps</xref>',
            xml,
        )
        self.assertIn("step 5", xml)


class VersionHistoryAndWideTableTest(unittest.TestCase):
    def test_kit_component_section_table_is_180mm(self):
        xml = _content_to_dita_xml(
            "试剂套装组分清单",
            "| 试剂盒信息 | 组分 | 规格及数量 | 储存温度 | 运输温度 | 有效期 |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
            "| 载片 | 测序载片 | 1 张 | 10 ℃ | 2 ℃ | 10 个月 |",
            "concept",
            "DTO041002",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('<table outputclass="180 mm">', xml)

    def test_version_history_column_table_is_transposed(self):
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<concept cms:title="版本记录" xmlns:cms="http://www.w3.org/ime/cms">'
            "<title>版本记录</title><conbody><table><tgroup cols=\"3\">"
            "<thead><row><entry>版本</entry><entry>8.0</entry><entry>1.0</entry></row></thead>"
            "<tbody><row><entry>发布日期</entry><entry>2026年10月9日</entry>"
            "<entry>2023年3月22日</entry></row>"
            "<row><entry>修订内容摘要</entry><entry>优化</entry><entry>首次发布</entry></row>"
            "</tbody></tgroup></table></conbody></concept>"
        )
        out = _transpose_version_column_table(xml)
        self.assertIn("<tgroup cols=\"3\">", out)
        self.assertIn("<entry><p>版本</p></entry>", out)
        self.assertIn("<entry><p>发布日期</p></entry>", out)
        self.assertIn("<entry><p>修订内容摘要</p></entry>", out)
        self.assertIn("<entry><p>8.0</p></entry>", out)
        self.assertIn("<entry><p>2026年10月9日</p></entry>", out)
        self.assertIn("<entry><p>首次发布</p></entry>", out)
        self.assertNotIn("<entry>8.0</entry>", out)

    def test_large_screenshot_gets_page_width(self):
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmpdir:
            image_dir = Path(tmpdir) / "image"
            image_dir.mkdir()
            Image.new("RGB", (800, 600), "white").save(image_dir / "screen.png")
            Image.new("RGB", (80, 80), "white").save(image_dir / "icon.png")
            topic = Path(tmpdir) / "DTO041025.dita"
            topic.write_text(
                '<topic><body>'
                '<image href="image/screen.png"></image>'
                '<image href="image/icon.png"></image>'
                "</body></topic>",
                encoding="utf-8",
            )
            updated = _apply_dita_image_page_widths(tmpdir)
            self.assertEqual(updated, 1)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('href="image/screen.png" width="150mm"', text)
            self.assertIn('href="image/icon.png"', text)
            self.assertNotIn('href="image/icon.png" width=', text)

    def test_note_icons_in_first_bullet_wrap_list_as_tip(self):
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmpdir:
            icon = Path(tmpdir) / "tip.png"
            Image.new("RGB", (48, 48), "yellow").save(icon)
            xml = _content_to_dita_xml(
                "试剂套装组分清单",
                f"- ![tip]({icon})不同批次之间的试剂组分严禁混用。\n"
                "- 组分和包装盒的批次是不同的。\n"
                "- 请将组分存放在包装盒中，直至使用完毕。\n",
                "concept",
                "DTO041002",
                "zh-CN",
                topic_kind="task",
            )
        self.assertIn('<note type="tip">', xml)
        self.assertIn("<ul>", xml)
        self.assertIn("不同批次之间的试剂组分严禁混用。", xml)
        self.assertNotIn("tip.png", xml)

    def test_noteish_leading_list_postprocess_wraps_tip(self):
        xml = (
            '<topic cms:title="试剂套装组分清单"><title>试剂套装组分清单</title>'
            "<body><ul>"
            "<li><p>不同批次之间的试剂组分严禁混用。</p></li>"
            "<li><p>请将组分存放在包装盒中，直至使用完毕。</p></li>"
            "</ul><table><tgroup cols=\"1\"></tgroup></table></body></topic>"
        )
        out = _wrap_noteish_top_level_lists(xml)
        self.assertIn('<note type="tip">', out)
        self.assertIn("<ul>", out)

    def test_collapsed_about_manual_splits_into_paragraphs(self):
        xml = (
            '<?xml version="1.0"?>\n'
            '<concept cms:title="关于说明书" xmlns:cms="http://www.w3.org/ime/cms">'
            "<title>关于说明书</title><conbody>"
            "<p>本说明书适用于DNBSEQ-E25RS高通量测序试剂套装。说明书版本8.0，试剂套装版本2.0，主机软件版本V1。 "
            "本说明书及其包含的信息为青岛华大智造科技有限责任公司（以下简称华大智造）的专有保密信息，未经华大智造的书面许可，任何个人或组织不得全部或部分地对本说明书进行重印、复制、修改、传播或公布给他人。"
            "本说明书的读者为终端用户。说明书作为产品的一部分，由华大智造授权终端用户予以使用。严禁未授权的个人使用本说明书。 "
            "华大智造对本说明书不做任何种类的保证，包括（但不限于）用于特定目的的商业性和合理性的隐含保证。"
            "华大智造已经采取措施，确保本说明书的准确性。但是，华大智造对遗漏不承担责任，并保留任何对本说明书和产品进行改进以提高其可靠性、功能或设计的权利。 "
            "本说明书中的所有图片均为示意图，图片内容可能与实物有细微差异，请以购买的产品为准。 "
            "DNBSEQTM是华大智造或其子公司在中国和/或其他国家（地区）的商标或注册商标。QubitTM是赛默飞世尔科技公司或其子公司的商标。文中涉及的其它名称及商标属于各自所有者资产。 "
            "©2023-2026青岛华大智造科技有限责任公司 版权所有。</p>"
            "</conbody></concept>"
        )
        out = _split_about_manual_paragraphs(xml)
        self.assertGreaterEqual(out.count("<p>"), 6)
        self.assertIn(
            "<p>本说明书适用于DNBSEQ-E25RS高通量测序试剂套装。说明书版本8.0，试剂套装版本2.0，主机软件版本V1。</p>",
            out,
        )
        self.assertIn("<p>本说明书及其包含的信息", out)
        self.assertIn("<p>本说明书的读者为终端用户。", out)
        self.assertIn("<p>DNBSEQTM是华大智造或其子公司在中国和/或其他国家（地区）的商标或注册商标。", out)
        self.assertNotIn("<p>D</p>", out)
        self.assertIn("<p>©2023-2026青岛华大智造科技有限责任公司 版权所有。</p>", out)

    def test_untitled_block_image_wraps_in_fig(self):
        xml = _content_to_dita_xml(
            "新建测序+分析任务",
            "1. 点击选择文件。\n![image_016.png](image/image_016.png)\n",
            "task",
            "DTO041025",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('<fig><image href="image/image_016.png"></image></fig>', xml)

    def test_inline_icon_stays_inside_paragraph(self):
        xml = _content_to_dita_xml(
            "运行控制软件",
            "双击桌面图标 ![image_007.png](image/image_007.png) ，打开仪器软件。",
            "task",
            "DTO041014",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn(
            '<p>双击桌面图标 <image href="image/image_007.png"></image> ，打开仪器软件。</p>',
            xml,
        )
        self.assertNotIn("<fig>", xml)

    def test_standalone_image_line_postprocess_wraps_fig(self):
        xml = (
            "<topic><body>\n"
            '        <image href="image/image_016.png" width="150mm"></image>\n'
            '        <p>双击桌面图标 <image href="image/image_007.png"></image> 。</p>\n'
            "</body></topic>"
        )
        out = _wrap_standalone_dita_images_in_fig(xml)
        self.assertIn(
            '<fig><image href="image/image_016.png" width="150mm"></image></fig>',
            out,
        )
        self.assertIn(
            '<p>双击桌面图标 <image href="image/image_007.png"></image> 。</p>',
            out,
        )


class ImeFeedbackFixesTest(unittest.TestCase):
    def test_sequencing_kit_section_table_is_180mm(self):
        xml = _content_to_dita_xml(
            "测序试剂套装",
            "| 名称 | 规格 | 数量 | 储存 |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| 试剂盒 | 1 | 1 | -25 ℃ |",
            "concept",
            "DTO041045",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('<table outputclass="180 mm">', xml)

    def test_version_history_white_corner_is_cleared(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="3">'
            '<Cell Self="c00" Name="0:0" AppliedCellStyle="CellStyle/white cell">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>版本</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c10" Name="1:0" AppliedCellStyle="CellStyle/Table heading-with frames">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>日期</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c20" Name="2:0" AppliedCellStyle="CellStyle/Table heading-with frames">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>版本</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c01" Name="0:1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>1.0</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c11" Name="1:1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>2026年1月1日</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c21" Name="2:1">'
            "<ParagraphStyleRange><CharacterStyleRange><Content>首次发布</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(ET.fromstring(table))
        header = lines[0] if lines[0].startswith("|") else lines[-3]
        for line in lines:
            if line.startswith("|") and "日期" in line:
                header = line
                break
        cells = [cell.strip() for cell in header.strip("|").split("|")]
        self.assertEqual(cells[0], "")
        self.assertIn("日期", cells)
        self.assertIn("版本", cells)

    def test_biological_icon_is_omitted_from_note(self):
        import xml.etree.ElementTree as ET

        table = (
            '<Table Self="t1" HeaderRowCount="0" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c0" Name="0:0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:Symbols-CN">'
            '<CharacterStyleRange><Link LinkResourceURI="file:Links/icon_biological risk.svg"/>'
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            '<Cell Self="c1" Name="1:0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence-CN">'
            "<CharacterStyleRange><Content>涉及生物安全的操作请遵守实验室规范。</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
            "</Table>"
        )

        def resolve(uri):
            return "/tmp/icon_biological risk.svg"

        lines = _idml_table_to_markdown(ET.fromstring(table), image_resolver=resolve)
        joined = "\n".join(lines)
        self.assertIn("[[NOTE:", joined)
        self.assertNotIn("icon_biological risk.svg", joined)
        xml = _content_to_dita_xml(
            "生物安全", joined, "concept", "DTO041013", "zh-CN",
            topic_kind="concept", source_format="idml",
        )
        self.assertIn('<note type="biological_risk">', xml)
        self.assertNotIn("icon_biological risk.svg", xml)

    def test_placed_image_size_is_applied(self):
        import tempfile
        import xml.etree.ElementTree as ET

        rect = ET.fromstring(
            '<Rectangle ItemTransform="1 0 0 1 0 0">'
            '<PathPointType Anchor="0 0"/>'
            '<PathPointType Anchor="96.377 0"/>'
            '<PathPointType Anchor="96.377 48.189"/>'
            '<PathPointType Anchor="0 48.189"/>'
            "</Rectangle>"
        )
        width_mm, height_mm = _idml_frame_size_mm(rect)
        self.assertAlmostEqual(width_mm, 34.0, places=0)
        self.assertAlmostEqual(height_mm, 17.0, places=0)

        with tempfile.TemporaryDirectory() as tmpdir:
            topic = Path(tmpdir) / "DTO041006.dita"
            topic.write_text(
                '<topic><body><image href="image/icon_laser.svg"></image></body></topic>',
                encoding="utf-8",
            )
            updated = _apply_dita_placed_image_sizes(
                tmpdir, {"icon_laser": [34.0, 17.0]}
            )
            self.assertEqual(updated, 1)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('width="34mm"', text)
            self.assertIn('height="17mm"', text)

    def test_idml_image_stem_strips_pack_variants(self):
        self.assertEqual(
            _idml_normalize_image_stem("icon_status bar_negative pressure_normal_g99_32"),
            "icon_status bar_negative pressure_normal",
        )
        self.assertEqual(
            _idml_normalize_image_stem("button_pause_click-table20-01"),
            "button_pause_click-table20",
        )
        self.assertEqual(
            _idml_normalize_image_stem("icon_status sequencing_1_1"),
            "icon_status sequencing_1_1",
        )
        namelist = [
            "Links/icon_status bar_negative pressure_normal.svg",
            "Links/button_pause_click-table20-01.svg",
            "Links/323-CLIENT-INI_new-01.svg",
        ]
        self.assertEqual(
            _idml_find_link_target(
                namelist, "icon_status bar_negative pressure_normal_g99_32.svg"
            ),
            "Links/icon_status bar_negative pressure_normal.svg",
        )
        self.assertEqual(
            _idml_find_link_target(namelist, "button_pause_click-table20.svg"),
            "Links/button_pause_click-table20-01.svg",
        )
        self.assertEqual(
            _idml_find_link_target(namelist, "323-CLIENT-INI_new.svg"),
            "Links/323-CLIENT-INI_new-01.svg",
        )

    def test_idml_line_separator_folds_into_same_sentence(self):
        import xml.etree.ElementTree as ET

        body = (
            '<Story><ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Text:L3-CN">'
            "<CharacterStyleRange><Content>如超过24 h，\u2028不建议使用。</Content>"
            "</CharacterStyleRange></ParagraphStyleRange></Story>"
        )
        blocks = []
        _idml_walk(ET.fromstring(body), {}, {}, blocks)
        self.assertEqual(len(blocks), 1)
        self.assertNotIn("\u2028", blocks[0]["text"])
        self.assertIn("不建议使用", blocks[0]["text"])
        self.assertIn("如超过24 h", blocks[0]["text"])


    def test_nested_cell_note_inside_ul_becomes_dita_note(self):
        xml = _content_to_dita_xml(
            "测序仪维护",
            "| 类型 | 适用场景 |\n"
            "| :--- | :--- |\n"
            "| 深度清洗 | [[UL]]闲置超过7天[[LI]]每月一次[[LI]][[NOTE:tip]]正常使用指测序间隔不超过7天。[[/NOTE]][[/UL]] |",
            "concept",
            "DTO041122",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
        )
        self.assertNotIn("[[NOTE:tip]]", xml)
        self.assertIn('<note type="tip">', xml)
        self.assertIn("正常使用指测序间隔不超过7天。", xml)

    def test_danger_icon_maps_to_danger_note(self):
        import xml.etree.ElementTree as ET

        cell = ET.fromstring(
            '<Cell Self="c0" Name="0:0">'
            '<Rectangle><Image>'
            '<Link LinkResourceURI="file:/Links/label000018_Danger.ai"/>'
            "</Image></Rectangle></Cell>"
        )
        self.assertEqual(_idml_callout_note_type(cell), "danger")

    def test_chapter_opening_warnings_get_precautions_heading(self):
        md = (
            "# 仪器维护与保养\n\n"
            "本章介绍仪器及各部件维护和保养的方法。\n\n"
            "| [[NOTE:danger]] |\n"
            "| :--- |\n"
            "| - 清洁前，确保电源已关闭。 |\n\n"
            "| [[NOTE:warning]] |\n"
            "| :--- |\n"
            "| - 建议不要使用本指南未提及的清洗液。 |\n\n"
            "## 服务计划\n"
        )
        out = _idml_insert_precautions_heading(md)
        self.assertIn("## 注意事项", out)
        self.assertLess(out.index("## 注意事项"), out.index("[[NOTE:danger]]"))
        self.assertLess(out.index("[[NOTE:danger]]"), out.index("## 服务计划"))

    def test_overflow_screenshot_width_is_clamped_to_143mm(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            topic = Path(tmpdir) / "DTO041116.dita"
            topic.write_text(
                '<topic><image href="image/image_writeFQ14.svg" '
                'width="180.2mm" height="139.8mm"></image></topic>',
                encoding="utf-8",
            )
            updated = _apply_dita_overflow_image_widths(tmpdir)
            self.assertEqual(updated, 1)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('width="143 mm"', text)
            self.assertIn('height="110.9mm"', text)

    def test_cell_images_collapse_to_headerless_single_row(self):
        import xml.etree.ElementTree as ET

        def resolve(uri):
            name = uri.rsplit("/", 1)[-1]
            return f"/tmp/{name}"

        table = ET.fromstring(
            '<Table Self="t1" HeaderRowCount="1" BodyRowCount="1" ColumnCount="2">'
            '<Cell Self="c00" Name="0:0">'
            '<Rectangle><Image>'
            '<Link LinkResourceURI="file:/Links/33.Stop sequencing.svg"/>'
            "</Image></Rectangle></Cell>"
            '<Cell Self="c10" Name="1:0">'
            '<Rectangle><Image>'
            '<Link LinkResourceURI="file:/Links/34.Confirm to stop sequencing.svg"/>'
            "</Image></Rectangle></Cell>"
            '<Cell Self="c01" Name="0:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>点击停止测序</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            '<Cell Self="c11" Name="1:1"><ParagraphStyleRange>'
            "<CharacterStyleRange><Content>确认停止测序</Content></CharacterStyleRange>"
            "</ParagraphStyleRange></Cell>"
            "</Table>"
        )
        lines = _idml_table_to_markdown(table, image_resolver=resolve)
        joined = "\n".join(lines)
        self.assertIn("[[THEAD:0]]", joined)
        self.assertIn("33.Stop sequencing.svg", joined)
        self.assertIn("34.Confirm to stop sequencing.svg", joined)
        self.assertIn("[[FIGCAP]]点击停止测序", joined)
        self.assertIn("[[FIGCAP]]确认停止测序", joined)
        self.assertEqual(sum(1 for line in lines if line.startswith("| ") and "---" not in line), 1)
        xml = _content_to_dita_xml(
            "PE测序时漏加MDA混合液", joined, "task", "DTO041141", "zh-CN",
            topic_kind="task", source_format="idml",
        )
        self.assertIn("<title>点击停止测序</title>", xml)
        self.assertIn("<title>确认停止测序</title>", xml)
        self.assertIn("<fig>", xml)
        self.assertNotIn("<thead>", xml)
        self.assertIn('valign="bottom"', xml)

    def test_svg_screenshot_wrapper_flattens_to_png(self):
        import base64
        import tempfile

        jpeg = base64.b64decode(
            "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
        )
        b64 = base64.b64encode(jpeg).decode("ascii")
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'width="100mm" height="64mm">'
            f'<image width="405" height="259" xlink:href="data:image/jpeg;base64,{b64}"/>'
            "</svg>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            svg_path = Path(tmpdir) / "323-CLIENT-INI_new-01.svg"
            svg_path.write_text(svg, encoding="utf-8")
            out = _idml_flatten_svg_embedded_raster(str(svg_path))
            self.assertTrue(out)
            self.assertTrue(out.endswith(".jpg"))
            self.assertTrue(Path(out).is_file())

    def test_svg_with_text_labels_is_not_flattened(self):
        import base64
        import tempfile

        jpeg = base64.b64decode(
            "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
        )
        b64 = base64.b64encode(jpeg).decode("ascii")
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'width="100mm" height="64mm">'
            f'<image width="405" height="259" xlink:href="data:image/jpeg;base64,{b64}"/>'
            '<text x="10" y="20">DNB</text>'
            "</svg>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            svg_path = Path(tmpdir) / "image_copyflowcell_EN.svg"
            svg_path.write_text(svg, encoding="utf-8")
            self.assertIsNone(_idml_flatten_svg_embedded_raster(str(svg_path)))

    def test_cell_br_splits_into_paragraphs(self):
        md = _idml_cell_markdown([
            ("[[UI]]Device[[/UI]]", None),
            ("[[UI]]maintenance[[/UI]]", None),
        ])
        self.assertEqual(md, "[[UI]]Device[[/UI]][[P]][[UI]]maintenance[[/UI]]")
        xml = _content_to_dita_xml(
            "Maintenance",
            "| Control | Function |\n| :--- | :--- |\n| " + md + " | Open the page |",
            "concept",
            "DTO041034",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("<uicontrol>Device</uicontrol></p><p><uicontrol>maintenance</uicontrol>", xml)

    def test_regulation_number_and_name_split(self):
        md = _idml_cell_markdown([
            ("IEC 61326-1:2020 Electrical equipment for measurement, control and laboratory use", "ul"),
        ])
        self.assertIn("[[P]]", md)
        xml = _content_to_dita_xml(
            "Compliance",
            "- IEC 61326-1:2020 Electrical equipment for measurement, control and laboratory use\n",
            "concept",
            "CTO041093",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("<p>IEC 61326-1:2020</p><p>Electrical equipment for measurement, control and laboratory use</p>", xml)

    def test_wash_section_table_is_180mm(self):
        xml = _content_to_dita_xml(
            "Performing a wash",
            "| Solution | Frequency |\n| :--- | :--- |\n| Wash buffer | Daily |",
            "task",
            "DTO041075",
            "en-US",
            topic_kind="task",
            source_format="idml",
        )
        self.assertIn('<table outputclass="180 mm">', xml)

    def test_performance_table_has_firstcol_rowheader(self):
        xml = _content_to_dita_xml(
            "Performance specifications",
            "[[TABCAP]]Test results of genetic sequencer\n"
            "| Experiment | Accuracy rate | Precision rate |\n"
            "| :--- | :--- | :--- |\n"
            "| Run 1 | 99.9% | 99.8% |",
            "concept",
            "CTO041094",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn('rowheader="firstcol"', xml)

    def test_mixed_title_adjacent_figs_pair_into_white_table(self):
        xml = (
            "<topic><body>\n"
            '<fig id="fig1"><image href="image/image_200H_frontview_EN.svg" '
            'width="44.1mm" height="41.2mm"></image></fig>\n'
            '<fig id="fig2"><title id="tit1">Basic components</title>'
            '<image href="image/image_200H_backview_EN.svg" '
            'width="28.9mm" height="35.1mm"></image></fig>\n'
            "</body></topic>"
        )
        out = _pair_adjacent_dita_figures(xml)
        self.assertIn("<title>Basic components</title>", out)
        self.assertIn('vf:bgcolor="#FFFFFF"', out)
        self.assertIn("image_200H_frontview_EN.svg", out)
        self.assertIn("image_200H_backview_EN.svg", out)
        self.assertEqual(out.count("<fig"), 0)

    def test_native_cell_vector_exports_svg(self):
        import tempfile
        import xml.etree.ElementTree as ET

        cell = ET.fromstring(
            '<Cell Self="c0" Name="1:0">'
            '<Rectangle Self="uRect1" FillColor="Color/C=100 M=0 Y=0 K=0" StrokeWeight="0" '
            'ItemTransform="1 0 0 1 0 0">'
            "<Properties><PathGeometry><GeometryPathType PathOpen=\"false\">"
            "<PathPointArray>"
            '<PathPointType Anchor="0 0" LeftDirection="0 0" RightDirection="0 0"/>'
            '<PathPointType Anchor="20 0" LeftDirection="20 0" RightDirection="20 0"/>'
            '<PathPointType Anchor="20 10" LeftDirection="20 10" RightDirection="20 10"/>'
            '<PathPointType Anchor="0 10" LeftDirection="0 10" RightDirection="0 10"/>'
            "</PathPointArray></GeometryPathType></PathGeometry></Properties>"
            "</Rectangle></Cell>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            def resolve(_uri):
                return None
            resolve.media_dir = tmpdir
            resolve.native_cache = {}
            items = _idml_cell_text_items(cell, image_resolver=resolve)
            self.assertTrue(items)
            markup = items[0][0]
            self.assertIn(".svg", markup)
            exported = list(Path(tmpdir).glob("*.svg"))
            self.assertEqual(len(exported), 1)
            svg = exported[0].read_text(encoding="utf-8")
            self.assertIn("<path", svg)
            self.assertIn("#00FFFF", svg)

    def test_native_vector_inside_paragraph_exports_svg(self):
        import tempfile
        import xml.etree.ElementTree as ET

        cell = ET.fromstring(
            '<Cell Self="c0" Name="0:3">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Symbols-EN">'
            '<CharacterStyleRange>'
            '<Group Self="u1f4e" FillColor="Color/c61m0y45k0 2" StrokeWeight="0" '
            'ItemTransform="1 0 0 1 0 0">'
            '<Polygon Self="u1f51" FillColor="Color/c61m0y45k0 2" StrokeColor="Color/C=0 M=0 Y=0 K=85" '
            'StrokeWeight="0.5" ItemTransform="1 0 0 1 0 0">'
            "<Properties><PathGeometry><GeometryPathType PathOpen=\"false\">"
            "<PathPointArray>"
            '<PathPointType Anchor="0 0" LeftDirection="0 0" RightDirection="0 0"/>'
            '<PathPointType Anchor="12 0" LeftDirection="12 0" RightDirection="12 0"/>'
            '<PathPointType Anchor="12 12" LeftDirection="12 12" RightDirection="12 12"/>'
            '<PathPointType Anchor="0 12" LeftDirection="0 12" RightDirection="0 12"/>'
            "</PathPointArray></GeometryPathType></PathGeometry></Properties>"
            "</Polygon></Group></CharacterStyleRange></ParagraphStyleRange></Cell>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            def resolve(_uri):
                return None
            resolve.media_dir = tmpdir
            resolve.native_cache = {}
            resolve.color_map = {"Color/c61m0y45k0 2": ("RGB", "24 210 159")}
            items = _idml_cell_text_items(cell, image_resolver=resolve)
            self.assertTrue(items)
            self.assertIn(".svg", items[0][0])
            exported = list(Path(tmpdir).glob("*.svg"))
            self.assertEqual(len(exported), 1)
            svg = exported[0].read_text(encoding="utf-8")
            self.assertIn("<path", svg)
            self.assertIn("#18D29F", svg)
            self.assertNotIn("#63FF8C", svg)

    def test_paint_hex_uses_swatch_rgb_not_compact_name(self):
        color_map = {
            "Color/c61m0y45k0副本": ("RGB", "245 88 73"),
            "Color/c61m0y45k0 2": ("RGB", "24 210 159"),
        }
        self.assertEqual(_idml_paint_hex("Color/c61m0y45k0副本", color_map), "#F55849")
        self.assertEqual(_idml_paint_hex("Color/c61m0y45k0 2", color_map), "#18D29F")
        self.assertIsNone(_idml_paint_hex("Color/c61m0y45k0副本"))
        self.assertIsNone(_idml_paint_hex("Color/c61m0y45k0 2"))
        self.assertEqual(_idml_paint_hex("Color/c61m0y45k0"), "#63FF8C")
        self.assertEqual(_idml_paint_hex("Color/C=0 M=0 Y=0 K=85"), "#262626")

    def test_epstext_bbox_exports_filled_rect(self):
        import tempfile
        import xml.etree.ElementTree as ET

        group = ET.fromstring(
            '<Group Self="u1f67" ItemTransform="1 0 0 1 0 0">'
            '<Polygon Self="u1f6a" FillColor="Color/C=0 M=0 Y=0 K=85" StrokeWeight="0" '
            'ItemTransform="1 0 0 1 0 0">'
            "<Properties><PathGeometry><GeometryPathType PathOpen=\"false\">"
            "<PathPointArray>"
            '<PathPointType Anchor="0 0" LeftDirection="0 0" RightDirection="0 0"/>'
            '<PathPointType Anchor="20 0" LeftDirection="20 0" RightDirection="20 0"/>'
            '<PathPointType Anchor="20 20" LeftDirection="20 20" RightDirection="20 20"/>'
            '<PathPointType Anchor="0 20" LeftDirection="0 20" RightDirection="0 20"/>'
            "</PathPointArray></GeometryPathType></PathGeometry></Properties>"
            "</Polygon>"
            '<EPSText Self="u1f6e" FillColor="Color/c61m0y45k0 4" StrokeWeight="0" '
            'ItemTransform="0.87 0 0 0.87 120 19">'
            '<Properties><PathBoundingBox Left="6" Top="6" Right="10" Bottom="10" /></Properties>'
            "</EPSText></Group>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            def resolve(_uri):
                return None
            resolve.media_dir = tmpdir
            resolve.native_cache = {}
            resolve.color_map = {"Color/c61m0y45k0 4": ("RGB", "0 160 233")}
            path = _idml_export_native_cell_svg(group, resolve)
            self.assertTrue(path)
            svg = Path(path).read_text(encoding="utf-8")
            self.assertIn("#00A0E9", svg)
            self.assertGreaterEqual(svg.count("<path"), 2)

    def test_packaging_symbol_is_enlarged_to_15mm(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            topic = Path(tmpdir) / "DTO041013.dita"
            topic.write_text(
                '<topic cms:title="Packaging"><title>Packaging</title>'
                "<p>The following table describes symbols on the packaging or on the label of the packaging:</p>"
                '<p><image href="image/icon_donotroll.svg" width="9.9mm" height="11.2mm"></image></p>'
                "</topic>",
                encoding="utf-8",
            )
            updated = _apply_dita_flow_and_symbol_sizes(tmpdir)
            self.assertEqual(updated, 1)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('width="13.3mm"', text)
            self.assertIn('height="15mm"', text)

    def test_flow_svg_canvas_is_cropped(self):
        import tempfile

        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1190 1222" '
            'width="1190" height="1222">'
            '<image y="0" height="300" width="1190" href="data:image/png;base64,aaa"/>'
            '<text x="10" y="330" font-size="11">Load</text>'
            "</svg>"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            svg_path = Path(tmpdir) / "flow_sequencingflow_New_EN.svg"
            svg_path.write_text(svg, encoding="utf-8")
            _idml_crop_tall_flow_svg(str(svg_path))
            text = svg_path.read_text(encoding="utf-8")
            self.assertIn('viewBox="0 0 1190 349"', text)


    def test_ordering_section_table_is_180mm(self):
        xml = _content_to_dita_xml(
            "订购信息",
            "| 货号 | 型号 | 名称 | 品牌 |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| 900-000608-00 | G99 | 基因测序仪 | MGI |",
            "concept",
            "CTO041188",
            "zh-CN",
            topic_kind="chapter",
        )
        self.assertIn('<table outputclass="180 mm">', xml)

    def test_tips_icon_wins_over_warning_style(self):
        import xml.etree.ElementTree as ET

        cell = ET.fromstring(
            '<Cell Self="c0" Name="0:0">'
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Table:Warning sentence list-CN">'
            '<CharacterStyleRange><Link LinkResourceURI="file:/Links/label000073_Tips.ai"/>'
            "</CharacterStyleRange></ParagraphStyleRange></Cell>"
        )
        self.assertEqual(_idml_callout_note_type(cell), "tip")

    def test_page_reference_becomes_nested_indexterm(self):
        import xml.etree.ElementTree as ET

        marker = _idml_index_marker(ET.fromstring(
            '<PageReference ReferencedTopic="u1fdeTopicn计算机Topicn控制软件"/>'
        ))
        self.assertEqual(marker, "[[INDEX:计算机/控制软件]]")
        xml = _content_to_dita_xml(
            "生物安全",
            "请遵守[[INDEX:生物安全]]实验室规范。\n",
            "concept",
            "DTO041013",
            "zh-CN",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("<indexterm>生物安全</indexterm>", xml)
        self.assertIn("请遵守<indexterm>生物安全</indexterm>实验室规范", xml)
        self.assertNotIn("<prolog>", xml)
        self.assertNotIn("<keywords>", xml)
        nested = _content_to_dita_xml(
            "控制软件",
            "打开[[INDEX:计算机/控制软件]]。\n",
            "concept",
            "DTO041080",
            "zh-CN",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn(
            "<indexterm>计算机<indexterm>控制软件</indexterm></indexterm>",
            nested,
        )
        self.assertIn(
            "打开<indexterm>计算机<indexterm>控制软件</indexterm></indexterm>。",
            nested,
        )
        self.assertNotIn("<prolog>", nested)

    def test_inline_icon_width_is_forced_to_6mm(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            topic = Path(tmpdir) / "DTO041146.dita"
            topic.write_text(
                '<topic><p>负压图标<image href="image/icon_status bar_negative pressure_abnormal.svg" '
                'width="8.5mm" height="8.5mm"></image></p></topic>',
                encoding="utf-8",
            )
            updated = _apply_dita_inline_icon_widths(tmpdir)
            self.assertEqual(updated, 1)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('width="6mm"', text)
            self.assertIn('height="6mm"', text)

    def test_graphical_symbol_topic_keeps_idml_icon_size(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            topic = Path(tmpdir) / "DTO041005.dita"
            topic.write_text(
                '<topic cms:title="外箱"><title>外箱</title>'
                "<p>外箱丝印及标签上的图形符号说明如下：</p>"
                '<p><image href="image/icon_upwards.svg" width="12mm" height="12mm"></image></p>'
                "</topic>",
                encoding="utf-8",
            )
            updated = _apply_dita_inline_icon_widths(tmpdir)
            self.assertEqual(updated, 0)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('width="12mm"', text)
            self.assertNotIn('width="6mm"', text)

    def test_small_inline_icon_is_capped_to_6mm(self):
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmpdir:
            image_dir = Path(tmpdir) / "image"
            image_dir.mkdir()
            Image.new("RGB", (45, 26), "white").save(image_dir / "image_025.png")
            Image.new("RGB", (1261, 660), "white").save(image_dir / "image_026.png")
            topic = Path(tmpdir) / "DTO041013.dita"
            topic.write_text(
                '<topic><p>Click the control <image href="image/image_025.png"></image> '
                'below the chat input box.</p>'
                '<fig><image href="image/image_026.png"></image></fig></topic>',
                encoding="utf-8",
            )
            updated = _cap_dita_inline_icon_widths(tmpdir)
            self.assertEqual(updated, 1)
            text = topic.read_text(encoding="utf-8")
            self.assertIn('<image href="image/image_025.png" width="6mm" height="3.5mm"></image>', text)
            self.assertIn('<image href="image/image_026.png"></image>', text)

    def test_adjacent_screenshot_figs_pair_into_headerless_table(self):
        xml = (
            "<topic><body>\n"
            '<fig><image href="image/22.Main interface.svg" '
            'width="110.3mm" height="64.3mm"></image></fig>\n'
            '<fig><image href="image/39.Main interface with resuming sequencing.svg" '
            'width="110.3mm" height="64.3mm"></image></fig>\n'
            "</body></topic>"
        )
        out = _pair_adjacent_dita_figures(xml)
        self.assertIn("<table>", out)
        self.assertNotIn("<thead>", out)
        self.assertIn("22.Main interface.svg", out)
        self.assertIn("39.Main interface with resuming sequencing.svg", out)
        self.assertEqual(out.count("<fig>"), 0)
        self.assertIn('valign="bottom"', out)

    def test_titled_adjacent_figs_are_not_paired(self):
        xml = (
            "<topic><body>\n"
            '<fig><title>放置载片</title><image href="image/15.Loading flow cell.svg" '
            'width="90.3mm" height="93.1mm"></image></fig>\n'
            '<fig><title>扫描载片ID</title><image href="image/16.Scanning flow cell ID.svg" '
            'width="90.3mm" height="93.2mm"></image></fig>\n'
            "</body></topic>"
        )
        out = _pair_adjacent_dita_figures(xml)
        self.assertNotIn("<table>", out)
        self.assertEqual(out.count("<fig>"), 2)
        self.assertIn("<title>放置载片</title>", out)
        self.assertIn("<title>扫描载片ID</title>", out)

    def test_figure_pairing_does_not_swallow_intervening_list_items(self):
        """A later adjacent pair must not eat earlier figs or nested list tags."""
        import xml.etree.ElementTree as ET

        xml = (
            "<topic><body>\n"
            "        <ol>\n"
            "          <li><p>准备清洗试剂槽。</p>\n"
            '        <fig><title>NaOH与MDA孔位</title><image href="image/Figure 63_1.svg" '
            'width="90.2mm" height="50.7mm"></image></fig>\n'
            "          </li>\n"
            "          <li><p>在NaOH孔位加入7.5 mL 0.1 M NaOH。</p></li>\n"
            "          <li><p>点击是开始清洗。</p>\n"
            '        <fig><title>清洗前自检完成界面</title>'
            '<image href="image/29.Selfcheck finished before washing using washing cartridge.svg" '
            'width="80.1mm" height="81mm"></image></fig>\n'
            '        <fig><title>是否清洗界面</title>'
            '<image href="image/30.Wash or not.svg" '
            'width="68.4mm" height="39.6mm"></image></fig>\n'
            "          </li>\n"
            "        </ol>\n"
            "</body></topic>"
        )
        out = _pair_adjacent_dita_figures(xml)
        ET.fromstring(out)
        self.assertIn("在NaOH孔位加入7.5 mL 0.1 M NaOH。", out)
        self.assertIn("Figure 63_1.svg", out)
        self.assertEqual(out.count("<fig>"), 3)
        self.assertNotIn("<table>", out)
        self.assertIn("29.Selfcheck finished before washing using washing cartridge.svg", out)
        self.assertIn("30.Wash or not.svg", out)
        self.assertEqual(out.count("<li>"), 3)

    def test_indexterm_stays_in_uicontrol(self):
        xml = _content_to_dita_xml(
            "报告参数说明",
            "【[[INDEX:ChipProductivity(%)]]ChipProductivity(%)】\n",
            "concept",
            "DTO041107",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
        )
        self.assertIn("<indexterm>ChipProductivity(%)</indexterm>", xml)
        self.assertIn(
            "<uicontrol><indexterm>ChipProductivity(%)</indexterm></uicontrol>",
            xml,
        )
        self.assertNotIn(
            "<uicontrol><indexterm>ChipProductivity(%)</indexterm>ChipProductivity(%)</uicontrol>",
            xml,
        )
        self.assertNotIn("<keywords>", xml)
        self.assertNotIn("<prolog>", xml)
        self.assertEqual(xml.count("ChipProductivity(%)"), 1)

    def test_indexterm_wraps_first_occurrence_only(self):
        xml = _content_to_dita_xml(
            "保险丝",
            "如[[INDEX:保险丝]]保险丝损坏。另一处[[INDEX:保险丝]]保险丝也要检查。\n",
            "concept",
            "DTO053889",
            "zh-CN",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("如<indexterm>保险丝</indexterm>损坏", xml)
        self.assertIn("另一处保险丝也要检查", xml)
        self.assertEqual(xml.count("<indexterm>"), 1)
        self.assertNotIn("<prolog>", xml)

    def test_container_title_maps_to_first_child_topic(self):
        prepared = [
            (
                {"title": "制备G99 FCL SE100 DNB", "content": "", "has_children": True},
                "制备G99 FCL SE100 DNB",
                "task",
                "",
                "",
                "task",
            ),
            (
                {"title": "计算ssDNA文库所需量", "content": "body", "has_children": False},
                "计算ssDNA文库所需量",
                "task",
                "DTO041064",
                "DTO041064.dita",
                "task",
            ),
        ]
        xref_map = _build_xref_map(prepared)
        self.assertEqual(xref_map.get("制备G99 FCL SE100 DNB"), "DTO041064")
        self.assertEqual(xref_map.get("制备G99FCLSE100DNB"), "DTO041064")
        xml = _content_to_dita_xml(
            "试剂盒暂存",
            "参考[[XREF:制备G99 FCL SE100 DNB#52]]。\n",
            "concept",
            "DTO041061",
            "zh-CN",
            topic_kind="concept",
            source_format="idml",
            xref_map=xref_map,
        )
        self.assertIn(
            '<xref href="DTO041064.dita" cms:title="制备G99 FCL SE100 DNB"/>',
            xml,
        )
        self.assertNotIn("第52 页", xml)

    def test_table_and_figure_xrefs_bind_to_caption_titles(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "book.ditamap").write_text(
                '<bookmap><topicref href="DTO041064.dita"/>'
                '<topicref href="DTO041157.dita"/></bookmap>',
                encoding="utf-8",
            )
            Path(tmpdir, "DTO041064.dita").write_text(
                '<?xml version="1.0"?>\n'
                '<topic id="topic-DTO041064">'
                '<title id="title_DTO041064">计算ssDNA文库所需量</title>'
                '<body>\n<p>体积V填入<xref cms:title="表 25">第53 页“表 25”</xref>。</p>\n'
                "<table><title>ssDNA文库所需量</title><tgroup cols=\"1\"/></table>\n"
                "</body></topic>\n",
                encoding="utf-8",
            )
            Path(tmpdir, "DTO041157.dita").write_text(
                '<?xml version="1.0"?>\n'
                '<topic id="topic-DTO041157">'
                '<title id="title_DTO041157">准备Barcode</title>'
                '<body>\n<p>参考<xref cms:title="图 121">第154 页“图 121”</xref>。</p>\n'
                "<fig><title>PE测序的MGI Barcode文件</title>"
                '<image href="image/x.svg"></image></fig>\n'
                "</body></topic>\n",
                encoding="utf-8",
            )
            _postprocess_dita_topics(tmpdir)
            t64 = Path(tmpdir, "DTO041064.dita").read_text(encoding="utf-8")
            t157 = Path(tmpdir, "DTO041157.dita").read_text(encoding="utf-8")
            self.assertIn(
                'cms:title="ssDNA文库所需量"',
                t64,
            )
            self.assertRegex(
                t64,
                r'<xref href="DTO041064\.dita#topic-DTO041064/tit[a-f0-9]{8}" cms:title="ssDNA文库所需量" id="xre[a-f0-9]{8}"/>',
            )
            self.assertNotIn("第53 页", t64)
            self.assertNotIn("表 25", t64)
            self.assertNotIn("keyref=", t64)
            self.assertIn(
                'cms:title="PE测序的MGI Barcode文件"',
                t157,
            )
            self.assertRegex(
                t157,
                r'<xref href="DTO041157\.dita#topic-DTO041157/tit[a-f0-9]{8}" cms:title="PE测序的MGI Barcode文件" id="xre[a-f0-9]{8}"/>',
            )
            self.assertNotIn("图 121", t157)
            self.assertNotIn("keyref=", t157)
            self.assertRegex(t64, r'<table id="tab[a-f0-9]{8}">')
            self.assertRegex(t64, r'<title id="tit[a-f0-9]{8}">ssDNA文库所需量</title>')
            self.assertRegex(t157, r'<fig id="fig[a-f0-9]{8}">')
            self.assertRegex(t157, r'<title id="tit[a-f0-9]{8}">PE测序的MGI Barcode文件</title>')
            self.assertRegex(t157, r'<image [^>]*id="ima[a-f0-9]{8}"')

    def test_chapter_xrefs_use_ime_topic_path_without_keyref(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "book.ditamap").write_text(
                '<bookmap><topicref href="DTO041061.dita"/>'
                '<topicref href="DTO041064.dita"/></bookmap>',
                encoding="utf-8",
            )
            Path(tmpdir, "DTO041061.dita").write_text(
                '<?xml version="1.0"?>\n'
                '<topic id="topic-DTO041061">'
                '<title id="title_DTO041061">试剂盒暂存</title>'
                '<body>\n<p>参考<xref href="DTO041064.dita" cms:title="制备G99 FCL SE100 DNB"/>。</p>\n'
                "</body></topic>\n",
                encoding="utf-8",
            )
            Path(tmpdir, "DTO041064.dita").write_text(
                '<?xml version="1.0"?>\n'
                '<topic id="topic-DTO041064">'
                '<title id="title_DTO041064">制备G99 FCL SE100 DNB</title>'
                '<body>\n<p>正文</p>\n'
                "</body></topic>\n",
                encoding="utf-8",
            )
            _postprocess_dita_topics(tmpdir)
            t61 = Path(tmpdir, "DTO041061.dita").read_text(encoding="utf-8")
            self.assertRegex(
                t61,
                r'<xref href="DTO041064\.dita#topic-DTO041064/title_DTO041064" cms:title="制备G99 FCL SE100 DNB" id="xre[a-f0-9]{8}"/>',
            )
            self.assertNotIn("keyref=", t61)

    def test_idml_xref_uses_paragraph_destination_caption(self):
        import xml.etree.ElementTree as ET
        import app.api.convert as conv

        story = (
            '<ParagraphStyleRange AppliedParagraphStyle="ParagraphStyle/Figure:Title-CN">'
            "<CharacterStyleRange>"
            '<ParagraphDestination Self="ParagraphDestination/锚点 52" Name="锚点 52"/>'
            "<Content>PE测序的MGI Barcode文件</Content>"
            "</CharacterStyleRange></ParagraphStyleRange>"
        )
        titles = _idml_collect_paragraph_destination_titles(story)
        self.assertEqual(
            titles.get("ParagraphDestination/锚点 52"),
            "PE测序的MGI Barcode文件",
        )
        designmap = (
            '<Hyperlink Self="u52d7" Name="交叉引用 11" Source="u4a8d">'
            "<Properties>"
            '<Destination type="object">ParagraphDestination/锚点 52</Destination>'
            "</Properties></Hyperlink>"
        )
        mapping = _idml_collect_hyperlink_source_destinations(designmap)
        self.assertEqual(mapping.get("u4a8d"), "ParagraphDestination/锚点 52")
        saved = conv._IDML_XREF_DEST_TITLES
        conv._IDML_XREF_DEST_TITLES = {"u4a8d": "PE测序的MGI Barcode文件"}
        try:
            elem = ET.fromstring(
                '<CrossReferenceSource Self="u4a8d" AppliedFormat="u1fdd">'
                "<CharacterStyleRange><Content>第</Content></CharacterStyleRange>"
                '<CharacterStyleRange><TextVariableInstance ResultText="154"/></CharacterStyleRange>'
                '<CharacterStyleRange><Content>页 “图 121”</Content></CharacterStyleRange>'
                "</CrossReferenceSource>"
            )
            self.assertEqual(
                _idml_xref_marker(elem),
                "[[XREF:PE测序的MGI Barcode文件#154]]",
            )
        finally:
            conv._IDML_XREF_DEST_TITLES = saved
        xml = _content_to_dita_xml(
            "准备Barcode文件",
            "参考[[XREF:PE测序的MGI Barcode文件#154]]。\n",
            "concept",
            "DTO041156",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
            xref_map={"Barcode文件": "DTO041157"},
        )
        self.assertIn('<xref cms:title="PE测序的MGI Barcode文件"/>', xml)
        self.assertNotIn("DTO041157.dita", xml)
        self.assertNotIn("图 121", xml)

    def test_two_col_fig_table_entries_align_bottom(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "DTO041170.dita").write_text(
                '<topic><body><table><tgroup cols="2"><tbody><row>'
                '<entry><fig><title>选择自定义</title>'
                '<image href="a.svg"></image></fig></entry>'
                '<entry><fig><title>创建自定义方案</title>'
                '<image href="b.svg"></image></fig></entry>'
                "</row></tbody></tgroup></table></body></topic>",
                encoding="utf-8",
            )
            _postprocess_dita_topics(tmpdir)
            text = Path(tmpdir, "DTO041170.dita").read_text(encoding="utf-8")
            self.assertEqual(text.count('valign="bottom"'), 2)

    def test_table_fig_titles_get_ids_for_ime_xref_picker(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "DTO041065.dita").write_text(
                '<?xml version="1.0"?>\n'
                '<topic cms:number="DTO041065">'
                '<title id="title_DTO041065">制备DNB</title>'
                '<body id="body_DTO041065"><ol><li><p>准备反应体系：</p>\n'
                '<table><title>DNB制备反应体系1</title><tgroup cols="1"/></table>\n'
                "</li></ol>\n"
                "<fig><title>PE测序的MGI Barcode文件</title>"
                '<image href="image/x.svg"></image></fig>\n'
                "</body></topic>\n",
                encoding="utf-8",
            )
            _postprocess_dita_topics(tmpdir)
            text = Path(tmpdir, "DTO041065.dita").read_text(encoding="utf-8")
            self.assertRegex(text, r'<table id="tab[a-f0-9]{8}">')
            self.assertRegex(text, r'<title id="tit[a-f0-9]{8}">DNB制备反应体系1</title>')
            self.assertRegex(text, r'<fig id="fig[a-f0-9]{8}">')
            self.assertRegex(text, r'<title id="tit[a-f0-9]{8}">PE测序的MGI Barcode文件</title>')
            self.assertRegex(text, r'<image [^>]*id="ima[a-f0-9]{8}"')
            self.assertIn('id="title_DTO041065"', text)
            self.assertIn('id="body_DTO041065"', text)

    def test_index_chapter_emits_backmatter_indexlist(self):
        lines = []
        topic_roots = [
            {"topic": {"title": "产品概述", "filename": "CTO041001.dita", "id": "CTO041001", "topic_kind": "chapter"}, "children": []},
            {"topic": {"title": "索引", "filename": "CTO041189.dita", "id": "CTO041189", "topic_kind": "chapter", "is_appendix": True}, "children": []},
        ]
        _append_bookmap_topics(lines, topic_roots, "20261110_120000", "zh-CN")
        output = "\n".join(lines)
        self.assertIn("<backmatter ", output)
        self.assertIn('cms:type="backmatter"', output)
        self.assertIn("<indexlist ", output)
        self.assertIn('cms:type="indexlist"', output)
        self.assertIn("</booklists>", output)
        self.assertNotIn('navtitle="索引"', output)
        self.assertNotIn("CTO041189.dita", output)

    def test_manufacturer_and_specs_emit_appendix_not_frontmatter(self):
        lines = []
        topic_roots = [
            {"topic": {"title": "Product overview", "filename": "CTO041001.dita", "id": "CTO041001", "topic_kind": "chapter"}, "children": []},
            {"topic": {"title": "Operation", "filename": "CTO041011.dita", "id": "CTO041011", "topic_kind": "chapter"}, "children": []},
            {"topic": {"title": "Technical specifications", "filename": "CTO041016.dita", "id": "CTO041016", "topic_kind": "chapter", "is_appendix": True}, "children": []},
            {"topic": {"title": "Manufacturer information", "filename": "DTO041017.dita", "id": "DTO041017", "topic_kind": "chapter", "is_appendix": True}, "children": []},
            {"topic": {"title": "Index", "filename": "", "id": "", "topic_kind": "chapter", "is_index_list": True}, "children": []},
        ]
        _append_bookmap_topics(lines, topic_roots, "20261202_120000", "en-US")
        output = "\n".join(lines)
        self.assertIn('<chapter navtitle="Product overview"', output)
        self.assertIn('<chapter navtitle="Operation"', output)
        self.assertIn('<appendix navtitle="Technical specifications"', output)
        self.assertIn('<appendix navtitle="Manufacturer information"', output)
        self.assertIn("<backmatter ", output)
        self.assertIn("<indexlist ", output)
        self.assertNotIn('navtitle="Manufacturer information" xml:lang="en-US" id="PN', output.split("<appendix")[0] if "<appendix" in output else output)

    def test_system_guide_detection_and_image_width_policy(self):
        self.assertTrue(_is_system_guide_source(
            "H-020-000876-00 DNBSEQ-G99RS 系统操作指南.idml",
        ))
        self.assertTrue(_is_system_guide_source(
            "DNBSEQ-G99RS System Guide.idml",
        ))
        self.assertFalse(_is_system_guide_source(
            "DNBSEQ-T1+RS 基因测序仪快速操作指南.idml",
        ))
        self.assertFalse(_is_system_guide_source(
            "MGIEasy 全基因组甲基化建库试剂盒使用说明书.docx",
        ))
        self.assertFalse(_should_limit_dita_image_widths(True))
        self.assertFalse(_should_limit_dita_image_widths(False))

    def test_system_guide_empty_parent_maps_xref_to_itself(self):
        prepared = [
            (
                {"title": "进行前期准备", "content": "", "has_children": True},
                "进行前期准备",
                "task",
                "DTO041010",
                "DTO041010.dita",
                "task",
            ),
            (
                {"title": "准备耗材", "content": "body", "has_children": False},
                "准备耗材",
                "task",
                "DTO041011",
                "DTO041011.dita",
                "task",
            ),
        ]
        xref_map = _build_xref_map(prepared, is_system_guide=True)
        self.assertEqual(xref_map.get("进行前期准备"), "DTO041010")
        default_map = _build_xref_map(prepared)
        self.assertEqual(default_map.get("进行前期准备"), "DTO041011")

    def test_system_guide_xref_period_stays_in_paragraph(self):
        xml = _content_to_dita_xml(
            "步骤",
            "参考[[XREF:准备耗材]][[I]]。[[/I]]\n",
            "task",
            "DTO041012",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
            xref_map={"准备耗材": "DTO041011"},
            is_system_guide=True,
        )
        self.assertIn(
            '<xref href="DTO041011.dita" cms:title="准备耗材"/>。',
            xml,
        )
        self.assertNotIn("<i>。</i>", xml)
        self.assertIn("<p>", xml)
        kept = _content_to_dita_xml(
            "步骤",
            "参考[[XREF:准备耗材]][[I]]。[[/I]]\n",
            "task",
            "DTO041012",
            "zh-CN",
            topic_kind="task",
            source_format="idml",
            xref_map={"准备耗材": "DTO041011"},
        )
        self.assertIn(
            '<xref href="DTO041011.dita" cms:title="准备耗材"/>。',
            kept,
        )
        self.assertNotIn("<i>。</i>", kept)
        self.assertEqual(
            _unwrap_italic_punct_after_xref(
                '<p>参考<xref href="DTO041011.dita" cms:title="准备耗材"/><i>。</i></p>'
            ),
            '<p>参考<xref href="DTO041011.dita" cms:title="准备耗材"/>。</p>',
        )

    def test_cell_paragraph_marker_is_not_uicontrol(self):
        xml = _content_to_dita_xml(
            "Ensure",
            "Ensure[[P]]that the reagent is loaded.\n",
            "concept",
            "DTO041005",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertNotIn("<uicontrol>P</uicontrol>", xml)
        self.assertIn("<p>Ensure</p>", xml)
        self.assertIn("<p>that the reagent is loaded.</p>", xml)

    def test_nested_cell_note_splits_paragraph_marker(self):
        xml = _content_to_dita_xml(
            "Run",
            "| Status | Detail |\n"
            "| :--- | :--- |\n"
            "| Ready | sequencing.[[P]][[NOTE:tip]]Keep the flow cell.[[/NOTE]] |\n",
            "concept",
            "DTO041071",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertNotIn("<uicontrol>P</uicontrol>", xml)
        self.assertIn("<p>sequencing.</p>", xml)
        self.assertIn('<note type="tip">', xml)
        self.assertIn("Keep the flow cell.", xml)

    def test_indexterm_folds_into_matching_uicontrol(self):
        xml = _content_to_dita_xml(
            "Software",
            "Click [[INDEX:Upload]][[UI]]Upload[[/UI]] to start.\n",
            "concept",
            "DTO041033",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("<uicontrol><indexterm>Upload</indexterm></uicontrol>", xml)
        self.assertNotIn("</indexterm><uicontrol>Upload</uicontrol>", xml)

    def test_xref_page_zero_is_omitted(self):
        import xml.etree.ElementTree as ET

        zero = ET.fromstring(
            "<CrossReferenceSource>"
            "<Content>Rear view on Page</Content>"
            '<TextVariableInstance ResultText="0"/>'
            "</CrossReferenceSource>"
        )
        self.assertEqual(_idml_xref_marker(zero), "[[XREF:Rear view]]")
        numbered = ET.fromstring(
            "<CrossReferenceSource>"
            "<Content>Rear view on Page</Content>"
            '<TextVariableInstance ResultText="12"/>'
            "</CrossReferenceSource>"
        )
        self.assertEqual(_idml_xref_marker(numbered), "[[XREF:Rear view#12]]")

    def test_regulation_year_stays_with_identifier(self):
        md = _idml_cell_markdown(
            [
                ("IEC 61010-2-010", None),
                ("2019", None),
                ("Safety requirements for electrical equipment", None),
            ]
        )
        self.assertIn("IEC 61010-2-010 2019", md)
        self.assertNotIn("IEC 61010-2-010[[P]]2019", md)
        xml = _content_to_dita_xml(
            "Standards",
            f"| {md} |\n| :--- |\n",
            "concept",
            "CTO041093",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("<p>IEC 61010-2-010 2019</p>", xml)
        self.assertIn("<p>Safety requirements for electrical equipment</p>", xml)

    def test_full_rowspan_header_stays_in_tbody_with_gray(self):
        xml = _content_to_dita_xml(
            "Performance specifications",
            "[[THEAD:0]]\n"
            "| Performance requirement[[SPAN:1,3]] | Experiment | Accuracy rate | Precision rate |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| [[SPANC]] | 1 | 99.7% | 0.06% |\n"
            "| [[SPANC]] | 2 | 99.6% | 0.06% |\n",
            "concept",
            "CTO041094",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertNotIn("<thead>", xml)
        self.assertIn('morerows="2"', xml)
        self.assertIn('vf:bgcolor="#C0C0C0"', xml)
        self.assertIn("Performance requirement", xml)

    def test_native_svg_uses_cubic_when_handles_differ(self):
        curved = _idml_svg_path_d(
            [((0.0, 0.0), (0.0, 0.0), (10.0, 0.0)), ((20.0, 0.0), (10.0, 0.0), (20.0, 0.0))],
            False,
            0.0,
            0.0,
        )
        self.assertIn("C", curved)
        straight = _idml_svg_path_d(
            [((0.0, 0.0), (0.0, 0.0), (0.0, 0.0)), ((10.0, 0.0), (10.0, 0.0), (10.0, 0.0))],
            True,
            0.0,
            0.0,
        )
        self.assertIn("L", straight)
        self.assertNotIn("C", straight)

    def test_untitled_parts_table_is_absorbed_into_figure(self):
        xml = _content_to_dita_xml(
            "DNB loader overview",
            "[[FIGCAP]]Rear view\n\n"
            "![rear](image/rear.svg)\n\n"
            "| No. | Name | Description |\n"
            "| :--- | :--- | :--- |\n"
            "| 1 | Wheel | Used for moving the device. |\n",
            "concept",
            "DTO041038",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        fig_start = xml.find("<fig")
        fig_end = xml.find("</fig>")
        table_pos = xml.find("<table")
        self.assertGreaterEqual(fig_start, 0)
        self.assertGreater(table_pos, fig_start)
        self.assertLess(table_pos, fig_end)
        self.assertEqual(xml.find("<table", fig_end), -1)
        self.assertIn("Wheel", xml[fig_start:fig_end])

    def test_parts_legend_absorbs_preceding_image_table(self):
        xml = _content_to_dita_xml(
            "DNB loader overview",
            "[[TABCAP]]Basic components\n"
            "| ![front](image/front.svg) | ![back](image/back.svg) |\n"
            "| :--- | :--- |\n\n"
            "| No. | Name | Description |\n"
            "| :--- | :--- | :--- |\n"
            "| 1 | Upper cover | Fastens the flow cell. |\n",
            "concept",
            "DTO041038",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        fig_start = xml.find("<fig")
        fig_end = xml.find("</fig>")
        self.assertGreaterEqual(fig_start, 0)
        fragment = xml[fig_start:fig_end]
        self.assertIn("Basic components", fragment)
        self.assertIn("Upper cover", fragment)
        self.assertIn("<table", fragment)
        self.assertEqual(xml.find("<table", fig_end), -1)

    def test_regulation_spaced_year_is_not_split_from_id(self):
        md = _idml_cell_markdown(
            [
                ("IEC 61010-2-010 2019", "ul"),
                (
                    "Safety requirements for electrical equipment for the heating of materials",
                    None,
                ),
            ]
        )
        self.assertIn("IEC 61010-2-010 2019", md)
        self.assertNotIn("IEC 61010-2-010[[P]]2019", md)
        xml = _content_to_dita_xml(
            "Standards",
            f"| {md} |\n| :--- |\n",
            "concept",
            "CTO041093",
            "en-US",
            topic_kind="concept",
            source_format="idml",
        )
        self.assertIn("<p>IEC 61010-2-010 2019</p>", xml)

    def test_pair_mixed_figs_keeps_inner_legend_table(self):
        xml = (
            "<topic><body>\n"
            '<fig id="fig1"><image href="image/image_200H_frontview_EN.svg" '
            'width="44.1mm" height="41.2mm"></image></fig>\n'
            '<fig id="fig2"><title id="tit1">Basic components</title>'
            '<image href="image/image_200H_backview_EN.svg" '
            'width="28.9mm" height="35.1mm"></image>'
            "<table id=\"tab1\"><tgroup cols=\"3\"><tbody>"
            "<row><entry><p>No.</p></entry>"
            "<entry><p>Name</p></entry>"
            "<entry><p>Description</p></entry></row>"
            "<row><entry><p>1</p></entry>"
            "<entry><p>Upper cover</p></entry>"
            "<entry><p>Fastens the flow cell.</p></entry></row>"
            "</tbody></tgroup></table></fig>\n"
            "</body></topic>"
        )
        out = _pair_adjacent_dita_figures(xml)
        fig_start = out.find("<fig")
        fig_end = out.find("</fig>")
        self.assertGreaterEqual(fig_start, 0)
        fragment = out[fig_start:fig_end]
        self.assertIn("Basic components", fragment)
        self.assertIn("image_200H_frontview_EN.svg", fragment)
        self.assertIn("image_200H_backview_EN.svg", fragment)
        self.assertIn("Upper cover", fragment)
        self.assertIn("<table", fragment)
        self.assertEqual(out.find("<table", fig_end), -1)


    def test_precautions_topic_list_is_not_wrapped_as_note(self):
        xml = (
            '<topic cms:title="注意事项"><title>注意事项</title>'
            "<body><ul>"
            "<li><p>本产品仅用于科研用途，不用于临床诊断，使用前请仔细阅读本说明书。</p></li>"
            "<li><p>实验前请熟悉和掌握需使用的各种仪器的操作方法和注意事项。</p></li>"
            "</ul></body></topic>"
        )
        out = _wrap_noteish_top_level_lists(xml)
        self.assertNotIn('<note type="tip">', out)
        self.assertIn("<ul>", out)

    def test_nested_platform_label_list_becomes_nested_ul(self):
        xml = _content_to_dita_xml(
            "适配测序平台",
            "- 文库适配测序平台：\n"
            "  - DNBSEQ-T1+RS\n"
            "  - DNBSEQ-T7+RS\n"
            "  - DNBSEQ-T7RS\n"
            "- cDNA文库测序类型：\n"
            "  - 100（1链）+100（2链）+10\n",
            "concept",
            "DTO041005",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn("<li><p>文库适配测序平台：</p>", xml)
        self.assertIn("<li><p>DNBSEQ-T1+RS</p></li>", xml)
        platform_li = xml.split("<li><p>文库适配测序平台：</p>", 1)[1]
        nested = platform_li.split("</li>", 1)[0]
        self.assertIn("<ul>", nested)
        self.assertIn("DNBSEQ-T7RS", xml)
        self.assertLess(xml.index("<li><p>文库适配测序平台：</p>"), xml.index("<li><p>DNBSEQ-T1+RS</p></li>"))

    def test_outline_procedure_steps_become_ol(self):
        xml = _content_to_dita_xml(
            "细胞固定",
            "1. 细胞悬液转移至15mL低吸附离心管，4℃离心5 min，弃上清。\n"
            "注意：若细胞已重悬在200μL PBS中，可省略此步。\n"
            "1. 向200 μL细胞悬液中加入800 μL Fixation Buffer，阔口枪头轻柔吸打混匀。\n",
            "task",
            "DTO041022",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn("<ol>", xml)
        self.assertIn("<li><p>细胞悬液转移至15mL低吸附离心管，4℃离心5 min，弃上清。</p>", xml)
        self.assertIn('<note type="caution">', xml)
        self.assertEqual(xml.count("<li>"), 2)

    def test_docx_accepts_revisions_and_emits_procedure_ol(self):
        import tempfile
        from docx import Document
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        def make_run(text):
            run = OxmlElement("w:r")
            node = OxmlElement("w:t")
            if text[:1].isspace() or text[-1:].isspace():
                node.set(qn("xml:space"), "preserve")
            node.text = text
            run.append(node)
            return run

        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "steps.docx")
            doc = Document()
            doc.add_paragraph("3.2 细胞固定", style="Heading 2")
            paragraph = doc.add_paragraph()
            paragraph._p.append(make_run("3."))
            deleted = OxmlElement("w:del")
            deleted.set(qn("w:id"), "1")
            deleted.set(qn("w:author"), "tester")
            del_run = OxmlElement("w:r")
            del_text = OxmlElement("w:delText")
            del_text.text = "x"
            del_run.append(del_text)
            deleted.append(del_run)
            paragraph._p.append(deleted)
            inserted = OxmlElement("w:ins")
            inserted.set(qn("w:id"), "2")
            inserted.set(qn("w:author"), "tester")
            inserted.append(make_run("2.1 细胞悬液转移至15mL低吸附离心管，弃上清。"))
            paragraph._p.append(inserted)
            doc.add_paragraph("3.2.2 向细胞悬液中加入Fixation Buffer，轻柔吸打混匀。")
            doc.save(path)
            markdown = _docx_to_markdown(path)
        self.assertIn("1. 细胞悬液转移至15mL低吸附离心管，弃上清。", markdown)
        self.assertIn("1. 向细胞悬液中加入Fixation Buffer，轻柔吸打混匀。", markdown)
        self.assertNotIn("3.2.1", markdown)
        self.assertNotIn("3.x", markdown)

    def test_docx_label_and_list_paragraphs_nest_as_ul(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "platforms.docx")
            doc = Document()
            doc.add_paragraph("1.3 适配测序平台", style="Heading 2")
            doc.add_paragraph("文库适配测序平台：")
            doc.add_paragraph("DNBSEQ-T1+RS", style="List Paragraph")
            doc.add_paragraph("DNBSEQ-T7+RS", style="List Paragraph")
            doc.add_paragraph("DNBSEQ-T7RS", style="List Paragraph")
            doc.save(path)
            markdown = _docx_to_markdown(path)
        self.assertIn("- 文库适配测序平台：", markdown)
        self.assertIn("  - DNBSEQ-T1+RS", markdown)
        self.assertIn("  - DNBSEQ-T7RS", markdown)
        xml = _content_to_dita_xml(
            "适配测序平台", markdown.split("适配测序平台", 1)[-1],
            "concept", "DTO041005", "zh-CN", topic_kind="task",
        )
        self.assertIn("<li><p>文库适配测序平台：</p>", xml)
        self.assertIn("<li><p>DNBSEQ-T1+RS</p></li>", xml)

    def test_docx_table_emits_word_colwidths(self):
        from docx.oxml.ns import qn

        table = DocxTableMarkdownTest()._real_table(
            2,
            2,
            {
                (0, 0): "仪器",
                (0, 1): "单细胞液滴生成仪",
                (1, 0): "仪器",
                (1, 1): "超净工作台",
            },
            merges=[((0, 0), (1, 0))],
            heading="客户自备物料清单",
        )
        grid = table._tbl.find(qn("w:tblGrid"))
        cols = grid.findall(qn("w:gridCol"))
        cols[0].set(qn("w:w"), "851")
        cols[1].set(qn("w:w"), "8706")
        lines = _docx_table_to_markdown(table, heading="客户自备物料清单")
        self.assertIn("[[COLW:0.09*,0.91*]]", lines)
        self.assertIn("[[ROWHEADER:firstcol]]", lines)
        xml = _content_to_dita_xml(
            "客户自备物料清单",
            "表1-3 客户自备物料清单\n" + "\n".join(lines),
            "concept",
            "DTO041008",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn('colwidth="0.09*"', xml)
        self.assertIn('colwidth="0.91*"', xml)
        self.assertIn('rowheader="firstcol"', xml)

    def test_empty_docx_table_is_dropped(self):
        table = DocxTableMarkdownTest()._real_table(
            2, 4,
            {(0, 0): "", (0, 1): "", (0, 2): "", (0, 3): ""},
            header_rows=1,
        )
        self.assertEqual(_docx_table_to_markdown(table), [])

    def test_empty_header_rows_are_dropped_before_real_header(self):
        table = DocxTableMarkdownTest()._real_table(
            3, 4,
            {
                (1, 0): "试剂盒种类",
                (1, 1): "组分信息",
                (1, 2): "管盖颜色",
                (1, 3): "规格及数量",
                (2, 0): "盒1",
                (2, 1): "PCR Mix",
                (2, 2): "透明",
                (2, 3): "1",
            },
            header_rows=1,
        )
        lines = _docx_table_to_markdown(table)
        self.assertEqual(lines[0], "[[THEAD:1]]")
        joined = "\n".join(lines)
        self.assertIn("试剂盒种类", joined)
        self.assertNotIn("|  |  |  |  |", joined)
        xml = _content_to_dita_xml(
            "试剂准备", "\n".join(lines), "concept", "DTO041050", "zh-CN",
            topic_kind="task",
        )
        self.assertIn("<thead>", xml)
        self.assertIn("试剂盒种类", xml)
        self.assertNotIn("<row>\n              </row>", xml)

    def test_page_split_reagent_tables_are_merged(self):
        import tempfile
        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "kits.docx")
            doc = Document()
            first = doc.add_table(rows=2, cols=4)
            first.cell(0, 0).text = "试剂盒种类"
            first.cell(0, 1).text = "组分信息"
            first.cell(0, 2).text = "管盖颜色"
            first.cell(0, 3).text = "规格及数量"
            first.cell(1, 0).text = "盒1 试剂盒套装"
            first.cell(1, 1).text = "PCR Mix"
            first.cell(1, 2).text = "透明"
            first.cell(1, 3).text = "1"
            second = doc.add_table(rows=2, cols=4)
            second.cell(1, 0).text = "盒5 试剂盒套装"
            second.cell(1, 1).text = "primer"
            second.cell(1, 2).text = "蓝"
            second.cell(1, 3).text = "1"
            doc.save(path)
            markdown = _docx_to_markdown(path)
        self.assertEqual(markdown.count("[[THEAD:"), 1)
        self.assertIn("盒1 试剂盒套装", markdown)
        self.assertIn("盒5 试剂盒套装", markdown)
        xml = _content_to_dita_xml(
            "试剂准备", markdown, "concept", "DTO041051", "zh-CN", topic_kind="task",
        )
        self.assertEqual(xml.count("<table"), 1)
        self.assertIn("盒5 试剂盒套装", xml)

    def test_qie_wu_inside_list_item_stays_a_list_item(self):
        xml = _content_to_dita_xml(
            "注意事项",
            "- 所有样本及试剂应避免直接接触皮肤和眼睛，切勿吞咽。\n"
            "- 所有样本和各种废弃物均应按相关法规规定进行污染物处理。",
            "concept", "DTO041052", "zh-CN", topic_kind="concept",
        )
        self.assertEqual(xml.count("<li>"), 2)
        self.assertNotIn("<note", xml)
        self.assertIn("切勿吞咽", xml)

    def test_qing_wu_sentence_without_colon_stays_paragraph(self):
        xml = _content_to_dita_xml(
            "储存",
            "请勿将其置于室温以上的环境中。",
            "concept", "DTO041053", "zh-CN", topic_kind="concept",
        )
        self.assertIn("<p>请勿将其置于室温以上的环境中。</p>", xml)
        self.assertNotIn("<note", xml)

    def test_attention_example_and_enum_items_share_one_note_list(self):
        xml = _content_to_dita_xml(
            "cDNA扩增",
            "- [[B]]注意：[[/B]]\n\n"
            "[[B]]针对不同样本和不同的细胞投入量，PCR循环数可适当调整。[[/B]]\n\n"
            "[[B]]例[[/B]][[B]]：[[/B]]\n\n"
            "[[B]]【1】第一项。[[/B]]\n\n"
            "[[B]]【2】第二项。[[/B]]\n\n"
            "[[B]]【3】第三项。[[/B]]",
            "concept", "DTO041054", "zh-CN", topic_kind="task",
        )
        self.assertEqual(xml.count("<note "), 1)
        self.assertIn('<note type="caution">', xml)
        self.assertIn("<ul>", xml)
        self.assertIn("针对不同样本和不同的细胞投入量", xml)
        self.assertIn("<li><p>例：</p></li>", xml)
        self.assertIn("<li><p>第一项。</p></li>", xml)
        self.assertIn("<li><p>第三项。</p></li>", xml)
        self.assertLess(xml.index("针对不同样本"), xml.index("<ul>"))
        self.assertGreater(xml.index("</note>"), xml.index("第三项"))

    def test_operation_precaution_paragraphs_become_ul(self):
        xml = _content_to_dita_xml(
            "DNA Clean Beads操作注意事项",
            "使用前请充分混匀。\n\n请勿剧烈震荡。",
            "concept", "DTO041055", "zh-CN", topic_kind="concept",
        )
        wrapped = _wrap_operation_precaution_paragraphs(xml)
        self.assertIn("<ul>", wrapped)
        self.assertIn("<li><p>使用前请充分混匀。</p></li>", wrapped)
        self.assertIn("<li><p>请勿剧烈震荡。</p></li>", wrapped)

    def test_sequencer_and_read_before_lines_are_paragraphs(self):
        xml = _content_to_dita_xml(
            "测序试剂准备",
            "- 测序仪：DNBSEQ-G400RS、DNBSEQ-T7RS\n"
            "- DNBSEQ-G400RS高通量测序试剂套装\n"
            "- DNBSEQ-T7RS高通量测序试剂套装\n"
            "- 测序前请仔细阅读基因测序仪用户手册。",
            "concept",
            "DTO041055",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn("<p>测序仪：DNBSEQ-G400RS、DNBSEQ-T7RS</p>", xml)
        self.assertIn("<p>测序前请仔细阅读基因测序仪用户手册。</p>", xml)
        self.assertIn("<li><p>DNBSEQ-G400RS高通量测序试剂套装</p></li>", xml)
        self.assertIn("<li><p>DNBSEQ-T7RS高通量测序试剂套装</p></li>", xml)
        self.assertLess(xml.index("测序仪："), xml.index("<ul>"))
        self.assertGreater(xml.index("测序前请仔细阅读"), xml.index("</ul>"))

    def test_sequencer_paragraph_after_kit_list_stays_outside_ul(self):
        xml = _content_to_dita_xml(
            "仪器、试剂和耗材准备",
            "测序仪：DNBSEQ-T7RS\n"
            "- DNBSEQ-T7RS 高通量测序试剂套装(FCL PE100) V2.0\n"
            "- DNBSEQ-T7RS 高通量测序试剂套装(FCL PE150) V2.0\n"
            "测序前请仔细阅读对应的说明书《DNBSEQ T7RS 高通量测序试剂套装使用说明书》，并严格按照说明书的内容进行操作。",
            "concept",
            "DTO041058",
            "zh-CN",
            topic_kind="task",
        )
        self.assertIn("<p>测序仪：DNBSEQ-T7RS</p>", xml)
        self.assertIn("<p>测序前请仔细阅读对应的说明书《DNBSEQ T7RS 高通量测序试剂套装使用说明书》，并严格按照说明书的内容进行操作。</p>", xml)
        self.assertLess(xml.index("</ul>"), xml.index("测序前请仔细阅读"))
        last_li = xml[xml.rfind("<li>"):xml.rfind("</li>") + 5]
        self.assertNotIn("测序前请仔细阅读", last_li)

    def test_empty_para_image_before_caption_overwrites_leftover_scrap(self):
        import tempfile
        from PIL import Image
        from docx import Document

        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = str(Path(tmpdir) / "oligo.docx")
            leftover_dir = str(Path(tmpdir) / "oligo_media")
            Path(leftover_dir).mkdir()
            Image.new("RGB", (130, 130), "red").save(
                str(Path(leftover_dir) / "docx_image_001.png")
            )
            large_path = str(Path(tmpdir) / "large.png")
            Image.new("RGB", (1146, 430), "blue").save(large_path)
            doc = Document()
            doc.add_paragraph().add_run().add_picture(large_path)
            doc.add_paragraph()
            doc.add_paragraph("图7-1 Oligo文库片段分布图（使用2100片段分析仪检测参考图）")
            doc.save(docx_path)
            markdown = _docx_to_markdown(docx_path)
            with Image.open(str(Path(leftover_dir) / "docx_image_001.png")) as img:
                self.assertGreater(img.size[0], 400)
            self.assertIn("docx_image_001.png", markdown)
            self.assertIn("Oligo文库片段分布图", markdown)
            xml = _content_to_dita_xml(
                "文库质控",
                "\n".join(
                    line for line in markdown.splitlines() if not line.startswith("# ")
                ),
                "concept",
                "DTO041044",
                "zh-CN",
                topic_kind="task",
            )
            self.assertIn("<image href=", xml)
            self.assertIn("Oligo文库片段分布图", xml)
            self.assertIn("<fig>", xml)

    def test_disabled_numbering_joins_previous_list_item(self):
        import tempfile
        from docx import Document
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        def _set_num(paragraph, num_id):
            p_pr = paragraph._p.get_or_add_pPr()
            num_pr = OxmlElement("w:numPr")
            ilvl = OxmlElement("w:ilvl")
            ilvl.set(qn("w:val"), "0")
            num_id_el = OxmlElement("w:numId")
            num_id_el.set(qn("w:val"), str(num_id))
            num_pr.append(ilvl)
            num_pr.append(num_id_el)
            p_pr.append(num_pr)

        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "continue.docx")
            doc = Document()
            first = doc.add_paragraph("Connect the power cable", style="List Paragraph")
            _set_num(first, 1)
            cont = doc.add_paragraph("to the socket.", style="List Paragraph")
            _set_num(cont, 0)
            doc.save(path)
            markdown = _docx_to_markdown(path)
        self.assertIn("- Connect the power cable to the socket.", markdown)
        self.assertNotIn("\nto the socket.", markdown)

    def test_unlabeled_note_icons_prefix_note_and_drop_images(self):
        import tempfile
        from docx import Document
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmpdir:
            icon_a = str(Path(tmpdir) / "note_a.png")
            icon_b = str(Path(tmpdir) / "note_b.png")
            Image.new("RGB", (52, 25), "yellow").save(icon_a)
            Image.new("RGB", (49, 43), "orange").save(icon_b)
            path = str(Path(tmpdir) / "notes.docx")
            doc = Document()
            para = doc.add_paragraph()
            para.add_run().add_picture(icon_a)
            para.add_run("The default IP address of this device is 192.168.1.1.")
            para.add_run().add_picture(icon_b)
            warn = doc.add_paragraph()
            warn.add_run().add_picture(icon_a)
            warn.add_run("Do not stack devices.")
            warn.add_run().add_picture(icon_b)
            doc.save(path)
            markdown = _docx_to_markdown(path)
        self.assertIn("Note: The default IP address of this device is 192.168.1.1.", markdown)
        self.assertIn("Warning: Do not stack devices.", markdown)
        self.assertNotIn("![", markdown)
        xml = _content_to_dita_xml(
            "Network",
            "\n".join(line for line in markdown.splitlines() if not line.startswith("#")),
            "concept",
            "DTO041050",
            "en-US",
            topic_kind="concept",
        )
        self.assertIn('<note type="tip">', xml)
        self.assertIn('<note type="warning">', xml)
        self.assertIn("default IP address", xml)
        self.assertNotIn("<image", xml)

    def test_research_use_only_note_becomes_warning(self):
        xml = _content_to_dita_xml(
            "Product functions",
            "Note: This device is for research use only and not for clinical diagnosis.",
            "concept",
            "DTO041002",
            "en-US",
            topic_kind="concept",
            source_format="docx",
        )
        self.assertIn('<note type="warning">', xml)
        self.assertIn("research use only", xml)
        self.assertNotIn('<note type="tip">', xml)


if __name__ == "__main__":
    unittest.main()
