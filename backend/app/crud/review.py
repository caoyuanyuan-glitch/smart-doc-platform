import logging
import json

from sqlalchemy import or_
from sqlalchemy.orm import Session
from app.models.review import Review
from app.models.issue import Issue
from app.models.document import Document
from app.models.false_positive_memory import FalsePositiveMemory
from app.models.notification import Notification
from app.schemas.review import ReviewCreate, IssueCreate, IssueUpdate
from datetime import datetime


# 只校验来自审核管线的问题；对比审核/人工补录没有统一的页面锚点口径。
ANCHORED_ISSUE_SOURCES = {"ai", "rule", "spellcheck", "visual", ""}


def issue_anchor_missing_reasons(issue: IssueCreate) -> list[str]:
    """返回缺失的锚点字段：page / quote。不硬拒绝，调用方转 HOLD。"""
    source = str(getattr(issue, "source", "") or "").strip().lower()
    if source not in ANCHORED_ISSUE_SOURCES:
        return []
    reasons: list[str] = []
    raw_position = getattr(issue, "position", "") or ""
    position: dict = {}
    if isinstance(raw_position, dict):
        position = raw_position
    elif isinstance(raw_position, str) and raw_position.strip().startswith("{"):
        try:
            position = json.loads(raw_position)
        except Exception:
            position = {}
    page = getattr(issue, "page_number", None)
    if page in (None, "", 0):
        page = position.get("page_number") or position.get("page")
    if page in (None, "", 0):
        reasons.append("page")
    quote = str(getattr(issue, "anchor_text", "") or "").strip()
    if not quote:
        quote = str(getattr(issue, "original_text", "") or "").strip()
    if len(quote) < 4:
        reasons.append("quote")
    return reasons


PRESET_FALSE_POSITIVE_MEMORY_ENTRIES = [
    (
        "FP-V1-001",
        "排版格式类",
        "嵌套有序列表编号差异是正常层级表达：外层 1. 2. 3.、内层子步骤 1) 2) 3)（ol 嵌套），不标记格式不统一",
    ),
    (
        "FP-V1-002",
        "排版格式类",
        "正文商标 ® 不要求重复标注：商标声明页即首次出现处，声明页已带 ® 即合规，正文中的商标名不再加 ®",
    ),
    (
        "FP-V1-003",
        "排版格式类",
        "软件实际生成的文件名，占位符+名称直接拼接（如 ROINAMEquantification.csv）属产品命名规则，不标记文件名连写",
    ),
    (
        "FP-V1-004",
        "PDF文本提取伪影类",
        "内嵌图标/按钮图片不会进入文本层，界面图标引用处显示缺失是工具限制，不判缺失图标；须渲染页面图像核实后再下结论",
    ),
    (
        "FP-V1-005",
        "PDF文本提取伪影类",
        "弯引号开/直引号闭的混用，多为字体 ToUnicode 映射伪影，不上报",
    ),
    (
        "FP-V1-006",
        "PDF文本提取伪影类",
        '英文句号在闭引号外（"xxx".）属英式标点风格，可接受，不上报',
    ),
    (
        "FP-V1-007",
        "PDF文本提取伪影类",
        "文本层单复数/短语动词词序异常（如 following status、turn on it）按可接受表达/提取伪影处理，不上报；以渲染页实际显示为准",
    ),
    (
        "FP-V1-008",
        "PDF文本提取伪影类",
        "双层文本层重复（如 一旦您开始使 / 一旦您开始使 / 用本软件）是提取伪影，非文档问题，不上报",
    ),
    (
        "FP-V1-009",
        "内容规范类",
        "海外（英文）手册的制造商/联系信息仅提供 Email、不写电话，属行业惯例与公司海外手册规范，不标记缺联系电话",
    ),
    (
        "FP-V1-012",
        "内容规范类",
        "海外（英文）手册中 https://global-mgitech.com 是正确官网地址，不标记官网地址错误或术语一致性问题",
    ),
    (
        "FP-V1-010",
        "已判定排除的疑点",
        "表 17/18 标题完全相同（凸阵式探头 B 模式声输出数据）：额定频率不同（3.5 vs 5.0 MHz），属同探头不同频率档的合规表达",
    ),
    (
        "FP-V1-011",
        "已判定排除的疑点",
        "缺页码（目录页码与实际章节页不符的扫描结果）：均为章节隔页/留白页（隔页显示章号 01-08），属正常排版",
    ),
]


def _false_positive_memory_signature(rule: str, category: str, original_text: str) -> str:
    return f"{rule}|{category}|{original_text}".strip().lower()[:512]


def _normalize_fp_fingerprint(value) -> str:
    return str(value or "").strip().lower()[:512]


