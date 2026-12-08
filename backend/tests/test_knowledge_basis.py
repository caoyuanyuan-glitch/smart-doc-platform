"""审核依据统一取数层（knowledge_basis）测试。

覆盖 2026-12-03 打通改造的关键行为：
  1. 目录语义驱动分类（不再只认 4 个硬编码文件名）
  2. 三级取数：DB 物理文件 → 仓库 seed 副本 → 本地兜底
  3. DB 物理文件不可读（ACL）时能自动落到 seed 副本
  4. 规则库条目化（跳过背景叙述段）
  5. 句式清单不进 prompt
"""

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.review_engine import knowledge_basis as kb  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_cache():
    kb.reset_seed_cache()
    yield
    kb.reset_seed_cache()


class _FakeFolder(dict):
    pass


def _tree(*folders):
    """构造 get_folder_tree 风格的树。"""
    return list(folders)


def _folder(fid, name, parent_id=None, files=None, children=None):
    return {
        "id": fid,
        "name": name,
        "parent_id": parent_id,
        "files": files or [],
        "children": children or [],
    }


def test_folder_role_map_covers_new_knowledge_folders():
    """新增纳入的目录：审核依据汇总 / 技术文档审核规则库 / 句式清单。"""
    assert kb.FOLDER_ROLE_MAP["审核依据汇总"] == kb.ROLE_HUMAN_REVIEW_KB
    assert kb.FOLDER_ROLE_MAP["技术文档审核规则库"] == kb.ROLE_RULE_LIBRARY
    assert kb.FOLDER_ROLE_MAP["句式清单"] == kb.ROLE_SENTENCE_PATTERN
    assert kb.FOLDER_ROLE_MAP["写作风格指南"] == "style_guide"


def test_style_guide_splits_by_language():
    """风格指南目录按语言拆成 cn / en 两个角色。"""
    assert kb.FOLDER_ROLE_TO_ROLES["style_guide"] == (
        kb.ROLE_STYLE_GUIDE_CN,
        kb.ROLE_STYLE_GUIDE_EN,
    )


def test_role_to_spec_key_keeps_legacy_names():
    """旧调用点依赖的 spec_key 命名保持不变。"""
    assert kb.ROLE_TO_SPEC_KEY[kb.ROLE_STYLE_GUIDE_CN] == "cn_style"
    assert kb.ROLE_TO_SPEC_KEY[kb.ROLE_STYLE_GUIDE_EN] == "en_style"
    assert kb.ROLE_TO_SPEC_KEY[kb.ROLE_CHECKLIST] == "final_checklists"


def test_collect_knowledge_files_uses_folder_semantics(monkeypatch):
    """目录语义驱动：文件名完全不同的文件也能被正确归类。"""
    tree = [
        _folder(1, "写作规范", None, children=[
            _folder(2, "技术文档审核规则库", 1, files=[
                {"name": "任意文件名.md", "file_path": "/x/任意文件名.md"},
            ]),
            _folder(3, "审核依据汇总", 1, files=[
                {"name": "随便什么.md", "file_path": "/x/随便什么.md"},
            ]),
            _folder(4, "写作风格指南", 1, files=[
                {"name": "中文技术文档写作风格指南.md", "file_path": "/x/cn.md"},
                {"name": "MGI英文技术文档写作风格指南.md", "file_path": "/x/en.md"},
            ]),
        ]),
    ]
    # get_folder_tree 返回嵌套 children
    monkeypatch.setattr(
        "app.crud.knowledge.get_folder_tree",
        lambda db, parent_id: tree,
    )

    files = kb.collect_knowledge_files(db=None)
    by_role = {}
    for item in files:
        by_role.setdefault(item["role"], []).append(item["name"])

    assert "任意文件名.md" in by_role[kb.ROLE_RULE_LIBRARY]
    assert "随便什么.md" in by_role[kb.ROLE_HUMAN_REVIEW_KB]
    assert "中文技术文档写作风格指南.md" in by_role[kb.ROLE_STYLE_GUIDE_CN]
    assert "MGI英文技术文档写作风格指南.md" in by_role[kb.ROLE_STYLE_GUIDE_EN]


