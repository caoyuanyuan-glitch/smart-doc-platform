"""DET-SPACE-PUNCT 默认关闭回归（方案第5节：确定性规则不涨 recall）。

这段标点/空格规则是 2026-12-11 代码审查发现的方案外夹带。默认开启会
污染 issue 数且历史实测对 recall 净增 0，故加 env flag 默认关；本测试
锁住"默认关、显式开才生效"，防止后续误改回默认开。
"""
import os
import unittest
from unittest.mock import patch

from app.review_engine import unit_spacing


class DetSpacePunctFlagTest(unittest.TestCase):
    SAMPLE = "样本 device,pcr 与 25~50 mg 的标点空格写法。"

    def test_default_off_emits_no_det_space_punct(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("REVIEW_DET_SPACE_PUNCT", None)
            issues = unit_spacing.check_units_and_spacing(self.SAMPLE)
        self.assertFalse([i for i in issues if i.get("rule") == "DET-SPACE-PUNCT"])

    def test_explicit_on_emits_det_space_punct(self):
        with patch.dict(os.environ, {"REVIEW_DET_SPACE_PUNCT": "1"}):
            issues = unit_spacing.check_fulltext_punctuation_spacing(self.SAMPLE)
        self.assertTrue([i for i in issues if i.get("rule") == "DET-SPACE-PUNCT"])


if __name__ == "__main__":
    unittest.main()
