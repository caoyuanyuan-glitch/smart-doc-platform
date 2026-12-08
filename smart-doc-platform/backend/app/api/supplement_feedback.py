"""人工审核意见样本池 API。

- POST  /api/review/supplements/import     批量导入人工审核意见（md/json/csv）
- GET   /api/review/supplements/cluster    按类别聚合统计（人工标尺分布）
- POST  /api/review/supplements/{id}/convert-rule   把意见转为规则候选（open -> rule_draft）
- POST  /api/review/supplements/{id}/dismiss       否决该意见（dismissed）

注：GET /api/review/supplements 列表查询由 review.py 的 list_manual_supplements
提供（补录快照 + 批量导入共用同一张表，此处不再重复注册）。
"""
from __future__ import annotations

import logging
from collections import defaultdict

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.supplement_feedback import SupplementFeedback

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/review/supplements", tags=["人工意见样本池"])


def _fmt_row(row: SupplementFeedback) -> dict:
    return {
        "id": row.id,
        "doc_name": row.doc_name,
        "page": row.page,
        "annotation_type": row.annotation_type,
        "author": row.author,
        "comment": row.comment,
        "original_text": row.original_text,
        "context": row.context,
        "category": row.category,
        "suggestion": row.suggestion,
        "layer": row.layer,
        "expected_rule": row.expected_rule,
        "source": row.source,
        "batch_name": row.batch_name,
        "rule_candidate_status": row.rule_candidate_status,
        "review_id": row.review_id,
        "issue_id": row.issue_id,
        "document_id": row.document_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.post("/import")
async def import_supplements(
    file: UploadFile = File(...),
    batch_name: str = Form(""),
    db: Session = Depends(get_db),
):
    """导入人工审核意见文件（.md / .json / .csv）。

    - md：review_comment_extractor 汇总格式 或 人工整理汇总
    - json：gold_v0 评测集格式（list of {file,page,comment,selected_text,...}）
    - csv：标注集 v0 格式（batch,doc,page,comment,selected,context,auto_category,...）
    """
    from app.services.manual_feedback_import import parse_upload

    filename = file.filename or "upload"
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传文件为空")
    try:
        rows = parse_upload(filename, raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析失败: {exc}") from exc

    if not rows:
        raise HTTPException(status_code=400, detail="未从文件中解析出任何人工意见（每条至少需要 comment 字段）")

    batch = batch_name.strip() or (filename.rsplit("/", 1)[-1].rsplit(".", 1)[0])
    inserted = 0
    skipped = 0
    for r in rows:
        # 同批次内按 (doc_name, page, comment) 去重
        exists = (
            db.query(SupplementFeedback.id)
            .filter(
                SupplementFeedback.batch_name == batch,
                SupplementFeedback.doc_name == (r.get("doc_name") or ""),
                SupplementFeedback.page == (r.get("page") or ""),
                SupplementFeedback.comment == r.get("comment"),
            )
            .first()
        )
        if exists:
            skipped += 1
            continue
        db.add(
            SupplementFeedback(
                doc_name=r.get("doc_name") or "",
                page=r.get("page") or "",
                annotation_type=r.get("annotation_type") or "",
                author=r.get("author") or "",
                comment=r.get("comment") or "",
                original_text=r.get("original_text") or "",
                context=r.get("context") or "",
                category=(r.get("category") or "未分类")[:128],
                suggestion=r.get("suggestion") or "",
                layer=r.get("layer") or "ai_assisted",
                expected_rule=r.get("expected_rule") or "",
                source="batch_import",
                batch_name=batch,
                rule_candidate_status="open",
            )
        )
        inserted += 1
    db.commit()

    # 类别分布统计
    cat_rows = (
        db.query(SupplementFeedback.category, func.count(SupplementFeedback.id))
        .filter(SupplementFeedback.batch_name == batch)
        .group_by(SupplementFeedback.category)
        .all()
    )
    cat_counts = {c or "未分类": n for c, n in cat_rows}

    return {
        "ok": True,
        "batch_name": batch,
        "parsed": len(rows),
        "inserted": inserted,
        "skipped": skipped,
        "category_distribution": cat_counts,
        "sample": rows[:5],
    }


@router.get("/cluster")
def cluster_supplements(
    min_count: int = 3,
    db: Session = Depends(get_db),
):
    """按类别聚合，得到“人工到底在标什么”的分布（用于校准规则优先级）。"""
    cat_rows = (
        db.query(SupplementFeedback.category, func.count(SupplementFeedback.id))
        .group_by(SupplementFeedback.category)
        .order_by(func.count(SupplementFeedback.id).desc())
        .all()
    )
    distribution = {c or "未分类": n for c, n in cat_rows}

    # 类别内按意见文本聚类（相同/相似意见出现多次 -> 高频规则候选）
    clusters = defaultdict(list)
    all_rows = db.query(SupplementFeedback).filter(SupplementFeedback.comment != "").all()
    for r in all_rows:
        clusters[(r.category or "未分类", r.comment)].append(r.id)

    candidates = []
    for (cat, comment), ids in clusters.items():
        if len(ids) >= min_count:
            candidates.append(
                {
                    "category": cat,
                    "comment": comment[:200],
                    "count": len(ids),
                    "ids": ids[:100],
                    "status": "rule_draft_candidate",
                }
            )
    candidates.sort(key=lambda x: -x["count"])

    return {
        "total": db.query(SupplementFeedback).count(),
        "category_distribution": distribution,
        "rule_candidates": candidates[:50],
        "rule_candidate_count": len(candidates),
    }


@router.post("/{item_id}/convert-rule")
def convert_rule(
    item_id: int,
    db: Session = Depends(get_db),
):
    """把一条人工意见转成"学习规则草案"（open -> rule_draft）。

    安全设计：草案 regex 恒为 `(?!)`（永不匹配），不产生任何检出；
    抽象检测要点写入 rules 表，待人工确认启用后作为审核依据注入 prompt。
    不做"意见原文→正则"（会照搬臆造，属用户已裁定误报类型）。
    """
    from app.models.rule import Rule
    from app.review_engine.learned_rules import (
        DISABLED_REGEX, abstract_hint, make_rule_no,
    )

    row = db.query(SupplementFeedback).filter(SupplementFeedback.id == item_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="意见不存在")
    if row.rule_candidate_status == "converted":
        raise HTTPException(status_code=400, detail="该意见已转为正式规则")

    language = "en" if str(row.layer or "").startswith("en") else "cn"
    rule_no = make_rule_no(language, row.comment or "", row.original_text or "")
    existing = db.query(Rule).filter(Rule.rule_no == rule_no).first()
    if not existing:
        hint = abstract_hint(row.category or row.expected_rule)
        db.add(Rule(
            rule_no=rule_no,
            category=row.category or "人工学习规则",
            description=hint,
            regex=DISABLED_REGEX,
            example=(row.original_text or "")[:500],
            suggestion=(row.suggestion or "")[:500],
            audit_basis=f"人工审核意见样本池（来源样本 #{row.id}）",
            severity=row.severity or "general",
            language=language,
        ))
    row.rule_candidate_status = "rule_draft"
    db.commit()
    db.refresh(row)
    return {"ok": True, "item": _fmt_row(row), "rule_no": rule_no, "enabled": False}


@router.post("/{item_id}/enable-rule")
def enable_rule(
    item_id: int,
    db: Session = Depends(get_db),
):
    """人工确认启用一条学习规则草案（rule_draft -> converted）。

    启用只意味着"作为审核依据注入 prompt"，不会变成正则匹配；
    regex 保持 `(?!)`，因此零误报风险。可再次调用 disable 回退。
    """
    from app.models.rule import Rule
    from app.review_engine.learned_rules import ENABLED_PREFIX, make_rule_no

    row = db.query(SupplementFeedback).filter(SupplementFeedback.id == item_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="意见不存在")
    language = "en" if str(row.layer or "").startswith("en") else "cn"
    rule_no = make_rule_no(language, row.comment or "", row.original_text or "")
    rule = db.query(Rule).filter(Rule.rule_no == rule_no).first()
    if not rule:
        raise HTTPException(status_code=404, detail="学习规则草案不存在，请先转规则候选")
    if not str(rule.description or "").startswith(ENABLED_PREFIX):
        rule.description = ENABLED_PREFIX + str(rule.description or "")
    row.rule_candidate_status = "converted"
    db.commit()
    db.refresh(row)
    return {"ok": True, "item": _fmt_row(row), "rule_no": rule_no, "enabled": True}


@router.post("/{item_id}/disable-rule")
def disable_rule(
    item_id: int,
    db: Session = Depends(get_db),
):
    """停用一条已启用学习规则（回到草案态，不删除规则）。"""
    from app.models.rule import Rule
    from app.review_engine.learned_rules import ENABLED_PREFIX, make_rule_no

    row = db.query(SupplementFeedback).filter(SupplementFeedback.id == item_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="意见不存在")
    language = "en" if str(row.layer or "").startswith("en") else "cn"
    rule_no = make_rule_no(language, row.comment or "", row.original_text or "")
    rule = db.query(Rule).filter(Rule.rule_no == rule_no).first()
    if rule and str(rule.description or "").startswith(ENABLED_PREFIX):
        rule.description = str(rule.description)[len(ENABLED_PREFIX):].strip()
    row.rule_candidate_status = "rule_draft"
    db.commit()
    db.refresh(row)
    return {"ok": True, "item": _fmt_row(row), "rule_no": rule_no, "enabled": False}


@router.post("/{item_id}/dismiss")
def dismiss_rule(
    item_id: int,
    db: Session = Depends(get_db),
):
    """否决该意见（dismissed），不再作为规则候选。"""
    row = db.query(SupplementFeedback).filter(SupplementFeedback.id == item_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="意见不存在")
    row.rule_candidate_status = "dismissed"
    db.commit()
    db.refresh(row)
    return {"ok": True, "item": _fmt_row(row)}


@router.get("/learning-effect")
def learning_effect(
    days: int = 30,
    db: Session = Depends(get_db),
):
    """人工意见学习闭环的效果回归。

    统计近 N 天：已启用学习规则的实际命中数、全局检出率/误报率。
    命中取自已落库 issue 的 rule 字段（不做昂贵重放），作为
    "规则是否真在工作"的可观测指标。原准确率计算逻辑完全复用。
    """
    from datetime import datetime, timedelta
    from collections import Counter
    from app.models.issue import Issue
    from app.models.rule import Rule
    from app.review_engine.learned_rules import make_rule_no
    from app.review_engine.dashboard_metrics import compute_quality_rates

    days = max(1, min(int(days or 30), 365))
    since = datetime.utcnow() - timedelta(days=days)

    rows = db.query(SupplementFeedback).filter(
        SupplementFeedback.rule_candidate_status.in_(['rule_draft', 'converted'])
    ).all()
    items = []
    for row in rows:
        language = "en" if str(row.layer or "").startswith("en") else "cn"
        rule_no = make_rule_no(language, row.comment or "", row.original_text or "")
        rule = db.query(Rule).filter(Rule.rule_no == rule_no).first()
        enabled = str(row.rule_candidate_status or '').lower() == 'converted'
        items.append({
            'id': row.id,
            'rule_no': rule_no,
            'category': row.category or '',
            'comment': (row.comment or '')[:90],
            'status': row.rule_candidate_status,
            'enabled': enabled,
            'rule_enabled_in_library': bool(rule and str(rule.regex or '').strip() != r"(?!)"),
        })

    recent_issues = db.query(Issue).filter(Issue.created_at >= since).all()
    rule_hits = Counter(str(getattr(i, 'rule', '') or '') for i in recent_issues)
    for item in items:
        item['hits'] = rule_hits.get(item['rule_no'], 0)

    # 准确率沿用原有 compute_quality_rates，口径与看板 KPI 一致
    platform = [i for i in recent_issues if str(getattr(i, 'source', '') or '').lower() != 'manual']
    manual = [i for i in recent_issues if str(getattr(i, 'source', '') or '').lower() == 'manual']
    fp = [i for i in platform if str(getattr(i, 'status', '') or '').lower() == 'false_positive']
    valid_platform = [i for i in platform if str(getattr(i, 'status', '') or '').lower() not in {'false_positive', 'ignored'}]
    valid_manual = [i for i in manual if str(getattr(i, 'status', '') or '').lower() not in {'false_positive', 'ignored'}]
    quality = compute_quality_rates(
        platform_detected=len(valid_platform),
        manual_supplemented=len(valid_manual),
        false_positive_count=len(fp),
        platform_reported=len(platform),
    )
    return {
        'days': days,
        'total_rules': len(items),
        'enabled_rules': sum(1 for i in items if i['enabled']),
        'pending_rules': sum(1 for i in items if not i['enabled']),
        'hit_rules': sum(1 for i in items if i['hits'] > 0),
        'items': sorted(items, key=lambda x: (-x['hits'], x['id'])),
        'quality': quality,
    }
