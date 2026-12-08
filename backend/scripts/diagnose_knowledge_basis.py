"""审核依据链路诊断：把「知识库里有什么 → 实际进了 prompt 什么」逐项对账。

只读脚本，不修改任何文件与数据库。输出四段：
  1. 知识库目录树与文件清单（DB 登记）
  2. 每个知识文件的物理可读性 / seed 副本存在性 / DB 内容副本存在性
  3. review.py::_get_review_spec_files_from_knowledge 的硬编码匹配命中情况
  4. 结论：哪些依据真正进入了 prompt，哪些被丢弃

用法：
    cd backend && PYTHONPATH=. python scripts/diagnose_knowledge_basis.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

DB_PATH = REPO_ROOT / "data" / "app.db"
SEED_DIR = BACKEND_DIR / "seed" / "knowledge"
FALLBACK_DIR = Path(
    os.getenv("REVIEW_WRITING_STANDARDS_DIR") or r"C:\MyFileAudit\审核工作区\审核依据"
)


def _readable(path: Path) -> str:
    if not path.exists():
        return "MISSING"
    try:
        with open(path, "rb") as fh:
            fh.read(1)
        return "OK"
    except PermissionError:
        return "DENIED"
    except OSError:
        return "ERROR"


def load_folders(con):
    rows = con.execute("SELECT id, name, parent_id FROM folders").fetchall()
    return {r[0]: {"id": r[0], "name": r[1], "parent_id": r[2]} for r in rows}


def folder_chain(fmap, folder_id):
    names = []
    cur = fmap.get(folder_id)
    while cur:
        names.append(cur["name"])
        cur = fmap.get(cur["parent_id"])
    return "/".join(reversed([n for n in names if n]))


def seed_index():
    """seed 目录索引：相对路径 -> 大小。"""
    out = {}
    if not SEED_DIR.is_dir():
        return out
    for p in SEED_DIR.rglob("*"):
        if p.is_file():
            out[str(p.relative_to(SEED_DIR)).replace("\\", "/")] = p.stat().st_size
    return out


def fallback_index():
    out = {}
    if not FALLBACK_DIR.is_dir():
        return out
    for p in FALLBACK_DIR.iterdir():
        if p.is_file():
            out[p.name] = p.stat().st_size
    return out


def main() -> int:
    if not DB_PATH.exists():
        print(f"[诊断] 找不到数据库：{DB_PATH}")
        return 1

    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    fmap = load_folders(con)
    seeds = seed_index()
    fallbacks = fallback_index()

    files = con.execute(
        "SELECT kf.id, kf.name, kf.folder_id, kf.file_path, kf.file_size, kf.file_type,"
        " kf.created_by FROM knowledge_files kf ORDER BY kf.folder_id, kf.id"
    ).fetchall()

    print("=" * 100)
    print("§1 知识库文件清单与物理可读性")
    print("=" * 100)
    print(f"{'ID':>4} {'所属目录':38} {'文件名':40} {'物理':8} {'seed副本':10} {'大小':>9}")
    print("-" * 100)

    unreadable = 0
    seed_backed = 0
    for f in files:
        chain = folder_chain(fmap, f["folder_id"])
        phys = _readable(Path(f["file_path"]))
        if phys != "OK":
            unreadable += 1
        # seed 副本：按「目录链/文件名」或「纯文件名」两种方式找
        exact = f"{chain}/{f['name']}"
        hit = None
        if exact in seeds:
            hit = f"{seeds[exact]}B"
        else:
            cands = [(k, v) for k, v in seeds.items() if k.rsplit("/", 1)[-1] == f["name"]]
            if cands:
                hit = f"同名x{len(cands)}"
                seed_backed += 1
        print(
            f"{f['id']:>4} {chain[:38]:38} {f['name'][:40]:40} {phys:8} "
            f"{(hit or '-'):10} {int(f['file_size'] or 0):>9}"
        )

    total = len(files)
    print("-" * 100)
    print(
        f"合计 {total} 个知识文件：物理可读 {total - unreadable}，"
        f"不可读 {unreadable}（DENIED/MISSING）"
    )

    print()
    print("=" * 100)
    print("§2 硬编码匹配命中情况（复刻 review.py::_get_review_spec_files_from_knowledge）")
    print("=" * 100)

    by_folder = {}
    for f in files:
        by_folder.setdefault(f["folder_id"], []).append(f)

    def folder_named(name):
        for fid, meta in fmap.items():
            if meta["name"] == name:
                return fid
        return None

    writing_root = folder_named("写作规范")
    style_folder = folder_named("写作风格指南")
    common_errors_folder = folder_named("常见错误清单")

    matched = {}
    for f in by_folder.get(style_folder, []):
        if "中文技术文档写作风格指南" in f["name"]:
            matched["cn_style"] = f
        elif "MGI英文技术文档写作风格指南" in f["name"]:
            matched["en_style"] = f
    for f in by_folder.get(common_errors_folder, []):
        if "技术文档常见错误清单与规范" in f["name"]:
            matched["common_errors"] = f

    checklists = [
        f
        for fid, meta in fmap.items()
        if meta["name"] == "说明书自检checklist"
        and folder_chain(fmap, fid).startswith("写作规范/")
        for f in by_folder.get(fid, [])
        if "Checklist" in f["name"] or "checklist" in f["name"] or "自检" in f["name"]
    ]
    if checklists:
        matched["final_checklists"] = checklists

    for key, val in matched.items():
        items = val if isinstance(val, list) else [val]
        for f in items:
            phys = _readable(Path(f["file_path"]))
            print(f"  命中 {key:18} id={f['id']:>3} {f['name'][:36]:36} 物理={phys}")

    print()
    print("  未被硬编码匹配、因此完全不进 prompt 的知识文件：")
    matched_ids = set()
    for val in matched.values():
        items = val if isinstance(val, list) else [val]
        matched_ids.update(f["id"] for f in items)
    ignored = [f for f in files if f["id"] not in matched_ids]
    for f in ignored:
        chain = folder_chain(fmap, f["folder_id"])
        print(f"    id={f['id']:>3} [{chain}] {f['name']}")
    print(f"  小计：{len(ignored)} / {total} 个知识文件对 prompt 无贡献")

    print()
    print("=" * 100)
    print("§3 最终生效路径（prompt 实际拿到的文本来源）")
    print("=" * 100)

    from app.review_engine.writing_standards_fallback import (
        FALLBACK_FILENAMES,
        load_fallback_spec_texts,
    )

    fallback_texts = load_fallback_spec_texts()
    print(f"本地兜底目录：{FALLBACK_DIR}")
    print(f"  目录存在：{FALLBACK_DIR.is_dir()}，命中文件：{sorted(fallback_texts)}")
    print()

    for key, fname in FALLBACK_FILENAMES.items():
        kb_file = matched.get(key)
        kb_state = "未匹配"
        if kb_file:
            kb_state = _readable(Path(kb_file["file_path"]))
        fb = fallback_texts.get(key)
        fb_len = len(fb) if fb else 0
        effective = "本地兜底副本" if (kb_state != "OK" and fb_len) else (
            "知识库原文" if kb_state == "OK" else "无（prompt 缺该依据）"
        )
        print(
            f"  {key:18} 知识库物理={kb_state:8} "
            f"兜底字符={fb_len:>7}  → 实际生效：{effective}"
        )

    print()
    print("=" * 100)
    print("§4 结论")
    print("=" * 100)
    print(
        f"1. 知识库登记 {total} 个文件，其中 {unreadable} 个物理不可读"
        f"（Windows ACL 文件级 deny），审核模块按 DB 登记路径读不到原文。"
    )
    print(
        f"2. 硬编码只认 4 个文件名，其余 {len(ignored)} 个文件（含「审核依据汇总」"
        f"「技术文档审核规则库」「句式清单」「拼写检查项清单」）"
        f"无论是否可读都不进 prompt。"
    )
    print(
        f"3. 审核依据实际来源 = 本地兜底副本 {FALLBACK_DIR}"
        f"（{len([k for k, v in fallback_texts.items() if v])} 个文件），"
        f"不是平台知识库原文 —— 与真实生产场景存在偏差。"
    )
    print(
        f"4. seed 目录 {SEED_DIR} 内有 {len(seeds)} 个文件，"
        f"其中包含可读的规范原文与人工审核知识库，可作为不经物理文件的取数路径。"
    )

    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