def test_collect_knowledge_files_ignores_non_standard_folders(monkeypatch):
    """资源库/脚本等非规范目录不进审核依据。"""
    tree = [
        _folder(1, "资源库", None, files=[
            {"name": "术语库.xlsx", "file_path": "/x/t.xlsx"},
        ]),
    ]
    monkeypatch.setattr(
        "app.crud.knowledge.get_folder_tree",
        lambda db, parent_id: tree,
    )
    assert kb.collect_knowledge_files(db=None) == []


def test_resolve_falls_back_to_seed_when_db_file_unreadable(tmp_path, monkeypatch):
    """DB 物理文件不可读（ACL）→ 自动落到 seed 仓库副本。"""
    seed_root = tmp_path / "seed"
    seed_file = seed_root / "写作规范" / "常见错误清单" / "技术文档常见错误清单与规范.md"
    seed_file.parent.mkdir(parents=True)
    seed_file.write_text("seed 版常见错误正文", encoding="utf-8")
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    # DB 登记了一个不存在的物理文件（模拟 ACL deny 的效果）
    db_files = [{
        "name": "技术文档常见错误清单与规范.md",
        "role": kb.ROLE_COMMON_ERRORS,
        "folder_path": "写作规范/常见错误清单",
        "file_path": str(tmp_path / "denied" / "技术文档常见错误清单与规范.md"),
        "language": "cn",
    }]

    entry = kb.load_role_basis(kb.ROLE_COMMON_ERRORS, db_files)
    assert entry.source == kb.SOURCE_SEED_REPO
    assert "seed 版常见错误正文" in entry.text
    assert "写作规范/常见错误清单" in entry.origin


def test_resolve_prefers_db_physical_file(tmp_path, monkeypatch):
    """DB 物理文件可读时优先于 seed 副本。"""
    seed_root = tmp_path / "seed"
    seed_file = seed_root / "写作规范" / "常见错误清单" / "技术文档常见错误清单与规范.md"
    seed_file.parent.mkdir(parents=True)
    seed_file.write_text("seed 正文", encoding="utf-8")
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    db_file = tmp_path / "kb.md"
    db_file.write_text("DB 正文", encoding="utf-8")
    db_files = [{
        "name": "技术文档常见错误清单与规范.md",
        "role": kb.ROLE_COMMON_ERRORS,
        "folder_path": "写作规范/常见错误清单",
        "file_path": str(db_file),
        "language": "cn",
    }]

    entry = kb.load_role_basis(kb.ROLE_COMMON_ERRORS, db_files)
    assert entry.source == kb.SOURCE_KB_FILE
    assert "DB 正文" in entry.text
    assert "seed 正文" not in entry.text


def test_resolve_uses_seed_known_path_when_db_has_no_candidate(tmp_path, monkeypatch):
    """DB 未登记该文件时，仍能按角色已知路径从 seed 取到。"""
    seed_root = tmp_path / "seed"
    seed_file = seed_root / "写作规范" / "审核依据汇总" / "2026历史人工审核意见知识库.md"
    seed_file.parent.mkdir(parents=True)
    seed_file.write_text("## 十一、免报清单\n免报A", encoding="utf-8")
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    entry = kb.load_role_basis(kb.ROLE_HUMAN_REVIEW_KB, [])
    assert entry.source == kb.SOURCE_SEED_REPO
    assert "免报A" in entry.text


def test_local_fallback_is_last_resort(tmp_path, monkeypatch):
    """DB 与 seed 都取不到时，才用本地兜底副本。"""
    empty_seed = tmp_path / "seed"
    empty_seed.mkdir()
    monkeypatch.setattr(kb, "_seed_root", lambda: empty_seed)

    fb_dir = tmp_path / "fb"
    fb_dir.mkdir()
    (fb_dir / "技术文档常见错误清单与规范.md").write_text("兜底正文", encoding="utf-8")
    monkeypatch.setenv("REVIEW_WRITING_STANDARDS_DIR", str(fb_dir))

    entry = kb.load_role_basis(kb.ROLE_COMMON_ERRORS, [])
    assert entry.source == kb.SOURCE_LOCAL_FALLBACK
    assert "兜底正文" in entry.text


