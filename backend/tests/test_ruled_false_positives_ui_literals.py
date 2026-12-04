"""UI 字面量/路径空格护栏单测：只挡跟随界面的字面量伪影，不挡整句缺陷。"""
import unittest

from app.review_engine.ruled_false_positives import (
    is_ruled_path_space,
    is_ruled_ui_literal_field,
    should_drop_ruled_fp,
)


class UiLiteralGuardTestCase(unittest.TestCase):
    def test_lowercase_ui_field_token_dropped(self):
        for text in ("【ehars_uid】", "【sample_dt】"):
            issue = {
                "source": "ai",
                "original_text": text,
                "description": "字段名拼写与正文其他引用不一致，需统一",
                "suggestion": "统一字段名",
            }
            self.assertTrue(is_ruled_ui_literal_field(issue), text)
            self.assertTrue(should_drop_ruled_fp(issue), text)

    def test_uppercase_folder_name_kept(self):
        """【Summary_excels】是文件夹名，不是小写界面字段，不能按字面量放过。"""
        issue = {
            "source": "ai",
            "original_text": "【Summary_excels】",
            "description": "文件夹名称拼写疑似错误，与正文其他引用不一致",
            "suggestion": "Summary_excels",
        }
        self.assertFalse(is_ruled_ui_literal_field(issue))
        self.assertFalse(should_drop_ruled_fp(issue))

    def test_sentence_containing_ui_token_kept(self):
        issue = {
            "source": "ai",
            "original_text": "点击【SampleID】> SampleID.tar.gz 文件旁的将包含目标样本所有分析结果的压缩包下载至默认路径。",
            "description": "“文件旁的”后缺少被点击的图标/按钮对象，句子成分残缺",
            "suggestion": "补出图标/按钮对象",
        }
        self.assertFalse(is_ruled_ui_literal_field(issue))
        self.assertFalse(should_drop_ruled_fp(issue))

    def test_path_space_only_dropped(self):
        issue = {
            "source": "ai",
            "original_text": "For example, /storeData/ztron/ rawdata/xxxx should be input in the Read1 Files Path field.",
            "description": "Path example contains a stray space that makes the path invalid",
            "suggestion": "For example, /storeData/ztron/rawdata/xxxx should be input in the Read1 Files Path field.",
        }
        self.assertTrue(is_ruled_path_space(issue))
        self.assertTrue(should_drop_ruled_fp(issue))

    def test_path_content_change_kept(self):
        issue = {
            "source": "ai",
            "original_text": "/storeData/ztron/ rawdata/xxxx",
            "description": "Path example contains a stray space that makes the path invalid",
            "suggestion": "/storeData/ztron/rawdata/yyyy",
        }
        self.assertFalse(is_ruled_path_space(issue))
        self.assertFalse(should_drop_ruled_fp(issue))


if __name__ == "__main__":
    unittest.main()
