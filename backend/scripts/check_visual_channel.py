#!/usr/bin/env python3
"""视觉通道自检：确认 key 配置后 L1 几何扫描 + L2 视觉复核是否就绪。

用法：
  cd backend
  PYTHONPATH=. python scripts/check_visual_channel.py

输出：
  - L1 几何扫描：状态 + 在样例 PDF 上的疑点数（零 API 成本）
  - L2 provider 链：每个 provider 的 key/可用性、为何不可用
  - 下一步：填 key 的具体位置（不打印任何真实 key 值）
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def check_l1() -> None:
    print("=== L1 几何扫描（零 API 成本）===")
    try:
        from app.review_engine.pdf_geometry_audit import run_pdf_geometry_audit
    except Exception as exc:
        print(f"  模块加载失败: {exc}")
        return
    enabled = os.getenv("REVIEW_PDF_GEOMETRY_AUDIT", "1").lower() not in {"0", "false", "off"}
    print(f"  开关: {'ON' if enabled else 'OFF'} (REVIEW_PDF_GEOMETRY_AUDIT)")
    sample_dir = Path("C:/MyFileAudit/caoyuanyuan/智能技术文档平台优化/待审核文件-落地")
    if not sample_dir.exists():
        print("  样例目录不存在，跳过实测")
        return
    sample = next((p for p in sample_dir.glob("*.pdf") if "Tina" not in p.name), None)
    if not sample:
        print("  未找到样例 PDF")
        return
    try:
        candidates = run_pdf_geometry_audit(sample, language="cn")
        print(f"  样例: {sample.name[:50]}")
        print(f"  疑点数: {len(candidates)}（全部 needs_human_review，仅作候选页信号）")
    except Exception as exc:
        print(f"  运行失败: {exc}")


def check_l2() -> None:
    print("\n=== L2 视觉模型复核 ===")
    try:
        from app.utils.ai_client import ai_client
        from app.review_engine.visual import visual_provider_chain
    except Exception as exc:
        print(f"  模块加载失败: {exc}")
        return
    chain = visual_provider_chain()
    print(f"  provider 链: {' → '.join(chain)} (REVIEW_VISUAL_PROVIDERS)")
    for name in chain:
        available = False
        reason = ""
        if name == "kimi":
            available = bool(getattr(ai_client, "kimi_client", None))
            reason = "KIMI_API_KEY" if not available else "已连接"
        elif name == "qwen":
            available = bool(getattr(ai_client, "qwen_client", None) or getattr(ai_client, "dashscope_client", None))
            reason = "QWEN_API_KEY / DASHSCOPE_API_KEY" if not available else "已连接"
        elif name == "visual":
            available = bool(getattr(ai_client, "visual_client", None))
            reason = "VISUAL_API_KEY + VISUAL_BASE_URL" if not available else "已连接"
        print(f"  - {name}: {'✅ 可用' if available else '❌ 未配置'} ({reason})")
    print(f"  复核总开关: {os.getenv('REVIEW_PDF_VISUAL_VERIFY', '0')} (REVIEW_PDF_VISUAL_VERIFY=1 开启)")
    if not any(
        (name == "kimi" and getattr(ai_client, "kimi_client", None))
        or (name == "qwen" and (getattr(ai_client, "qwen_client", None) or getattr(ai_client, "dashscope_client", None)))
        or (name == "visual" and getattr(ai_client, "visual_client", None))
        for name in chain
    ):
        print("\n  ⚠ 当前无可用视觉 provider：候选页会被标记 blocked（这是预期行为，不是 bug）")
        print("  配置位置: backend/runtime.env.local，取消以下任一组注释并填 key：")
        print("    KIMI_API_KEY=...  + KIMI_VL_MODEL=...")
        print("    QWEN_API_KEY=...  + QWEN_VL_MODEL=...")
        print("    VISUAL_API_KEY=... + VISUAL_BASE_URL=... + VISUAL_MODEL=...")
        print("  填完重启服务，再跑本脚本确认 ✅ 可用。")


if __name__ == "__main__":
    check_l1()
    check_l2()