def test_rule_library_extracted_to_items_only():
    """规则库只保留「小节 + 条目」，跳过背景叙述段。"""
    text = (
        "# 说明书审核能力补强方案\n\n"
        "## 背景\n\n"
        "针对英文说明书人工审核意见与平台审核结果的对比，当前审核模块已能较好发现单位问题。\n\n"
        "## 人工审核意见类型归类\n\n"
        "### 版本记录\n\n"
        "- Revision History 中最新版本记录应置于最上方。\n"
        "- 版本号、日期和修订说明格式应统一。\n"
    )
    out = kb._extract_rule_items(text, limit=1600)
    assert "Revision History 中最新版本记录应置于最上方。" in out
    assert "版本记录：版本号、日期和修订说明格式应统一。" in out
    assert "当前审核模块已能较好发现单位问题" not in out  # 背景叙述被丢弃


def test_rule_library_items_kept_within_limit():
    """条目化后仍受字符上限约束。"""
    text = "## 判定规则\n\n" + "".join(f"- 第 {i} 条判定要点。\n" for i in range(500))
    out = kb._extract_rule_items(text, limit=300)
    assert len(out) <= 320


def test_truncate_by_structure_keeps_paragraph_boundary():
    text = "第一段内容。\n\n第二段内容。\n\n第三段内容。"
    out = kb._truncate_by_structure(text, limit=12)
    assert "第一段内容。" in out
    assert "第三段" not in out


def test_read_basis_file_unreadable_returns_empty(tmp_path):
    """文件不存在或不可读时返回空串，不抛异常打断审核链路。"""
    assert kb.read_basis_file(tmp_path / "不存在.md") == ""


def test_basis_diagnostics_reports_source_and_chars():
    basis = {
        kb.ROLE_COMMON_ERRORS: kb.BasisEntry(
            role=kb.ROLE_COMMON_ERRORS,
            text="正文",
            source=kb.SOURCE_SEED_REPO,
            origin="写作规范/常见错误清单/x.md",
        ),
    }
    diag = kb.basis_diagnostics(basis)
    assert diag[kb.ROLE_COMMON_ERRORS]["source"] == "seed_repo"
    assert diag[kb.ROLE_COMMON_ERRORS]["chars"] == 2
    assert diag[kb.ROLE_COMMON_ERRORS]["available"] is True


# ---------------------------------------------------------------------------
# 2026-12-03 追加：DB 正文快照（上传即生效）
# ---------------------------------------------------------------------------

def test_db_content_snapshot_wins_over_physical_file(tmp_path, monkeypatch):
    """DB 正文快照优先于物理文件（runtime 目录文件级 ACL 拒绝读取时的唯一可靠来源）。"""
    seed_root = tmp_path / "seed"
    seed_root.mkdir()
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    physical = tmp_path / "kb.md"
    physical.write_text("物理文件正文", encoding="utf-8")

    db_files = [{
        "name": "技术文档常见错误清单与规范.md",
        "role": kb.ROLE_COMMON_ERRORS,
        "folder_path": "写作规范/常见错误清单",
        "file_path": str(physical),
        "language": "cn",
        "content": "DB 正文快照",
    }]

    entry = kb.load_role_basis(kb.ROLE_COMMON_ERRORS, db_files)
    assert entry.source == kb.SOURCE_DB_CONTENT
    assert "DB 正文快照" in entry.text
    assert "物理文件正文" not in entry.text


def test_db_content_snapshot_works_when_physical_file_missing(tmp_path, monkeypatch):
    """物理文件根本读不到时，DB 正文快照仍能供数。"""
    seed_root = tmp_path / "seed"
    seed_root.mkdir()
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    db_files = [{
        "name": "用户上传的新规范.md",
        "role": kb.ROLE_RULE_LIBRARY,
        "folder_path": "写作规范/技术文档审核规则库",
        "file_path": str(tmp_path / "denied" / "用户上传的新规范.md"),
        "language": "cn",
        "content": "用户上传的规范正文",
    }]

    entry = kb.load_role_basis(kb.ROLE_RULE_LIBRARY, db_files)
    assert entry.source == kb.SOURCE_DB_CONTENT
    assert "用户上传的规范正文" in entry.text


