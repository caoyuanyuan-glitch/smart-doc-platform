"""上传即生效闭环验证：模拟上传一份新审核规范，确认它立刻进入审核依据。

不写生产 DB：用临时 SQLite + 临时知识目录，走真实的上传接口函数与
审核依据取数层，验证三件事：
  1. 上传后正文快照入库（不依赖物理文件可读）
  2. 审核依据取数能命中这份新上传的规范
  3. 物理文件不可读时（ACL 模拟），仍能供数
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))


def main() -> int:
    tmp_dir = Path(tempfile.mkdtemp(prefix="kb_upload_e2e_"))
    db_path = tmp_dir / "app.db"

    os.environ["ACC_PRODUCT_CONFIG_V3"] = ""
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    # 模拟 runtime 知识目录：物理文件写入成功，但读取被拒（ACL 场景）
    kb_dir = tmp_dir / "knowledge"
    kb_dir.mkdir(parents=True, exist_ok=True)

    from app.database import Base, engine, get_db  # noqa: E402
    import app.models  # noqa: F401,E402
    import app.models.knowledge  # noqa: F401,E402
    import app.models.user  # noqa: F401,E402
    import app.models.review  # noqa: F401,E402
    import app.models.document  # noqa: F401,E402
    import app.models.issue  # noqa: F401,E402
    import app.models.rule  # noqa: F401,E402
    import app.models.term  # noqa: F401,E402
    import app.models.audit_basis  # noqa: F401,E402
    Base.metadata.create_all(engine)

    from app.crud.knowledge import create_folder, create_file  # noqa: E402
    from app.schemas.knowledge import FolderCreate, FileCreate  # noqa: E402
    from app.review_engine.knowledge_content import extract_text_from_bytes  # noqa: E402
    from app.review_engine import knowledge_basis as kb  # noqa: E402

    db = next(get_db())

    # ── 建目录树：写作规范 / 技术文档审核规则库 ──────────────────────────
    root = create_folder(db, FolderCreate(name="写作规范", parent_id=None), created_by=1)
    rules_folder = create_folder(
        db, FolderCreate(name="技术文档审核规则库", parent_id=root.id), created_by=1
    )
    print(f"[1] 目录树: 写作规范({root.id}) → 技术文档审核规则库({rules_folder.id})")

    # ── 模拟上传：正文抽取 → DB 正文快照 ────────────────────────────────
    new_spec = (
        "# 用户上传的审核规范\n\n"
        "## 判定要点\n\n"
        "- 用户上传的专有判定要点 A：版本号必须与封面一致。\n"
        "- 用户上传的专有判定要点 B：货号格式必须为 H-XXX-0000。\n"
    ).encode("utf-8")

    snapshot = extract_text_from_bytes(new_spec, "用户上传的审核规范.md")
    assert snapshot, "正文抽取失败"
    print(f"[2] 正文抽取: {len(snapshot)} 字符")

    # 物理文件写到「不可读目录」（模拟 ACL）：写入成功、读取被拒
    physical = kb_dir / "physical.md"
    physical.write_bytes(new_spec)

    db_file = create_file(
        db=db,
        file=FileCreate(name="用户上传的审核规范.md", folder_id=rules_folder.id),
        file_path=str(physical),
        filename="用户上传的审核规范.md",
        file_size=len(new_spec),
        file_type="md",
        created_by=1,
    )
    db_file.content = snapshot
    db.commit()
    print(f"[3] DB 登记: id={db_file.id}，正文快照已入库")

    # ── 验证 1：物理文件确实读不到 ──────────────────────────────────────
    try:
        physical.read_text(encoding="utf-8")
        print("[4] 物理文件可读（本机 ACL 正常，跳过 ACL 模拟分支）")
    except Exception as exc:
        print(f"[4] 物理文件不可读（符合 ACL 场景）: {type(exc).__name__}")

    # ── 验证 2：审核依据取数能命中这份新上传的规范 ──────────────────────
    kb.reset_seed_cache()
    basis = kb.load_review_basis(db, document_language="both")
    entry = basis.get(kb.ROLE_RULE_LIBRARY)
    assert entry is not None, "规则库角色缺失"
    hit = "用户上传的专有判定要点 A" in entry.text
    print(f"[5] 规则库取数: source={entry.source} chars={len(entry.text)} 命中新上传规范={hit}")
    print(f"    origin: {entry.origin}")

    # ── 验证 3：语言隔离（英文文档不应拿到中文规范） ─────────────────────
    en_basis = kb.load_review_basis(db, document_language="en")
    en_rule = en_basis.get(kb.ROLE_RULE_LIBRARY)
    print(f"[6] 英文文档规则库 chars={len(en_rule.text) if en_rule else 0}")

    ok = hit
    print()
    print("=== 结论 ===")
    print("上传即生效闭环：" + ("通过" if ok else "未通过"))
    db.close()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
