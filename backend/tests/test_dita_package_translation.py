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

from app.api.translation import _translate_zip_archive


class DitaPackageTranslationTest(unittest.TestCase):
    def _write_zip(self, members):
        handle = tempfile.NamedTemporaryFile("wb", suffix=".zip", delete=False)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        with zipfile.ZipFile(handle.name, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, payload in members.items():
                archive.writestr(name, payload)
        return handle.name

    @staticmethod
    def _translate(text, *_args, **_kwargs):
        return f"EN[{text}]"

    @patch("app.api.translation._do_translate", side_effect=_translate)
    def test_package_translates_ime_metadata_and_keeps_provenance(self, _mock):
        path = self._write_zip({
            "PM000001.ditamap": (
                '<map xmlns:cms="http://imecms/ns" xml:lang="zh-CN" cms:sourceLang="zh-CN">'
                '<topicref navtitle="安全" cms:title="安全" href="DTO000001.dita"/>'
                "</map>"
            ),
            "DTO000001.dita": (
                '<topic xmlns:cms="http://imecms/ns" id="topic-DTO000001" xml:lang="zh-CN" cms:lang="zh-CN" '
                'cms:sourceLang="zh-CN" cms:title="安全">'
                "<title>安全</title><body><p>正文内容</p>"
                '<othermeta name="Factory" content="深圳-01,武汉-02"/>'
                "</body></topic>"
            ),
            "infotree.xml": (
                '<infotree xmlns:cms="http://imecms/ns" xml:lang="zh-CN" sourceLang="zh-CN">'
                '<node name="安全" title="安全" navtitle="安全" cms:title="安全" '
                'productname="产品名称" iba_lang="zh-CN"/>'
                "</infotree>"
            ),
            "jsonData.json": (
                '{"iba_title":"安全","name":"安全","lang":"zh-CN",'
                '"iba_sourceLang":"zh-CN","iba_lang":"zh-CN"}'
            ),
            "image/图.svg": "<svg><text>保持原样</text></svg>",
        })

        content, originals, translated = _translate_zip_archive(
            path, "ai", "kimi", "zh-CN", "en-US", None
        )

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertEqual(
                archive.namelist(),
                [
                    "PM000001.ditamap",
                    "DTO000001.dita",
                    "infotree.xml",
                    "jsonData.json",
                    "image/图.svg",
                ],
            )
            ditamap = archive.read("PM000001.ditamap").decode("utf-8")
            self.assertIn('xml:lang="en-US"', ditamap)
            self.assertIn('cms:sourceLang="zh-CN"', ditamap)
            self.assertIn('navtitle="EN[安全]"', ditamap)
            self.assertIn('cms:title="EN[安全]"', ditamap)

            dita = archive.read("DTO000001.dita").decode("utf-8")
            self.assertIn('cms:title="EN[安全]"', dita)
            self.assertIn('cms:lang="en-US"', dita)
            self.assertIn('cms:sourceLang="zh-CN"', dita)
            self.assertIn('content="深圳-01,武汉-02"', dita)

            infotree = archive.read("infotree.xml").decode("utf-8")
            self.assertIn('name="EN[安全]"', infotree)
            self.assertIn('productname="EN[产品名称]"', infotree)
            self.assertIn('sourceLang="zh-CN"', infotree)
            self.assertIn('iba_lang="en-US"', infotree)

            payload = archive.read("jsonData.json").decode("utf-8")
            self.assertIn('"iba_title":"EN[安全]"', payload)
            self.assertIn('"lang":"en-US"', payload)
            self.assertIn('"iba_lang":"en-US"', payload)
            self.assertIn('"iba_sourceLang":"zh-CN"', payload)

            self.assertEqual(
                archive.read("image/图.svg"),
                b"<svg><text>\xe4\xbf\x9d\xe6\x8c\x81\xe5\x8e\x9f\xe6\xa0\xb7</text></svg>",
            )
        self.assertIn("安全", originals)
        self.assertIn("EN[安全]", translated)

    @patch("app.api.translation._do_translate", side_effect=_translate)
    def test_package_rewrites_master_conref_to_local_topic_reference(self, _mock):
        path = self._write_zip({
            "DTO000168.dita": (
                '<topic id="topic-DTO000168"><title>目标主题</title>'
                '<body><ul><li id="li57689db5">复用内容</li></ul></body></topic>'
            ),
            "DTO000170.dita": (
                '<topic id="topic-DTO000170"><title>来源主题</title>'
                '<body><p conref="com.imecms.doc.XMLDocumentMaster:39168'
                '#topic-DTO000168/li57689db5"/></body></topic>'
            ),
        })

        content, _originals, _translated = _translate_zip_archive(
            path, "ai", "kimi", "zh-CN", "en-US", None
        )

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            source = archive.read("DTO000170.dita").decode("utf-8")
            self.assertNotIn("com.imecms.doc.XMLDocumentMaster", source)
            self.assertIn(
                'conref="DTO000168.dita#topic-DTO000168/li57689db5"',
                source,
            )

    @patch("app.api.translation._do_translate", side_effect=_translate)
    def test_package_without_infotree_or_json_still_translates(self, _mock):
        path = self._write_zip({
            "topic.dita": (
                '<topic xml:lang="zh-CN"><title>标题</title>'
                '<body><p>正文</p></body></topic>'
            ),
        })

        content, originals, translated = _translate_zip_archive(
            path, "ai", "kimi", "zh-CN", "en-US", None
        )

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            topic = archive.read("topic.dita").decode("utf-8")
            self.assertIn('xml:lang="en-US"', topic)
            self.assertIn("<title>EN[标题]</title>", topic)
        self.assertIn("标题", originals)
        self.assertIn("EN[标题]", translated)

    @patch(
        "app.api.translation._do_translate",
        side_effect=lambda text, *_args, **_kwargs: "of <4 Ω",
    )
    def test_package_escapes_xml_introduced_by_translation(self, _mock):
        path = self._write_zip({
            "topic.dita": (
                '<topic xmlns:cms="http://imecms/ns" cms:title="小于4欧姆" xml:lang="zh-CN">'
                "<title>小于4欧姆</title><body><p>小于4欧姆</p></body></topic>"
            ),
        })

        content, _originals, _translated = _translate_zip_archive(
            path, "ai", "kimi", "zh-CN", "en-US", None
        )

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            topic = archive.read("topic.dita").decode("utf-8")
            self.assertIn("of &lt;4 Ω", topic)
            self.assertNotIn("of <4 Ω", topic)


if __name__ == "__main__":
    unittest.main()
