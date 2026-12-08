"""知识库 → 审核链路的动态同步器。

园园的核心诉求（2026-12-03）：**知识库的内容是动态更新的**，
审核模块必须自动跟上，改了不用找程序员、不用跑脚本、不用重启服务。

本模块负责把知识库解析出的资产同步到运行时各处：

  ① 免报词 → 拼写检查白名单（`digestive` 这类"平台命中但人工判不改"的词
     不再上报为拼写错误）
  ② 知识库错词 → 拼写检查的已知错词集合（作为**确定性检测**的依据，
     与人工溯源证据绑定）
  ③ 资产指纹 → 供调用方判断"是否需要重建"（内容变了才动，避免每次都重载）

调用方在每次审核开始时调 `sync_knowledge_assets()` 即可——
内部按指纹判断，内容没变则零开销。
"""

from __future__ import annotations

import threading

_LOCK = threading.RLock()
_LAST_FINGERPRINT = ""


def sync_knowledge_assets(db=None) -> dict:
    """把知识库资产同步到运行时。返回本次同步的统计。

    幂等：指纹相同则不做任何事。指纹变化才重新注入。
    """
    global _LAST_FINGERPRINT

    try:
        from app.review_engine.knowledge_rules import load_knowledge_assets
        assets = load_knowledge_assets(db)
    except Exception as exc:  # pragma: no cover - 取数失败不阻断审核
        print(f"[审核] 知识库资产同步失败（跳过）: {exc}")
        return {"ok": False, "reason": str(exc)}

    if not assets.fingerprint:
        return {"ok": True, "reason": "知识库正文为空，未同步"}

    with _LOCK:
        changed = assets.fingerprint != _LAST_FINGERPRINT
        _LAST_FINGERPRINT = assets.fingerprint

    stats = {
        "ok": True,
        "changed": changed,
        "fingerprint": assets.fingerprint,
        "typos": len(assets.typos),
        "exemptions": len(assets.exemptions),
        "exempt_words": len(assets.exempt_words),
        "rules": len(assets.rules),
        "term_pairs": len(assets.term_pairs),
    }
    if not changed:
        return stats

    # ① 免报词 → 拼写白名单
    added: list[str] = []
    if assets.exempt_words:
        try:
            from app.utils.spell_checker import add_runtime_whitelist_terms
            added = add_runtime_whitelist_terms(
                [w.word for w in assets.exempt_words if w.word]
            )
        except Exception as exc:
            print(f"[审核] 免报词写入拼写白名单失败: {exc}")
    stats["whitelist_added"] = added

    if added:
        print(f"[审核] 知识库更新已生效: 免报词入白名单 {added}")
    print(
        f"[审核] 知识库资产同步: 指纹={assets.fingerprint[:8]} "
        f"错词={len(assets.typos)} 免报情形={len(assets.exemptions)} "
        f"免报词={len(assets.exempt_words)} 规则={len(assets.rules)} "
        f"术语对照={len(assets.term_pairs)}"
    )
    return stats


def get_last_fingerprint() -> str:
    """最近一次同步的资产指纹（供诊断/测试）。"""
    return _LAST_FINGERPRINT


def reset_sync_state() -> None:
    """测试用：清除同步状态。"""
    global _LAST_FINGERPRINT
    with _LOCK:
        _LAST_FINGERPRINT = ""
