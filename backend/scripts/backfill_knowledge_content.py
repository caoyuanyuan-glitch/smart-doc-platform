"""知识文件正文快照回填：把已有知识文件的正文补进 `knowledge_files.content`。

背景
----
runtime 知识目录（`~/.smart-doc-platform/knowledge`）在部分机器上文件级 ACL
拒绝读取——上传的文件内容读回来是 PermissionError，导致审核依据取数只能走
seed 副本（用户新上传的规范不在 seed 里）。

本脚本把可读到正文的知识文件（seed 仓库副本同名匹配）回填进 DB 正文列，
让审核依据统一取数层直接命中 DB 正文。

用法
----
    cd backend && PYTHONPATH=. python scripts/backfill_knowledge_content.py
    cd backend && PYTHONPATH=. python scripts/backfill_knowledge_content.py --dry-run
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.crud.knowledge import get_folder_tree  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.review_engine.knowledge_basis import (  # noqa: E402
    _seed_name_index,
    _seed_root,
    read_basis_file,
)


def _flatten_files(tree) -> list[dict]:
    """展开目录树里的文件，并带上其文件夹路径。

    返回 [{id, name, file_path, content, folder_path}]。
    """
    out: list[dict] = []

    def walk(nodes, prefix: str):
        for node in nodes or []:
            node_name = (node.get("name") or "").strip()
            path = f"{prefix}/{node_name}" if prefix else node_name
            for item in node.get("files") or []:
                record = dict(item)
                record["folder_path"] = path
                out.append(record)
            walk(node.get("children") or [], path)

    walk(tree, "")
    return out


# 只回填「写作规范」子树：这是审核依据统一取数层实际会读取的范围
# （见 review_engine/knowledge_basis.py::collect_knowledge_files）。
# 其他子树（术语库/记忆库/脚本）不入库，避免 DB 膨胀无意义内容。
BACKFILL_FOLDER_PREFIX = "写作规范"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只统计不写库")
    parser.add_argument("--all", action="store_true", help="回填全部子树（默认仅写作规范）")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        tree = get_folder_tree(db, None)
        files = _flatten_files(tree)
        if not args.all:
            files = [f for f in files
                     if (f.get("folder_path") or "").lstrip("/").startswith(BACKFILL_FOLDER_PREFIX)]
        index = _seed_name_index()
        seed_root = _seed_root()

        stats = {"total": len(files), "filled": 0, "skipped_has_content": 0,
                 "not_found": 0, "empty": 0}

        for item in files:
            file_id = item.get("id")
            name = item.get("name") or ""
            if (item.get("content") or "").strip():
                stats["skipped_has_content"] += 1
                continue

            # 先试物理文件（ACL 正常时能读到）
            text = read_basis_file(item.get("file_path") or "")
            origin = "kb_file"

            # 再试 seed 仓库副本（按同名全仓索引）
            if not text:
                for rel in index.get(name, []):
                    candidate = seed_root / rel
                    text = read_basis_file(candidate)
                    if text:
                        origin = f"seed:{rel}"
                        break

            if not text:
                stats["not_found"] += 1
                print(f"[未找到] id={file_id} {name}")
                continue

            stats["filled"] += 1
            print(f"[{origin}] id={file_id} {name} → {len(text)} 字符")
            if not args.dry_run:
                from app.models.knowledge import KnowledgeFile
                db.query(KnowledgeFile).filter(KnowledgeFile.id == file_id).update(
                    {"content": text}
                )

        if not args.dry_run:
            db.commit()

        print()
        print("=== 回填统计 ===")
        for key, value in stats.items():
            print(f"  {key:22s} {value}")
        if args.dry_run:
            print("\n(--dry-run：未写库)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
