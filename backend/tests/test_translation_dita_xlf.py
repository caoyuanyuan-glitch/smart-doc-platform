import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api.translation import (  # noqa: E402
    DITA_TRANSLATION_EXTENSIONS,
    UNSUPPORTED_TRANSLATION_EXTENSIONS,
    _detect_xliff_namespace,
    _keeps_original_filename,
    _translate_dita_xml,
    _translate_zip_archive,
    _translate_xlf_xml,
    _zip_member_name,
)
from app.utils.document_parser import parse_dita_zip, parse_file  # noqa: E402

XLIFF_12 = "urn:oasis:names:tc:xliff:document:1.2"
XLIFF_20 = "urn:oasis:names:tc:xliff:document:2.0"


def _fake_translate(text, *_args, **_kwargs):
    return f"EN[{text}]"


class DitaXlfSupportTest(unittest.TestCase):
    def test_dita_is_no_longer_blocked(self):
        self.assertNotIn(".dita", UNSUPPORTED_TRANSLATION_EXTENSIONS)
        self.assertNotIn(".zip", UNSUPPORTED_TRANSLATION_EXTENSIONS)
        self.assertTrue({".dita", ".ditamap", ".xml"} <= DITA_TRANSLATION_EXTENSIONS)

    def _write(self, suffix: str, content: str) -> str:
        handle = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8")
        handle.write(content)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_12_translates_and_keeps_inline_markup(self, _mock):
        path = self._write(
            ".xlf",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<xliff xmlns="{XLIFF_12}" version="1.2"><file source-language="zh" target-language="en">'
            f"<body><trans-unit id=\"1\"><source>你好 <g id=\"1\">世界</g> 结束</source></trans-unit></body>"
            f"</file></xliff>",
        )
        content, originals, _ = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn('state="translated"', content)
        self.assertIn("<g", content)
        # One segment = one translation call, so the whole sentence is translated
        # together and the inline <g> keeps its place inside the sentence.
        # originals keep the plain sentence (tags stripped) for memory/self-check matching.
        self.assertEqual(originals, ["你好 世界 结束"])
        self.assertIn("EN[你好 <g id=\"1\">世界</g> 结束]", content)

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_20_is_supported(self, _mock):
        path = self._write(
            ".xlf",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<xliff xmlns="{XLIFF_20}" version="2.0" srcLang="zh" trgLang="en">'
            f'<file id="f1"><unit id="u1"><segment><source>你好</source></segment></unit></file></xliff>',
        )
        content, originals, _ = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("EN[你好]", content)
        self.assertIn('state="translated"', content)
        self.assertEqual(originals, ["你好"])

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_placeholder_text_is_not_translated(self, _mock):
        path = self._write(
            ".xlf",
            f'<xliff xmlns="{XLIFF_12}" version="1.2"><file><body>'
            f"<trans-unit id=\"1\"><source>按 <ph id=\"p1\">F1</ph> 继续</source></trans-unit>"
            f"</body></file></xliff>",
        )
        content, originals, _ = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("F1", content)
        self.assertNotIn("EN[F1]", content)
        self.assertEqual(originals, ["按  继续"])
        # The placeholder tail must not be appended twice during rebuild.
        target_segment = content.split("<target", 1)[1]
        self.assertEqual(target_segment.count("继续"), 1)

    def test_unknown_xliff_namespace_raises(self):
        path = self._write(
            ".xlf",
            '<xliff xmlns="urn:example:unknown" version="9.9"><file><body/></file></xliff>',
        )
        with self.assertRaises(ValueError):
            _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)

    def test_xliff_without_units_raises(self):
        path = self._write(
            ".xlf",
            f'<xliff xmlns="{XLIFF_12}" version="1.2"><file><body/></file></xliff>',
        )
        with self.assertRaises(ValueError):
            _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_dita_translates_text_and_keeps_structure(self, _mock):
        path = self._write(
            ".dita",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<!DOCTYPE topic PUBLIC "-//OASIS//DTD DITA Topic//EN" "topic.dtd">'
            '<topic xmlns:ditaarch="http://dita.oasis-open.org/architecture/2005/" id="t1">'
            "<title>标题</title><body><p>正文 <b>加粗</b> 结尾</p></body></topic>",
        )
        content, originals, _ = _translate_dita_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("<title>EN[标题]</title>", content)
        # The paragraph is one sentence; the inline <b> stays inside it.
        self.assertIn("EN[正文 <b>加粗</b> 结尾]", content)
        self.assertNotIn("EN[正文]", content)
        self.assertIn("ditaarch", content)
        self.assertIn("<!DOCTYPE topic", content)
        self.assertEqual(originals, ["标题", "正文 加粗 结尾"])

    def test_parser_reads_ditamap_and_xml(self):
        dita_path = self._write(
            ".ditamap",
            '<map xmlns:ditaarch="http://dita.oasis-open.org/architecture/2005/"><title>地图</title>'
            '<topicref href="a.dita"/></map>',
        )
        self.assertIn("地图", parse_file(dita_path))
        xml_path = self._write(".xml", "<root><p>内容</p></root>")
        self.assertIn("内容", parse_file(xml_path))

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_dita_codeblock_is_not_translated(self, _mock):
        path = self._write(
            ".dita",
            '<topic id="t1"><title>标题</title><body>'
            "<codeblock>print('hello')</codeblock><p>正文</p></body></topic>",
        )
        content, originals, _ = _translate_dita_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("print('hello')", content)
        self.assertNotIn("EN[print('hello')]", content)
        self.assertIn("EN[正文]", content)
        self.assertEqual(originals, ["标题", "正文"])

    def test_dita_sentence_with_inline_tags_is_one_translation_call(self):
        path = self._write(
            ".dita",
            "<topic><body><p>请确认 <uicontrol>电源</uicontrol> 已关闭，然后 <b>长按</b> 三秒。</p></body></topic>",
        )
        calls = []

        def _record(text, *_args, **_kwargs):
            calls.append(text)
            return f"EN[{text}]"

        with patch("app.api.translation._do_translate", side_effect=_record):
            content, _originals, _ = _translate_dita_xml(path, "ai", "kimi", "zh", "en", None)

        self.assertEqual(len(calls), 1, calls)
        self.assertIn("[[T0]]电源[[/T0]]", calls[0])
        self.assertIn("[[T1]]长按[[/T1]]", calls[0])
        self.assertIn("<uicontrol>电源</uicontrol>", content)
        self.assertIn("<b>长按</b>", content)

    def test_dita_table_and_list_units_translate_per_block(self):
        path = self._write(
            ".dita",
            "<topic><body>"
            "<ul><li>第一项</li><li>第二项</li></ul>"
            '<table><title>规格</title><tgroup cols="2"><tbody><row>'
            "<entry>名称</entry><entry>数值</entry></row></tbody></tgroup></table>"
            "</body></topic>",
        )
        calls = []

        def _record(text, *_args, **_kwargs):
            calls.append(text)
            return f"EN[{text}]"

        with patch("app.api.translation._do_translate", side_effect=_record):
            content, _originals, _ = _translate_dita_xml(path, "ai", "kimi", "zh", "en", None)

        self.assertEqual(calls, ["第一项", "第二项", "规格", "名称", "数值"])
        self.assertIn("<li>EN[第一项]</li>", content)
        self.assertIn("<entry>EN[名称]</entry>", content)

    def test_dita_keeps_restored_inline_tag_when_model_drops_token(self):
        path = self._write(
            ".dita",
            "<topic><body><p>请按 <b>开始</b> 继续。</p></body></topic>",
        )

        def _drop_tokens(text, *_args, **_kwargs):
            # Simulate a model that ignores the positional placeholders.
            stripped = text.replace("[[T0]]", "").replace("[[/T0]]", "")
            return f"EN[{stripped}]" if stripped.strip() else stripped

        with patch("app.api.translation._do_translate", side_effect=_drop_tokens):
            content, _originals, _ = _translate_dita_xml(path, "ai", "kimi", "zh", "en", None)

        # When the model drops the positional token, translation falls back to
        # in-place node translation so the markup keeps its original position.
        self.assertIn("<b>EN[开始]</b>", content)
        self.assertIn("EN[请按]", content)
        self.assertIn("EN[继续。]", content)

    def test_parser_reads_xliff_20(self):
        path = self._write(
            ".xlf",
            f'<xliff xmlns="{XLIFF_20}" version="2.0"><file id="f"><unit id="u">'
            f"<segment><source>你好</source><target>Hello</target></segment></unit></file></xliff>",
        )
        self.assertEqual(parse_file(path), "你好")

    def test_detect_namespace_variants(self):
        import lxml.etree as ET_LXML

        root_12 = ET_LXML.fromstring(f'<xliff xmlns="{XLIFF_12}" version="1.2"/>')
        root_20 = ET_LXML.fromstring(f'<xliff xmlns="{XLIFF_20}" version="2.0"/>')
        root_version_only = ET_LXML.fromstring('<xliff version="2.0"/>')
        self.assertEqual(_detect_xliff_namespace(root_12), XLIFF_12)
        self.assertEqual(_detect_xliff_namespace(root_20), XLIFF_20)
        # An unqualified root really has no namespace; version/segment decide 1.2 vs 2.0.
        self.assertEqual(_detect_xliff_namespace(root_version_only), "")
        self.assertEqual(_detect_xliff_namespace(ET_LXML.fromstring('<xliff version="1.2"/>')), "")

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_without_namespace_is_supported(self, _mock):
        path = self._write(
            ".xlf",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<xliff version="1.2"><file source-language="zh-CN" target-language="en-US"><body>'
            '<trans-unit id="1"><source xml:lang="zh-CN">已完成</source>'
            '<target xml:lang="en-US">Already done</target></trans-unit>'
            '<trans-unit id="2"><source xml:lang="zh-CN">待翻译</source>'
            '<target xml:lang="en-US"></target></trans-unit>'
            "</body></file></xliff>",
        )
        content, originals, translated = _translate_xlf_xml(path, "ai", "kimi", "zh-CN", "en-US", None)
        self.assertIn('<target xml:lang="en-US">Already done</target>', content)
        self.assertIn("EN[待翻译]", content)
        self.assertEqual(_mock.call_count, 1)
        self.assertEqual(originals, ["已完成", "待翻译"])
        self.assertEqual(translated, ["Already done", "EN[待翻译]"])

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_without_namespace_20_is_supported(self, _mock):
        path = self._write(
            ".xlf",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<xliff version="2.0" srcLang="zh" trgLang="en"><file id="f1"><unit id="u1">'
            "<segment><source>你好</source></segment></unit></file></xliff>",
        )
        content, originals, _ = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("EN[你好]", content)
        self.assertIn('state="translated"', content)
        self.assertEqual(originals, ["你好"])

    def _write_zip(self, members: dict) -> str:
        handle = tempfile.NamedTemporaryFile("wb", suffix=".zip", delete=False)
        handle.close()
        with zipfile.ZipFile(handle.name, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, payload in members.items():
                archive.writestr(name, payload)
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_zip_keeps_nested_layout_and_translates_every_member(self, mock):
        path = self._write_zip({
            "root.dita": "<topic><title>根标题</title><body><p>根正文</p></body></topic>",
            "docs/guide.dita": (
                '<topic><title>指南标题</title><body>'
                '<p>指南正文</p><xref href="sub/ref.dita">参见</xref></body></topic>'
            ),
            "docs/sub/ref.dita": "<topic><title>参考标题</title></topic>",
            "docs/guide.xlf": (
                '<xliff version="1.2"><file><body>'
                '<trans-unit id="1"><source>指南条目</source><target></target></trans-unit>'
                '<trans-unit id="2"><source>已完成条目</source>'
                "<target>Done already</target></trans-unit>"
                "</body></file></xliff>"
            ),
            "docs/img/logo.png": b"\x89PNG\r\n\x1a\nFAKE",
            "__MACOSX/docs/._guide.dita": b"appledouble",
            "docs/empty/": b"",
        })
        content, originals, translated = _translate_zip_archive(
            path, "ai", "kimi", "zh", "en", None
        )

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            # Folder hierarchy is preserved exactly.
            self.assertEqual(
                names,
                [
                    "root.dita",
                    "docs/guide.dita",
                    "docs/sub/ref.dita",
                    "docs/guide.xlf",
                    "docs/img/logo.png",
                    "__MACOSX/docs/._guide.dita",
                    "docs/empty/",
                ],
            )
            self.assertIn("EN[根标题]", archive.read("root.dita").decode("utf-8"))
            nested = archive.read("docs/sub/ref.dita").decode("utf-8")
            self.assertIn("EN[参考标题]", nested)
            guide = archive.read("docs/guide.dita").decode("utf-8")
            # href stays relative so sibling resolution still works.
            self.assertIn('href="sub/ref.dita"', guide)
            xlf = archive.read("docs/guide.xlf").decode("utf-8")
            self.assertIn("EN[指南条目]", xlf)
            # Existing target is never overwritten, even inside a package.
            self.assertIn("Done already", xlf)
            # Binary and unrecognized members stay byte-identical.
            self.assertEqual(archive.read("docs/img/logo.png"), b"\x89PNG\r\n\x1a\nFAKE")
            self.assertEqual(archive.read("__MACOSX/docs/._guide.dita"), b"appledouble")
            self.assertTrue(zipfile.ZipInfo("docs/empty/").is_dir())

        self.assertIn("根标题", originals)
        self.assertIn("EN[根标题]", translated)
        self.assertGreaterEqual(mock.call_count, 5)

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_zip_ignores_non_dita_xml_and_keeps_its_bytes(self, mock):
        metadata = b'<?xml version="1.0"?><config><item>keep-me-chinese</item></config>'
        path = self._write_zip({
            "content/topic.dita": "<topic><title>标题</title></topic>",
            "content/meta.xml": metadata,
        })
        content, originals, _ = _translate_zip_archive(path, "ai", "kimi", "zh", "en", None)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertEqual(archive.read("content/meta.xml"), metadata)
            self.assertIn("EN[标题]", archive.read("content/topic.dita").decode("utf-8"))
        self.assertEqual(originals, ["标题"])
        self.assertEqual(mock.call_count, 1)

    def test_zip_surfaces_translate_failures_instead_of_shipping_source(self):
        path = self._write_zip({
            "a/topic.dita": "<topic><title>坏文件</title></topic>",
            "a/valid.dita": "<topic><title>好文件</title></topic>",
        })

        def _flaky(text, *_args, **_kwargs):
            if "坏文件" in text:
                raise RuntimeError("model unavailable")
            return f"EN[{text}]"

        with patch("app.api.translation._do_translate", side_effect=_flaky):
            with self.assertRaises(ValueError) as ctx:
                _translate_zip_archive(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("a/topic.dita", str(ctx.exception))
        self.assertIn("model unavailable", str(ctx.exception))

    def test_zip_without_translatable_members_raises(self):
        path = self._write_zip({"a/readme.txt": "plain text", "a/logo.png": b"\x89PNG"})
        with self.assertRaises(ValueError):
            _translate_zip_archive(path, "ai", "kimi", "zh", "en", None)

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_zip_xliff_without_namespace_is_translated(self, _mock):
        path = self._write_zip({
            "pkg/strings.xlf": (
                '<xliff version="1.2"><file><body>'
                '<trans-unit id="1"><source>无命名空间</source><target></target></trans-unit>'
                "</body></file></xliff>"
            ),
        })
        content, _originals, translated = _translate_zip_archive(path, "ai", "kimi", "zh", "en", None)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertIn("EN[无命名空间]", archive.read("pkg/strings.xlf").decode("utf-8"))
        self.assertEqual(translated, ["EN[无命名空间]"])

    def test_zip_preserves_member_metadata(self):
        handle = tempfile.NamedTemporaryFile("wb", suffix=".zip", delete=False)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        stamp = (2020, 1, 2, 3, 4, 6)
        with zipfile.ZipFile(handle.name, "w", zipfile.ZIP_DEFLATED) as archive:
            info = zipfile.ZipInfo("deep/nested/topic.dita", date_time=stamp)
            info.external_attr = 0o644 << 16
            archive.writestr(info, "<topic><title>标题</title></topic>")
        with patch("app.api.translation._do_translate", side_effect=_fake_translate):
            content, _originals, _translated = _translate_zip_archive(
                handle.name, "ai", "kimi", "zh", "en", None
            )
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            info = archive.getinfo("deep/nested/topic.dita")
            self.assertEqual(info.date_time, stamp)
            self.assertEqual(info.external_attr, 0o644 << 16)

    def test_parse_dita_zip_reads_nested_dita_and_xliff_sources(self):
        path = self._write_zip({
            "pkg/root.dita": "<topic><title>根标题</title></topic>",
            "pkg/sub/strings.xlf": (
                '<xliff version="1.2"><file><body>'
                "<trans-unit id=\"1\"><source>源文甲</source>"
                "<target>Existing target should not leak</target></trans-unit>"
                "<trans-unit id=\"2\"><source>源文乙</source><target></target></trans-unit>"
                "</body></file></xliff>"
            ),
            "pkg/img/logo.png": b"\x89PNG\r\n\x1a\nFAKE",
        })
        text = parse_dita_zip(path)
        self.assertIn("根标题", text)
        self.assertIn("源文甲", text)
        self.assertIn("源文乙", text)
        self.assertNotIn("Existing target should not leak", text)

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_zip_recovers_legacy_gbk_member_names(self, _mock):
        class _GbkZipInfo(zipfile.ZipInfo):
            def _encodeFilenameFlags(self):
                try:
                    return self.filename.encode("gbk"), self.flag_bits
                except UnicodeEncodeError:
                    return self.filename.encode("utf-8"), self.flag_bits | 0x800

        handle = tempfile.NamedTemporaryFile("wb", suffix=".zip", delete=False)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        with zipfile.ZipFile(handle.name, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(_GbkZipInfo("中文目录/说明.dita"), "<topic><title>标题</title></topic>")
            archive.writestr(_GbkZipInfo("中文目录/资源/图.png"), b"\x89PNGbytes")

        # The raw cp437-decoded name is mojibake; the helper must recover it.
        with zipfile.ZipFile(handle.name) as archive:
            raw_info = archive.infolist()[0]
            self.assertNotEqual(raw_info.filename, "中文目录/说明.dita")
            self.assertEqual(_zip_member_name(raw_info), "中文目录/说明.dita")

        content, _originals, _translated = _translate_zip_archive(
            handle.name, "ai", "kimi", "zh", "en", None
        )
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            self.assertIn("中文目录/说明.dita", names)
            self.assertIn("中文目录/资源/图.png", names)
            self.assertTrue(all("\ufffd" not in name for name in names))
            self.assertIn(
                "EN[标题]", archive.read("中文目录/说明.dita").decode("utf-8")
            )
            self.assertEqual(archive.read("中文目录/资源/图.png"), b"\x89PNGbytes")
            # Recovered names are rewritten with the UTF-8 flag so any tool reads them.
            self.assertTrue(archive.getinfo("中文目录/说明.dita").flag_bits & 0x800)

    def test_dita_and_xliff_filenames_are_not_translated(self):
        for ext in (".dita", ".ditamap", ".xml", ".xlf", ".xliff", ".zip"):
            self.assertTrue(_keeps_original_filename(ext), ext)
        for ext in (".docx", ".pdf", ".md", ".txt"):
            self.assertFalse(_keeps_original_filename(ext), ext)

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_12_keeps_existing_target_and_skips_translation(self, mock):
        path = self._write(
            ".xlf",
            f'<xliff xmlns="{XLIFF_12}" version="1.2"><file><body>'
            f'<trans-unit id="1"><source>已完成</source>'
            f'<target state="final">Already done</target></trans-unit>'
            f'<trans-unit id="2"><source>待翻译</source>'
            f'<target state="needs-translation"></target></trans-unit>'
            f"</body></file></xliff>",
        )
        content, originals, translated = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        # Completed segment is untouched: no extra translation call, target verbatim.
        self.assertIn('<target state="final">Already done</target>', content)
        self.assertNotIn("EN[已完成]", content)
        self.assertEqual(mock.call_count, 1)
        self.assertIn("EN[待翻译]", content)
        self.assertEqual(originals, ["已完成", "待翻译"])
        self.assertEqual(translated, ["Already done", "EN[待翻译]"])

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_20_keeps_existing_target(self, mock):
        path = self._write(
            ".xlf",
            f'<xliff xmlns="{XLIFF_20}" version="2.0" srcLang="zh" trgLang="en">'
            f'<file id="f1"><unit id="u1"><segment><source>你好</source>'
            f'<target>Finished</target></segment></unit>'
            f'<unit id="u2"><segment><source>世界</source></segment></unit></file></xliff>',
        )
        content, originals, translated = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("<target>Finished</target>", content)
        self.assertNotIn("EN[你好]", content)
        self.assertEqual(mock.call_count, 1)
        self.assertIn("EN[世界]", content)
        self.assertEqual(originals, ["你好", "世界"])
        self.assertEqual(translated, ["Finished", "EN[世界]"])

    @patch("app.api.translation._do_translate", side_effect=_fake_translate)
    def test_xliff_all_targets_present_returns_without_error(self, mock):
        path = self._write(
            ".xlf",
            f'<xliff xmlns="{XLIFF_12}" version="1.2"><file><body>'
            f'<trans-unit id="1"><source>甲</source><target>Alpha</target></trans-unit>'
            f'<trans-unit id="2"><source>乙</source><target>Beta</target></trans-unit>'
            f"</body></file></xliff>",
        )
        content, originals, translated = _translate_xlf_xml(path, "ai", "kimi", "zh", "en", None)
        self.assertIn("<target>Alpha</target>", content)
        self.assertIn("<target>Beta</target>", content)
        self.assertEqual(mock.call_count, 0)
        self.assertEqual(originals, ["甲", "乙"])
        self.assertEqual(translated, ["Alpha", "Beta"])


if __name__ == "__main__":
    unittest.main()
