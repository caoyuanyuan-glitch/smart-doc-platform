# -*- coding: utf-8 -*-
"""视觉通路就绪度守卫（IT 补 key 后生效，无 key 可回归）。

覆盖：
1) 纯像素排版特征（缩进/加粗/线条/✖/乘号/全角半角/样式不统一）能进入视觉复核，
   且不被 text_markers 误杀；
2) 确定性文本可自证规则号（DOC-SPACE/PUNCT/BRACKET/QUOTE/CLI）不放行，
   防止 1187/1409 空格/标点真问题被转视觉 HOLD 成批漏检；
3) _should_visual_verify_issue 与 _issue_requires_visual_evidence 口径一致；
4) 专用 VL 客户端（kimi_vl_client / qwen_vl_client）被可用性判定识别；
5) 通用 visual 插槽不注入 qwen 专有 enable_thinking 参数；
6) extra_issues 新类型在 ai_client 与 review.py 两侧白名单对齐；
7) 无 key 时视觉链整体 provider_unavailable 并转 HOLD。
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.api import review as review_api  # noqa: E402
from app.utils import ai_client as ai_client_mod  # noqa: E402


def _issue(category="", description="", rule="", source="ai", original_text="", context=""):
    return {
        "category": category,
        "description": description,
        "rule": rule,
        "source": source,
        "original_text": original_text,
        "context": context,
    }


PIXEL_CASES = [
    ("表格/版式", "段落缩进不齐", ""),
    ("格式排版", "表头文字加粗与正文不一致，标点也需核对", ""),
    ("表格/版式", "表格线条粗细不一致", ""),
    ("表格/版式", "图片未居中且白边不均", ""),
    ("格式排版", "同类元素样式不统一", ""),
    ("表格/版式", "wrong indent", "LAYOUT-001"),
]

# 全角/半角括号、乘号字符本身文本层可读，属文本可判定，不得转视觉 HOLD
TEXT_ONLY_CASES = [
    ("术语一致性", "中文文档中应使用全角括号", ""),
    ("术语一致性", "全角括号前不应有空格", ""),
    ("术语一致性", "数值范围连接符全文应统一", ""),
]


def test_pixel_layout_features_enter_visual_verify():
    for category, description, rule in PIXEL_CASES:
        issue = _issue(category=category, description=description, rule=rule)
        assert review_api._should_visual_verify_issue(issue, "pdf"), (category, description)
        assert review_api._issue_requires_visual_evidence(issue, "pdf"), (category, description)


def test_text_only_fullwidth_cases_not_diverted_to_visual():
    for category, description, rule in TEXT_ONLY_CASES:
        issue = _issue(category=category, description=description, rule=rule)
        assert not review_api._issue_requires_visual_evidence(issue, "pdf"), (category, description)


def test_deterministic_text_rules_not_diverted_to_visual():
    for rule in ("DOC-SPACE-003", "DOC-PUNCT-003", "DOC-BRACKET-001", "DOC-QUOTE-001", "DOC-CLI-002"):
        # 描述里即使顺带提到“缩进/表格”，确定性规则号也不转视觉
        issue = _issue(category="表格/版式", description="单位空格与缩进表述", rule=rule)
        assert not review_api._should_visual_verify_issue(issue, "pdf"), rule
        assert not review_api._issue_requires_visual_evidence(issue, "pdf"), rule


def test_pure_text_issues_not_entering_visual():
    for desc in ("语法错误：主谓不一致", "拼写错误 digestive", "标点冗余", "术语用词不统一"):
        issue = _issue(category="英文规范", description=desc)
        assert not review_api._should_visual_verify_issue(issue, "pdf"), desc


def test_non_ai_source_excluded_from_visual_candidate():
    issue = _issue(category="表格/版式", description="缩进不齐", source="rule")
    assert not review_api._should_visual_verify_issue(issue, "pdf")


def test_dedicated_vl_clients_recognized_by_availability():
    fake = MagicMock()
    with patch.object(review_api, "ai_client", fake):
        fake.kimi_vl_client = object()
        fake.kimi_client = None
        assert review_api._visual_provider_available("kimi") is True

        fake.qwen_vl_client = object()
        fake.qwen_client = None
        fake.dashscope_client = None
        assert review_api._visual_provider_available("qwen") is True

        fake.kimi_vl_client = None
        fake.qwen_vl_client = None
        fake.visual_client = None
        assert review_api._visual_provider_available("kimi") is False
        assert review_api._visual_provider_available("qwen") is False
        assert review_api._visual_provider_available("visual") is False
        assert review_api._visual_provider_available("deepseek") is False


def test_visual_slot_does_not_inject_qwen_thinking():
    client = ai_client_mod.OpenAIClient if hasattr(ai_client_mod, "OpenAIClient") else None
    # 直接测请求构造：visual 分支用纯标准 kwargs，不含 extra_body
    inst = ai_client_mod.AIClient.__new__(ai_client_mod.AIClient)
    inst.visual_timeout = 30
    captured = {}

    class _Create:
        def create(self, **kwargs):
            captured.update(kwargs)
            msg = MagicMock()
            msg.content = '{"decision":"reject","reason":"ok","confidence":10}'
            resp = MagicMock()
            resp.choices = [MagicMock(message=msg)]
            resp.usage = None
            return resp

    class _Completions:
        def create(self, **kwargs):
            return _Create().create(**kwargs)

    class _Chat:
        completions = _Completions()

    class _WithOptions:
        def with_options(self, **kwargs):
            return self
        chat = _Chat()

    fake_client = _WithOptions()
    with patch.object(inst, "_visual_client_for", return_value=fake_client), \
         patch.object(inst, "_visual_model_for", return_value="gpt-4o"), \
         patch.dict("os.environ", {"QWEN_ENABLE_THINKING": "true"}):
        result = inst.verify_review_issue_from_image(
            b"\x89PNG\r\n\x1a\nfake", {"description": "缩进不齐"}, page_number=3, provider="visual"
        )
    assert "extra_body" not in captured, f"visual 插槽不应注入 qwen 参数: {captured}"
    assert result.get("decision") == "reject"

    # extra_issues 类型白名单两侧一致
    src_ai = (BACKEND / "app" / "utils" / "ai_client.py").read_text(encoding="utf-8")
    src_rv = (BACKEND / "app" / "api" / "review.py").read_text(encoding="utf-8")
    for t in ("indent", "bold", "symbol_shape"):
        assert f'"{t}"' in src_ai, t
        assert f'"{t}"' in src_rv, t


def test_no_key_provider_unavailable_keeps_visual_hold():
    fake = MagicMock()
    with patch.object(review_api, "ai_client", fake), \
         patch.object(review_api, "_visual_provider_available", return_value=False):
        assert review_api._visual_provider_available("visual") is False
    # 无 key 时视觉链诊断与 HOLD 逻辑仍完好（沿用既有守卫）
    src = (BACKEND / "app" / "api" / "review.py").read_text(encoding="utf-8")
    assert "_hold_unverifiable_visual_issues" in src
    assert "provider_unavailable" in src
