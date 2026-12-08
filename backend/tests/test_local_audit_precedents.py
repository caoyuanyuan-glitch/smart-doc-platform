"""本地审核工作区依据（skill + memory）接入的守护测试。

园园 2026-12-02 裁定：审核依据必须同时调取平台知识库模块 + 本地 skill + memory。
本测试锁定三件事：
  ① 抽取器能取到误报防火墙与免报裁定（不是空壳）
  ② 平台 prompt 构建时这些依据确实作为 section 注入，且无条件拼接（不受 relevance/budget 限制）
  ③ 注入内容不得退化为整篇灌入（受字符预算约束）
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.review_engine.local_audit_precedents import (
    load_review_precedents,
    workspace_dir,
)

WORKSPACE = Path(r"C:\MyFileAudit\审核工作区")
HAS_WORKSPACE = WORKSPACE.is_dir() and (WORKSPACE / ".workbuddy" / "memory" / "审核方法细则.md").is_file()

pytestmark = pytest.mark.skipif(
    not HAS_WORKSPACE,
    reason="本地审核工作区不存在（.workbuddy/memory/审核方法细则.md）",
)


def test_workspace_dir_resolves():
    assert workspace_dir() is not None
    assert (workspace_dir() / ".workbuddy").is_dir()


def test_loads_firewall_with_real_precedents():
    payload = load_review_precedents("en", "H-020-001407-00 POSEQ-100 Thai_RUO")
    firewall = payload.get("firewall")
    assert firewall, "误报防火墙为空——本地依据未生效"
    # 必须含具体人工裁定条目，而不是只有标题
    assert len(firewall) > 400
    assert firewall.count("\n- ") >= 5


def test_firewall_contains_known_exemptions():
    payload = load_review_precedents("en", "H-020-001407-00 POSEQ-100 Thai_RUO")
    firewall = payload.get("firewall", "")
    # 「This/this instructions for use 不是问题」是用户明确裁定的免报项，必须送达模型
    assert "instructions for use" in firewall
    # 「过程档不报」是过程档判定纪律
    assert "过程档" in firewall or "未定稿" in firewall


def test_oem_methodology_only_for_oem_docs():
    oem = load_review_precedents("en", "H-020-001407-00 POSEQ-100 Thai_RUO_MLOPTIC")
    assert oem.get("methodology"), "OEM 文档未注入本类审核方法要点"
    assert "母版" in oem["methodology"] or "语言标签" in oem["methodology"]


def test_budget_is_respected():
    payload = load_review_precedents(
        "en", "H-020-001407-00 POSEQ-100 Thai_RUO", max_chars=1500
    )
    total = sum(len(v) for v in payload.values())
    # 允许小幅超出的渲染开销，但不得把整篇 46KB 方法细则灌进来
    assert total < 2600


def test_platform_injects_local_precedents_section():
    from app.api.review import _build_ai_review_basis_sections

    sections = _build_ai_review_basis_sections(
        {"en_style": "E" * 100},
        "en",
        document_name="H-020-001407-00 POSEQ-100 Thai_RUO",
    )
    local = [s for s in sections if s.get("basis_type") == "local_precedents"]
    assert local, "平台未注入 local_precedents section"
    assert any("误报防火墙" in str(s.get("label")) for s in local)


def test_local_precedents_always_concatenated():
    """本地依据是全局偏好，必须无条件拼接，不受 relevance 阈值与 char_budget 限制。"""
    from app.api.review import _build_ai_review_basis_sections, _select_relevant_ai_review_basis

    sections = _build_ai_review_basis_sections(
        {"en_style": "E" * 100},
        "en",
        document_name="H-020-001407-00 POSEQ-100 Thai_RUO",
    )
    out = _select_relevant_ai_review_basis(
        "完全无关的内容", sections, max_sections=1, char_budget=100
    )
    assert "误报防火墙" in out
    assert "instructions for use" in out