def create_review(db: Session, review: ReviewCreate):
    db_review = Review(
        document_id=review.document_id,
        mode=review.mode,
        provider=review.provider,
    )
    db.add(db_review)
    db.commit()
    db.refresh(db_review)
    return db_review

def get_review(db: Session, review_id: int):
    return db.query(Review).filter(Review.id == review_id).first()

def get_reviews(db: Session, document_id: int = None, skip: int = 0, limit: int = 100):
    query = db.query(Review)
    if document_id is not None:
        query = query.filter(Review.document_id == document_id)
    return query.order_by(Review.id.desc()).offset(skip).limit(limit).all()

_REVIEW_NOTIFICATION_TITLES = {
    "completed": "审核完成",
    "failed": "审核失败",
    "cancelled": "审核已停止",
}
_REVIEW_TERMINAL_STATUSES = set(_REVIEW_NOTIFICATION_TITLES)


def _humanize_review_summary(status: str, summary: str) -> str:
    """把后台排障用的 summary 转成用户能看懂的通知文案。

    review.summary / error_message 保持原值供排障，这里只改通知展示。
    实测线上通知全是「审核任务心跳超时，已回收」「用户已停止审核（操作人=...，
    IP=...）」这类术语/内部字段，用户看不懂是哪份文档、要做什么。
    """
    text = str(summary or "").strip()
    if status == "failed":
        if "心跳超时" in text or "回收" in text:
            return "任务长时间无响应，已自动停止，请重新发起审核。"
        if text:
            return f"审核未完成：{text}。请查看任务详情或重新发起审核。"
        return "审核未完成，请查看任务详情或重新发起审核。"
    if status == "cancelled":
        # 去掉操作人/IP 等内部字段，避免暴露给用户也避免看不懂
        return "你已停止本次审核，如需继续请重新发起。"
    if status == "completed":
        return "审核已完成，可查看审核报告。"
    return text or "任务状态已更新。"


def _write_review_notification(db: Session, review, status: str, summary: str) -> None:
    """审核终态唯一写入口：一条任务只通知一次。"""
    try:
        document = db.query(Document).filter(Document.id == review.document_id).first()
        user_id = getattr(review, "requested_by", None)
        if not user_id:
            user_id = getattr(document, "user_id", None)
        if not user_id:
            return
        doc_name = getattr(document, "filename", "") or "该文档"
        # 文档名 + 人话说明，让通知一眼能看懂是哪份、发生了什么
        content = f"《{doc_name}》{_humanize_review_summary(status, summary)}"
        db.add(Notification(
            user_id=user_id,
            type="review",
            title=_REVIEW_NOTIFICATION_TITLES.get(status, "审核任务通知"),
            content=content[:500],
            related_review_id=review.id,
            is_read=False,
        ))
    except Exception as exc:
        logging.getLogger(__name__).warning("写入审核通知失败 review_id=%s: %s", review.id, exc)


def update_review_status(db: Session, review_id: int, status: str, total_issues: int = 0, summary: str = ""):
    review = db.query(Review).filter(Review.id == review_id).first()
    if review:
        previous_status = review.status
        review.status = status
        review.total_issues = total_issues
        review.summary = summary
        if status == "running" and not getattr(review, "started_at", None):
            review.started_at = datetime.utcnow()
        review.heartbeat_at = datetime.utcnow()
        if status in _REVIEW_TERMINAL_STATUSES:
            review.completed_at = datetime.utcnow()
            if previous_status not in _REVIEW_TERMINAL_STATUSES:
                _write_review_notification(db, review, status, summary)
        db.commit()
        db.refresh(review)
    return review

def normalize_issue_position_anchor(issue: IssueCreate) -> dict:
    """把 page/quote/char 区间/bbox 规范化写入 position，不新增 DB 列。"""
    raw = getattr(issue, "position", "") or "{}"
    if isinstance(raw, dict):
        payload = dict(raw)
    elif isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}
    else:
        payload = {}
    page = getattr(issue, "page_number", None)
    if page in (None, "", 0):
        page = payload.get("page_number") or payload.get("page") or payload.get("page_no")
    quote = str(getattr(issue, "anchor_text", "") or "").strip()
    if not quote:
        quote = str(getattr(issue, "original_text", "") or "").strip()
    bbox = getattr(issue, "anchor_bbox", "") or payload.get("bbox") or payload.get("rect") or None
    anchor_payload = {
        "page": page or None,
        "quote": quote or None,
        "char_start": payload.get("char_start"),
        "char_end": payload.get("char_end"),
        "bbox": bbox,
        "quality": "ok" if page and len(quote) >= 4 else "unlocated",
    }
    payload["anchor"] = anchor_payload
    if page:
        payload["page_number"] = page
    return payload