# ---------------------------------------------------------------------------
# 2026-12-03 追加：seed 基线补漏 + 文件级预算
# ---------------------------------------------------------------------------

def test_seed_baseline_fills_gap_when_db_not_registered(tmp_path, monkeypatch):
    """DB 目录树与 seed 分叉时，seed 里更完整的规范原文要补进来。

    实测场景：DB「审核依据汇总」只登记 3 个文件，而核心的
    `2026历史人工审核意见知识库.md` 只在 seed 里——只取 DB 候选会丢内容。
    """
    seed_root = tmp_path / "seed"
    seed_file = seed_root / "写作规范" / "审核依据汇总" / "2026历史人工审核意见知识库.md"
    seed_file.parent.mkdir(parents=True)
    seed_file.write_text("## 十一、免报清单\n免报条目A", encoding="utf-8")
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    db_files = [{
        "name": "README.md",
        "role": kb.ROLE_HUMAN_REVIEW_KB,
        "folder_path": "写作规范/审核依据汇总",
        "file_path": str(tmp_path / "denied" / "README.md"),
        "language": "cn",
        "content": "DB 侧的 README",
    }]

    entry = kb.load_role_basis(kb.ROLE_HUMAN_REVIEW_KB, db_files)
    assert "DB 侧的 README" in entry.text
    assert "免报条目A" in entry.text
    assert entry.source == "mixed"


def test_same_name_db_version_wins_over_seed(tmp_path, monkeypatch):
    """同名文件以 DB 版本为准（用户上传/编辑的版本优先），不重复并入 seed。"""
    seed_root = tmp_path / "seed"
    seed_file = seed_root / "写作规范" / "常见错误清单" / "技术文档常见错误清单与规范.md"
    seed_file.parent.mkdir(parents=True)
    seed_file.write_text("seed 旧版本正文", encoding="utf-8")
    monkeypatch.setattr(kb, "_seed_root", lambda: seed_root)

    db_files = [{
        "name": "技术文档常见错误清单与规范.md",
        "role": kb.ROLE_COMMON_ERRORS,
        "folder_path": "写作规范/常见错误清单",
        "file_path": str(tmp_path / "denied" / "技术文档常见错误清单与规范.md"),
        "language": "cn",
        "content": "DB 新版本正文",
    }]

    entry = kb.load_role_basis(kb.ROLE_COMMON_ERRORS, db_files)
    assert "DB 新版本正文" in entry.text
    assert "seed 旧版本正文" not in entry.text


def test_budget_is_allocated_per_file_not_first_file_eats_all():
    """多文件时按文件平分预算，不允许第一个文件吃掉全部额度。"""
    files = [
        {"text": "甲" * 5000, "source": "db_content", "origin": "a.md"},
        {"text": "乙" * 5000, "source": "db_content", "origin": "b.md"},
    ]
    entry = kb.BasisEntry(role=kb.ROLE_COMMON_ERRORS, extra={"files": files})
    out = kb._apply_role_budget(kb.ROLE_COMMON_ERRORS, entry, limit=1800)
    assert "甲" in out
    assert "乙" in out


def test_truncate_skips_oversized_chunk_instead_of_stopping():
    """超长单段不应让后续内容全部丢失（实测 36012 → 1076 的退化根因）。"""
    text = "X" * 5000 + "\n\n" + "后面的小段内容"
    out = kb._truncate_by_structure(text, limit=100)
    assert "后面的小段内容" in out


def test_read_basis_file_accepts_string_path(tmp_path):
    """read_basis_file 接受 str 路径（调用方传 DB 原始字符串）。"""
    target = tmp_path / "a.md"
    target.write_text("正文", encoding="utf-8")
    assert kb.read_basis_file(str(target)) == "正文"
    assert kb.read_basis_file(None) == ""
