# -*- coding: utf-8 -*-
"""dify-MCP 输出层硬门禁单测：18 条 selftest + 469 产出净收益护栏。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.review_engine import dify_output_guard as G


def test_selftest_18_cases():
    ok, fails = G.selftest()
    assert ok, f"selftest 不符: {fails}"


def test_keep_punct_space_and_word_repeat():
    assert G.triage({"description": "逗号前有多余空格", "suggestion": '改为 "Shut down, and"',
                     "original_text": "Select > Shut down , and select"})[0] == "KEEP"
    assert G.triage({"description": "For 重复出现两次", "suggestion": '改为 "For Research Use Only"',
                     "original_text": "For For Research Use Only."})[0] == "KEEP"


def test_drop_self_deny_and_external_reference():
    assert G.triage({"description": "多余定冠词 the，但属我方专用写法保留不报",
                     "suggestion": "", "original_text": "contact the technical support"})[0] == "DROP_ARTIFACT"
    assert G.triage({"description": "与中文版本相比温度范围不一致", "suggestion": "改为 15℃~30℃",
                     "original_text": "Operate at 2℃~8℃"})[0] == "DROP_ARTIFACT"


def test_apply_guard_only_touches_ai():
    issues = [
        {"source": "rule", "rule": "DOC-SPACE-003", "publish_state": "confirmed",
         "description": "格式", "suggestion": "", "original_text": "x"},
        {"source": "ai", "rule": "AI", "publish_state": "confirmed",
         "description": "标题在片段中重复出现两次", "suggestion": "", "original_text": "FCC statement"},
        {"source": "ai", "rule": "AI", "publish_state": "confirmed",
         "description": "逗号前有多余空格", "suggestion": "去掉空格", "original_text": "Shut down , and"},
    ]
    G.apply_dify_output_guard(issues)
    assert issues[0]["publish_state"] == "confirmed"
    assert issues[1]["publish_state"] == "suppressed"
    assert issues[2]["publish_state"] == "confirmed"