def create_issue(db: Session, issue: IssueCreate):
    publish_state = issue.publish_state or "confirmed"
    hold_reason = issue.hold_reason or ""
    missing = issue_anchor_missing_reasons(issue)
    if missing:
        # 不硬拒绝：无锚点条目进 HOLD 待人工裁定，避免规则族/页级问题被静默丢弃。
        publish_state = "hold"
        tag = "anchor_missing:" + ",".join(missing)
        hold_reason = f"{tag}|{hold_reason}" if hold_reason else tag
    position_payload = normalize_issue_position_anchor(issue)
    position_json = json.dumps(position_payload, ensure_ascii=False) if position_payload else "{}"
    db_issue = Issue(
        review_id=issue.review_id,
        severity=issue.severity,
        category=issue.category,
        rule=issue.rule,
        chapter=issue.chapter,
        original_text=issue.original_text,
        context=issue.context,
        suggestion=issue.suggestion,
        description=issue.description,
        audit_basis=issue.audit_basis,
        confidence=issue.confidence,
        source=issue.source,
        position=position_json,
        status=issue.status,
        providers=issue.providers,
        publish_state=publish_state,
        hold_reason=hold_reason or None,
        issue_kind=issue.issue_kind or None,
        confidence_score=issue.confidence_score or None,
        confidence_level=issue.confidence_level or None,
        parse_diagnostic=issue.parse_diagnostic or None,
        fp_fingerprint=issue.fp_fingerprint or None,
        page_number=issue.page_number,
        anchor_text=issue.anchor_text or None,
        anchor_bbox=issue.anchor_bbox or None,
        section_path=issue.section_path or None,
        evidence_type=issue.evidence_type or None,
    )
    db.add(db_issue)
    db.commit()
    db.refresh(db_issue)
    return db_issue

def get_issues(db: Session, review_id: int):
    return db.query(Issue).filter(Issue.review_id == review_id).all()

def update_issue(db: Session, issue_id: int, issue_update: IssueUpdate):
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if issue:
        issue.status = issue_update.status
        db.commit()
        db.refresh(issue)
    return issue


def seed_preset_false_positive_memory(db: Session):
    inserted = 0
    for rule, category, original_text in PRESET_FALSE_POSITIVE_MEMORY_ENTRIES:
        signature = _false_positive_memory_signature(rule, category, original_text)
        exists = (
            db.query(FalsePositiveMemory)
            .filter(FalsePositiveMemory.signature == signature)
            .first()
        )
        if exists:
            continue
        db.add(FalsePositiveMemory(
            source_issue_id=0,
            signature=signature,
            rule=rule,
            category=category,
            original_text=original_text,
            enabled=True,
        ))
        inserted += 1
    if inserted:
        db.commit()
    return inserted


def list_false_positive_memory_signatures(db: Session):
    rows = db.query(FalsePositiveMemory).filter(FalsePositiveMemory.enabled.is_(True)).all()
    signatures = {
        str(row.signature or '').strip().lower()
        for row in rows
        if str(row.signature or '').strip()
    }
    signatures.update(
        _normalize_fp_fingerprint(getattr(row, "fingerprint", ""))
        for row in rows
        if _normalize_fp_fingerprint(getattr(row, "fingerprint", ""))
    )
    return signatures


def list_false_positive_memory_fingerprints(db: Session):
    """返回已启用的规范化误报指纹（RULE|归一化原文），与 exact signature 互补。"""
    rows = db.query(FalsePositiveMemory).filter(FalsePositiveMemory.enabled.is_(True)).all()
    return {
        _normalize_fp_fingerprint(getattr(row, "fingerprint", ""))
        for row in rows
        if _normalize_fp_fingerprint(getattr(row, "fingerprint", ""))
    }


def list_false_positive_memory_payloads(db: Session):
    """返回可用于结构化指纹匹配的 (rule, original_text) 列表。

    历史实现只回传 signature 字符串，只能做精确相等比对，
    换一个措辞（`Add 5 min` vs `Add 5 mins`）就失效。
    这里同时回传规则号与问题原文，让调用方可以按
    「同规则族 + token 覆盖相似度」判定是否属于同一问题。
    """
    rows = db.query(FalsePositiveMemory).filter(FalsePositiveMemory.enabled.is_(True)).all()
    payloads = []
    for row in rows:
        rule = str(getattr(row, 'rule', '') or '').strip()
        text = str(getattr(row, 'original_text', '') or '').strip()
        if not text:
            continue
        payloads.append((rule, text))
    return payloads


def delete_false_positive_memory_for_issue(db: Session, source_issue_id: int):
    db.query(FalsePositiveMemory).filter(FalsePositiveMemory.source_issue_id == source_issue_id).delete(synchronize_session=False)
    db.commit()


def upsert_false_positive_memory_for_issue(db: Session, issue, signatures: set[str], fingerprint: str = ""):
    normalized_signatures = {
        str(signature or '').strip().lower()
        for signature in signatures
        if str(signature or '').strip()
    }
    normalized_fingerprint = _normalize_fp_fingerprint(fingerprint)
    db.query(FalsePositiveMemory).filter(FalsePositiveMemory.source_issue_id == issue.id).delete(synchronize_session=False)
    for signature in sorted(normalized_signatures):
        db.add(FalsePositiveMemory(
            source_issue_id=issue.id,
            signature=signature,
            rule=str(getattr(issue, 'rule', '') or ''),
            category=str(getattr(issue, 'category', '') or ''),
            original_text=str(getattr(issue, 'original_text', '') or ''),
            fingerprint=normalized_fingerprint or None,
            enabled=True,
        ))
    db.commit()


def list_false_positive_memory(db: Session, keyword: str = "", skip: int = 0, limit: int = 50):
    query = (
        db.query(FalsePositiveMemory, Issue, Review, Document)
        .outerjoin(Issue, Issue.id == FalsePositiveMemory.source_issue_id)
        .outerjoin(Review, Review.id == Issue.review_id)
        .outerjoin(Document, Document.id == Review.document_id)
    )

    normalized_keyword = str(keyword or "").strip()
    if normalized_keyword:
        like_pattern = f"%{normalized_keyword}%"
        query = query.filter(or_(
            FalsePositiveMemory.signature.ilike(like_pattern),
            FalsePositiveMemory.rule.ilike(like_pattern),
            FalsePositiveMemory.category.ilike(like_pattern),
            FalsePositiveMemory.original_text.ilike(like_pattern),
            Document.filename.ilike(like_pattern),
        ))

    total = query.count()
    rows = (
        query.order_by(FalsePositiveMemory.created_at.desc(), FalsePositiveMemory.id.desc())
        .offset(max(skip, 0))
        .limit(max(1, limit))
        .all()
    )

    items = []
    for memory, issue, review, document in rows:
        document_name = str(getattr(document, "filename", "") or "")
        if not document_name and getattr(memory, "source_issue_id", None) == 0:
            document_name = "预置"
        items.append({
            "id": memory.id,
            "source_issue_id": memory.source_issue_id,
            "signature": str(memory.signature or ""),
            "rule": str(memory.rule or ""),
            "category": str(memory.category or ""),
            "original_text": str(memory.original_text or ""),
            "created_at": memory.created_at,
            "review_id": getattr(review, "id", None),
            "document_id": getattr(document, "id", None),
            "document_name": document_name,
        })
    return items, total


def delete_false_positive_memory_entry(db: Session, memory_id: int):
    entry = db.query(FalsePositiveMemory).filter(FalsePositiveMemory.id == memory_id).first()
    if entry:
        db.delete(entry)
        db.commit()
    return entry

def delete_issue(db: Session, issue_id: int):
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if issue:
        db.delete(issue)
        db.commit()
    return issue


def delete_reviews_by_document(db: Session, document_id: int):
    reviews = db.query(Review).filter(Review.document_id == document_id).all()
    if not reviews:
        return 0

    document = db.query(Document).filter(Document.id == document_id).first()
    filename = str(getattr(document, "filename", "") or "")
    is_test = filename.startswith("文本片段_")
    if not is_test:
        return 0

    review_ids = [review.id for review in reviews]
    db.query(Issue).filter(Issue.review_id.in_(review_ids)).delete(synchronize_session=False)
    db.query(Review).filter(Review.id.in_(review_ids)).delete(synchronize_session=False)
    db.commit()
    return len(review_ids)


def persist_review_progress(db: Session, review_id: int, status: str, step: str, progress: int, message: str = ""):
    review = db.query(Review).filter(Review.id == review_id).first()
    if not review:
        return None
    review.status = status or review.status
    review.stage = step or getattr(review, "stage", "") or ""
    review.progress = int(progress or 0)
    review.message = message or ""
    review.heartbeat_at = datetime.utcnow()
    if status == "failed":
        review.error_message = message
    db.commit()
    db.refresh(review)
    return review


def reclaim_stale_running_reviews(db: Session, timeout_seconds: int = 900) -> int:
    cutoff = datetime.utcnow().timestamp() - max(30, int(timeout_seconds or 900))
    running = db.query(Review).filter(Review.status == "running").all()
    count = 0
    for review in running:
        heartbeat = getattr(review, "heartbeat_at", None) or getattr(review, "started_at", None) or review.created_at
        stamp = heartbeat.timestamp() if heartbeat else 0
        if stamp and stamp < cutoff:
            review.status = "failed"
            review.error_message = "审核任务心跳超时，已回收"
            review.message = review.error_message
            review.completed_at = datetime.utcnow()
            count += 1
    if count:
        db.commit()
    return count
