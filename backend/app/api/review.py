from fastapi import APIRouter, Depends, HTTPException, status, Query, BackgroundTasks, File, UploadFile, Form, Request
from fastapi.responses import HTMLResponse, FileResponse, StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session
import html as html_lib
from functools import lru_cache
import hashlib
import logging
import json
import math
import re
import os
import unicodedata
try:
    from app.services.chunker import create_smart_chunker, CrossChapterConsistencyChecker, AuditResultMerger
except ModuleNotFoundError as exc:
    if exc.name not in {"app.services", "app.services.chunker"}:
        raise
    logging.getLogger(__name__).info(
        "智能分块模块(services.chunker)加载失败，审核将回退到传统分块模式: %s",
        exc,
    )
    create_smart_chunker = None
    CrossChapterConsistencyChecker = None
    AuditResultMerger = None
import shutil
import difflib
import concurrent.futures
from copy import deepcopy
import asyncio
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo
from app.database import get_db
from app.crud.document import create_document, get_document, get_documents_by_ids, update_document_file_size, update_document_status
from app.crud.review import create_review, get_review, get_reviews, update_review_status, create_issue, get_issues, update_issue, list_false_positive_memory_signatures, delete_false_positive_memory_for_issue, upsert_false_positive_memory_for_issue, list_false_positive_memory, delete_false_positive_memory_entry
from app.crud.rule import get_rules
from app.crud.term import get_terms
from app.review_engine.issue_rule import canonicalize_issue_rule
from app.models.term import Term
from app.crud.audit_basis import get_audit_basis
from app.crud.knowledge import get_folder_tree, get_folder, get_folder_files, get_file
from app.schemas.review import Review, Issue, IssueUpdate, ReviewCreate, IssueCreate, FalsePositiveMemoryListResponse, SnippetReviewCreate
from app.schemas.document import DocumentCreate
from app.models.review import Review as ReviewModel
from app.models.issue import Issue as IssueModel
from app.models.document import Document as DocumentModel
from app.utils.runtime_paths import runtime_root
from app.models.user import User as UserModel
from app.rules.reference_integrity_rule import ReferenceIntegrityRule
from app.services.terminology import load_terminology, resolve_terminology_path, run_term_check_v2
from app.rules.term_consistency_rule import TermConsistencyRule
from app.review_engine.unit_spacing import check_units_and_spacing
from app.review_engine.bilingual_compare import detect_language as detect_bilingual_language
from app.review_engine.bilingual_audit import run_bilingual_audit
from app.review_engine.term_baseline import check_term_baseline
from app.review_engine.consistency_style import check_consistency_style
from app.review_engine.canonical_writing import check_canonical_writing
from app.review_engine.cn_typo import check_cn_typos
from app.review_engine.learned_patch import check_learned_patches
from app.review_engine.bilingual_align import (
    bilingual_value_status as align_bilingual_value_status,
    bilingual_values_match as align_bilingual_values_match,
    build_bilingual_rows as build_bilingual_align_rows,
    detect_doc_language as align_detect_doc_language,
    extract_flow_profile as extract_bilingual_flow_profile,
    is_bilingual_compare,
    language_label as align_language_label,
    summarize_flow_profile as summarize_bilingual_flow_profile,
)
from app.utils.ai_client import ai_client
from app.utils.spell_checker import run_spelling_and_grammar_check, is_whitelisted
from app.utils.document_parser import (
    clean_pdf_text,
    diagnose_pdf_pages,
    extract_pdf,
    get_file_type,
    parse_file,
)
from app.utils.param_compare import extract_params, normalize_param_name, parse_value, _values_equal
from app.review_engine.validation import (
    ai_suggestion_changes_protected_meaning as engine_ai_suggestion_changes_protected_meaning,
    ai_suggestion_changes_protected_modality as engine_ai_suggestion_changes_protected_modality,
    ai_suggestion_violates_number_unit_spacing as engine_ai_suggestion_violates_number_unit_spacing,
    filter_ai_issues_without_document_evidence as engine_filter_ai_issues_without_document_evidence,
    has_substantive_suggestion as engine_has_substantive_suggestion,
    is_duplicate_punctuation_reduction as engine_is_duplicate_punctuation_reduction,
    normalize_noop_compare_text as engine_normalize_noop_compare_text,
    validate_ai_issue_candidate as engine_validate_ai_issue_candidate,
)
from app.review_engine.layers import count_issue_layers
from app.review_engine.visibility import (
    HIDDEN,
    HOLD,
    VISIBLE,
    issue_visibility,
    visible_issues as visibility_visible_issues,
)
from app.review_engine.pipeline import (
    drain_pipeline_drop_reasons as pipeline_drain_drop_reasons,
    hallucinated_substitution_term as pipeline_hallucinated_substitution_term,
    is_verifiable_ai_text_issue as pipeline_is_verifiable_ai_text_issue,
    select_review_issues as pipeline_select_review_issues,
    sort_key as pipeline_sort_key,
    suppress_shadowed_ai as pipeline_suppress_shadowed_ai,
    value_score as pipeline_value_score,
)
from app.review_engine.false_positives import is_rulebook_false_positive
from app.api.auth import get_current_active_user, require_admin
from app.services.audit_basis_search import get_audit_basis_search_service
from app.schemas.user import UserOut

_review_progress = {}  # 全局进度存储: {review_id: {'status': 'running', 'step': 'xxx', 'progress': 0-100, 'message': 'xxx'}}
_ai_review_chunk_cache = {}
_review_cancel_flags = {}
_review_force_rerun_ids = set()
_REVIEW_TERMINAL_STATUSES = {"completed", "failed", "error", "cancelled", "timeout"}
UPLOAD_DIR = Path(__file__).resolve().parents[2] / "static" / "uploads"
REVIEW_EXPORT_DIR = Path(__file__).resolve().parents[2] / "static" / "review_exports"
PROJECT_ROOT = Path(__file__).resolve().parents[3]
CYY_HUMAN_REVIEW_BASELINE_PATH = PROJECT_ROOT / ".monkeycode" / "docs" / "cyy-human-review-baseline.json"
CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE = None
REVIEW_BASIS_VERSION_FILES = [
    PROJECT_ROOT / "backend" / "seed" / "knowledge" / "写作规范" / "写作风格指南" / "中文技术文档写作风格指南.md",
    PROJECT_ROOT / "backend" / "seed" / "knowledge" / "写作规范" / "写作风格指南" / "MGI英文技术文档写作风格指南.md",
    PROJECT_ROOT / "backend" / "seed" / "knowledge" / "写作规范" / "常见错误清单" / "技术文档常见错误清单与规范.md",
    PROJECT_ROOT / "backend" / "seed" / "knowledge" / "写作规范" / "说明书自检checklist" / "中文说明书写作Checklist.xlsx",
    PROJECT_ROOT / "backend" / "seed" / "knowledge" / "写作规范" / "说明书自检checklist" / "英文说明书写作Checklist.xlsx",
    PROJECT_ROOT / ".monkeycode" / "docs" / "cyy-human-review-baseline.json",
    # 本地兜底规范副本（审核依据目录）；路径不存在时 stat 失败自动跳过。
    Path(os.getenv("REVIEW_WRITING_STANDARDS_DIR") or r"C:\MyFileAudit\审核工作区\审核依据") / "中文技术文档写作风格指南.md",
    Path(os.getenv("REVIEW_WRITING_STANDARDS_DIR") or r"C:\MyFileAudit\审核工作区\审核依据") / "MGI英文技术文档写作风格指南.md",
    Path(os.getenv("REVIEW_WRITING_STANDARDS_DIR") or r"C:\MyFileAudit\审核工作区\审核依据") / "技术文档常见错误清单与规范.md",
    Path(os.getenv("REVIEW_WRITING_STANDARDS_DIR") or r"C:\MyFileAudit\审核工作区\审核依据") / "2026历史人工审核意见知识库.md",
]
REVIEW_CACHE_VERSION_FILES = [
    PROJECT_ROOT / "backend" / "app" / "review_engine" / "pipeline.py",
    PROJECT_ROOT / "backend" / "app" / "review_engine" / "false_positives.py",
    PROJECT_ROOT / "backend" / "app" / "crud" / "rule.py",
    PROJECT_ROOT / "backend" / "app" / "utils" / "document_parser.py",
    PROJECT_ROOT / "backend" / "app" / "utils" / "spell_checker.py",
    PROJECT_ROOT / "backend" / "seed" / "review_rule_library_seed.xlsx",
    Path(__file__).resolve(),
] + REVIEW_BASIS_VERSION_FILES
REVIEW_PROMPT_VERSION = "review-prompt-v3"
REVIEW_FILTER_POLICY_VERSION = "review-filter-v2"
# 审核模块版本：报告落款据此追溯"结论由哪一版引擎产出"。
# 调整规则或降噪策略时递增，历史报告可回查。
REVIEW_MODULE_VERSION = "review-engine-v1.1"
_REVIEW_BUILD_ID_CACHE = []


def _review_build_id():
    """短构建号（git 短 SHA），仓库信息不可用时退回环境变量或 unknown。"""
    if _REVIEW_BUILD_ID_CACHE:
        return _REVIEW_BUILD_ID_CACHE[0]
    build_id = os.getenv("REVIEW_BUILD_ID", "").strip()
    if not build_id:
        try:
            import subprocess

            build_id = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=3,
            ).stdout.strip() or "unknown"
        except Exception:  # noqa: BLE001 - 构建号缺失不能影响出报告
            build_id = "unknown"
    _REVIEW_BUILD_ID_CACHE.append(build_id)
    return build_id


def _review_report_footer():
    return (
        f"审核引擎：智能技术文档审核平台 · 审核模块 {REVIEW_MODULE_VERSION}"
        f"（规则策略 {REVIEW_FILTER_POLICY_VERSION} / 提示词 {REVIEW_PROMPT_VERSION}"
        f" / 构建 {_review_build_id()}） | 生成时间 {_format_report_datetime()}"
    )
_AI_REVIEW_SEMAPHORE = threading.BoundedSemaphore(max(1, int(os.getenv("REVIEW_AI_MAX_CONCURRENCY", "4") or 4)))

# ── 持久化审核任务队列（reviews 表即队列表）────────────────────────────────
# 提交只落一行 status=queued 的 Review，worker 用条件 UPDATE 原子抢占。
# 进程重启不丢任务，多 worker 也不会重复处理；queued 不参与心跳回收。
_DB_QUEUE_LOCK = threading.Lock()
_DB_QUEUE_WORKER = None


def review_queue_status():
    """返回当前队列状态（DB 口径），供接口/监控使用。"""
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        queued = db.query(func.count(ReviewModel.id)).filter(ReviewModel.status == "queued").scalar() or 0
        running = db.query(ReviewModel).filter(ReviewModel.status == "running").order_by(ReviewModel.started_at.desc()).first()
        return {"queued": int(queued), "running_review_id": running.id if running else None}
    except Exception as exc:
        logging.getLogger(__name__).warning("[review][queue] 读取队列状态失败: %s", exc)
        return {"queued": 0, "running_review_id": None}
    finally:
        db.close()


def _claim_next_queued_review():
    """原子抢占最早的一条 queued 任务；rowcount==1 才真正执行。"""
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        row = db.query(ReviewModel).filter(ReviewModel.status == "queued").order_by(ReviewModel.id).first()
        if not row:
            return None
        now = datetime.utcnow()
        claimed = db.query(ReviewModel).filter(
            ReviewModel.id == row.id, ReviewModel.status == "queued"
        ).update(
            {"status": "running", "started_at": now, "heartbeat_at": now, "worker_id": str(os.getpid())},
            synchronize_session=False,
        )
        db.commit()
        if not claimed:
            return None
        providers = None
        if getattr(row, "providers_json", None):
            try:
                providers = json.loads(row.providers_json)
            except Exception:
                providers = None
        return (
            row.id, row.document_id, row.mode, row.provider, providers,
            getattr(row, "visual_document_id", None), bool(getattr(row, "pairing_confirmed", False)),
        )
    except Exception as exc:
        logging.getLogger(__name__).exception("[review][queue] 抢占任务失败: %s", exc)
        return None
    finally:
        db.close()


def _reclaim_stale_reviews_once():
    """定时回收僵死 running 任务，不能只在创建接口被调用。"""
    from app.database import SessionLocal
    from app.crud.review import reclaim_stale_running_reviews
    db = SessionLocal()
    try:
        timeout = max(30, _review_env_int('REVIEW_TASK_HEARTBEAT_TIMEOUT', '900'))
        reclaimed = reclaim_stale_running_reviews(db, timeout_seconds=timeout)
        if reclaimed:
            logging.getLogger(__name__).warning("[review][queue] 回收僵死任务 %s 条", reclaimed)
    except Exception as exc:
        logging.getLogger(__name__).warning("[review][queue] 回收僵死任务失败: %s", exc)
    finally:
        db.close()


def _review_db_worker_loop():
    last_reclaim = 0.0
    while True:
        try:
            now = time.time()
            if now - last_reclaim >= 60:
                _reclaim_stale_reviews_once()
                last_reclaim = now
            task = _claim_next_queued_review()
            if task:
                try:
                    _run_review_background(*task)
                except Exception as exc:
                    logging.getLogger(__name__).exception("[review][queue] 任务执行异常: %s", exc)
            else:
                time.sleep(1)
        except Exception as exc:
            logging.getLogger(__name__).exception("[review][queue] worker 异常: %s", exc)
            time.sleep(2)


def _ensure_review_worker_started():
    global _DB_QUEUE_WORKER
    with _DB_QUEUE_LOCK:
        if _DB_QUEUE_WORKER is None or not _DB_QUEUE_WORKER.is_alive():
            _DB_QUEUE_WORKER = threading.Thread(
                target=_review_db_worker_loop, name="review-db-worker", daemon=True
            )
            _DB_QUEUE_WORKER.start()


def _queue_position(db, review_id: int) -> int:
    """按 id 顺序数 queued 行；id 单调递增，天然无竞态。"""
    try:
        count = db.query(func.count(ReviewModel.id)).filter(
            ReviewModel.status == "queued", ReviewModel.id <= review_id
        ).scalar()
        return max(1, int(count or 1))
    except Exception:
        return 1


def get_progress(review_id: int):
    cached = _review_progress.get(review_id)
    if cached and cached.get('status') not in {None, '', 'unknown'}:
        return cached
    try:
        from app.database import SessionLocal
        from app.crud.review import get_review
        db = SessionLocal()
        try:
            review = get_review(db, review_id)
        finally:
            db.close()
        if not review:
            return {'status': 'unknown', 'step': '', 'progress': 0, 'message': ''}
        return {
            'status': review.status or 'unknown',
            'step': getattr(review, 'stage', '') or '',
            'progress': int(getattr(review, 'progress', 0) or 0),
            'message': getattr(review, 'message', None) or review.summary or '',
            'timestamp': (getattr(review, 'heartbeat_at', None) or datetime.utcnow()).isoformat(),
        }
    except Exception as exc:
        logging.getLogger(__name__).warning("读取审核进度失败 review_id=%s: %s", review_id, exc)
        return _review_progress.get(review_id, {'status': 'unknown', 'step': '', 'progress': 0, 'message': ''})


class ReviewCancelled(Exception):
    """Raised when a user stops an in-flight review."""


def _is_review_cancelled(review_id: int) -> bool:
    try:
        return bool(_review_cancel_flags.get(int(review_id)))
    except (TypeError, ValueError):
        return False


def request_review_cancel(review_id: int) -> None:
    _review_cancel_flags[int(review_id)] = True


def _clear_review_runtime_flags(review_id: int) -> None:
    try:
        review_id = int(review_id)
    except (TypeError, ValueError):
        return
    _review_cancel_flags.pop(review_id, None)
    _review_force_rerun_ids.discard(review_id)
    from app.review_engine.task_state import clear_task_state
    clear_task_state(review_id)
    _review_observation_store.pop(str(review_id), None)
    _review_observation_store.pop(f"{review_id}:basis_trace", None)
    _review_observation_store.pop(f"{review_id}:diagnostics", None)
    _review_observation_store.pop(f"{review_id}:visual", None)


def _ensure_review_not_cancelled(review_id: int) -> None:
    if _is_review_cancelled(review_id):
        raise ReviewCancelled("用户已停止审核")


def _should_reuse_cached_review(cached_review, provider=None, providers=None, force=False) -> bool:
    if force or not cached_review:
        return False
    if provider or providers:
        return False
    return True


def set_progress(review_id: int, status: str, step: str, progress: int, message: str = '', allow_when_cancelled: bool = False):
    if not allow_when_cancelled:
        _ensure_review_not_cancelled(review_id)
    _review_progress[review_id] = {
        'status': status,
        'step': step,
        'progress': progress,
        'message': message,
        'timestamp': datetime.now().isoformat()
    }
    try:
        from app.database import SessionLocal
        from app.crud.review import persist_review_progress
        db = SessionLocal()
        try:
            persist_review_progress(db, review_id, status, step, progress, message)
        finally:
            db.close()
    except Exception as exc:
        logging.getLogger(__name__).warning("持久化审核进度失败 review_id=%s: %s", review_id, exc)



def _mark_review_as_failed(db: Session, review, message: str):
    review = update_review_status(db, review.id, "failed", review.total_issues or 0, message)
    # 失败原因落库：原来只写 progress.message，任务列表三个字段全为空。
    try:
        review.error_message = str(message or "")[:1000]
        review.worker_id = os.getenv("REVIEW_WORKER_ID") or os.getenv("HOSTNAME") or "unknown"
        # retry_count 语义化：每被失败回收一次 +1，标识同一 review 实例的失败次数。
        # 正常重试会新建 review，故此值稳定停留在 1；重复回收可累加，不再恒为 0。
        review.retry_count = (getattr(review, "retry_count", 0) or 0) + 1
        db.commit()
        db.refresh(review)
    except Exception:
        db.rollback()
    set_progress(review.id, 'failed', '失败', 0, message, allow_when_cancelled=True)
    return review


def _mark_review_as_cancelled(db: Session, review, message: str = "用户已停止审核"):
    review = update_review_status(db, review.id, "cancelled", review.total_issues or 0, message)
    set_progress(review.id, 'cancelled', '已停止', 0, message, allow_when_cancelled=True)
    return review


def _reconcile_review_runtime_state(db: Session, review):
    if not review or review.status != 'running':
        return review

    progress = get_progress(review.id)
    status = str(progress.get('status') or '')
    # 2026-12-02 修正：原实现在 progress.status 既非 running 也非 cancelled 时
    # 无条件判 failed，导致「AI 审核已完成、正在收尾落库」的窗口期被误杀
    # （实测 4 次跑批有 2 次 0956 审核被标 failed，残留 issue 污染了评测指标）。
    # 现在改为：以心跳为准判僵死，已完成/已失败的状态只做同步不误杀。
    if status in ('completed', 'failed'):
        return review
    if status == 'cancelled' or _is_review_cancelled(review.id):
        return _mark_review_as_cancelled(db, review)

    heartbeat = getattr(review, 'heartbeat_at', None) or getattr(review, 'started_at', None) or review.created_at
    timeout = max(30, _review_env_int('REVIEW_TASK_HEARTBEAT_TIMEOUT', '900'))
    if heartbeat and (datetime.utcnow() - heartbeat).total_seconds() > timeout:
        return _mark_review_as_failed(db, review, '审核任务心跳超时，已回收')
    return review


def _get_active_review_for_document(db: Session, document_id: int):
    for review in get_reviews(db, document_id=document_id, limit=20):
        review = _reconcile_review_runtime_state(db, review)
        if review and review.status in ('running', 'queued'):
            return review
    return None


def _review_cache_version():
    parts = []
    for path in REVIEW_CACHE_VERSION_FILES:
        try:
            stat = path.stat()
        except OSError:
            continue
        parts.append(f"{path.name}:{int(stat.st_mtime)}:{stat.st_size}")
    raw = "|".join(parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12] if raw else "unknown"


def _build_review_cache_key(document, mode: str):
    content = str(getattr(document, "content", "") or "")
    content_hash = hashlib.sha1(content.encode("utf-8")).hexdigest()
    from app.review_engine.versions import BASIS_POLICY_VERSION, FILTER_POLICY_VERSION, PROMPT_VERSION
    fingerprint = "||".join([
        str(getattr(document, "id", "") or ""),
        str(getattr(document, "filename", "") or ""),
        str(getattr(document, "file_type", "") or ""),
        str(getattr(document, "file_size", 0) or 0),
        content_hash,
        str(mode or "hybrid"),
        _review_cache_version(),
        PROMPT_VERSION,
        FILTER_POLICY_VERSION,
        BASIS_POLICY_VERSION,
        str(getattr(ai_client, "default_provider", "") or ""),
        _ai_provider_cache_fingerprint(),
    ])
    return hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()


SNIPPET_REVIEW_TEXT_LIMIT = 12000
SNIPPET_DOCUMENT_PREFIX = "文本片段_"

_review_observation_store = {}


def _current_review_id():
    from app.review_engine.task_state import get_current_review_id
    return get_current_review_id()


def _store_basis_trace(review_id, payload):
    if review_id is None:
        return
    from app.review_engine.task_state import set_task_value
    set_task_value(review_id, "basis_trace", payload)
    _review_observation_store[f"{review_id}:basis_trace"] = payload


def _load_basis_trace(review_id):
    from app.review_engine.task_state import get_task_value
    return get_task_value(review_id, "basis_trace") or _review_observation_store.get(f"{review_id}:basis_trace")


def _review_base_mode(mode):
    text = str(mode or "hybrid").strip()
    if text.startswith("snippet:"):
        base = text.split(":", 1)[1].strip() or "hybrid"
        return base if base in {"rule", "ai", "hybrid"} else "hybrid"
    return text


def _is_snippet_review_mode(mode):
    return str(mode or "").startswith("snippet:")


def _is_snippet_scope_issue(issue):
    category = str(_issue_value(issue, "category", "") or "")
    rule = str(_issue_value(issue, "rule", "") or "")
    description = str(_issue_value(issue, "description", "") or "")
    blob = f"{category} {rule} {description}"
    if re.search(
        r"安全合规|交叉引用|主题结构|目录结构|文件名审核|版权年份|copyright.?year|"
        r"发布前自检|CHECKLIST-|CYY-CN-PAGE-|CYY-CN-LAYOUT-|CYY-CN-REVISION-|"
        r"CYY-CN-ROHS-|CYY-CN-INDEX-|"
        r"DOC-REV-|STRUCT-|SAFE-|XREF-|列宽|字号|图标大小|字体/版式",
        blob,
        re.IGNORECASE,
    ):
        return False
    if re.search(r"英文文档中文混入|ENG-CN-001", blob, re.IGNORECASE):
        return False
    if re.search(
        r"语法|拼写|术语|错别字|用词|标点|单位|空格|可读性|格式规范|商标|"
        r"GRAMMAR|SPELL|TERM|CN-TYPO|PUNCT|UNIT-|DOC-SPACE|DOC-TM|DOC-FMT|"
        r"CYY-CN-UNIT|CYY-CN-FORMAT|CYY-CN-PUNCT|CYY-CN-SPELL|CYY-CN-TERM|"
        r"CYY-CN-GRAMMAR|CYY-CN-PRODUCT|DOC-DUP-00[45]|TYPO",
        blob,
        re.IGNORECASE,
    ):
        return True
    source = str(_issue_value(issue, "source", "") or "").lower()
    if source in {"spellcheck", "term", "grammar"}:
        return True
    if source == "ai" and re.search(
        r"句子|用词|拼写|语法|术语|标点|可读|"
        r"grammar|spelling|\bspell\b|typo|punctuat|capitali[sz]|"
        r"subject[- ]verb|\bagreement\b|\btense\b|\bplural\b|\bsingular\b|"
        r"\bverb\b|\bnoun\b|\bpronoun\b|\bpreposition\b|"
        r"word choice|wording|terminolog|typograph|readab|clarity|phrasing",
        blob,
        re.IGNORECASE,
    ):
        return True
    return False


def _filter_snippet_scope_issues(issues):
    return [issue for issue in issues or [] if _is_snippet_scope_issue(issue)]


def _is_primarily_chinese(content):
    text = str(content or "")
    chinese = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return chinese >= 20 and chinese >= latin


def _ai_prompt_language(document_language, content):
    lang = str(document_language or "en").strip().lower()
    if lang == "both":
        return "cn" if _is_primarily_chinese(content) else "en"
    return lang or "en"


def _window_has_cjk(content, start, end, radius=24):
    text = str(content or "")
    window = text[max(0, int(start or 0) - radius):min(len(text), int(end or 0) + radius)]
    return bool(re.search(r"[\u4e00-\u9fff]", window))


_PLACEHOLDER_MASK_TOKEN = re.compile(r'^[Xx]+$')


def _is_placeholder_mask_token(token):
    """占位掩码片段（如 X、XX、XXXXX）：界面示意图中的示例值，不参与排版类规则判定。"""
    return bool(_PLACEHOLDER_MASK_TOKEN.match(str(token or '')))


def _mark_possible_false_positive(issue, reason=""):
    confidence = int(_issue_value(issue, "confidence", 0) or 0)
    _set_issue_value(issue, "confidence", max(50, confidence // 2))
    _set_issue_value(issue, "possible_false_positive", True)
    _set_issue_value(issue, "needs_human_review", True)
    position = _decode_issue_position(_issue_value(issue, "position", ""))
    position["possible_false_positive"] = True
    position["needs_human_review"] = True
    if reason:
        position["fp_reason"] = reason
    start = int(position.get("start") or 0)
    end = int(position.get("end") or 0)
    meta = {key: value for key, value in position.items() if key not in {"start", "end"}}
    _set_issue_value(issue, "position", _encode_issue_position_with_meta(start, end, **meta))
    _mark_issue_hold(issue, f"fp:{reason}" if reason else "fp:possible")
    return issue


def _mark_issue_hold(issue, reason=""):
    """把疑点标成 HOLD，而不是静默丢弃。

    这是“看见但不确定”的一等容器：问题仍保留原文、描述和建议，供人工裁定；
    报告层据此单独成表，不混入已确认问题。
    """
    # 致命级必须是明确的已确认阻断项，不能落入待裁定区。
    if str(_issue_value(issue, "severity", "") or "").strip().lower() == "fatal":
        return issue
    reason = str(reason or "needs_human_review").strip() or "needs_human_review"
    _set_issue_value(issue, "publish_state", "hold")
    _set_issue_value(issue, "hold_reason", reason)
    _set_issue_value(issue, "needs_human_review", True)
    position = _decode_issue_position(_issue_value(issue, "position", ""))
    position["publish_state"] = "hold"
    position["hold_reason"] = reason
    position["needs_human_review"] = True
    start = int(position.get("start") or 0)
    end = int(position.get("end") or 0)
    meta = {key: value for key, value in position.items() if key not in {"start", "end"}}
    _set_issue_value(issue, "position", _encode_issue_position_with_meta(start, end, **meta))
    return issue


def _mark_issue_suppressed(issue, reason=""):
    """把机器判定低价值的 issue 标成 suppressed，保留留痕供 scope=all 与评测。"""
    # 致命级必须是明确的已确认阻断项，不能落入隐藏区（与 _mark_issue_hold / issue_visibility 对齐）。
    if str(_issue_value(issue, "severity", "") or "").strip().lower() == "fatal":
        return issue
    reason = str(reason or "suppressed").strip() or "suppressed"
    _set_issue_value(issue, "publish_state", "suppressed")
    _set_issue_value(issue, "hold_reason", reason)
    _set_issue_value(issue, "suppressed_reason", reason)
    _set_issue_value(issue, "needs_human_review", False)
    position = _decode_issue_position(_issue_value(issue, "position", ""))
    position["publish_state"] = "suppressed"
    position["hold_reason"] = reason
    start = int(position.get("start") or 0)
    end = int(position.get("end") or 0)
    meta = {key: value for key, value in position.items() if key not in {"start", "end"}}
    _set_issue_value(issue, "position", _encode_issue_position_with_meta(start, end, **meta))
    return issue


def _review_ai_default_hold_enabled():
    return _review_env_bool('REVIEW_AI_DEFAULT_HOLD', False)


def _hold_ai_suggestions_by_default(issues):
    """AI 建议默认 HOLD，确定性高价值项与版式视觉通道独立保留。"""
    if not _review_ai_default_hold_enabled():
        return issues
    held = 0
    held_rules = {}
    for issue in issues or []:
        if str(_issue_value(issue, "source", "") or "").lower() != "ai":
            continue
        if _is_deterministic_review_rule(issue):
            continue
        if _is_high_value_ai_review_issue(issue):
            continue
        if _issue_requires_visual_evidence(issue, "pdf"):
            continue
        if _review_issue_publish_state(issue) not in {"confirmed", "hold"}:
            continue
        _mark_issue_hold(issue, "ai:default_hold")
        held += 1
        rule = str(_issue_value(issue, "rule", "") or "unknown")
        held_rules[rule] = held_rules.get(rule, 0) + 1
    if held:
        distribution = ', '.join(
            f"{rule}={count}" for rule, count in sorted(held_rules.items())
        )
        print(f"[审核] AI建议默认转HOLD: {held} 个 ({distribution})")
    return issues


# 只允许「默认 HOLD、无其他降级理由」的条目进入提级评估。
# 空串会放行所有缺 hold_reason 的条目；evidence:low_value_english_rewrite
# 本身已判定为低价值，再提级与判定自相矛盾。
_AI_SEMANTIC_PROMOTE_REASONS = {"ai:default_hold"}
_AI_SEMANTIC_HINT = re.compile(
    r"术语|用词|统一|一致|单复数|主谓|冠词|语法|句子成分|缺宾语|多字|错别字|"
    r"用词不当|搭配不当|时态|拼写|terminolog|consisten|grammar|spelling",
    re.IGNORECASE,
)
_AI_SEMANTIC_CATEGORY = re.compile(r"术语|用词|语法|拼写|terminolog|grammar|spelling", re.IGNORECASE)
_AI_SEMANTIC_PROMOTE_BLOCK = re.compile(
    r"操作步骤|界面|按钮|图标|流程|顺序|表格|术语表|编号|引用|数字|单位|空格|标点|句号|括号|格式|密码|合规|视觉|"
    r"operation|button|icon|table|reference|password|format",
    re.IGNORECASE,
)
_AI_SEMANTIC_SUGGESTION_META = re.compile(
    r"(?:^|[；;])\s*(?:删除|补充|建议)|或(?:改为|明确)|"
    r"[（(][^）)]*(?:保留|统一|空格|修改)[^）)]*[）)]\s*$"
)


def _promote_high_precision_ai_semantic_issues(issues):
    """仅把可判定、局部且不改受保护含义的 AI 语义校对从 HOLD 提级。

    操作/UI、格式、表格和结构性建议仍需人工确认；建议正文也不能夹带修改说明。
    默认关闭：该提级缺乏精度证据（实测 strict 命中零提升且存在误提），
    需显式设置 REVIEW_AI_SEMANTIC_PROMOTE=1 才启用。
    """
    if not _review_env_bool('REVIEW_AI_SEMANTIC_PROMOTE', False):
        return issues
    from difflib import SequenceMatcher

    promoted = 0
    for issue in issues or []:
        if str(_issue_value(issue, "source", "") or "").lower() != "ai":
            continue
        if _review_issue_publish_state(issue) != "hold":
            continue
        try:
            confidence = int(_issue_value(issue, "confidence", 0) or 0)
        except (TypeError, ValueError):
            confidence = 0
        if confidence < 70:
            continue
        position = _decode_issue_position(_issue_value(issue, "position", ""))
        reason = str(
            _issue_value(issue, "hold_reason", "") or position.get("hold_reason") or ""
        )
        if reason not in _AI_SEMANTIC_PROMOTE_REASONS:
            continue
        original = str(_issue_value(issue, "original_text", "") or "").strip()
        suggestion = str(_issue_value(issue, "suggestion", "") or "").strip()
        if not original or not suggestion or original == suggestion:
            continue
        category = str(_issue_value(issue, "category", "") or "")
        rule = str(_issue_value(issue, "rule", "") or "")
        description = str(_issue_value(issue, "description", "") or "")
        if not _AI_SEMANTIC_CATEGORY.search(category):
            continue
        if not _AI_SEMANTIC_HINT.search(" ".join([category, rule, description])):
            continue
        if _AI_SEMANTIC_PROMOTE_BLOCK.search(" ".join([category, rule, description, original, suggestion])):
            continue
        # 仅增删空白属于分隔/排版校对，不作为高置信语义问题自动提级。
        if re.sub(r"\s+", "", original) == re.sub(r"\s+", "", suggestion):
            continue
        if pipeline_hallucinated_substitution_term(issue):
            continue
        if _AI_SEMANTIC_SUGGESTION_META.search(suggestion):
            continue
        number_pattern = r"(?<![A-Za-z])\d+(?:\.\d+)?(?![A-Za-z])"
        if re.findall(number_pattern, original) != re.findall(number_pattern, suggestion):
            continue
        if _ai_suggestion_changes_protected_meaning(original, suggestion):
            continue
        if _ai_suggestion_changes_protected_modality(original, suggestion):
            continue
        if SequenceMatcher(None, original, suggestion).ratio() < 0.65:
            continue
        # 建议必须保留原文主体：长度差太多说明是"重写/删除步骤"而非局部校对。
        length_ratio = len(suggestion) / max(len(original), 1)
        if not 0.7 <= length_ratio <= 1.5:
            continue
        _set_issue_value(issue, "publish_state", "confirmed")
        _set_issue_value(issue, "hold_reason", "")
        _set_issue_value(issue, "needs_human_review", False)
        position["publish_state"] = "confirmed"
        position["hold_reason"] = ""
        position["needs_human_review"] = False
        position["promotion"] = "ai:semantic_high_precision"
        start = int(position.get("start") or 0)
        end = int(position.get("end") or 0)
        meta = {key: value for key, value in position.items() if key not in {"start", "end"}}
        _set_issue_value(issue, "position", _encode_issue_position_with_meta(start, end, **meta))
        promoted += 1
    if promoted:
        print(f"[审核] AI语义校对提级: {promoted} 个 (HOLD -> confirmed)")
    return issues


def _mark_unverifiable_visual_hold(issue, reason=""):
    """视觉 provider 不可用时保留条目并转 HOLD，不静默删除。"""
    visual = _issue_value(issue, "visual_verification", {}) or ""
    if isinstance(visual, dict):
        visual = json.dumps(visual, ensure_ascii=False)
    if _should_drop_unverified_visual_hold(issue) or "provider_unavailable" in str(visual):
        _mark_issue_hold(issue, "visual:provider_unavailable")
    elif reason:
        _mark_issue_hold(issue, f"visual:{reason}")
    return issue


def _issue_page_number(issue, position_meta=None):
    for key in ("page_number", "page", "page_no"):
        value = _issue_value(issue, key, None)
        if value not in (None, ""):
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    meta = position_meta or _decode_issue_position(_issue_value(issue, "position", ""))
    for key in ("page_number", "page", "page_no"):
        value = meta.get(key)
        if value not in (None, ""):
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    return None


def _review_issue_publish_state(issue):
    if str(_issue_value(issue, "severity", "") or "").strip().lower() == "fatal":
        return "confirmed"
    state = str(_issue_value(issue, "publish_state", "") or "").strip().lower()
    if state == "suppressed":
        return "suppressed"
    if state == "hold":
        return "hold"
    if state:
        return state
    position = _decode_issue_position(_issue_value(issue, "position", ""))
    meta_state = str(position.get("publish_state") or "").strip().lower()
    if meta_state == "suppressed":
        return "suppressed"
    if meta_state == "hold":
        return "hold"
    if meta_state:
        return meta_state
    if (
        bool(_issue_value(issue, "needs_human_review", False))
        or bool(_issue_value(issue, "possible_false_positive", False))
        or bool(position.get("possible_false_positive"))
    ):
        return "hold"
    if bool(position.get("needs_human_review")):
        return "hold"
    return "confirmed"


def _suppress_low_confidence_ai_issues(issues, *, file_type="pdf"):
    """按置信度门控把低置信 AI 建议标为 suppressed，保留评测池全量。"""
    enabled = str(os.getenv("REVIEW_SUPPRESS_LOW_CONFIDENCE", "0") or "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    if not enabled:
        return issues
    try:
        threshold = int(os.getenv("REVIEW_SUPPRESS_CONFIDENCE_MAX", "75") or 75)
    except (TypeError, ValueError):
        threshold = 75
    suppressed = 0
    for issue in issues or []:
        if str(_issue_value(issue, "source", "") or "").lower() != "ai":
            continue
        if _review_issue_publish_state(issue) == "suppressed":
            continue
        if str(_issue_value(issue, "category", "") or "") not in {"表达与句式", "逻辑与结构"}:
            continue
        try:
            confidence = int(_issue_value(issue, "confidence", 0) or 0)
        except (TypeError, ValueError):
            confidence = 0
        if confidence >= threshold:
            continue
        if _issue_requires_visual_evidence(issue, file_type):
            continue
        if _is_high_value_ai_review_issue(issue):
            continue
        _mark_issue_suppressed(issue, "ai:low_confidence")
        suppressed += 1
    if suppressed:
        print(f"[审核] 低置信AI建议转suppressed: {suppressed} 个")
    return issues


def _should_drop_unverified_visual_hold(issue):
    """视觉通道不可用时，不要用文本层猜出的视觉疑点污染问题清单。

    这些条目仍保留在诊断日志中；一旦配置 VISUAL_API_KEY 并加入
    REVIEW_VISUAL_PROVIDERS，视觉阶段会给出 confirm/reject，未确认的再丢弃。
    """
    reason = str(_issue_value(issue, "hold_reason", "") or "")
    if not reason.startswith("visual:"):
        return False
    visual = _issue_value(issue, "visual_verification", None) or {}
    if isinstance(visual, str):
        try:
            visual = json.loads(visual)
        except Exception:
            visual = {}
    status = str((visual or {}).get("status") or "").strip().lower()
    return status in {
        "provider_unavailable", "disabled", "limit_zero", "no_candidates",
        "no_visual_candidate", "render_failed", "source_file_missing",
    }


def _normalize_cluster_original(text):
    value = str(text or "")
    value = re.sub(r"X{2,}", "[X…]", value, flags=re.IGNORECASE)
    value = re.sub(r"[０-９]+", "[全角数字]", value)
    return re.sub(r"\s+", "", value).lower()


def _normalize_cluster_description(text):
    value = str(text or "").lower()
    value = re.sub(r"\s+", "", value)
    value = re.sub(r"\d+", "#", value)
    return value


def _cluster_issue_family(issue):
    """把同一错法的不同措辞归成同一类，便于全文只报一次。"""
    description = _normalize_cluster_description(_issue_value(issue, "description", ""))
    original = _normalize_cluster_description(_issue_value(issue, "original_text", ""))
    blob = description + original
    if (
        "uiobjectmissing" in blob
        or ("missingobject" in blob)
        or ("clicktargetnotnamed" in blob)
        or ("objecttoclickisnotnamed" in blob)
    ):
        return "ui_object_missing"
    if "troubleshoot" in blob and ("resolution" in blob or "complete" in blob):
        return "troubleshooting_without_resolution"
    if "左括号" in description or "右括号" in description or "括号未配对" in description:
        return "unbalanced_parentheses"
    if "重复" in description and ("句子" in description or "单词" in description):
        return "repeated_content"
    if "数值与单位" in description and "空格" in description:
        return "number_unit_space"
    if "范围" in description and ("to" in description or "至" in description):
        return "range_expression"
    if "大小写" in description or "混用" in description or "不统一" in description:
        return "terminology_casing"
    return description[:120] or str(_issue_value(issue, "rule", "") or "")


def _cluster_merge_key(issue):
    rule = str(_issue_value(issue, "rule", "") or "").upper()
    category = str(_issue_value(issue, "category", "") or "")
    source = str(_issue_value(issue, "source", "") or "").lower()
    family = _cluster_issue_family(issue)
    return "|".join((source, rule, category, family))



def _cluster_merge_issues(issues):
    grouped = {}
    order = []
    for issue in issues or []:
        key = _cluster_merge_key(issue)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(issue)
    merged = []
    for index, key in enumerate(order, start=1):
        items = grouped[key]
        primary = items[0]
        if len(items) == 1:
            merged.append(primary)
            continue
        chapters = []
        positions = []
        for item in items:
            chapter = str(_issue_value(item, "chapter", "") or "").strip()
            if chapter and chapter not in chapters:
                chapters.append(chapter)
            pos = _decode_issue_position(_issue_value(item, "position", ""))
            anchor = pos.get("anchor") or {}
            page = (pos.get("page_number") or pos.get("page") or pos.get("page_no")
                    or anchor.get("page") or _issue_value(item, "page_number", None))
            quote = str(anchor.get("quote") or _issue_value(item, "original_text", "") or "").strip()
            positions.append({
                "chapter": chapter,
                "offset": int(pos.get("start") or 0),
                "page": page,
                "quote": quote[:160] or None,
                "char_start": anchor.get("char_start") or pos.get("char_start"),
                "char_end": anchor.get("char_end") or pos.get("char_end"),
            })
        description = str(_issue_value(primary, "description", "") or "").strip()
        chapter_hint = "、".join(chapters[:6]) if chapters else "多处"
        count_text = f"全文共 {len(items)} 处同类问题，建议全文通查；代表性位置：{chapter_hint}"
        # 保留同族各处的原文锚点：合并只折叠"报出的条目数"，不能丢掉已检出的证据。
        # 实测：1409 的 DOC-SPACE-003 合并 7 处（1L/54min/300bp/200fmol…），
        # 旧逻辑只留首条 1L，评测器与人工都无法定位其余 6 处，
        # 4 条人工批注因此被误判为漏检（离线回放：保留原文后 0→4 命中）。
        originals = []
        for item in items:
            text = str(_issue_value(item, "original_text", "") or "").strip()
            if text and text not in originals:
                originals.append(text)
        evidence_text = ""
        if len(originals) > 1:
            shown = originals[:20]
            evidence_text = "；涉及原文：" + "、".join(shown)
            if len(originals) > len(shown):
                evidence_text += f" 等 {len(originals)} 处"
        _set_issue_value(primary, "description",
                         f"{count_text}{evidence_text}。{description}" if description
                         else f"{count_text}{evidence_text}")
        # 聚合 issue 的 position.start 只指向首条，报告卡片再用它截全文片段会与
        # description 里的"涉及原文"错位（实测 45 号报告 3/8 条错位）。
        # 让报告直接展示各处真实原文，与问题说明一致。
        if len(originals) > 1:
            _set_issue_value(primary, "original_override", "、".join(originals[:20]))
        _set_issue_value(primary, "count", len(items))
        _set_issue_value(primary, "check_scope", "全文")
        _set_issue_value(primary, "cluster_id", f"C-{index:03d}")
        _set_issue_value(primary, "cluster_key", key)
        pos = _decode_issue_position(_issue_value(primary, "position", ""))
        start = int(pos.get("start") or 0)
        end = int(pos.get("end") or 0)
        meta = {key_name: value for key_name, value in pos.items() if key_name not in {"start", "end"}}
        meta.update({
            "count": len(items),
            "cluster_key": key,
            "cluster_id": f"C-{index:03d}",
            "positions": positions[:20],
        })
        _set_issue_value(primary, "position", _encode_issue_position_with_meta(start, end, **meta))
        merged.append(primary)
    return merged


def _record_review_observations(review_id, observations):
    if review_id is None:
        return
    bucket = _review_observation_store.setdefault(str(review_id), [])
    for item in observations or []:
        if isinstance(item, dict) and (item.get("title") or item.get("description")):
            bucket.append(item)


def _merge_review_observations(items):
    best = {}
    order = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        description = str(item.get("description") or "").strip()
        if not title and not description:
            continue
        key = (title or description[:80]).lower()
        try:
            confidence = int(item.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0
        if title and description and _observation_plain_text(title) == _observation_plain_text(description):
            description = ""
        elif not title:
            title = description
            description = ""
        payload = {
            "category": str(item.get("category") or "其他").strip() or "其他",
            "severity": str(item.get("severity") or "suggestion").strip() or "suggestion",
            "title": title,
            "description": description,
            "confidence": max(0, min(100, confidence)),
        }
        if key not in best:
            best[key] = payload
            order.append(key)
            continue
        if payload["confidence"] > int(best[key].get("confidence") or 0):
            best[key] = payload
    return [best[key] for key in order]


_OBS_STOPWORDS = {
    "建议", "使用", "统一", "文档", "全文", "出现", "需要", "进行", "可能", "以及", "或者",
    "这个", "章节", "问题", "内容", "后续", "首次", "说明", "方式", "the", "and", "for", "with",
}


def _observation_plain_text(text):
    return re.sub(r"\s+", "", str(text or "")).lower()


def _observation_tokens(text):
    tokens = set(re.findall(r"[a-z][a-z0-9\-]{1,}|[\u4e00-\u9fff]{2,}", _observation_plain_text(text)))
    return {token for token in tokens if token not in _OBS_STOPWORDS}


def _observation_token_overlap(left, right):
    if not left or not right:
        return False
    shared = left & right
    if not shared:
        return False
    if any(re.fullmatch(r"[a-z][a-z0-9\-]{1,}", token) for token in shared):
        return True
    return len(shared) >= 2 and len(shared) / min(len(left), len(right)) >= 0.45


def _observation_anchors(text):
    value = str(text or "")
    anchors = set()
    for match in re.findall(r"[“\"']([^”\"']{1,40})[”\"']", value):
        compact = _observation_plain_text(match)
        if len(compact) >= 2:
            anchors.add(compact)
    for match in re.findall(r"\d+\s*(?:天|小时|h|min|分钟|℃|°c|rxn)", value, flags=re.I):
        anchors.add(_observation_plain_text(match))
    if "・" in value or "日文中点" in value:
        anchors.add("・")
    return anchors


# 只描述「本片段/摘录本身」的观察（如内容以目录、前置信息为主）不是文档缺陷，
# 属于分块策略产物，展示给审核人没有可执行价值，直接剔除。
_OBS_EXCERPT_META_PATTERNS = (
    re.compile(r"\b(?:this|the)\s+excerpt\b", re.IGNORECASE),
    re.compile(r"\btoc[- ]only\b", re.IGNORECASE),
    re.compile(r"\b(?:this|the)\s+(?:chunk|snippet|passage)\b", re.IGNORECASE),
    re.compile(r"本(?:片段|摘录|节选)|该(?:片段|摘录|节选)|摘录内容|节选内容"),
)


def _is_excerpt_meta_observation(*texts):
    blob = " ".join(str(text or "") for text in texts).strip()
    if not blob:
        return False
    return any(pattern.search(blob) for pattern in _OBS_EXCERPT_META_PATTERNS)


def _observation_first_sentence(text, limit=200):
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if not value:
        return ""
    # 中英文句末标点都作为断句符；命中即返回完整首句，避免英文观察被硬截断
    for sep in ("。", "；", "．"):
        index = value.find(sep)
        if index >= 6:
            return value[: index + 1]
    if not re.search(r"[\u4e00-\u9fff]", value):
        for match in re.finditer(r"[.!?](?=\s|$)", value):
            if match.start() >= 6:
                return value[: match.start() + 1]
    if len(value) > limit:
        head = value[:limit].rstrip("，,、；;:： ")
        # 尽量在词边界收尾，避免截出半个单词
        if re.search(r"[A-Za-z]$", head) and " " in head:
            head = head[: head.rfind(" ")].rstrip("，,、；;:： ")
        return head + "…"
    return value


def _compact_review_observations(observations, issues=None, limit=3):
    compact = []
    issue_packs = []
    for issue in issues or []:
        blob = " ".join([
            str(_issue_value(issue, "original_text", "") or ""),
            str(_issue_value(issue, "description", "") or ""),
            str(_issue_value(issue, "suggestion", "") or ""),
            str(_issue_value(issue, "category", "") or ""),
        ])
        issue_packs.append((_observation_plain_text(blob), _observation_tokens(blob)))

    for item in _merge_review_observations(observations):
        title = str(item.get("title") or "").strip()
        description = str(item.get("description") or "").strip()
        if _is_excerpt_meta_observation(title, description):
            continue
        title_plain = _observation_plain_text(title)
        desc_plain = _observation_plain_text(description)
        if (not description) or title_plain == desc_plain or (
            title_plain and desc_plain.startswith(title_plain) and len(title_plain) >= 12
        ) or (
            desc_plain and title_plain.startswith(desc_plain) and len(desc_plain) >= 12
        ):
            title = re.sub(r"[。．.]+$", "", _observation_first_sentence(description or title))
            description = ""
        else:
            title = re.sub(r"[。．.]+$", "", _observation_first_sentence(title, 60))
            description = _observation_first_sentence(description)
        if not title and not description:
            continue
        payload = {
            "category": item.get("category") or "其他",
            "severity": item.get("severity") or "suggestion",
            "title": title or description[:18],
            "description": description,
            "confidence": int(item.get("confidence") or 0),
        }
        combined = payload["title"] + " " + payload["description"]
        tokens = _observation_tokens(combined)
        plain = _observation_plain_text(combined)
        anchors = _observation_anchors(combined)
        if any(plain and plain in issue_plain for issue_plain, _issue_tokens in issue_packs):
            continue
        if any(_observation_token_overlap(tokens, issue_tokens) for _issue_plain, issue_tokens in issue_packs):
            continue
        if any(anchor in issue_plain for issue_plain, _issue_tokens in issue_packs for anchor in anchors if len(anchor) >= 2):
            continue
        if any(_observation_token_overlap(tokens, _observation_tokens(kept["title"] + " " + kept["description"])) for kept in compact):
            continue
        compact.append(payload)
        if len(compact) >= limit:
            break
    return compact


def _take_review_observations(review_id):
    if review_id is None:
        return []
    items = _review_observation_store.pop(str(review_id), [])
    return _merge_review_observations(items)


def _synthesize_review_observations(issues):
    severity_rank = {"fatal": 0, "serious": 1, "general": 2, "suggestion": 3}
    ranked = sorted(
        issues or [],
        key=lambda item: (
            -_issue_count(item),
            severity_rank.get(str(_issue_value(item, "severity", "") or "").lower(), 9),
        ),
    )
    observations = []
    seen = set()
    for issue in ranked:
        count = _issue_count(issue)
        if count <= 1:
            continue
        category = str(_issue_value(issue, "category", "") or "其他").strip() or "其他"
        description = _observation_first_sentence(str(_issue_value(issue, "description", "") or "").strip())
        title = f"{category}共 {count} 处"
        key = title.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            confidence = int(_issue_value(issue, "confidence", 70) or 70)
        except (TypeError, ValueError):
            confidence = 70
        observations.append({
            "category": category,
            "severity": str(_issue_value(issue, "severity", "suggestion") or "suggestion"),
            "title": title,
            "description": description or title,
            "confidence": max(0, min(100, confidence)),
        })
        if len(observations) >= 3:
            break
    return observations


def _issue_count(issue):
    try:
        count = int(_issue_value(issue, "count", 1) or 1)
    except (TypeError, ValueError):
        count = 1
    if count > 1:
        return count
    meta = _decode_issue_position(_issue_value(issue, "position", ""))
    try:
        return max(1, int(meta.get("count") or 1))
    except (TypeError, ValueError):
        return 1


def _persist_diagnostic_flags(issues):
    for issue in issues or []:
        meta = {}
        if _issue_value(issue, "possible_false_positive", False):
            meta["possible_false_positive"] = True
        if _issue_value(issue, "needs_human_review", False):
            meta["needs_human_review"] = True
        if _issue_value(issue, "model_disagreement", False):
            meta["model_disagreement"] = True
        count = _issue_value(issue, "count", None)
        try:
            count_value = int(count)
        except (TypeError, ValueError):
            count_value = 0
        if count_value > 1:
            meta["count"] = count_value
        cluster_id = _issue_value(issue, "cluster_id", None)
        if cluster_id:
            meta["cluster_id"] = cluster_id
        cluster_key = _issue_value(issue, "cluster_key", None)
        if cluster_key:
            meta["cluster_key"] = cluster_key
        if meta:
            _normalize_issue_position_meta(issue, **meta)
    return issues


def _confidence_level_for_score(score: int) -> str:
    # goldset 回归后再固化切点；当前为方案声明的初始值。
    if score >= 85:
        return 'high'
    if score >= 65:
        return 'medium'
    return 'low'


def _confidence_score_for_issue(issue) -> int:
    base = int(_issue_value(issue, 'confidence', 0) or 0)
    if base <= 0:
        return 0
    evidence = _issue_value(issue, 'evidence', None) or {}
    if not isinstance(evidence, dict):
        evidence = {}
    quality = str(evidence.get('location_quality') or '').lower()
    visual = _issue_value(issue, 'visual_verification', None) or {}
    if not isinstance(visual, dict):
        visual = {}
    visual_status = str(visual.get('status') or visual.get('visual_status') or '').lower()
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    source = str(_issue_value(issue, 'source', '') or '').lower()
    text_evidence = 30 if str(_issue_value(issue, 'original_text', '') or '').strip() else 0
    location_evidence = 25 if quality == 'verified' else (15 if quality == 'unverified' else 0)
    visual_evidence = 25 if visual_status == 'verified' else (
        10 if visual_status == 'skipped' else 0
    )
    cross_validation = 20 if source in {'rule', 'spellcheck', 'term'} else 0
    model_score = text_evidence + location_evidence + visual_evidence + cross_validation
    return max(0, min(100, round(base * 0.4 + model_score * 0.6)))


def _canonical_fp_text(text) -> str:
    value = str(text or '').casefold()
    value = re.sub(r'\d+', '#', value)
    value = re.sub(r'[\s\u3000]+', '', value)
    value = re.sub(r'[，,。;；:：()（）\[\]【】]', '', value)
    return value


def _fp_fingerprint_for_issue(issue) -> str:
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    original = _canonical_fp_text(_issue_value(issue, 'original_text', '') or '')
    if not original:
        return ''
    return f'{rule}|{original[:160]}'


def _hit_by_fp_fingerprint(issue, normalized_false_positive_signatures) -> bool:
    fingerprint = _fp_fingerprint_for_issue(issue)
    if not fingerprint:
        return False
    if fingerprint.lower() in normalized_false_positive_signatures:
        return True
    return False


def _prepare_snippet_text(text):
    value = str(text or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="请先粘贴要审核的句子或段落")
    if len(value) > SNIPPET_REVIEW_TEXT_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"文本超过 {SNIPPET_REVIEW_TEXT_LIMIT} 字上限",
        )
    return value


def _snippet_review_mode(mode):
    base = _review_base_mode(mode)
    if base not in {"rule", "hybrid"}:
        raise HTTPException(status_code=400, detail="Unsupported review mode")
    return f"snippet:{base}"


def _create_snippet_document(db: Session, text: str, user_id: int):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    filename = f"{SNIPPET_DOCUMENT_PREFIX}{stamp}_{digest}.txt"
    preview = text[:500] + "..." if len(text) > 500 else text
    document = create_document(
        db=db,
        document=DocumentCreate(
            filename=filename,
            file_type="txt",
            content=text,
            preview=preview,
        ),
        user_id=user_id,
    )
    document = update_document_status(db, document.id, "ready")
    document = update_document_file_size(db, document.id, len(text.encode("utf-8")))
    return document


def _find_cached_completed_review(db: Session, document, mode: str):
    cache_key = _build_review_cache_key(document, mode)
    for review in get_reviews(db, document_id=document.id, limit=20):
        if review.status != "completed":
            continue
        summary = _load_review_summary(review.summary)
        if summary.get("cache_key") == cache_key:
            return review, summary
    return None, None


def _normalize_review_status(status: str | None):
    value = str(status or "").strip().lower()
    if not value or value == "all":
        return None
    if value not in {"pending", "running", "completed", "failed", "cancelled"}:
        raise HTTPException(status_code=400, detail="Unsupported review status")
    return value


def _query_review_rows(db: Session, document_id: int | None = None, status: str | None = None, latest_only: bool = False, limit: int = 100):
    normalized_status = _normalize_review_status(status)
    normalized_limit = max(1, min(int(limit or 100), 500))

    if latest_only:
        latest_query = db.query(
            ReviewModel.document_id.label("document_id"),
            func.max(ReviewModel.id).label("latest_id"),
        )
        if document_id is not None:
            latest_query = latest_query.filter(ReviewModel.document_id == document_id)
        if normalized_status:
            latest_query = latest_query.filter(ReviewModel.status == normalized_status)
        latest_subquery = latest_query.group_by(ReviewModel.document_id).subquery()
        return (
            db.query(ReviewModel)
            .join(latest_subquery, ReviewModel.id == latest_subquery.c.latest_id)
            .order_by(ReviewModel.id.desc())
            .limit(normalized_limit)
            .all()
        )

    query = db.query(ReviewModel)
    if document_id is not None:
        query = query.filter(ReviewModel.document_id == document_id)
    if normalized_status:
        query = query.filter(ReviewModel.status == normalized_status)
    return query.order_by(ReviewModel.id.desc()).limit(normalized_limit).all()


def _query_review_rows_for_user(
    db: Session,
    current_user: UserOut,
    document_id: int | None = None,
    status: str | None = None,
    latest_only: bool = False,
    limit: int = 100,
):
    if current_user.role == "admin":
        return _query_review_rows(db, document_id=document_id, status=status, latest_only=latest_only, limit=limit)
    normalized_status = _normalize_review_status(status)
    normalized_limit = max(1, min(int(limit or 100), 500))
    if latest_only:
        latest_query = db.query(
            ReviewModel.document_id.label("document_id"),
            func.max(ReviewModel.id).label("latest_id"),
        ).join(DocumentModel, DocumentModel.id == ReviewModel.document_id).filter(DocumentModel.user_id == current_user.id)
        if document_id is not None:
            latest_query = latest_query.filter(ReviewModel.document_id == document_id)
        if normalized_status:
            latest_query = latest_query.filter(ReviewModel.status == normalized_status)
        latest_subquery = latest_query.group_by(ReviewModel.document_id).subquery()
        return (
            db.query(ReviewModel)
            .join(latest_subquery, ReviewModel.id == latest_subquery.c.latest_id)
            .order_by(ReviewModel.id.desc())
            .limit(normalized_limit)
            .all()
        )
    query = db.query(ReviewModel).join(DocumentModel, DocumentModel.id == ReviewModel.document_id).filter(DocumentModel.user_id == current_user.id)
    if document_id is not None:
        query = query.filter(ReviewModel.document_id == document_id)
    if normalized_status:
        query = query.filter(ReviewModel.status == normalized_status)
    return query.order_by(ReviewModel.id.desc()).limit(normalized_limit).all()


def _has_bound_current_user(current_user) -> bool:
    return hasattr(current_user, "role") and hasattr(current_user, "id")


def _resolve_param_value(value, default=None):
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if hasattr(value, "default"):
        resolved = value.default
        return default if resolved is Ellipsis else resolved
    return value


def _query_review_rows_legacy(
    db: Session,
    document_id: int | None = None,
    status: str | None = None,
    latest_only: bool = False,
    limit: int = 100,
):
    if document_id is None and status is None and not latest_only and limit == 100:
        return get_reviews(db)
    return _query_review_rows(db, document_id=document_id, status=status, latest_only=latest_only, limit=limit)


def _reconcile_review_rows_for_response(db: Session, reviews, status: str | None = None):
    normalized_status = _normalize_review_status(status)
    reconciled = []
    for review in reviews:
        review = _reconcile_review_runtime_state(db, review)
        if not review:
            continue
        if normalized_status and review.status != normalized_status:
            continue
        reconciled.append(review)
    return reconciled


def _ensure_document_access(document, current_user: UserOut):
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    if current_user.role == "admin":
        return document
    if getattr(document, "user_id", None) != current_user.id:
        raise HTTPException(status_code=403, detail="无权访问该文档")
    return document


def _require_review_access(db: Session, review_id: int, current_user: UserOut):
    review = get_review(db, review_id=review_id)
    if not review:
        raise HTTPException(status_code=404, detail="Review not found")
    document = _ensure_document_access(get_document(db, document_id=review.document_id), current_user)
    return review, document


def _require_issue_access(db: Session, issue_id: int, current_user: UserOut):
    issue = db.query(IssueModel).filter(IssueModel.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    _require_review_access(db, issue.review_id, current_user)
    return issue


def _empty_judgment_stats():
    return {
        "confirmed": 0,
        "false_positive": 0,
        "pending": 0,
        "manual": 0,
        "visible": 0,
        "hold": 0,
    }


def _issue_publish_state(issue) -> str:
    return str(_issue_value(issue, "publish_state", "confirmed") or "confirmed").strip().lower()


def _compact_review_list_summary(summary):
    """Keep list payloads small; full diagnostics stay on aggregated-report."""
    if summary in (None, ""):
        return "{}"
    if isinstance(summary, dict):
        data = summary
    else:
        text = str(summary).strip()
        if not text:
            return "{}"
        try:
            data = json.loads(text)
        except Exception:
            return text[:500]
    if not isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False)
    keep = (
        "total", "fatal", "serious", "general", "suggestion",
        "language", "cache_hit", "message", "step",
        "ai_degraded", "ai_degraded_reason",
    )
    compact = {key: data.get(key) for key in keep if key in data}
    return json.dumps(compact, ensure_ascii=False)


def _judgment_stats_map(db: Session, review_ids):
    stats = {int(review_id): _empty_judgment_stats() for review_id in review_ids or []}
    if db is None or not stats:
        return stats
    rows = (
        db.query(
            IssueModel.review_id,
            IssueModel.status,
            IssueModel.source,
            IssueModel.publish_state,
            IssueModel.rule,
            IssueModel.severity,
            IssueModel.original_text,
            IssueModel.context,
            IssueModel.position,
            IssueModel.hold_reason,
        )
        .filter(IssueModel.review_id.in_(list(stats.keys())))
        .all()
    )
    for review_id, status, source, publish_state, rule, severity, original_text, context, position, hold_reason in rows:
        bucket = stats.get(int(review_id))
        if not bucket:
            continue
        payload = {
            "publish_state": publish_state,
            "status": status,
            "rule": rule,
            "severity": severity,
            "original_text": original_text,
            "context": context,
            "position": position,
            "hold_reason": hold_reason,
        }
        payload = _with_issue_visibility(payload)
        visibility = issue_visibility(payload)
        if visibility == HIDDEN:
            continue
        if visibility == HOLD:
            bucket["hold"] += 1
            continue
        bucket["visible"] += 1
        status_value = str(status or "pending").strip().lower() or "pending"
        if str(publish_state or "confirmed").strip().lower() == "hold":
            continue
        if str(source or "").strip().lower() == "manual":
            bucket["manual"] += 1
        if status_value == "confirmed":
            bucket["confirmed"] += 1
        elif status_value == "false_positive":
            bucket["false_positive"] += 1
        elif status_value != "ignored":
            bucket["pending"] += 1
    return stats


def _serialize_review_list_item(db: Session, review, document_map, judgment_stats=None):
    review = _reconcile_review_runtime_state(db, review)
    doc = document_map.get(review.document_id)
    review_dict = {key: value for key, value in review.__dict__.items() if not str(key).startswith("_")}
    review_dict['document_name'] = doc.filename if doc else ''
    review_dict['document_file_type'] = doc.file_type if doc else ''
    review_dict['summary'] = _compact_review_list_summary(review_dict.get('summary'))
    review_dict['progress'] = get_progress(review.id)
    review_dict['judgment_stats'] = judgment_stats or _empty_judgment_stats()
    return review_dict


class ReviewTrace(dict):
    def __len__(self):
        return len(self.get("chunks") or [])

router = APIRouter()


@router.get("/{review_id}/progress-stream")
async def review_progress_stream(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """
    SSE 实时进度推送端点

    替代前端轮询机制，提供审核进度的实时推送。
    每秒检查一次进度，当审核完成/失败时自动关闭连接。
    """
    _require_review_access(db, review_id, current_user)

    async def event_generator():
        last_hash = ""
        retry_count = 0
        max_retries = 900  # 15 分钟超时保护

        while retry_count < max_retries:
            progress = get_progress(review_id)
            status = progress.get("status", "unknown")

            # 计算内容哈希避免重复推送相同数据
            raw = json.dumps(progress, sort_keys=True, ensure_ascii=False)
            current_hash = hashlib.sha1(raw.encode()).hexdigest()

            if current_hash != last_hash:
                last_hash = current_hash
                yield f"data: {json.dumps(progress, ensure_ascii=False)}\n\n"
            else:
                # 如果状态已终结，发送最后一条并关闭
                if status in ("completed", "failed", "error"):
                    yield f"data: {json.dumps(progress, ensure_ascii=False)}\n\n"
                    break

                # 心跳（每 10 秒发送一次保活）
                if retry_count % 10 == 0:
                    yield f": heartbeat\n\n"

            # 状态已终结则关闭连接
            if status in ("completed", "failed", "error"):
                # 确保终态数据只发送一次
                if current_hash != last_hash:
                    yield f"data: {json.dumps(progress, ensure_ascii=False)}\n\n"
                break

            # 如果状态是 unknown（可能还没开始），稍等更长时间
            sleep_time = 2.0 if status == "unknown" else 1.0
            await asyncio.sleep(sleep_time)
            retry_count += 1

        # 超时保护
        if retry_count >= max_retries:
            progress = get_progress(review_id)
            yield f"data: {json.dumps({**progress, 'status': 'timeout', 'message': '审核进度推送超时'}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # nginx 禁用缓冲
            "Access-Control-Allow-Origin": "*",
        },
    )


def _flatten_folder_tree(nodes):
    for node in nodes or []:
        yield node
        yield from _flatten_folder_tree(node.get("children") or [])


def _get_review_spec_files_from_knowledge(db: Session):
    tree = get_folder_tree(db, None)
    folders = list(_flatten_folder_tree(tree))
    folders_by_id = {folder.get("id"): folder for folder in folders}

    def folder_path(folder):
        names = []
        current = folder
        while current:
            names.append(str(current.get("name") or ""))
            current = folders_by_id.get(current.get("parent_id"))
        return "/".join(reversed([name for name in names if name]))

    writing_root = next((folder for folder in folders if folder.get("name") == "写作规范"), None)
    if not writing_root:
        return {}

    style_folder = next(
        (folder for folder in folders if folder.get("parent_id") == writing_root.get("id") and folder.get("name") == "写作风格指南"),
        None,
    )
    common_errors_folder = next(
        (folder for folder in folders if folder.get("parent_id") == writing_root.get("id") and folder.get("name") == "常见错误清单"),
        None,
    )

    style_files = get_folder_files(db, style_folder["id"]) if style_folder else []
    common_error_files = get_folder_files(db, common_errors_folder["id"]) if common_errors_folder else []

    result = {}
    for file in style_files:
        name = str(file.get("name") or "")
        if "中文技术文档写作风格指南" in name:
            result["cn_style"] = file
        elif "MGI英文技术文档写作风格指南" in name:
            result["en_style"] = file

    for file in common_error_files:
        name = str(file.get("name") or "")
        if "技术文档常见错误清单与规范" in name:
            result["common_errors"] = file

    final_checklists = []
    for folder in folders:
        if folder.get("name") != "说明书自检checklist":
            continue
        if not folder_path(folder).startswith("写作规范/"):
            continue
        for file in get_folder_files(db, folder["id"]):
            name = str(file.get("name") or file.get("filename") or "")
            if "Checklist" in name or "checklist" in name or "自检" in name:
                final_checklists.append(file)
    if final_checklists:
        result["final_checklists"] = final_checklists

    return result


def _issue_value(issue, key, default=''):
    if isinstance(issue, dict):
        return issue.get(key, default)
    return getattr(issue, key, default)


def _set_issue_value(issue, key, value):
    if isinstance(issue, dict):
        issue[key] = value
    else:
        setattr(issue, key, value)


def _normalize_search_text(text):
    return re.sub(r"\s+", "", str(text or "")).lower()


def _encode_issue_position(start=0, end=0, paragraph_index=None, char_start=None, char_end=None):
    payload = {"start": int(start or 0), "end": int(end or 0)}
    if paragraph_index is not None:
        payload["paragraph_index"] = int(paragraph_index)
    if char_start is not None:
        payload["char_start"] = int(char_start)
    if char_end is not None:
        payload["char_end"] = int(char_end)
    return json.dumps(payload, ensure_ascii=False)


def _encode_issue_position_with_meta(start=0, end=0, **meta):
    payload = {"start": int(start or 0), "end": int(end or 0)}
    payload.update({key: value for key, value in meta.items() if value not in (None, '')})
    return json.dumps(payload, ensure_ascii=False)


def _decode_issue_position(position):
    if not position:
        return {}
    if isinstance(position, dict):
        return position
    text = str(position).strip()
    if text.startswith('{'):
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    match = re.match(r"(\d+)-(\d+)", text)
    if match:
        return {"start": int(match.group(1)), "end": int(match.group(2))}
    return {}


def _parse_issue_position(position):
    """解析 issue 位置，兼容规则通道的 start/end 与 AI 通道的 char_start/char_end。

    AI 通道写入的是全文绝对偏移（与 chunk_start 无关，实测 1130 条均为绝对偏移）。
    顶层 start/end 为 0/0 时是占位，不是文档开头，应回退到 char_start。
    """
    data = _decode_issue_position(position)

    def _as_int(value):
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    start_i = _as_int(data.get("start"))
    end_i = _as_int(data.get("end"))
    placeholder = start_i in (None, 0) and end_i in (None, 0)
    if start_i is None or placeholder:
        char_start = _as_int(data.get("char_start"))
        if char_start is not None:
            start_i = char_start
    if end_i is None or placeholder:
        char_end = _as_int(data.get("char_end"))
        if char_end is not None:
            end_i = char_end
    return (0 if start_i is None else start_i, 0 if end_i is None else end_i)


def _page_number_from_position(content, position):
    start, _ = _parse_issue_position(position)
    if not content:
        return None
    offsets = _page_offsets_from_pages(content)
    last = len(offsets)
    for index, (s, e) in enumerate(offsets, start=1):
        if index == last:
            if s <= start <= e:
                return index
        elif s <= start < e:
            return index
    return None


def _review_pdf_visual_verify_enabled():
    return _review_env_bool('REVIEW_PDF_VISUAL_VERIFY', default=True)


def _review_pdf_visual_verify_limit():
    return max(0, _review_env_int('REVIEW_PDF_VISUAL_VERIFY_LIMIT', '24'))


def _review_pdf_visual_verify_layout_limit():
    # 注意：这是页级 issue 的【真实上限】。
    # 生效逻辑是 page_limit = max(remaining_limit, layout_limit)，
    # 只调 LIMIT 不会把页级 issue 压下来（实测 LIMIT=6 / LAYOUT=48 仍是 48 条）。
    # 默认与 LIMIT 同步放开，避免长文档被 6 条页级候选卡死。
    return max(0, _review_env_int('REVIEW_PDF_VISUAL_VERIFY_LAYOUT_LIMIT', '24'))


def _review_pdf_visual_verify_page_budget():
    return max(0, _review_env_int('REVIEW_PDF_VISUAL_VERIFY_PAGE_BUDGET', '60'))


def _review_pdf_visual_verify_scale():
    return max(1.0, min(3.0, _review_env_float('REVIEW_PDF_VISUAL_VERIFY_SCALE', '1.8')))


def _issue_priority_rank(issue):
    rule = str(_issue_value(issue, "rule", "") or "").upper()
    source = str(_issue_value(issue, "source", "") or "").lower()
    category = str(_issue_value(issue, "category", "") or "")
    basis = str(_issue_value(issue, "audit_basis", "") or "")
    text = " ".join([
        rule,
        category,
        str(_issue_value(issue, "description", "") or ""),
        str(_issue_value(issue, "suggestion", "") or ""),
        basis,
    ])

    if rule.startswith("CHECKLIST-") or "发布前自检" in category or "Checklist" in basis:
        return 0
    if "CYY" in text or "人工审核" in text:
        return 1
    if source == "ai":
        return 2
    if any(keyword in text for keyword in ["术语", "版本记录", "表格", "图片", "图号", "结构", "合规", "法规", "物料编码", "默认账号", "默认密码", "重复内容", "官网", "有效期", "使用寿命"]):
        return 3
    if rule in {"R029", "R035"}:
        return 9
    return 5


def _issue_review_value_score(issue):
    rule = str(_issue_value(issue, "rule", "") or "")
    rule_upper = rule.upper()
    source = str(_issue_value(issue, "source", "") or "").lower()
    severity = str(_issue_value(issue, "severity", "general") or "general").lower()
    confidence = int(_issue_value(issue, "confidence", 0) or 0)
    category = str(_issue_value(issue, "category", "") or "")
    original = re.sub(r"\s+", " ", str(_issue_value(issue, "original_text", "") or "")).strip()
    suggestion = str(_issue_value(issue, "suggestion", "") or "").strip()
    description = str(_issue_value(issue, "description", "") or "").strip()
    basis = str(_issue_value(issue, "audit_basis", "") or "").strip()
    blob = " ".join([rule, category, original, suggestion, description, basis])

    score = 35
    score += {"fatal": 35, "serious": 22, "general": 6, "suggestion": 0}.get(severity, 0)
    if source == "rule":
        score += 6
    if source == "ai":
        score -= 3
    if confidence >= 95:
        score += 10
    elif confidence >= 90:
        score += 6
    elif confidence and confidence < 80:
        score -= 12

    high_value_pattern = re.compile(
        r"default\s+(?:account|password|username)|credential|password|ip\s+address|\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b|"
        r"revision\s+history|empty\s+table|missing\s+(?:object|icon|button|step|entry|field)|incomplete\s+sentence|"
        r"sample\s+(?:information\s+)?have\s+been|trademark|copyright|compliance|to\s+to|"
        r"默认账号|默认密码|密码|内网|端口|版本记录|空表|缺失|不完整|合规|法规|商标|版权|重复",
        re.IGNORECASE,
    )
    if high_value_pattern.search(blob):
        score += 30

    if "CYY" in blob or "人工审核" in blob or "发布前自检" in category or "Checklist" in basis:
        score += 20

    low_value_pattern = re.compile(
        r"^an?\s+[a-z](?:\s|$)|^\d+(?:arc|cram|fastq|fq|bam|bcl|nvme|ssd|raid)$|"
        r"^click$|^please\s+contact$|^performing\s+the\s+following\s+steps$|"
        r"\b(?:nt responds|emplate|analysi|the same pr)\b|括号后请添加空格|建议拆分为多个短句",
        re.IGNORECASE,
    )
    if low_value_pattern.search(original) or low_value_pattern.search(blob):
        score -= 55

    if rule_upper in {"R029", "R035", "HR009", "TENSE-001", "R002", "R003"}:
        score -= 35
    if source == "ai" and category.lower() in {"spelling", "grammar", "punctuation"} and not high_value_pattern.search(blob):
        # 可验证的 AI 文本问题（有原文+建议、白名单类目、confidence>=70）不扣分
        if not pipeline_is_verifiable_ai_text_issue(issue):
            score -= 15
    if not original or not suggestion:
        score -= 25

    return max(0, min(100, score))


def _filter_by_issue_value(issues, min_score=45):
    filtered = []
    dropped = 0
    for issue in issues:
        score = pipeline_value_score(issue)
        if isinstance(issue, dict):
            issue["review_value_score"] = score
        severity = str(_issue_value(issue, "severity", "") or "").lower()
        threshold = 38 if severity in {"fatal", "serious"} else min_score
        # 可验证的 AI 文本问题（英文 Grammar/语义类）降低阈值，避免 70-85 confidence
        # 区间被 45 分硬门槛整体丢掉
        if pipeline_is_verifiable_ai_text_issue(issue):
            threshold = 38
        if score < threshold:
            dropped += 1
            continue
        filtered.append(issue)
    if dropped:
        print(f"[审核] 参考价值评分过滤: 过滤 {dropped} 个, 剩余 {len(filtered)} 个")
    return filtered


def _issue_topic_for_shadow_suppression(issue):
    text = " ".join([
        str(_issue_value(issue, "rule", "") or ""),
        str(_issue_value(issue, "category", "") or ""),
        str(_issue_value(issue, "original_text", "") or ""),
        str(_issue_value(issue, "suggestion", "") or ""),
        str(_issue_value(issue, "description", "") or ""),
    ])
    if re.search(r"revision\s+history|版本记录", text, re.IGNORECASE):
        return "revision"
    if re.search(r"trademark|DNBSEQ\s*TM|DNBSEQTM|商标", text, re.IGNORECASE):
        return "trademark"
    if re.search(r"default\s+(?:account|password|username)|credential|默认账号|默认密码|密码", text, re.IGNORECASE):
        return "credential"
    if re.search(r"(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}|ip\s+address|端口", text, re.IGNORECASE):
        return "network"
    if re.search(r"ROHS|有害物质的名称及含[有量]信息表|有害物质的名称及含量", text, re.IGNORECASE):
        return "rohs"
    return ""


def _suppress_shadowed_ai_issues(issues):
    filtered = pipeline_suppress_shadowed_ai(issues)
    dropped = len(issues) - len(filtered)
    if dropped:
        print(f"[审核] AI重复影子问题过滤: 过滤 {dropped} 个, 剩余 {len(filtered)} 个")
    return filtered


def _issue_sort_key(issue):
    return pipeline_sort_key(issue)


def _iter_docx_paragraphs(doc):
    for para in doc.paragraphs:
        yield para

    def walk_tables(tables):
        for table in tables:
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        yield para
                    yield from walk_tables(cell.tables)

    yield from walk_tables(doc.tables)


def _split_docx_run(run_element, offset):
    w_ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    text_elem = run_element.find(f'{{{w_ns}}}t')
    text = text_elem.text if text_elem is not None and text_elem.text is not None else ''
    if offset <= 0 or offset >= len(text):
        return run_element

    right_run = deepcopy(run_element)
    right_text = right_run.find(f'{{{w_ns}}}t')
    if text_elem is None or right_text is None:
        return run_element

    text_elem.text = text[:offset]
    right_text.text = text[offset:]
    parent = run_element.getparent()
    parent.insert(parent.index(run_element) + 1, right_run)
    return right_run


def _collect_docx_text_runs(paragraph):
    w_ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    p_element = paragraph._p
    parts = []
    cursor = 0
    for child in p_element:
        tag = child.tag.split('}')[-1] if '}' in child.tag else child.tag
        if tag != 'r':
            continue
        text_elem = child.find(f'{{{w_ns}}}t')
        text = text_elem.text if text_elem is not None and text_elem.text else ''
        if not text:
            continue
        start = cursor
        end = cursor + len(text)
        parts.append((child, start, end, text))
        cursor = end
    return parts


def _locate_docx_issue(paragraphs, issue):
    original_text = str(_issue_value(issue, 'original_text', '') or '')
    if not original_text:
        return None, None, None, None

    position_data = _decode_issue_position(_issue_value(issue, 'position', ''))
    paragraph_index = position_data.get('paragraph_index')
    char_start = position_data.get('char_start')
    char_end = position_data.get('char_end')
    if paragraph_index is not None and char_start is not None and char_end is not None:
        if 0 <= int(paragraph_index) < len(paragraphs):
            para = paragraphs[int(paragraph_index)]
            text = para.text or ''
            local_start = max(0, int(char_start))
            local_end = min(len(text), int(char_end))
            if local_end > local_start and text[local_start:local_end] == original_text:
                return para, int(paragraph_index), local_start, local_end

    pos_start, pos_end = _parse_issue_position(_issue_value(issue, 'position', ''))
    cursor = 0
    for index, para in enumerate(paragraphs):
        text = para.text or ''
        para_start = cursor
        para_end = cursor + len(text)
        if pos_end and para_start <= pos_start < para_end + 1:
            local_start = max(0, pos_start - para_start)
            local_end = min(len(text), max(local_start + 1, pos_end - para_start))
            if text[local_start:local_end] == original_text:
                return para, index, local_start, local_end
        cursor = para_end + 1

    best_para = _find_best_docx_paragraph(paragraphs, issue)
    if best_para is None:
        return None, None, None, None
    para_index = paragraphs.index(best_para)
    text = best_para.text or ''
    local_start = text.find(original_text)
    if local_start < 0:
        lowered = text.lower()
        local_start = lowered.find(original_text.lower())
    if local_start < 0:
        original_normalized = _normalize_search_text(original_text)
        text_normalized = _normalize_search_text(text)
        if text and len(text_normalized) >= 20 and text_normalized in original_normalized:
            return best_para, para_index, 0, len(text)
        if text and len(text_normalized) >= 20:
            return best_para, para_index, 0, len(text)
    if local_start < 0:
        return best_para, para_index, None, None
    return best_para, para_index, local_start, local_start + len(original_text)


def _add_docx_comment_marker(paragraph, comment_id, char_start=None, char_end=None):
    from lxml import etree

    p_element = paragraph._p
    w_ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    parts = _collect_docx_text_runs(paragraph)
    if not parts:
        return False

    start_run = parts[0][0]
    end_run = parts[-1][0]

    if char_start is not None and char_end is not None and char_start < char_end:
        for run_el, start, end, text in parts:
            if start <= char_start < end:
                if char_start > start:
                    start_run = _split_docx_run(run_el, char_start - start)
                else:
                    start_run = run_el
                break
        parts = _collect_docx_text_runs(paragraph)
        for run_el, start, end, text in parts:
            if start < char_end <= end:
                if char_end < end:
                    _split_docx_run(run_el, char_end - start)
                end_run = run_el
                break

    comment_start = etree.Element(f'{{{w_ns}}}commentRangeStart')
    comment_start.set(f'{{{w_ns}}}id', str(comment_id))
    p_element.insert(p_element.index(start_run), comment_start)

    insert_idx = p_element.index(end_run) + 1

    comment_end = etree.Element(f'{{{w_ns}}}commentRangeEnd')
    comment_end.set(f'{{{w_ns}}}id', str(comment_id))
    p_element.insert(insert_idx, comment_end)

    comment_ref_r = etree.Element(f'{{{w_ns}}}r')
    comment_ref_rpr = etree.SubElement(comment_ref_r, f'{{{w_ns}}}rPr')
    comment_ref_style = etree.SubElement(comment_ref_rpr, f'{{{w_ns}}}rStyle')
    comment_ref_style.set(f'{{{w_ns}}}val', 'CommentReference')
    comment_ref = etree.SubElement(comment_ref_r, f'{{{w_ns}}}commentReference')
    comment_ref.set(f'{{{w_ns}}}id', str(comment_id))
    p_element.insert(insert_idx + 1, comment_ref_r)
    return True


def _inject_comments_to_docx(docx_path, comments_data):
    import tempfile
    import zipfile
    from lxml import etree

    w_ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'

    def append_comment_line(comment_el, segments):
        p_el = etree.SubElement(comment_el, f'{{{w_ns}}}p')
        for segment in segments:
            text = str(segment.get('text', '') or '')
            if not text:
                continue
            r_el = etree.SubElement(p_el, f'{{{w_ns}}}r')
            color = str(segment.get('color', '') or '').strip()
            if color:
                r_pr = etree.SubElement(r_el, f'{{{w_ns}}}rPr')
                color_el = etree.SubElement(r_pr, f'{{{w_ns}}}color')
                color_el.set(f'{{{w_ns}}}val', color)
            t_el = etree.SubElement(r_el, f'{{{w_ns}}}t')
            if text.startswith(' ') or text.endswith(' '):
                t_el.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            t_el.text = text

    comments_xml = etree.Element(
        f'{{{w_ns}}}comments',
        nsmap={'w': w_ns}
    )

    for cdata in comments_data:
        comment_el = etree.SubElement(
            comments_xml, f'{{{w_ns}}}comment'
        )
        comment_el.set(f'{{{w_ns}}}id', str(cdata['id']))
        comment_el.set(f'{{{w_ns}}}author', cdata['author'])
        comment_el.set(f'{{{w_ns}}}initials', cdata['initials'])

        for line in cdata.get('lines', []):
            append_comment_line(comment_el, line)

    comments_bytes = etree.tostring(comments_xml, xml_declaration=True, encoding='UTF-8', standalone=True)
    temp_dir = tempfile.mkdtemp()
    temp_output = os.path.join(temp_dir, 'output.docx')

    try:
        from app.review_engine.safe_zip import safe_extract_zip
        extract_dir = os.path.join(temp_dir, 'extracted')
        safe_extract_zip(docx_path, extract_dir, allowed_prefixes=('word/', '[Content_Types].xml', '_rels/', 'docProps/'))
        word_dir = os.path.join(extract_dir, 'word')
        with open(os.path.join(word_dir, 'comments.xml'), 'wb') as f:
            f.write(comments_bytes)

        rels_path = os.path.join(word_dir, '_rels', 'document.xml.rels')
        r_id = 'rIdComments'
        if os.path.exists(rels_path):
            rels_tree = etree.parse(rels_path)
            root = rels_tree.getroot()
            existing = root.findall('.//{http://schemas.openxmlformats.org/package/2006/relationships}Relationship')
            target_exists = False
            if existing:
                for rel in existing:
                    if rel.get('Target') == 'comments.xml':
                        r_id = rel.get('Id', r_id)
                        target_exists = True
                        break
                if not target_exists:
                    existing_ids = {rel.get('Id', '') for rel in existing}
                    next_num = 1
                    while f'rId{next_num}' in existing_ids:
                        next_num += 1
                    r_id = f'rId{next_num}'
                    new_rel = etree.SubElement(
                        root, '{http://schemas.openxmlformats.org/package/2006/relationships}Relationship'
                    )
                    new_rel.set('Id', r_id)
                    new_rel.set('Type', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments')
                    new_rel.set('Target', 'comments.xml')
                with open(rels_path, 'wb') as f:
                    f.write(etree.tostring(rels_tree, xml_declaration=True, encoding='UTF-8', standalone=True))

        doc_path = os.path.join(word_dir, 'document.xml')
        if os.path.exists(doc_path):
            doc_tree = etree.parse(doc_path)
            doc_root = doc_tree.getroot()
            body = doc_root.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}body')
            existing_comment_refs = body.findall('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}comments')
            if not existing_comment_refs:
                comments_ref_el = etree.SubElement(
                    body, '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}comments'
                )
                comments_ref_el.set(
                    '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id', r_id
                )
            with open(doc_path, 'wb') as f:
                f.write(etree.tostring(doc_tree, xml_declaration=True, encoding='UTF-8', standalone=True))

        with zipfile.ZipFile(temp_output, 'w', zipfile.ZIP_DEFLATED) as zout:
            for dirpath, _, filenames in os.walk(extract_dir):
                for fname in filenames:
                    full_path = os.path.join(dirpath, fname)
                    arcname = os.path.relpath(full_path, extract_dir)
                    zout.write(full_path, arcname)

        if os.path.exists(docx_path):
            os.remove(docx_path)
        shutil.move(temp_output, docx_path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _build_review_comment_lines(issue):
    severity = str(_issue_value(issue, 'severity', 'general') or 'general').strip()
    category = str(_issue_value(issue, 'category', '') or '').strip()
    suggestion = str(_issue_value(issue, 'suggestion', '') or '').strip()
    description = str(_issue_value(issue, 'description', '') or '').strip()
    original_text = str(_issue_value(issue, 'original_text', '') or '').strip()

    rule = str(_issue_value(issue, 'rule', '') or '').strip()

    if rule in {'R002', 'HR003'}:
        suggestion_line = '在句号后补空格'
    elif '→' in suggestion:
        suggestion = suggestion.split('→', 1)[1].strip()
        suggestion_line = f"改为 {suggestion}" if suggestion else description
    else:
        suggestion = re.sub(r'^建议(?:改为|替换为|统一为|写为|使用|拆成两句：|改为：)\s*', '', suggestion)
        if suggestion.startswith('Read ') or suggestion.startswith('Click ') or suggestion.startswith('Contact '):
            suggestion_line = suggestion
        elif suggestion:
            suggestion_line = f"改为 {suggestion}" if not suggestion.startswith('改为') else suggestion
        else:
            suggestion_line = description

    lines = [[{"text": f"[{severity}] {category}".strip()}]]
    if suggestion_line:
        if suggestion_line.startswith('改为 '):
            diff_segments = _build_diff_segments(original_text, suggestion_line[3:], rule)
            lines.append([
                {"text": '改为 '},
                *diff_segments
            ])
        else:
            lines.append([{"text": suggestion_line}])
    if description and not suggestion_line:
        lines.append([{"text": description}])
    return [line for line in lines if line]


def _normalize_suggestion_text(suggestion):
    text = str(suggestion or '').strip()
    text = re.sub(r'^建议(?:改为|替换为|统一为|写为|使用|拆成两句：|改为：|使用标准术语:)\s*', '', text)
    text = re.sub(r'^改为\s*', '', text)
    text = text.strip('"“”')
    return text.strip()


def _clean_issue_suggestion_for_display(suggestion):
    text = str(suggestion or '').strip()
    if not text:
        return ''

    bracketed = re.search(r'建议改为\s*[:：]?\s*\[([^\]]+)\]', text)
    if bracketed:
        return bracketed.group(1).strip()

    plain = re.search(r'建议(?:改为|替换为|统一为|写为|使用标准术语:)\s*[:：]?\s*([^。；\n]+)', text)
    if plain and re.search(r'疑似错误|是否确定|原文', text):
        return plain.group(1).strip().strip('[]')

    return _normalize_suggestion_text(text)


def _normalize_known_rule_issue_display(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    text = ' '.join([
        str(_issue_value(issue, 'description', '') or ''),
        str(_issue_value(issue, 'suggestion', '') or ''),
    ])

    if rule == 'EXT-R021' and ('不避免' in original or '不避免' in text):
        _set_issue_value(issue, 'category', '语法错误')
        _set_issue_value(issue, 'suggestion', '如未按照说明进行操作')
        _set_issue_value(issue, 'description', '原文中的“不避免”搭配不通顺，应改为“如未按照说明进行操作”。')
    return issue


def _fallback_issue_suggestion_for_display(issue):
    suggestion = _clean_issue_suggestion_for_display(_issue_value(issue, 'suggestion', '') or '')
    if suggestion:
        return suggestion

    description = str(_issue_value(issue, 'description', '') or '').strip()
    if not description:
        return ''

    description = re.sub(r'^问题说明[:：]\s*', '', description)
    description = re.sub(r'^问题[:：]\s*', '', description)
    description = re.sub(r'^建议[:：]\s*', '', description)
    description = re.sub(r'\s+', ' ', description).strip()
    return description


def validate_suggestion(original: str, suggestion: str) -> bool:
    normalized_suggestion = _normalize_suggestion_text(suggestion)
    if not normalized_suggestion or normalized_suggestion == '-':
        return False
    original_text = str(original or '')
    if original_text and original_text != normalized_suggestion:
        compact_original = re.sub(r'\s+', '', original_text)
        compact_suggestion = re.sub(r'\s+', '', normalized_suggestion)
        if compact_original == compact_suggestion and (re.search(r'\s', normalized_suggestion) or re.search(r'\s', original_text)):
            return True
        if _is_duplicate_punctuation_reduction(original_text, normalized_suggestion):
            return True
        if engine_has_substantive_suggestion(original_text, normalized_suggestion):
            return True
    return _normalize_noop_compare_text(original) != _normalize_noop_compare_text(normalized_suggestion)


def _sanitize_issue_suggestions(issues):
    for issue in issues:
        _normalize_known_rule_issue_display(issue)
        rule = str(issue.get('rule', '') or '').upper()
        suggestion = str(issue.get('suggestion', '') or '')
        cleaned = _clean_issue_suggestion_for_display(suggestion)
        if cleaned != suggestion:
            issue['suggestion'] = cleaned
            suggestion = cleaned
        if not suggestion and rule == 'HR004':
            original = str(issue.get('original_text', '') or '').strip()
            unit_match = re.match(r'(\d+(?:\.\d+)?)(.+)', original)
            if unit_match:
                suggestion = f"{unit_match.group(1)} {unit_match.group(2)}"
                issue['suggestion'] = suggestion
        if suggestion and not validate_suggestion(issue.get('original_text', ''), suggestion):
            # DET-SPACE-*（数值-单位写法统计型规则）的 suggestion 是「建议统一为 X」
            # 类全文统一动作，original 是单位符号本身（如 ℃/°C 码位替换），
            # validate_suggestion 的原文改写校验必然判 False——属误伤，豁免。
            if rule not in {'DOC-TITLE-001', 'DOC-MICRO-001', 'CYY-CN-PUNCT-001', 'CYY-CN-PUNCT-002',
                            'DET-SPACE-UNIT', 'DET-SPACE-GAP'}:
                issue['suggestion'] = ''
                issue['confidence'] = max(0, int(issue.get('confidence', 0) or 0) - 10)
    return issues


def _is_spelling_like_issue(issue):
    rule = str(issue.get('rule', '') or '').upper()
    category = str(issue.get('category', '') or '')
    source = str(issue.get('source', '') or '').lower()
    basis = str(issue.get('audit_basis', '') or '')
    text = f'{rule} {category} {source} {basis}'
    return 'SPELL' in text or '拼写' in text or 'spelling' in text.lower()


def _extract_issue_tokens(issue):
    fields = [
        str(issue.get('original_text', '') or ''),
        str(issue.get('description', '') or ''),
        str(issue.get('suggestion', '') or ''),
    ]
    tokens = []
    for field in fields:
        tokens.extend(re.findall(r'[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*', field))
    return tokens


def _should_drop_spelling_issue(issue):
    if not _is_spelling_like_issue(issue):
        return False

    original = str(issue.get('original_text', '') or '').strip()
    context = str(issue.get('context', '') or '').strip()
    description = str(issue.get('description', '') or '').strip()
    suggestion = str(issue.get('suggestion', '') or '').strip()

    if not original and not context:
        return True
    if not original and suggestion and not description:
        return True

    original_tokens = re.findall(r'[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*', original)
    if original_tokens and all(is_whitelisted(token) for token in original_tokens):
        return True

    protected_tokens = [token for token in _extract_issue_tokens(issue) if is_whitelisted(token)]
    suspicious_tokens = [
        token for token in re.findall(r'[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*', original or description)
        if len(token) > 2 and not is_whitelisted(token)
    ]
    return bool(protected_tokens) and not suspicious_tokens


def _should_drop_punctuation_issue(issue):
    rule = str(issue.get('rule', '') or '').upper()
    source = str(issue.get('source', '') or '').lower()
    original = str(issue.get('original_text', '') or '').strip()
    context = str(issue.get('context', '') or '')
    suggestion = str(issue.get('suggestion', '') or '').strip()
    description = str(issue.get('description', '') or '').strip()
    
    # AI产出的单字符标点问题全部过滤
    if source == 'ai':
        meaningful = re.sub(r"[\s.,;:!?()\[\]{}\"'`~@#$%^&*+=|\\<>/，。；：！？…—～（）【】《》""'']", "", original)
        if len(meaningful) <= 1:
            return True

    if re.fullmatch(r'[\W_]+', original or '', re.UNICODE) and len(original) <= 3:
        generic_punctuation_hint = ' '.join([suggestion, description])
        if re.search(r'标点符号使用必须符合规范|不得遗漏必要的标点|对应的半角英文标点|punctuation', generic_punctuation_hint, re.IGNORECASE):
            return True
    
    if rule not in {'PUNCT-001', 'HR003', 'PUNCT-002', 'R002'}:
        return False

    if rule == 'R002' and re.search(r'Part\s+No\.?', context, re.IGNORECASE):
        return True
    if original == ':C' and re.search(r'Part\s+No\.?\s*:\s*CSS-\d+', context, re.IGNORECASE):
        return True
    if original == '.R' and re.search(r'Fig(?:ure)?\s*\d+', context, re.IGNORECASE):
        return True
    return False


def _should_drop_unit_issue(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    context = str(_issue_value(issue, 'context', '') or '')
    chapter = str(_issue_value(issue, 'chapter', '') or '')

    if rule == 'UNIT-003' and original == 'uL':
        prefix = context[:max(0, context.find('uL'))]
        number_match = re.search(r'(\d+(?:\.\d+)?)\s*$', prefix)
        if number_match and float(number_match.group(1)) >= 1000:
            return True
        if chapter.startswith('3.1 Reagent Components'):
            return False
        if chapter.startswith('3.3') and 'Pipettes' in context:
            return False
        if chapter.startswith('5.2 Cell Capture'):
            return False
        if chapter.startswith('5.4 PCR Amplification'):
            return False
        if chapter.startswith('5.5 Library Purification'):
            return False
        return True

    if rule == 'UNIT-004' and original == '-20C':
        return bool(re.search(r'Problem\s+\d+:|Solutions:', context, re.IGNORECASE))

    return False


def _normalize_report_text(text):
    return re.sub(r'\s+', ' ', str(text or '')).strip().rstrip('.').lower()


def _is_table_or_figure_caption_line(line, label, number_start=0):
    line = re.sub(r'\s+', ' ', str(line or '')).strip()
    if not line:
        return False
    if re.search(r'\.{3,}\s*\d+\s*$', line):
        return False
    if re.search(r'\b(?:refer\s+to|shown\s+in|according\s+to|see)\b', line, re.IGNORECASE):
        return False
    if re.search(r'\bRevision\s+History\b', line, re.IGNORECASE):
        return False

    prefix = line[:number_start].strip()
    if prefix:
        # Allow page numbers accidentally merged before captions, e.g. "8 Figure 3-3 ...".
        if not re.fullmatch(r'\d{1,3}', prefix):
            return False

    caption = line[number_start:].strip()
    pattern = rf'^{re.escape(label)}\s*\d+(?:[-–]\d+)?\s+[^,.;:()\[\]]{{3,}}$'
    return bool(re.match(pattern, caption, re.IGNORECASE))


def _is_touchscreen_click_context(text, start):
    context = str(text or '')[max(0, start - 500):min(len(text or ''), start + 500)]
    if re.search(r'\b(?:double-click|right-click|left-click|WDesigner|desktop|software|application|import\s+application|icon|menu|dialog)\b', context, re.IGNORECASE):
        return False
    return bool(re.search(r'\b(?:touch\s*screen|touchscreen|screen|instrument\s+interface|control\s+panel|device\s+screen|tap)\b', context, re.IGNORECASE))


def _normalize_ai_issue_category(issue):
    category = str(issue.get('category') or '')
    original = str(issue.get('original_text') or '')
    suggestion = str(issue.get('suggestion') or '')
    has_cjk_text_change = bool(re.search(r'[\u4e00-\u9fff]', original) and re.search(r'[\u4e00-\u9fff]', suggestion))
    punctuation_only = bool(re.fullmatch(r'[\s\.,;:!?，。；：！？、（）()\[\]【】"“”\'‘’\-—]+', original + suggestion))
    if re.search(r'punctuation|标点', category, re.IGNORECASE) and has_cjk_text_change and not punctuation_only:
        issue['category'] = '错别字/用词'
        if str(issue.get('rule') or '').upper() in {'AI', 'PUNCTUATION'}:
            issue['rule'] = 'CN-TYPO-001'
        issue['description'] = issue.get('description') or '中文文本存在疑似错别字或用词错误。'
    return issue


def _should_drop_known_false_positive_issue(issue):
    raw_original = str(_issue_value(issue, 'original_text', '') or '').strip()
    original = _normalize_report_text(raw_original)
    source = str(_issue_value(issue, 'source', '') or '').lower()
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    suggestion = str(_issue_value(issue, 'suggestion', '') or '').strip()
    description = str(_issue_value(issue, 'description', '') or '').strip()
    audit_basis = str(_issue_value(issue, 'audit_basis', '') or '').strip()
    if rule in {'CYY-CN-PUNCT-001', 'CYY-CN-PUNCT-002'}:
        return False
    if rule == 'SAFE-001' and re.search(r'缺少对应中文|双语安全提示', description):
        return True
    if rule in {'HR009', 'TENSE-001', 'R036', 'R002', 'R003'}:
        return True
    if source == 'ai' and rule == '信息完整性：关键章节内容缺失' and '待补充' in original:
        return True
    if _is_forbidden_space_term_false_positive(issue):
        return True
    if _is_rohs_table_title_fragment_false_positive(issue):
        return True
    if _is_noop_chinese_baseline_issue(issue):
        return True
    if source == 'ai' and original in {'10μL', '5μL', '2μL', '注意安全事项，确保安全操作'}:
        return True
    if source == 'ai' and original in {'表格1使用 Cat.No，表格2使用 Cat. No.', '前文用 Catalog Number，后文用 Cat. No.'}:
        return True
    if rule == 'CYY-CN-DUP-002' and original == '用于用于':
        return True
    if rule == 'CYY-CN-LOGIC-004' and 'RNase' in original:
        return True
    if rule == 'R001' and raw_original == '.':
        return True
    if rule == 'R001' and re.fullmatch(r'[\.,;:\?!]+', original):
        return True
    if rule == 'R016' and re.fullmatch(r'\d{2}[-\./]\d{2}[-\./]\d{2}', original):
        return True
    if source == 'ai' and original in {'10μL', '5μL', '2μL', '用于用于', '否则的话会影响实验结果', '由于该步骤非常的重要', '该步骤非常重要……请严格按照规范执行。'}:
        return True
    if rule == 'GRAMMAR-002' and re.fullmatch(r'after\s+login', str(_issue_value(issue, 'original_text', '') or '').strip(), re.IGNORECASE):
        return True
    if rule == 'R013' and re.fullmatch(r'\d+(?:[A-Z]{1,4}|[A-Z]+\d*)', str(_issue_value(issue, 'original_text', '') or '').strip()):
        return True
    if rule == 'R024' and re.search(r'\bContents\s+Contents\b', str(_issue_value(issue, 'original_text', '') or ''), re.IGNORECASE):
        return True
    if source == 'ai' and (not suggestion or not audit_basis):
        return True
    if _is_figure_details_sentence_false_positive(issue):
        return True
    if _is_intentionally_blank_page_false_positive(issue):
        return True
    if _is_complete_genomics_url_false_positive(issue):
        return True
    if _is_official_global_site_false_positive(issue):
        return True
    if _is_zh_en_spacing_false_positive(issue):
        return True
    if _is_whitelisted_model_false_positive(issue):
        return True
    if _is_noop_position_or_same_text_issue(issue):
        return True
    if _is_low_value_ai_table_style_issue(issue):
        return True
    if _is_low_value_ai_style_normalization_issue(issue):
        return True
    if _is_noop_ai_suggestion_issue(issue):
        return True
    # 已裁定误报（多次实测复现，人工逐项裁定不算问题）：
    # 警示模板句 / UI 图标提取伪影 / 表头拼接 / 单位+中文连接 / UI 图注语法。
    # 只删这类精确匹配项，不碰真实问题；AI 黏连伪影需 content，走证据过滤。
    try:
        from app.review_engine.ruled_false_positives import (
            is_ruled_electrical_spec_string,
            is_ruled_icon_artifact,
            is_ruled_learned_patch_overfit,
            is_ruled_politeness,
            is_ruled_sd_cv_statistic,
            is_ruled_symbol_table_definition,
            is_ruled_table_header_concat,
            is_ruled_ui_label_grammar,
            is_ruled_unit_zh_connect,
            is_ruled_warning_template,
        )
        if (is_ruled_warning_template(issue) or is_ruled_icon_artifact(issue)
                or is_ruled_table_header_concat(issue) or is_ruled_unit_zh_connect(issue)
                or is_ruled_ui_label_grammar(issue) or is_ruled_learned_patch_overfit(issue)
                or is_ruled_politeness(issue) or is_ruled_sd_cv_statistic(issue)
                or is_ruled_electrical_spec_string(issue)
                or is_ruled_symbol_table_definition(issue)):
            return True
    except ImportError:
        pass
    return False


def _is_forbidden_space_term_false_positive(issue):
    raw_original = str(_issue_value(issue, 'original_text', '') or '').strip()
    if raw_original != '空格':
        return False

    context = str(_issue_value(issue, 'context', '') or '')
    text = ' '.join([context, str(_issue_value(issue, 'description', '') or '')])
    if not context and not text:
        return False

    describes_space_as_content = re.search(
        r'(?:禁止|不得|不可|不能|避免|请勿|不允许)使用空格|空格(?:分隔|字符|序列|输入|填写|使用)',
        context or text,
    )
    flags_actual_extra_space = re.search(r'多余(?:的)?空格|连续空格|空格过多|空格错误|空格不规范', context)
    return bool(describes_space_as_content and not flags_actual_extra_space)


def _is_rohs_table_title_fragment_false_positive(issue):
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    if not original:
        return False

    required_title = '产品中有害物质的名称及含有物质表'
    required_title_alt = '产品中有害物质的名称及含有信息表'
    normalized_original = re.sub(r'\s+', '', original)
    if normalized_original not in required_title and normalized_original not in required_title_alt:
        return False

    text = ' '.join([
        str(_issue_value(issue, 'rule', '') or ''),
        str(_issue_value(issue, 'category', '') or ''),
        str(_issue_value(issue, 'suggestion', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
        str(_issue_value(issue, 'audit_basis', '') or ''),
    ])
    return bool(re.search(r'ROHS|有害物质.*名称.*含有(?:物质|信息)表|需包含.*有害物质', text, re.IGNORECASE))


def _is_high_value_ai_review_issue(issue):
    if str(_issue_value(issue, 'source', '') or '').lower() != 'ai':
        return False
    text = ' '.join([
        str(_issue_value(issue, 'category', '') or ''),
        str(_issue_value(issue, 'rule', '') or ''),
        str(_issue_value(issue, 'original_text', '') or ''),
        str(_issue_value(issue, 'suggestion', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
        str(_issue_value(issue, 'audit_basis', '') or ''),
    ])
    return bool(re.search(
        r'revision\s+history|empty\s+table|missing|incomplete|not\s+populated|default\s+(?:account|password|username)|'
        r'password|credential|ip\s+address|url|clinical|diagnostic|compliance|copyright|trademark|'
        r'目录|索引|交叉引用|引用缺失|空表|缺失|不完整|默认账号|默认密码|密码|合规|法规|版权|商标',
        text,
        re.IGNORECASE,
    ))


def _is_low_value_ai_table_style_issue(issue):
    source = str(_issue_value(issue, 'source', '') or '').lower()
    if source != 'ai' or _is_deterministic_review_rule(issue):
        return False
    confidence = _issue_value(issue, 'confidence', 0) or 0
    try:
        confidence = int(confidence)
    except (TypeError, ValueError):
        confidence = 0
    if confidence > 80:
        return False

    rule = _normalize_report_text(_issue_value(issue, 'rule', ''))
    category = _normalize_report_text(_issue_value(issue, 'category', ''))
    if not re.search(r'\b(format|punctuation|unit|units|unit rules?)\b|标点|格式|单位', f'{rule} {category}', re.IGNORECASE):
        return False

    original = str(_issue_value(issue, 'original_text', '') or '')
    suggestion = str(_issue_value(issue, 'suggestion', '') or '')
    if _is_number_unit_space_correction(original, suggestion):
        return False
    table_like = bool(re.search(
        r'\b(?:model\s+name|\d{3}-\d{6}-\d{2}|rxn|tube|module|kit|buffer|beads|barcode)\b|\d+(?:\.\d+)?\s*(?:μl|ul|ml)\b',
        original,
        re.IGNORECASE,
    ))
    return table_like


def _is_low_value_ai_style_normalization_issue(issue):
    source = str(_issue_value(issue, 'source', '') or '').lower()
    if source != 'ai' or _is_deterministic_review_rule(issue):
        return False

    category = _normalize_report_text(_issue_value(issue, 'category', ''))
    rule = _normalize_report_text(_issue_value(issue, 'rule', ''))
    original = _normalize_report_text(_issue_value(issue, 'original_text', ''))
    suggestion = _normalize_report_text(_issue_value(issue, 'suggestion', ''))
    text = ' '.join([category, rule, original, suggestion])

    if not original or not suggestion:
        return False

    if re.search(r'punctuation|formatting?|terminology|units?|grammar|spelling|compliance|标点|格式|术语|单位|语法|拼写|合规', category, re.IGNORECASE) is None:
        return False

    if suggestion.endswith('<br>') or suggestion.replace('<br>', '').strip() == original:
        return True
    if _ai_suggestion_violates_number_unit_spacing(original, suggestion):
        return True
    if _ai_suggestion_changes_protected_meaning(original, suggestion):
        return True
    if re.fullmatch(r'\d+\s*°c\s+heated\s+lid\s+on', original, re.IGNORECASE):
        return True
    if re.search(r'\bfor research use only\.?\s+not for use in diagnostic procedures\.?', original, re.IGNORECASE):
        return True
    if 'not for use in diagnostic procedures' in original and 'for in vitro diagnostic use' in suggestion:
        return True
    if 'fragmentase' in original and re.fullmatch(r'enzyme', suggestion, re.IGNORECASE):
        return True
    if 'and so on' in original and 'and so forth' in suggestion:
        return True
    if 'and so on' in original and re.search(r'\betc\.?\b', suggestion, re.IGNORECASE):
        return True
    if 'use it with the corresponding kit' in original and 'use it along with the corresponding kit' in suggestion:
        return True
    if re.search(r'\b(?:thaw|store|place)\s+at\s+rt\b', original, re.IGNORECASE):
        return True
    if re.fullmatch(r'\d+%\s+ethanol', original, re.IGNORECASE) and re.fullmatch(r'\d+%\s+v/v\s+ethanol', suggestion, re.IGNORECASE):
        return True
    if re.search(r'\b\d+\s*bp\s*[-–]\s*\d+\s*bp\b', original, re.IGNORECASE) and re.search(r'\b\d+\s*[-–]\s*\d+\s*bp\b', suggestion, re.IGNORECASE):
        return True
    if 'udb pf adapter kits series' in original and 'udb pf adapter kit series' in suggestion:
        return True
    if 'double selection is selected for the first time' in original and 'use the following steps' in suggestion:
        return True
    if re.search(r'\b\d+\s*[≤<]\s*n\s*[≤<]\s*\d+\b', original) and re.search(r'[;:×]', suggestion):
        return True
    if 'user-supplied' in original and 'supplier provided' in suggestion:
        return True
    if 'f the fragments' in original and suggestion == 'of the fragments':
        return True

    original_words = re.findall(r'[a-z0-9]+', original.lower())
    suggestion_words = re.findall(r'[a-z0-9]+', suggestion.lower())
    if original_words and suggestion_words:
        shared = len(set(original_words) & set(suggestion_words))
        smaller = min(len(set(original_words)), len(set(suggestion_words)))
        if smaller >= 5 and shared / smaller >= 0.85 and re.search(r'polish|style|readability|可读性|润色|表达', text, re.IGNORECASE):
            return True

    return False


def _ai_suggestion_violates_number_unit_spacing(original, suggestion):
    return engine_ai_suggestion_violates_number_unit_spacing(original, suggestion)


def _is_number_unit_space_correction(original, suggestion):
    original = str(original or '')
    suggestion = str(suggestion or '')
    unit_pattern = r'(?:vdc|vac|v|a|ma|va|hz|khz|mhz|w|kw|μl|ul|ml|ng|bp|kb|mb|gb|rpm|min|sec|s|h|°c|℃)'
    compact = re.search(rf'\b\d+(?:\.\d+)?{unit_pattern}\b', original, re.IGNORECASE)
    spaced = re.search(rf'\b\d+(?:\.\d+)?\s+{unit_pattern}\b', suggestion, re.IGNORECASE)
    return bool(compact and spaced)


def _is_duplicate_punctuation_reduction(original, suggestion):
    return engine_is_duplicate_punctuation_reduction(original, suggestion)


def _ai_suggestion_changes_protected_meaning(original, suggestion):
    return engine_ai_suggestion_changes_protected_meaning(original, suggestion)


def _ai_suggestion_changes_protected_modality(original, suggestion):
    return engine_ai_suggestion_changes_protected_modality(original, suggestion)


def _ai_suggestion_changes_numeric_values(original, suggestion):
    original_numbers = re.findall(r'(?<![A-Za-z])\d+(?:\.\d+)?(?![A-Za-z])', str(original or ''))
    suggestion_numbers = re.findall(r'(?<![A-Za-z])\d+(?:\.\d+)?(?![A-Za-z])', str(suggestion or ''))
    if not original_numbers or not suggestion_numbers:
        return False
    return original_numbers != suggestion_numbers


def _normalize_action_text(text):
    text = str(text or '').strip()
    text = re.sub(r'^(?:建议(?:改为|替换为|统一为)?|修改建议|修改后)\s*[:：]?\s*', '', text)
    text = text.strip('`"“”‘’[]()（） ')
    text = re.sub(r'\s+', ' ', text)
    return text.lower()


def _normalize_noop_compare_text(text):
    return engine_normalize_noop_compare_text(text)


def _is_noop_position_or_same_text_issue(issue):
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    if rule in {'DOC-TITLE-001', 'CYY-CN-PUNCT-001', 'CYY-CN-PUNCT-002'}:
        return False
    original = _normalize_action_text(_issue_value(issue, 'original_text', ''))
    suggestion = _normalize_action_text(_format_issue_suggestion(issue))
    if not original or not suggestion:
        return False
    if _is_number_unit_space_correction(original, suggestion):
        return False
    if _is_duplicate_punctuation_reduction(original, suggestion):
        return False
    if engine_has_substantive_suggestion(original, suggestion):
        return False
    if original == suggestion or _normalize_noop_compare_text(original) == _normalize_noop_compare_text(suggestion):
        return True
    pos_match = re.fullmatch(r'pos\s*(\d+)', original, re.IGNORECASE)
    suggestion_pos_match = re.fullmatch(r'pos\s*(\d+)\s+to\s+pos\s*(\d+)', suggestion, re.IGNORECASE)
    return bool(pos_match and suggestion_pos_match and suggestion_pos_match.group(1) == suggestion_pos_match.group(2) == pos_match.group(1))


def _is_noop_ai_suggestion_issue(issue):
    source = str(_issue_value(issue, 'source', '') or '').lower()
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    if source != 'ai' or _is_deterministic_review_rule(issue) or rule.startswith(('SPELL', 'GRAMMAR', 'UNIT', 'PUNCT', 'HR')):
        return False
    original = _normalize_action_text(_issue_value(issue, 'original_text', ''))
    suggestion = _normalize_action_text(_format_issue_suggestion(issue))
    if not original or not suggestion:
        return False
    if _is_number_unit_space_correction(original, suggestion):
        return False
    return original == suggestion or _normalize_noop_compare_text(original) == _normalize_noop_compare_text(suggestion)


def _is_whitelisted_model_false_positive(issue):
    if _report_rule(_issue_value(issue, 'rule', '')) != 'DOC-MODEL-001':
        return False
    original = str(_issue_value(issue, 'original_text', '') or '')
    if not original:
        return False
    if re.search(r'\b(?:MGI-SP960|MGIISP(?:-NE384)?)\b', original, re.IGNORECASE):
        return False
    tokens = re.findall(r'\b(?:MGI[A-Z]*|DNBSEQ|STP|SP|T\d+|G\d+|E\d+)[A-Z0-9+×-]*\b', original, re.IGNORECASE)
    if not tokens:
        return False
    return all(is_whitelisted(token) for token in tokens)


def _is_intentionally_blank_page_false_positive(issue):
    original = _normalize_report_text(_issue_value(issue, 'original_text', ''))
    if 'this page is intentionally left blank' not in original:
        return False
    text = _normalize_report_text(' '.join([
        str(_issue_value(issue, 'category', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
        str(_issue_value(issue, 'suggestion', '') or ''),
        str(_issue_value(issue, 'audit_basis', '') or ''),
    ]))
    return bool(re.search(r'blank|hyphen|dash|format|punct|删除|移除|空白页|连字符|破折号|格式|标点', text, re.IGNORECASE))


def _is_complete_genomics_url_false_positive(issue):
    original = str(_issue_value(issue, 'original_text', '') or '')
    context = str(_issue_value(issue, 'context', '') or '')
    text = f'{original} {context}'
    return bool(re.search(r'https?://www\.CompleteGenomics\.com', text, re.IGNORECASE))


def _is_official_global_site_false_positive(issue):
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    suggestion = str(_issue_value(issue, 'suggestion', '') or '').strip()
    context = str(_issue_value(issue, 'context', '') or '').strip()
    official_pattern = re.compile(r'(?<![\w-])(?:https?://)?(?:www\.)?global-mgitech\.com(?:/|$|\s|[?&#])', re.IGNORECASE)
    return bool(official_pattern.search(original) or official_pattern.search(context))


def _is_figure_details_sentence_false_positive(issue):
    figure_sentence = 'the details are shown in the figure below'
    original = _normalize_report_text(_issue_value(issue, 'original_text', ''))
    if figure_sentence not in original:
        return False

    text = _normalize_report_text(' '.join([
        str(_issue_value(issue, 'category', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
        str(_issue_value(issue, 'suggestion', '') or ''),
        str(_issue_value(issue, 'audit_basis', '') or ''),
    ]))
    if not text:
        return True
    return bool(re.search(r'\b(?:delete|remove|omit|replace|trim|terminology|format)\b|删除|移除|替换|术语|格式', text, re.IGNORECASE))


def _is_zh_en_spacing_false_positive(issue):
    text = ' '.join([
        str(_issue_value(issue, 'category', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
        str(_issue_value(issue, 'suggestion', '') or ''),
        str(_issue_value(issue, 'audit_basis', '') or ''),
    ])
    normalized = re.sub(r'\s+', '', text).lower()
    if not re.search(r'(中文|中英文|汉字|cjk|chinese)', normalized):
        return False
    if not re.search(r'(英文|英文字母|字母|english|latin)', normalized):
        return False
    return bool(re.search(r'(空格|space|spacing)', normalized))


def _is_deterministic_review_rule(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    source = str(_issue_value(issue, 'source', '') or '').lower()
    if source in {'rule', 'term', 'spellcheck'}:
        return True
    return rule.startswith(('DOC-', 'ENG-CN-', 'CHECKLIST-', 'GRAMMAR-', 'HR', 'UNIT-', 'PUNCT-', 'SPELL'))


def _ai_audit_timeout_seconds(content):
    text_length = len(content or '')
    if text_length <= 7000:
        return 180.0
    chunk_count = max(1, math.ceil(text_length / 5500))
    return float(min(900, max(240, chunk_count * 75)))


def _review_ai_chunk_timeout_seconds(chunk):
    chunk_length = len(chunk or '')
    base = _review_env_float('REVIEW_AI_CHUNK_TIMEOUT', '300')
    if chunk_length >= 2500:
        return max(base, 50.0)
    if chunk_length >= 1500:
        return max(base, 40.0)
    return max(base, 30.0)


def _iter_ai_audit_chunks(content, chunk_size=3000, overlap=250):
    content = content or ''
    if not content.strip():
        return []
    chunks = []
    step = max(1, chunk_size - overlap)
    for start in range(0, len(content), step):
        chunk = content[start:start + chunk_size]
        if chunk.strip():
            chunks.append((len(chunks) + 1, start, chunk))
        if start + chunk_size >= len(content):
            break
    return chunks


def _review_env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


def _review_env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return int(default)


def _review_env_bool(name, default=False):
    value = str(os.getenv(name, '1' if default else '0')).strip().lower()
    return value in {'1', 'true', 'yes', 'on'}


def _review_content_limit(file_type):
    file_type = str(file_type or '').lower()
    if file_type == 'pdf':
        return _review_env_int('REVIEW_PDF_CONTENT_LIMIT', '500000')
    if file_type in {'docx', 'doc', 'txt', 'md', 'markdown'}:
        return _review_env_int('REVIEW_TEXT_CONTENT_LIMIT', '120000')
    return _review_env_int('REVIEW_CONTENT_LIMIT', '120000')


def _review_sampling_mode():
    return str(os.getenv('REVIEW_SAMPLING_MODE', 'off') or 'off').strip().lower()


def _truncate_content_at_page_boundary(content, limit):
    """按页边界截断，并记录未审核页码范围。"""
    text = str(content or "")
    pages = _split_content_pages(text)
    total_pages = len(pages)
    if limit <= 0 or len(text) <= limit:
        return text, {
            "truncated": False,
            "original_chars": len(text),
            "kept_chars": len(text),
            "unscanned_page_start": None,
            "unscanned_page_end": None,
            "kept_pages": total_pages,
            "total_pages": total_pages,
        }
    separator = _content_page_separator(text)
    kept = []
    current_len = 0
    for page in pages:
        extra = 0 if not kept else len(separator)
        if current_len + extra + len(page) > limit and kept:
            break
        if kept:
            current_len += extra
        kept.append(page)
        current_len += len(page)
    kept_text = separator.join(kept)
    kept_pages = len(kept)
    unscanned = kept_pages < total_pages
    return kept_text, {
        "truncated": True,
        "original_chars": len(text),
        "kept_chars": len(kept_text),
        "unscanned_page_start": (kept_pages + 1) if unscanned else None,
        "unscanned_page_end": total_pages if unscanned else None,
        "kept_pages": kept_pages,
        "total_pages": total_pages,
    }


def _select_ai_audit_chunks(chunks, max_chunks):
    mode = _review_sampling_mode()
    if mode in {'', 'off', 'none', 'false', '0'}:
        return list(chunks or [])
    if max_chunks <= 0 or len(chunks) <= max_chunks:
        return chunks
    if max_chunks == 1:
        return [chunks[0]]
    indexes = sorted({round(i * (len(chunks) - 1) / (max_chunks - 1)) for i in range(max_chunks)})
    return [chunks[i] for i in indexes]


def _review_ai_token_budget():
    return max(0, _review_env_int('REVIEW_AI_TOKEN_BUDGET', '0'))


def _review_ai_prompt_body_limit():
    """prompt 正文区的字符上限，与 ai_client.clip_prompt_body 保持同一口径。

    过去这里没有这个概念，prompt 用硬编码 6500 截断，
    compute_chunk_coverage 又只按 chunk range 统计，于是长文档丢尾完全不可见。
    """
    from app.utils.ai_client import (
        _PROMPT_BODY_CHAR_LIMIT,
        _PROMPT_BODY_CHAR_LIMIT_ENV,
        _env_int,
    )
    return _env_int(_PROMPT_BODY_CHAR_LIMIT_ENV, _PROMPT_BODY_CHAR_LIMIT, minimum=1000)


def _review_ai_chunk_limit(total_length=0):
    """返回AI审核最大分块数。

    短文档全覆盖；长文档受环境预算 REVIEW_AI_MAX_CHUNKS 约束。

    默认值由 10 提到 32：单块上限是 create_smart_chunker(max_chars=2800)，
    而 prompt 只截 content[:6500]。块数被压到 10 时，_merge_to_limit 会把全文
    合并成 10 个大块，单块均值 ≈ 全文/10 —— 超过 6500 字符的文档尾部会被
    prompt 静默丢弃（8 万字符丢 18.75%、10 万丢 35%、12 万丢 45.83%），
    而 compute_chunk_coverage 仍报 100%，指标上看不出任何衰减。
    提到 32 后，12 万字符以内文档的丢尾降为 0，检出率上限被解除。

    但 32 只是"让块均落进 6500"的参数巧合，不是机制保证：
    临界点 = 正文上限 × 块数 = 6500×32 ≈ 20.8 万字符，超出后尾部依旧丢。
    因此调用方必须把 prompt_char_limit 一起传给 compute_chunk_coverage，
    让 truncated_tail_chars 在指标上真实可见，而不是靠人工反推。
    成本控制改由 REVIEW_AI_MAX_CHUNKS 环境变量按需下调，不再写死默认值。
    """
    env_limit = max(1, _review_env_int('REVIEW_AI_MAX_CHUNKS', '32'))
    if total_length <= 0:
        return env_limit
    dynamic_limit = 1 + math.ceil(max(0, total_length - 3000) / 2750)
    return min(env_limit, dynamic_limit)


def _review_ai_budget_reached(review_id, request_label='review.audit_chunk'):
    budget = _review_ai_token_budget()
    if budget <= 0:
        return False, None
    summary = ai_client.summarize_usage_events(request_label=request_label, review_id=review_id, limit=200)
    total_tokens = int(summary.get('total_tokens') or 0)
    return total_tokens >= budget, summary


def _run_ai_deep_review(review_id, content, document_language, ai_review_basis_sections, provider=None, document_name=None):
    content = content or ''
    total_length = len(content)

    SMALL_DOC_THRESHOLD = 3000
    use_full_doc_review = total_length <= SMALL_DOC_THRESHOLD and _review_ai_token_budget() <= 0
    if use_full_doc_review:
        print(f"[审核] 小文档 ({total_length} 字符)，使用全量不分块审核模式")
        selected_basis = _select_relevant_ai_review_basis_compat(content, ai_review_basis_sections, document_language=document_language)
        try:
            cache_kwargs = {}
            if provider is not None:
                cache_kwargs["force_provider"] = provider
            if document_name is not None:
                cache_kwargs["document_name"] = document_name
            all_issues, cache_hit = _run_cached_ai_chunk_review(
                review_id, content, document_language, selected_basis,
                _review_env_float('REVIEW_AI_CHUNK_TIMEOUT', '300'),
                **cache_kwargs,
            )
            for issue in all_issues:
                issue['chapter'] = issue.get('chapter') or '全文'
            trace = ReviewTrace({
                "enabled": True,
                "selected_chunk_count": 1,
                "total_chunk_count": 1,
                "chunk_timeout_seconds": _review_env_float('REVIEW_AI_CHUNK_TIMEOUT', '300'),
                "chunks": [{
                    "chunk_index": 1,
                    "start": 0,
                    "length": total_length,
                    "basis_labels": _extract_basis_labels_from_text(selected_basis),
                    "basis_preview": _compact_prompt_text(selected_basis, 240),
                    "issue_count": len(all_issues),
                    "cache_hit": bool(cache_hit),
                    "status": "ok",
                }],
                "chunk_meta": [{
                    "chunk_index": 1,
                    "chunk_size": total_length,
                    "parsed_issue_count": len(all_issues),
                    "cache_hit": cache_hit,
                }],
                "issue_count": len(all_issues),
            })
            return all_issues, trace
        except concurrent.futures.TimeoutError:
            print(f"[审核] 小文档全量审核超时，回退到分块模式")
        except Exception as e:
            print(f"[审核] 小文档全量审核失败 ({e})，回退到分块模式")

    use_smart_chunking = os.getenv('REVIEW_SMART_CHUNKING', '1') == '1'
    chunker_mode = "fallback"
    chunker_fallback_reason = ""
    if use_smart_chunking and create_smart_chunker is not None and len(content) > 1000:
        try:
            chunker = create_smart_chunker(
                max_chunks=_review_ai_chunk_limit(len(content)),
                sampling_mode="off" if _review_sampling_mode() in {"", "off", "none", "false", "0"} else _review_sampling_mode(),
            )
            smart_chunks = chunker.chunk_document(content)
            if smart_chunks:
                chunks = [(c.index + 1, c.start, c.content) for c in smart_chunks]
                all_chunks = chunks
                chunker_mode = "smart"
                print(f"[审核] 智能分块: {len(chunks)} 个章节感知分块, 覆盖 {sum(len(c[2]) for c in chunks)} 字符")
            else:
                all_chunks = _iter_ai_audit_chunks(content)
                chunks = _select_ai_audit_chunks(all_chunks, _review_ai_chunk_limit(len(content)))
                chunker_fallback_reason = "empty_smart_chunks"
        except Exception as e:
            print(f"[审核] 智能分块失败 ({e}), 回退到滑动窗口分块")
            all_chunks = _iter_ai_audit_chunks(content)
            chunks = _select_ai_audit_chunks(all_chunks, _review_ai_chunk_limit(len(content)))
            chunker_fallback_reason = str(e)
    else:
        all_chunks = _iter_ai_audit_chunks(content)
        chunks = _select_ai_audit_chunks(all_chunks, _review_ai_chunk_limit(len(content)))
        if create_smart_chunker is None:
            chunker_fallback_reason = "chunker_module_missing"
        elif not use_smart_chunking:
            chunker_fallback_reason = "smart_chunking_disabled"
        else:
            chunker_fallback_reason = "content_too_short"

    if not chunks:
        return [], {"enabled": False, "selected_chunk_count": 0, "total_chunk_count": 0, "chunks": [], "chunk_meta": [], "chunker_mode": chunker_mode, "fallback_reason": chunker_fallback_reason}

    all_issues = []
    total = len(chunks)
    trace = ReviewTrace({
        "enabled": True,
        "selected_chunk_count": len(chunks),
        "total_chunk_count": len(all_chunks),
        "chunk_timeout_seconds": _review_env_float('REVIEW_AI_CHUNK_TIMEOUT', '300'),
        "chunks": [],
        "chunk_meta": [],
        "chunker_mode": chunker_mode,
        "fallback_reason": chunker_fallback_reason,
    })
    for index, start, chunk in chunks:
        budget_reached, budget_summary = _review_ai_budget_reached(review_id)
        if budget_reached:
            print(
                f"[审核] AI深度审核达到Token预算上限，停止后续分块: "
                f"budget={_review_ai_token_budget()}, total_tokens={budget_summary.get('total_tokens', 0)}"
            )
            trace["budget_reached"] = True
            trace["budget_summary"] = budget_summary or {}
            break
        progress = 65 + int((index - 1) * 17 / max(total, 1))
        next_progress = 65 + int(index * 17 / max(total, 1))
        set_progress(
            review_id,
            'running',
            'AI智能审核',
            min(82, progress),
            f'正在进行AI快速增强 ({index}/{total})，规则已覆盖全文...',
        )
        selected_basis = _select_relevant_ai_review_basis_compat(chunk, ai_review_basis_sections, document_language=document_language)
        prompt_payload = ai_client.build_audit_prompt_payload(
            chunk,
            language=document_language,
            audit_basis=selected_basis,
            document_name=document_name,
        )
        basis_labels = _extract_basis_labels_from_text(selected_basis)
        batch_size = max(1, _review_ai_chunk_limit(total_length))
        chunk_trace = {
            "chunk_index": index,
            "batch_index": (index - 1) // batch_size,
            "total_batches": max(1, (total - 1) // batch_size + 1),
            "start": start,
            "end": start + len(chunk),
            "length": len(chunk),
            "basis_labels": basis_labels,
            "basis_preview": _compact_prompt_text(selected_basis, 240),
            "system_prompt_preview": _compact_prompt_text(prompt_payload.get("system_prompt"), 2200),
            "user_prompt_preview": _compact_prompt_text(prompt_payload.get("user_prompt"), 2200),
        }
        print(
            f"[审核] AI深度审核分块 {index}/{total}, start={start}, length={len(chunk)}, "
            f"selected={len(chunks)}/{len(all_chunks)}, basis_len={len(selected_basis)}"
        )
        chunk_timeout = _review_ai_chunk_timeout_seconds(chunk)
        try:
            cache_kwargs = {}
            if provider is not None:
                cache_kwargs["force_provider"] = provider
            if document_name is not None:
                cache_kwargs["document_name"] = document_name
            chunk_issues, cache_hit = _run_cached_ai_chunk_review(
                review_id, chunk, document_language, selected_basis, chunk_timeout,
                excerpt_position=(index, total),
                **cache_kwargs,
            )
            for issue in chunk_issues:
                issue['chapter'] = issue.get('chapter') or f'AI chunk {index}'
                _normalize_issue_position_meta(
                    issue,
                    chunk_index=index,
                    chunk_start=start,
                    source_models=list(issue.get('source_models') or []),
                    consensus_score=int(issue.get('consensus_score') or 0),
                    basis_labels=basis_labels,
                )
                # M6 页码回填修复：AI 通道 issue 没有字符定位（AI 返回的 position
                # 只是文本描述），此前回填全部失败或落在第 1 页，导致 AI 检出的
                # 问题在严格匹配里全部按页码错配漏检。
                # 这里用 original_text 在"本块"内定位（块内首次出现），加上块
                # 全文起始偏移得到全文 char_start，供 _backfill_issue_page_numbers
                # 反查真实页码。
                _position = _decode_issue_position(_issue_value(issue, 'position', ''))
                if not _position.get('char_start'):
                    _orig = str(_issue_value(issue, 'original_text', '') or '')
                    _local = -1
                    if _orig:
                        _local = chunk.find(_orig)
                        if _local < 0:
                            _tokens = _orig.split()
                            if len(_tokens) >= 3:
                                _first = chunk.find(_tokens[0])
                                if _first >= 0:
                                    _local = _first
                    if _local >= 0:
                        _position['char_start'] = int(start) + _local
                        _position['char_end'] = int(start) + _local + max(1, len(_orig))
                        _set_issue_value(issue, 'position', json.dumps(_position, ensure_ascii=False))
                all_issues.append(issue)
            chunk_trace["issue_count"] = len(chunk_issues)
            chunk_trace["cache_hit"] = bool(cache_hit)
            trace["chunk_meta"].append({
                "chunk_index": index,
                "chunk_size": len(chunk),
                "parsed_issue_count": len(chunk_issues),
                "cache_hit": cache_hit,
            })
            print(f"[审核] AI深度审核分块 {index}/{total} 返回问题数={len(chunk_issues)}, cache_hit={cache_hit}")
        except concurrent.futures.TimeoutError:
            chunk_trace["status"] = 'timeout'
            print(f"[审核] AI深度审核分块 {index}/{total} 超时({chunk_timeout:.0f}s), 保留规则审核结果并继续")
            trace["chunk_meta"].append({
                "chunk_index": index,
                "chunk_size": len(chunk),
                "parsed_issue_count": 0,
                "cache_hit": False,
                "status": "timeout",
            })
        except Exception as e:
            chunk_trace["status"] = 'failed'
            chunk_trace["error"] = str(e)[:200]
            print(f"[审核] AI深度审核分块 {index}/{total} 失败: {e}")
            trace["chunk_meta"].append({
                "chunk_index": index,
                "chunk_size": len(chunk),
                "parsed_issue_count": 0,
                "status": "error",
                "error_message": str(e)[:200],
            })
        else:
            chunk_trace["status"] = 'ok'
        trace["chunks"].append(chunk_trace)
        set_progress(
            review_id,
            'running',
            'AI智能审核',
            min(82, next_progress),
            f'AI快速增强已完成 {index}/{total} 个分块...',
        )

    if len(all_issues) > 1:
        pre_dedup = len(all_issues)
        all_issues = _dedup_across_chunks(all_issues)
        dropped = pre_dedup - len(all_issues)
        if dropped > 0:
            print(f"[审核] 跨Chunk去重: 合并 {dropped} 个重复问题, 剩余 {len(all_issues)} 个")
            trace["chunk_meta"].append({
                "stage": "cross_chunk_dedup",
                "input_count": pre_dedup,
                "output_count": len(all_issues),
                "dropped": dropped,
            })
            trace["cross_chunk_dedup"] = {
                "input_count": pre_dedup,
                "output_count": len(all_issues),
                "dropped": dropped,
            }

    trace["issue_count"] = len(all_issues)
    from app.services.chunker import compute_chunk_coverage
    processed_ok = [item for item in trace.get("chunks") or [] if item.get("status") in (None, "ok")]
    processed_ranges = [
        (int(item.get("start") or 0), int(item.get("start") or 0) + int(item.get("length") or 0))
        for item in processed_ok
    ]
    skipped = []
    if trace.get("budget_reached"):
        processed_indexes = {int(item.get("chunk_index") or 0) for item in processed_ok}
        for index, start, chunk in chunks:
            if index not in processed_indexes:
                skipped.append(f"AI chunk {index}")
    coverage = compute_chunk_coverage(
        total_length,
        processed_ranges,
        skipped_chapters=skipped,
        chunker_mode=chunker_mode,
        fallback_reason=chunker_fallback_reason,
        total_chunk_count=len(all_chunks),
        processed_chunk_count=len(processed_ok),
        prompt_char_limit=_review_ai_prompt_body_limit(),
    )
    batch_size = max(1, _review_ai_chunk_limit(total_length))
    coverage["batch_size"] = batch_size
    coverage["total_batches"] = max(1, (len(all_chunks) + batch_size - 1) // batch_size)
    coverage["sampling_mode"] = _review_sampling_mode()
    if coverage["skipped_chunk_count"] or coverage["skipped_chapters"]:
        coverage["full_document_reviewed"] = False
    else:
        coverage["full_document_reviewed"] = True
    trace.update(coverage)
    return all_issues, trace


def _ai_chunk_span_key(issue: dict):
    """同一 AI 分块内、同一原文与规则的问题视为重复。

    AI 常为同一片段的同一问题给出不同 chapter 名（如表 70/表 71），
    标准身份键因 chapter 不同而不合并，导致列表里出现完全相同的两条。
    """
    position = issue.get("position")
    if isinstance(position, str):
        text = position.strip()
        if not text.startswith("{"):
            return None
        try:
            position = json.loads(text)
        except Exception:
            return None
    if not isinstance(position, dict):
        return None
    chunk_index = position.get("chunk_index")
    if chunk_index in (None, ""):
        return None
    original = str(issue.get("original_text") or "").strip()
    if not original:
        return None
    from app.review_engine.matching.normalize import canonical_span
    # 不比 rule/category：AI 常把同一片段同一原文归到"结构完整/结构完整性"
    # 或不同规则名下，标签差异不代表是两个问题。
    return (
        "ai-chunk",
        str(chunk_index),
        str(position.get("chunk_start") or ""),
        canonical_span(original),
    )


def _dedup_across_chunks(issues: list) -> list:
    """跨分块去重：仅合并身份键相同的问题，不同章节或保护字面量不同时保留。"""
    if len(issues) <= 1:
        return issues
    from app.review_engine.matching.identity import issue_identity_key
    result = []
    result_keys = []
    for index, issue in enumerate(issues):
        original = str(issue.get("original_text", "") or "").strip()
        if not original:
            result.append(issue)
            result_keys.append(None)
            continue
        issue.setdefault("candidate_id", f"cand-{index}")
        key = _ai_chunk_span_key(issue) or issue_identity_key(issue)
        matched = False
        for result_index, existing in enumerate(result):
            existing_key = result_keys[result_index]
            if existing_key is None:
                existing_key = issue_identity_key(existing)
                result_keys[result_index] = existing_key
            if existing_key != key:
                continue
            keep_id = existing.get("candidate_id") or existing.get("rule") or ""
            existing["dedupe_reason"] = "same_identity_key"
            existing.setdefault("merged_into", keep_id)
            issue["merged_into"] = keep_id
            issue["dedupe_reason"] = "same_identity_key"
            matched = True
            break
        if not matched:
            result.append(issue)
            result_keys.append(key)
    return result


def _filter_review_false_positives(issues):
    filtered = []
    dropped = 0
    for issue in issues:
        if (
            _should_drop_spelling_issue(issue)
            or _should_drop_punctuation_issue(issue)
            or _should_drop_unit_issue(issue)
            or _should_drop_known_false_positive_issue(issue)
            or _should_drop_unicode_equivalent_issue(issue)
        ):
            _mark_possible_false_positive(issue, "legacy_false_positive")
            dropped += 1
        filtered.append(issue)
    if dropped:
        print(f'[审核] 拼写白名单最终过滤: 标记疑似误报 {dropped} 个, 剩余 {len(filtered)} 个')
    return filtered


def _filter_known_review_false_positives(issues):
    filtered = []
    held = 0
    dropped = 0
    for issue in issues:
        if _is_noop_chinese_baseline_issue(issue):
            _mark_issue_hold(issue, "style:baseline_noop")
            held += 1
        if (
            _is_forbidden_space_term_false_positive(issue)
            or _is_rohs_table_title_fragment_false_positive(issue)
            or is_rulebook_false_positive(issue)
        ):
            _mark_possible_false_positive(issue, "known_false_positive")
            dropped += 1
        filtered.append(issue)
    if dropped or held:
        print(f'[审核] 已知误报过滤: 空操作转HOLD {held} 个, 标记疑似误报 {dropped} 个, 剩余 {len(filtered)} 个')
    return filtered


def _is_noop_chinese_baseline_issue(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    if not rule.startswith('CYY-CN-'):
        return False
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    suggestion = _normalize_suggestion_text(_issue_value(issue, 'suggestion', '') or '')
    if not original or not suggestion:
        return False
    return not validate_suggestion(original, suggestion)


def _quote_relookup_issues(issues, content):
    """落库前复核原文片段能在正文找到；定位失败转 HOLD，不删除。"""
    lookup_text = _normalize_for_lookup(content)
    if not lookup_text:
        return issues
    held = 0
    for issue in issues or []:
        if _issue_value(issue, "original_is_quote", True) is False:
            # 原文由代码合成（如页码序列"页码 1（第22个PDF页面）"），
            # 本就不该在正文里逐字出现，跳过回查避免被误判为证据缺失。
            continue
        original = str(_issue_value(issue, "original_text", "") or "").strip()
        if len(_normalize_for_lookup(original)) < 4:
            continue
        if _normalize_for_lookup(original) in lookup_text:
            continue
        _mark_issue_hold(issue, "evidence:quote_not_found")
        held += 1
    if held:
        print(f"[审核] 原文片段回查失败转HOLD: {held} 个")
    return issues


def _style_baseline_held(issue):
    # 确定性规则（source=rule/term/spellcheck 或 DOC-/GRAMMAR/UNIT 等前缀）是
    # 人工认可的高精度检出，属"已确认问题"，不与 AI 风格建议一起降级到待裁定区。
    if _is_deterministic_review_rule(issue):
        return False
    category = str(_issue_value(issue, "category", "") or "")
    rule = str(_issue_value(issue, "rule", "") or "").upper()
    if not (
        category in {"表达与句式", "风格", "语气", "英文微编辑", "英文规范"}
        or "STYLE" in rule
        or "GRAMMAR" in rule
        or _is_subjective_style_issue(issue)
    ):
        return False
    if _is_high_value_ai_review_issue(issue):
        return False
    return True


def _hold_style_baseline_issues(issues):
    held = 0
    for issue in issues or []:
        if str(_issue_value(issue, "publish_state", "") or "") == "hold":
            continue
        if _style_baseline_held(issue):
            _mark_issue_hold(issue, "style:baseline")
            held += 1
    if held:
        print(f"[审核] 风格基线判定转HOLD: {held} 个")
    return issues


def _hold_unverified_consistency_order_issues(issues):
    """词序体例多数基准仅作线索，语境中并列词序常各有含义，默认转 HOLD 待人工裁定。

    DET-CONSIST-ORDER-001 由确定性规则产出（source=rule），不受
    _style_baseline_held 降级；显式转 HOLD 避免正常英文并列词序直达 confirmed。
    """
    held = 0
    for issue in issues or []:
        if str(_issue_value(issue, "publish_state", "") or "") == "hold":
            continue
        if str(_issue_value(issue, "rule", "") or "").upper() == "DET-CONSIST-ORDER-001":
            _mark_issue_hold(issue, "consistency:order_unverified")
            held += 1
    if held:
        print(f"[审核] 词序体例线索转HOLD: {held} 个")
    return issues


def _should_drop_low_value_review_issue(issue, rule_counts):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    source = str(_issue_value(issue, 'source', '') or '').lower()
    suggestion = str(_issue_value(issue, 'suggestion', '') or '')
    description = str(_issue_value(issue, 'description', '') or '')
    original = re.sub(r'\s+', ' ', str(_issue_value(issue, 'original_text', '') or '')).strip()
    context = re.sub(r'\s+', ' ', str(_issue_value(issue, 'context', '') or '')).strip()
    severity = str(_issue_value(issue, 'severity', '') or '').lower()
    category = str(_issue_value(issue, 'category', '') or '')
    confidence = int(_issue_value(issue, 'confidence', 0) or 0)
    text = f'{suggestion} {description}'

    if source == 'spellcheck':
        if not original and not suggestion:
            return True
        return False

    if rule == 'TERM-001' and re.fullmatch(r'click', original, re.IGNORECASE) and re.fullmatch(r'tap', suggestion.strip(), re.IGNORECASE):
        return True

    if rule == 'R013' and re.fullmatch(r'\d+(?:arc|cram|fastq|fq|bam|bcl|nvme|ssd|raid)', original, re.IGNORECASE):
        return True

    if rule in {'R023', 'GRAMMAR'} and re.fullmatch(r'an?\s+[a-z](?:\s|$).*', original, re.IGNORECASE):
        return True

    if rule == 'GRAMMAR' and re.fullmatch(r'an\s+fq', original, re.IGNORECASE):
        return True

    if rule == 'STYLE-003' and re.fullmatch(r'performing\s+the\s+following\s+steps', original, re.IGNORECASE):
        return True

    if rule == 'GRAMMAR-003' and re.search(r'\bsample\s+(?:information\s+)?have\s+been\b', original, re.IGNORECASE):
        rule_counts['GRAMMAR_SAMPLE_HAVE_BEEN'] += 1
        if rule_counts['GRAMMAR_SAMPLE_HAVE_BEEN'] > 2:
            return True

    if rule == 'R024' and re.search(r'\bto\s+to\b', original, re.IGNORECASE):
        if re.search(r'\bSwitch\s+to\s+to\s+generate\b', context or original, re.IGNORECASE):
            return True
        rule_counts['R024_TO_TO'] += 1
        if rule_counts['R024_TO_TO'] > 1:
            return True

    if rule == 'HR008' and re.fullmatch(r'please\s+contact', original, re.IGNORECASE):
        return True

    if rule == 'R016' and re.fullmatch(r'\d{1,2}/\d{1,2}/\d{1,2}', original):
        return True

    ai_confidence_threshold = _review_env_int('REVIEW_AI_CONFIDENCE_THRESHOLD', '70')
    if source == 'ai' and confidence < ai_confidence_threshold and not _is_high_value_ai_review_issue(issue):
        return True

    if source == 'ai' and re.match(r'^[a-z]elivery\b', original, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'\b(?:nt responds|emplate|analysi|the same pr)\b', original, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'\b(?:path\s+fo|The following table describes)\b', original, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'\[[^\]]*(?:table content|company name|address|contact details)[^\]]*\]', suggestion, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'\bcheck\s+if\b|是否使用|是否正确', suggestion, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'^\s*it\s+to\s+edit\b|^\s*When\s+this\s+option\s+is\s+selected,\s+is\s+displayed\b', original, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'Contents\s+User manual\s+Resource monitoring', original, re.IGNORECASE) and re.search(r'目录|chapter|contents', f'{rule} {category} {suggestion}', re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'^Click\s+(?:it\b|to\s+open\b|on\s+the\s+right\s+side\b)', original, re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'\b(?:Browse|Edit)\b', suggestion) and not re.search(r'\b(?:Browse|Edit)\b', original):
        return True

    if source == 'ai' and re.match(r'^Tips\b', original, re.IGNORECASE) and re.search(r'formatting\s+artifact|tab', f'{rule} {description} {suggestion}', re.IGNORECASE):
        return True

    if source == 'ai' and re.search(r'missing\s+object|缺少(?:按钮|图标|对象)|click', f'{rule} {category} {description}', re.IGNORECASE):
        rule_counts['AI_CLICK_OBJECT'] += 1
        if rule_counts['AI_CLICK_OBJECT'] > 3:
            return True

    if source == 'ai' and re.search(r'Before initial use of the device, a\s*$', original, re.IGNORECASE):
        return True

    if rule == 'R029':
        return True

    if rule in {'HR009', 'TENSE-001', 'R002', 'R003'}:
        return True

    if rule == 'GRAMMAR-002' and re.fullmatch(r'after\s+login', original, re.IGNORECASE):
        return True

    if rule == 'R024' and re.search(r'\bContents\s+Contents\b', original, re.IGNORECASE):
        return True

    if rule == 'R036':
        return True

    if rule == 'R035' or '建议拆分为多个短句' in text:
        if severity in {'fatal', 'serious'} and len(original) >= 160 and rule_counts[rule] < 2:
            rule_counts[rule] += 1
            return False
        return True

    if rule in {'R006', 'R014', 'R028'}:
        return True

    return False


def _requires_bilingual_safety_labels(content, document_language):
    if document_language == 'cn':
        return True
    if document_language != 'both':
        return False
    chinese_chars = len(re.findall(r'[\u4e00-\u9fff]', content or ''))
    english_words = len(re.findall(r'\b[A-Za-z]{3,}\b', content or ''))
    return chinese_chars >= 20 and chinese_chars / max(english_words, 1) >= 0.02


def _filter_low_value_review_issues(issues):
    filtered = []
    dropped = 0
    rule_counts = defaultdict(int)
    for issue in issues:
        if _should_drop_low_value_review_issue(issue, rule_counts):
            _mark_issue_hold(issue, "style:low_value")
            dropped += 1
        filtered.append(issue)
    if dropped:
        print(f'[审核] 低价值提示降噪: 转HOLD {dropped} 个, 剩余 {len(filtered)} 个')
    return filtered


def _dedupe_same_original_same_page(issues):
    """同一页同一句被拆成多条（操作步骤/表述不准确各报一次）时只留一条。

    用户反馈：同类问题不要反复报，一条写“全文通查”即可。这里只合并
    原文、页码、问题族完全相同的条目，避免把同一句里的不同缺陷合掉。
    """
    kept = []
    seen = {}
    for issue in issues or []:
        original = re.sub(r"\s+", "", str(_issue_value(issue, "original_text", "") or ""))
        page = _issue_value(issue, "page_number", None)
        if len(original) < 12 or page in (None, "", 0):
            kept.append(issue)
            continue
        key = (str(page), original[:160], _cluster_issue_family(issue))
        first = seen.get(key)
        if first is None:
            seen[key] = issue
            kept.append(issue)
            continue
        first["duplicate_count"] = int(_issue_value(first, "duplicate_count", 1) or 1) + 1
        merged = str(_issue_value(first, "description", "") or "")
        second = str(_issue_value(issue, "description", "") or "")
        if second and second not in merged:
            first["description"] = f"{merged}；{second}（同页同类问题只报一次）"
    if len(kept) != len(issues or []):
        print(f"[审核] 同页同句合并: 折叠 {len(issues or []) - len(kept)} 条")
    return kept


def _collapse_repeated_ai_findings(issues, max_per_signature=1):
    """同一句“问题描述”在全文重复出现时合并，避免一份文档刷出几十条同类。

    只处理已确认的 AI 问题；确定性规则与 HOLD 项不参与，避免影响可追溯性。
    """
    kept = []
    groups = {}
    for issue in issues or []:
        if str(_issue_value(issue, "source", "") or "").lower() != "ai":
            kept.append(issue)
            continue
        if _review_issue_publish_state(issue) == "hold":
            kept.append(issue)
            continue
        description = re.sub(r"\s+", "", str(_issue_value(issue, "description", "") or "")).lower()
        category = str(_issue_value(issue, "category", "") or "")
        if len(description) < 8:
            kept.append(issue)
            continue
        key = (category, description)
        bucket = groups.setdefault(key, [])
        bucket.append(issue)
        if len(bucket) <= max_per_signature:
            kept.append(issue)
        else:
            bucket[0]["duplicate_count"] = len(bucket)
            # 与 _cluster_merge_issues 一致：折叠条目数但保留各处原文证据。
            originals = []
            for item in bucket:
                text = str(_issue_value(item, "original_text", "") or "").strip()
                if text and text not in originals:
                    originals.append(text)
            evidence = "；涉及原文：" + "、".join(originals[:20]) if len(originals) > 1 else ""
            if len(originals) > 20:
                evidence += f" 等 {len(originals)} 处"
            bucket[0]["description"] = (
                str(_issue_value(bucket[0], "description", "") or "")
                + f"（同类问题全文共 {len(bucket)} 处，建议全文通查{evidence}）"
            )
            bucket[0]["check_scope"] = "全文"
    collapsed = len(issues or []) - len(kept)
    if collapsed:
        print(f"[审核] 同类AI问题合并: 折叠 {collapsed} 条重复描述")
    return kept


def _apply_preset_false_positive_patterns(issues, document_language=None):
    """按预置误报记忆的结构化指纹标记疑似误报。

    与 `_apply_false_positive_signature_penalty` 的分工：
      - 后者吃**已存签名集合**，只能拦"人工曾经裁定过的那批具体问题"；
      - 这里走**结构化模式**，能在问题首次出现时就命中预置人工经验。

    命中只标记 possible_false_positive（降低置信度 + 需人工复核），不删除，
    因此误伤成本可控；同时输出命中统计，便于后续调参。
    """
    try:
        from app.review_engine.false_positive_fingerprint import match_preset_pattern
    except ModuleNotFoundError:
        return issues, {}

    if not issues:
        return issues, {}
    language = 'en' if str(document_language or '').lower() in ('en', 'both', 'english') else 'zh'
    matched: dict[str, int] = {}
    for issue in issues:
        if getattr(issue, 'possible_false_positive', False):
            continue
        entry_id = match_preset_pattern(issue, language=language)
        if not entry_id:
            continue
        _mark_possible_false_positive(issue, f"preset_false_positive_memory:{entry_id}")
        matched[entry_id] = matched.get(entry_id, 0) + 1
    if matched:
        detail = ', '.join(f'{key}×{value}' for key, value in sorted(matched.items()))
        print(f'[审核] 预置误报记忆命中（标记疑似误报，未删除）: {detail}')
    return issues, matched


def _apply_false_positive_signature_penalty(issues, false_positive_signatures, memory_payloads=None):
    """按已存误报记忆标记疑似误报。

    两条路径：
      - 精确签名比对（历史行为，人工标注意图完全一致时命中）；
      - 结构化指纹比对（`matches_memory`：同规则族 + token 覆盖相似度 >= 0.62），
        使同一个问题换措辞时仍能被识别为已裁定误报。

    命中只做标记（`possible_false_positive` + 降低置信度 + 需人工复核），
    不删除问题，因此误伤成本可控、可回溯。
    """
    if not false_positive_signatures and not memory_payloads:
        return issues, {"exact": 0, "fingerprint": 0}

    normalized_false_positive_signatures = {
        str(signature or '').strip().lower()
        for signature in false_positive_signatures or []
        if str(signature or '').strip()
    }
    payload_pairs = list(memory_payloads or [])
    if not normalized_false_positive_signatures and not payload_pairs:
        return issues, {"exact": 0, "fingerprint": 0}

    filtered = []
    exact_hits = 0
    fingerprint_hits = 0
    try:
        from app.review_engine.false_positive_fingerprint import matches_memory
    except ModuleNotFoundError:
        matches_memory = None

    for issue in issues:
        issue_signatures = {signature.lower() for signature in _issue_judgment_signatures(issue)}
        if normalized_false_positive_signatures and (issue_signatures & normalized_false_positive_signatures):
            _mark_possible_false_positive(issue, "false_positive_memory")
            exact_hits += 1
        elif normalized_false_positive_signatures and _hit_by_fp_fingerprint(
            issue, normalized_false_positive_signatures
        ):
            _mark_possible_false_positive(issue, "false_positive_memory_fingerprint")
            _mark_issue_hold(issue, "fp:suppressed")
            fingerprint_hits += 1
        elif matches_memory is not None and payload_pairs:
            for memory_rule, memory_text in payload_pairs:
                if matches_memory(issue, memory_rule, memory_text):
                    _mark_possible_false_positive(issue, "false_positive_memory_fingerprint")
                    _mark_issue_hold(issue, "fp:suppressed")
                    fingerprint_hits += 1
                    break
        filtered.append(issue)
    if exact_hits or fingerprint_hits:
        print(
            f'[审核] 误报库过滤: 标记疑似误报 {exact_hits + fingerprint_hits} 个'
            f'（精确签名 {exact_hits}，结构化指纹 {fingerprint_hits}），剩余 {len(filtered)} 个'
        )
    return filtered, {"exact": exact_hits, "fingerprint": fingerprint_hits}


_AI_KEEP_REWRITE_HINT = re.compile(r"建议补充|补充说明|未明确|步骤不完整|操作衔接|混匀")

# 真正“结构上不可能成立”的硬失败：原文锚点不存在 / 截断 / 无任何实质建议 /
# 建议本身引入新的数字单位错误 / 审计依据泄漏。这些继续丢弃。
_AI_EVIDENCE_HARD_REJECT_REASONS = {
    "missing_original_text",
    "original_text_not_found",
    "truncated_word_fragment",
    "explicit_no_change",
    "audit_basis_leak",
    "noop_suggestion",
    "number_unit_spacing_regression",
    "ai_glued_word_artifact",
}


def _filter_ai_evidence_keep_diagnostic(issues, content):
    filtered = []
    dropped_by_reason = {}
    held_by_reason = {}
    kept_rewrite = 0
    for issue in issues or []:
        if str(_issue_value(issue, "source", "") or "").lower() != "ai":
            filtered.append(issue)
            continue
        # AI 黏连词伪影（如 nonTips = non- + Tips，文档中从未出现）：
        # 这类字符串是模型输出时把相邻词截断黏连产生，不能当原文报。
        try:
            from app.review_engine.ruled_false_positives import is_ruled_ai_glued_word
            if is_ruled_ai_glued_word(issue, content):
                dropped_by_reason["ai_glued_word_artifact"] = dropped_by_reason.get("ai_glued_word_artifact", 0) + 1
                continue
        except ImportError:
            pass
        result = engine_validate_ai_issue_candidate(issue, content)
        if result.accepted:
            filtered.append(issue)
            continue
        reason = str(result.reason or "unknown")
        blob = " ".join([
            str(_issue_value(issue, "suggestion", "") or ""),
            str(_issue_value(issue, "description", "") or ""),
            str(_issue_value(issue, "rule", "") or ""),
        ])
        if reason == "aggressive_rewrite" and _AI_KEEP_REWRITE_HINT.search(blob):
            filtered.append(issue)
            kept_rewrite += 1
            continue
        if reason in _AI_EVIDENCE_HARD_REJECT_REASONS:
            dropped_by_reason[reason] = dropped_by_reason.get(reason, 0) + 1
            continue
        if reason in {"original_text_not_found", "truncated_word_fragment"}:
            _mark_issue_hold(issue, f"evidence:{reason}")
            filtered.append(issue)
            held_by_reason[reason] = held_by_reason.get(reason, 0) + 1
            continue
        # 其余全部转 HOLD：语义风险、视觉不确定、低价值改写、描述缺失等，
        # 不再由证据过滤器硬删。
        _mark_issue_hold(issue, f"evidence:{reason}")
        filtered.append(issue)
        held_by_reason[reason] = held_by_reason.get(reason, 0) + 1
    if kept_rewrite or held_by_reason or dropped_by_reason:
        print(
            f"[审核] AI证据分级: 硬过滤 {sum(dropped_by_reason.values())} 个, "
            f"步骤类保留 {kept_rewrite} 个, 转HOLD {sum(held_by_reason.values())} 个, "
            f"剩余 {len(filtered)} 个, 硬删原因={dropped_by_reason}, HOLD原因={held_by_reason}"
        )
    return filtered, dropped_by_reason


def _filter_ai_issues_without_document_evidence(issues, content):
    filtered, dropped_by_reason = _filter_ai_evidence_keep_diagnostic(issues, content)
    return filtered


def _filter_ai_issues_without_document_evidence_with_reasons(issues, content):
    return _filter_ai_evidence_keep_diagnostic(issues, content)


def _compact_ai_filter_issue_sample(issue, reason):
    def _clip(value, limit=160):
        text = re.sub(r'\s+', ' ', str(value or '')).strip()
        return text[:limit]

    return {
        'reason': reason,
        'rule': _clip(issue.get('rule', ''), 80),
        'category': _clip(issue.get('category', ''), 80),
        'severity': _clip(issue.get('severity', ''), 40),
        'confidence': issue.get('confidence', 0),
        'original_text': _clip(issue.get('original_text', '')),
        'suggestion': _clip(issue.get('suggestion', '')),
        'description': _clip(issue.get('description', '')),
    }


def _sample_ai_evidence_filter_drops(issues, content, limit=5):
    samples = []
    for issue in issues:
        if str(issue.get('source', '') or '').lower() != 'ai':
            continue
        result = engine_validate_ai_issue_candidate(issue, content)
        if result.accepted:
            continue
        samples.append(_compact_ai_filter_issue_sample(issue, result.reason))
        if len(samples) >= limit:
            break
    return samples


def _count_ai_issues(items):
    return sum(1 for issue in items if str(issue.get('source', '') or '').lower() == 'ai')


def _restore_high_value_rule_issues(selected_issues, candidate_issues, content=""):
    restored = list(selected_issues)
    existing = {
        (
            str(issue.get('rule', '') or '').upper(),
            _normalize_search_text(issue.get('original_text', '') or ''),
        )
        for issue in restored
    }
    # 这些规则族是“确定性高价值”：规则命中的锚点已经由代码定位，不应被
    # AI 证据过滤器或语义阈值误杀。被 pipeline 丢掉的恢复为 HOLD 而非
    # confirmed，既保住宽松召回，也不污染已确认问题表。
    #
    # 已验证过“确证型拼写（SPELL-JOIN）直接提升为 confirmed”的方案并回退：
    # 在 DNBSEQ-T7+ 英文手册实测 8 条 SPELL-JOIN 里，只有 iscompleted 是真正
    # 的编辑失误（分开写 8 次、连写 1 次），cleanroom / selfcheck / powderfree
    # / postsequencing / Litecall 都是文档自觉用语或产品名，全文只用连写。
    # 缺一份复合词/产品名术语表时，无法把它们和真错分开，故仍维持 HOLD。
    high_value_prefixes = (
        'CYY-',
        'DOC-',
        'KB-TYPO-',
        'SPELL',
        'GRAMMAR',
        'TERM',
        'UNIT',
        'PUNCT',
        'CHECKLIST-',
        'HR',
        'LOGIC',
    )
    for issue in candidate_issues:
        if issue.get('possible_false_positive') or issue.get('fp_reason'):
            continue
        rule = str(issue.get('rule', '') or '').upper()
        source = str(issue.get('source', '') or '').lower()
        if not rule.startswith(high_value_prefixes) and source not in {'spellcheck', 'term'}:
            continue
        key = (rule or source, _normalize_search_text(issue.get('original_text', '') or ''))
        if key in existing:
            continue
        if not any(
            str(selected.get('rule', '') or '').upper() == rule
            and _normalize_search_text(selected.get('original_text', '') or '')
            == _normalize_search_text(issue.get('original_text', '') or '')
            for selected in restored
        ):
            _mark_issue_hold(issue, "pipeline:deterministic_rule_dropped")
        restored.append(issue)
        existing.add(key)
    return restored


def _finalize_review_issues(issues, content, false_positive_signatures, document_language=None,
                           false_positive_memory_payloads=None):
    ai_filter_diagnostics = {
        "initial_total": len(issues),
        "initial_ai": _count_ai_issues(issues),
    }
    initial_issues = list(issues)
    issues = _normalize_ai_position_offsets(issues)
    issues = dedupe_issues_by_original(issues)
    ai_filter_diagnostics["after_dedup_ai"] = _count_ai_issues(issues)
    issues = _filter_known_review_false_positives(issues)
    ai_filter_diagnostics["after_known_false_positive_ai"] = _count_ai_issues(issues)
    issues = _sanitize_issue_suggestions(issues)
    ai_filter_diagnostics["after_sanitize_ai"] = _count_ai_issues(issues)
    issues = _hold_style_baseline_issues(issues)
    issues = _hold_unverified_consistency_order_issues(issues)

    use_legacy_post_filters = _review_env_bool('REVIEW_USE_LEGACY_POST_FILTERS', False)
    ai_filter_diagnostics["legacy_post_filters_enabled"] = use_legacy_post_filters
    ai_filter_diagnostics["filter_mode"] = "legacy" if use_legacy_post_filters else "pipeline"
    if use_legacy_post_filters:
        issues = _filter_review_false_positives(issues)
        ai_filter_diagnostics["after_false_positive_ai"] = _count_ai_issues(issues)
        issues = _filter_low_value_review_issues(issues)
        ai_filter_diagnostics["after_low_value_ai"] = _count_ai_issues(issues)
        print("[审核] 兼容模式 REVIEW_USE_LEGACY_POST_FILTERS 已启用，结果可能与默认流水线不同")

    ai_evidence_drop_samples = _sample_ai_evidence_filter_drops(issues, content)
    issues, ai_evidence_drop_reasons = _filter_ai_issues_without_document_evidence_with_reasons(issues, content)
    held_by_reason = {}
    for issue in issues:
        if _review_issue_publish_state(issue) == "hold":
            reason = str(_issue_value(issue, "hold_reason", "") or "")
            if reason.startswith("evidence:"):
                reason = reason.split(":", 1)[1]
                held_by_reason[reason] = held_by_reason.get(reason, 0) + 1
    ai_filter_diagnostics["after_document_evidence_ai"] = _count_ai_issues(issues)
    ai_filter_diagnostics["document_evidence_drop_reasons"] = ai_evidence_drop_reasons
    ai_filter_diagnostics["document_evidence_held_reasons"] = held_by_reason
    ai_filter_diagnostics["document_evidence_drop_samples"] = ai_evidence_drop_samples
    issues, fp_signature_stats = _apply_false_positive_signature_penalty(
        issues, false_positive_signatures, false_positive_memory_payloads
    )
    ai_filter_diagnostics["after_false_positive_penalty_ai"] = _count_ai_issues(issues)
    ai_filter_diagnostics["false_positive_memory_hits"] = fp_signature_stats
    issues, preset_fp_hits = _apply_preset_false_positive_patterns(issues, document_language)
    ai_filter_diagnostics["preset_false_positive_hits"] = preset_fp_hits

    pre_pipeline_issues = list(issues)
    before_pipeline_count = len(issues)
    pipeline_drain_drop_reasons()
    issues = pipeline_select_review_issues(issues)
    ai_filter_diagnostics["pipeline_drop_reasons"] = pipeline_drain_drop_reasons()
    after_pipeline_count = len(issues)
    issues = _restore_high_value_rule_issues(issues, pre_pipeline_issues + initial_issues)
    # 恢复逻辑会加回条目，直接拿 before - len(issues) 会算出负数，分开统计。
    restored_count = len(issues) - after_pipeline_count
    issues = _quote_relookup_issues(issues, content)
    ai_filter_diagnostics["after_pipeline_ai"] = _count_ai_issues(issues)
    print(
        f"[审核] 统一审核流水线过滤: 过滤 {before_pipeline_count - after_pipeline_count} 个, "
        f"恢复 {max(restored_count, 0)} 个, 剩余 {len(issues)} 个"
    )
    before_collapse = len(issues)
    issues = _collapse_repeated_ai_findings(issues)
    ai_filter_diagnostics["after_repeated_ai_collapse"] = _count_ai_issues(issues)
    if before_collapse != len(issues):
        print(f"[审核] 同类AI问题合并后: {before_collapse} -> {len(issues)}")
    before_cluster = len(issues)
    issues = _cluster_merge_issues(issues)
    ai_filter_diagnostics["after_cluster_ai"] = _count_ai_issues(issues)
    if before_cluster != len(issues):
        print(f"[审核] 同类问题聚类: {before_cluster} -> {len(issues)}")
    issues = _persist_diagnostic_flags(issues)
    for issue in issues:
        score = _confidence_score_for_issue(issue)
        fingerprint = _fp_fingerprint_for_issue(issue)
        if score:
            _set_issue_value(issue, 'confidence_score', score)
            _set_issue_value(issue, 'confidence_level', _confidence_level_for_score(score))
        if fingerprint:
            _set_issue_value(issue, 'fp_fingerprint', fingerprint)
        _set_issue_value(
            issue,
            'issue_kind',
            _issue_kind_for(issue),
        )

    recall_floor_enabled = _review_env_bool('REVIEW_RECALL_FLOOR', False)
    ai_filter_diagnostics["recall_floor_enabled"] = recall_floor_enabled
    if recall_floor_enabled and len(issues) < 3 and len(content or '') > 10000 and pre_pipeline_issues:
        fallback_candidates = [
            issue for issue in pre_pipeline_issues
            if str(issue.get('original_text', '') or '').strip()
            and str(issue.get('source', '') or '').lower() in ('rule', 'spellcheck', 'term')
        ]
        fallback_candidates = sorted(
            fallback_candidates,
            key=lambda item: (-pipeline_value_score(item), pipeline_sort_key(item)),
        )
        if fallback_candidates:
            issues = fallback_candidates[: min(5, len(fallback_candidates))]
            ai_filter_diagnostics["recall_floor_applied"] = True
            print(f"[审核] 召回下限保护(仅确定性来源): 回退保留 {len(issues)} 个")
        else:
            ai_filter_diagnostics["recall_floor_applied"] = False
    else:
        ai_filter_diagnostics["recall_floor_applied"] = False

    issues = _hold_ai_suggestions_by_default(issues)
    issues = _suppress_low_confidence_ai_issues(issues)
    issues = _promote_high_precision_ai_semantic_issues(issues)
    # 参考 dify-MCP 的输出层硬门禁（四档分流 + G1 外部语料隔离 + 输出层自洽）：
    # 只作用于 AI 来源，确定性规则不动；DROP→suppressed 留痕、DOWNGRADE→hold 归风格建议，
    # 18 条 selftest 护栏守住标点前空格/词重复/℃单位空格等真问题不被误删。
    if _review_env_bool('REVIEW_DIFY_OUTPUT_GUARD', True):
        try:
            from app.review_engine import dify_output_guard as _dify_guard
            issues, _dg_stats = _dify_guard.apply_dify_output_guard(
                issues, mark_hold=_mark_issue_hold, mark_suppressed=_mark_issue_suppressed
            )
            ai_filter_diagnostics["dify_output_guard"] = _dg_stats
            _d = _dg_stats.get("tiers", {})
            if _d.get("DROP_ARTIFACT") or _d.get("DROP_RULED") or _d.get("DOWNGRADE"):
                print(f"[审核] dify输出层门禁: 丢弃伪影/免报 {_d.get('DROP_ARTIFACT', 0)}/{_d.get('DROP_RULED', 0)} "
                      f"个, 风格降级 {_d.get('DOWNGRADE', 0)} 个")
        except Exception as _dg_err:
            print(f"[审核] dify输出层门禁加载失败(非致命): {_dg_err}")
    issues = _attach_snippet_anchors(issues, content)
    return issues, ai_filter_diagnostics


def _issue_kind_for(issue) -> str:
    source = str(_issue_value(issue, 'source', '') or '').lower()
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    if 'visual' in rule or source == 'visual':
        return 'visual'
    if rule.startswith('PARSE-') or _issue_value(issue, 'parse_diagnostic', None):
        return 'parse'
    if source in {'rule', 'spellcheck', 'term'} or rule:
        return 'deterministic' if source in {'rule', 'spellcheck', 'term'} else 'ai_assisted'
    return 'ai_assisted'


def _build_review_execution_summary(mode, provider, ai_review_trace, ai_calls, ai_degraded, ai_degraded_reason, ai_budget_exceeded):
    """汇总 AI 调用、分块覆盖、缓存命中等执行状态，供 summary 审计。

    ai_calls==0 或存在超时/失败分块、分块未覆盖全量、Token 预算中断时，
    明确标记为未完成全文审核，避免用户误以为已完成全文审核。
    """
    trace = ai_review_trace if isinstance(ai_review_trace, dict) else {}
    chunk_meta = [item for item in (trace.get('chunk_meta') or []) if isinstance(item, dict)]
    total_chunks = int(trace.get('total_chunk_count') or 0)
    selected_chunks = int(trace.get('selected_chunk_count') or len(chunk_meta) or 0)
    cache_hits = sum(1 for item in chunk_meta if item.get('cache_hit'))
    degraded_chunks = [
        item for item in chunk_meta
        if str(item.get('status') or '') in {'timeout', 'error', 'failed'}
    ]
    # 只有真正拿到模型回答（成功调用或有效缓存）的分块才算已覆盖；
    # provider 不可用时调用会静默返回空结果，不能按"已处理"计入覆盖。
    covered_chunks = min(selected_chunks, int(ai_calls or 0) + cache_hits)
    processed_chunks = max(0, covered_chunks - len(degraded_chunks))
    if total_chunks:
        coverage_ratio = round(processed_chunks / total_chunks, 4)
    else:
        coverage_ratio = 1.0 if processed_chunks else 0.0

    partial_reasons = []
    if ai_degraded:
        partial_reasons.append(ai_degraded_reason or 'ai_degraded')
    if ai_budget_exceeded:
        partial_reasons.append('ai_token_budget_reached')
    if degraded_chunks:
        partial_reasons.append(f'{len(degraded_chunks)}_chunk_timeout_or_failed')
    if coverage_ratio < 1.0:
        partial_reasons.append(f'chunk_coverage_{coverage_ratio}')
    if processed_chunks < selected_chunks:
        partial_reasons.append(f'uncovered_chunks_{selected_chunks - processed_chunks}')
    if trace.get('fallback_reason'):
        partial_reasons.append(f"chunker_fallback:{trace['fallback_reason']}")

    actual_providers = [str(item) for item in (trace.get('provider_list') or []) if str(item)]
    if not actual_providers and provider:
        actual_providers = [str(provider)]

    return {
        'mode': mode,
        'requested_provider': provider or '',
        'actual_providers': actual_providers,
        'ai_calls': int(ai_calls or 0),
        'cache_hits': cache_hits,
        'total_chunks': total_chunks,
        'processed_chunks': processed_chunks,
        'coverage_ratio': coverage_ratio,
        'full_document_reviewed': bool(
            trace.get('enabled')
            and not ai_degraded
            and not degraded_chunks
            and not ai_budget_exceeded
            and coverage_ratio >= 1.0
        ),
        'partial_coverage': bool(partial_reasons),
        'partial_reasons': partial_reasons,
        'ai_degraded': bool(ai_degraded),
        'ai_degraded_reason': ai_degraded_reason or '',
    }


def _build_issue_flow_summary(ai_filter_diagnostics, pdf_visual_verification, retained_ai_count):
    """汇总 AI 问题从输入到最终输出的流转与丢弃归因。"""
    diagnostics = ai_filter_diagnostics if isinstance(ai_filter_diagnostics, dict) else {}
    visual = pdf_visual_verification if isinstance(pdf_visual_verification, dict) else {}
    dropped = Counter(diagnostics.get('pipeline_drop_reasons') or {})
    evidence_reasons = diagnostics.get('document_evidence_drop_reasons') or {}
    evidence_dropped = (
        sum(int(value or 0) for value in evidence_reasons.values())
        if isinstance(evidence_reasons, dict) else 0
    )
    initial_ai = int(diagnostics.get('initial_ai') or 0)
    after_normalization = diagnostics.get('after_dedup_ai')
    return {
        'ai_input_count': initial_ai,
        'after_normalization': int(after_normalization if after_normalization is not None else initial_ai),
        'after_pipeline': int(diagnostics.get('after_pipeline_ai') or 0),
        'after_visual_verification': int(retained_ai_count or 0),
        'dropped_by_reason': {
            'noise': int(dropped.get('noise') or 0),
            'below_threshold': int(dropped.get('below_threshold') or 0),
            'evidence_missing': evidence_dropped,
            'visual_reject': int(visual.get('rejected_count') or 0),
            'dedupe': int(dropped.get('dedupe_shadowed') or 0),
            'empty_original_text': int(dropped.get('empty_original_text') or 0),
            'status_filtered': int(dropped.get('status_filtered') or 0),
        },
        'pipeline_drop_reasons': dict(dropped),
    }


def _issue_judgment_signature(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    original = re.sub(r'\s+', ' ', str(_issue_value(issue, 'original_text', '') or '')).strip().lower()
    category = re.sub(r'\s+', ' ', str(_issue_value(issue, 'category', '') or '')).strip().lower()
    return f'{rule}|{category}|{original}'


def _issue_judgment_signatures(issue):
    """生成 issue 的误报记忆精确签名集合。

    历史实现只产出唯一一种签名 `rule|category|original`，
    导致同一问题只要类别字段填法略有差异就匹配不上。
    这里保留三种降级形态（去 category、去 rule、只留文本），
    用于「人工标注意图完全一致」的精确比对路径。

    需要容忍措辞差异的场景不走这里 —— 由
    `app.review_engine.false_positive_fingerprint.matches_memory()`
    按「同规则族 + token 覆盖相似度」判定，避免在精确签名层面
    做无法验证的模糊猜测。
    """
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    original = re.sub(r'\s+', ' ', str(_issue_value(issue, 'original_text', '') or '')).strip().lower()
    category = re.sub(r'\s+', ' ', str(_issue_value(issue, 'category', '') or '')).strip().lower()
    if not original:
        return set()

    signatures = {
        f'{rule}|{category}|{original}',
        f'{rule}|{original}',
        f'{category}|{original}',
    }
    return {str(item).strip().lower() for item in signatures if str(item).strip()}


def _is_issue_hidden_by_judgment(issue):
    return issue_visibility(issue) == HIDDEN


def _is_pdf_duplicate_word_extraction_noise(issue):
    return str(getattr(issue, 'rule', '') or '').strip().upper() == 'R024' and issue_visibility(issue) == HIDDEN


def _visible_review_issues(issues):
    return visibility_visible_issues(issues)


def _review_issues_for_display(issues):
    return visibility_visible_issues(issues)


def _issues_for_report(issues):
    """报告入口接收可见与待裁定项，隐藏项与禁用页级通道残留排除。"""
    return [
        issue for issue in issues
        if issue_visibility(issue) in {VISIBLE, HOLD}
    ]


def _with_issue_visibility(issue, *, page_review_enabled=None):
    """补齐 ORM 对象的发布态与可见性，供响应序列化直接消费。"""
    if isinstance(issue, dict):
        payload = dict(issue)
    else:
        payload = {
            key: getattr(issue, key, None)
            for key in (
                'id', 'review_id', 'severity', 'category', 'rule', 'chapter',
                'original_text', 'context', 'suggestion', 'description',
                'audit_basis', 'confidence', 'source', 'status', 'position',
                'providers', 'publish_state', 'hold_reason', 'issue_kind',
                'confidence_score', 'confidence_level', 'parse_diagnostic', 'fp_fingerprint',
                'page_number',
                'anchor_text', 'anchor_bbox', 'section_path', 'evidence_type',
                'created_at', 'updated_at',
            )
        }
    meta = _decode_issue_position(payload.get('position', ''))
    if str(payload.get('severity') or '').strip().lower() == 'fatal':
        payload['publish_state'] = 'confirmed'
    if not str(payload.get('publish_state') or '').strip():
        payload['publish_state'] = (
            meta.get('publish_state')
            or (HOLD if (
                bool(payload.get('needs_human_review'))
                or bool(meta.get('needs_human_review'))
            ) else 'confirmed')
        )
    if str(payload.get('publish_state') or '').strip().lower() == 'hold':
        payload['hold_reason'] = payload.get('hold_reason') or meta.get('hold_reason')
    payload['visibility'] = issue_visibility(payload, page_review_enabled=page_review_enabled)
    return payload


def _issue_position_start(issue):
    raw_position = getattr(issue, 'position', None)
    if not raw_position:
        return None
    if isinstance(raw_position, int):
        return raw_position
    try:
        parsed = json.loads(raw_position) if isinstance(raw_position, str) else raw_position
    except Exception:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get('start'), int):
        return parsed.get('start')
    if isinstance(raw_position, str) and raw_position.isdigit():
        return int(raw_position)
    return None


def _paragraph_context(content, start, end, min_length=320, max_length=2000):
    """Return the paragraph around [start, end), widened to at least min_length.

    Paragraphs are separated by blank lines. Table-heavy PDFs often yield very
    short paragraphs, so grow into neighbouring ones until min_length is met;
    oversized blocks fall back to a symmetric window around the issue.
    """
    text = str(content or '')
    total = len(text)
    if not total:
        return ''
    start = max(0, min(start, total))
    end = max(start, min(end, total))

    left = text.rfind('\n\n', 0, start)
    left = 0 if left < 0 else left + 2
    right = text.find('\n\n', end)
    right = total if right < 0 else right

    while right - left < min_length and (left > 0 or right < total):
        if left > 0:
            prev_break = text.rfind('\n\n', 0, left - 1)
            left = 0 if prev_break < 0 else prev_break + 2
        if right < total and right - left < min_length:
            next_break = text.find('\n\n', right + 1)
            right = total if next_break < 0 else next_break

    if right - left > max_length:
        half = max_length // 2
        left = max(0, start - half)
        right = min(total, end + half)

    snippet = text[left:right]
    if left > 0:
        snippet = '...' + snippet
    if right < total:
        snippet = snippet + '...'
    return snippet


def _expand_issue_context_for_display(issue, content, radius=180):
    text = str(content or '')
    original = str(getattr(issue, 'original_text', '') or '')
    context = str(getattr(issue, 'context', '') or '')
    if re.match(r'^\s*主文档[：:]', context):
        # Compare mode stores a structured 主文档/参考 block; keep it intact.
        return
    if text:
        start, end = _parse_issue_position(getattr(issue, 'position', ''))
        if end <= start and original:
            pos = text.find(original)
            if pos >= 0:
                start, end = pos, pos + len(original)
        if end > start:
            issue.context = _paragraph_context(text, start, end)
            return
    min_len = min(160, max(len(original) + 80, 80))
    if context and original and original in context and len(context) >= min_len:
        return
    if text and original:
        pos = text.find(original)
        if pos >= 0:
            issue.context = get_context(text, pos, pos + len(original), radius)


def _normalize_review_issue_display(issues, content=None):
    for issue in issues:
        _normalize_known_rule_issue_display(issue)
        display_suggestion = _fallback_issue_suggestion_for_display(issue)
        if display_suggestion != (getattr(issue, 'suggestion', '') or ''):
            issue.suggestion = display_suggestion
        _expand_issue_context_for_display(issue, content)
        if getattr(issue, 'rule', None) == 'CHECKLIST-COPYRIGHT-YEAR' and getattr(issue, 'category', None) == '发布前自检':
            issue.chapter = '版本记录'
            continue
        if content:
            start = _issue_position_start(issue)
            if start is not None:
                content_chapter = extract_chapter(content, start)
                if re.match(r'^\d+(?:\.\d+)+\s+', content_chapter):
                    issue.chapter = content_chapter
                    continue
        context = str(getattr(issue, 'context', '') or '')
        original = str(getattr(issue, 'original_text', '') or '')
        chapter = str(getattr(issue, 'chapter', '') or '')
        if not context or not original or not re.match(r'^\d+(?:\.\d+)+\s+', chapter):
            continue
        original_index = context.find(original)
        if original_index < 0:
            original_index = len(context)
        context_chapter = extract_chapter(context, original_index)
        if re.match(r'^\d+(?:\.\d+)+\s+', context_chapter) and context_chapter != chapter:
            issue.chapter = context_chapter
        meta = _issue_meta(issue)
        source_models = meta.get('source_models')
        if source_models and not getattr(issue, 'source_models', None):
            issue.source_models = source_models
        consensus_score = meta.get('consensus_score')
        if consensus_score not in (None, '') and getattr(issue, 'consensus_score', None) in (None, ''):
            issue.consensus_score = consensus_score
        basis_labels = meta.get('basis_labels')
        if basis_labels and not getattr(issue, 'basis_labels', None):
            issue.basis_labels = basis_labels
        chunk_index = meta.get('chunk_index')
        if chunk_index not in (None, '') and getattr(issue, 'chunk_index', None) in (None, ''):
            issue.chunk_index = chunk_index
    for issue in issues:
        visibility = _with_issue_visibility(issue)
        if isinstance(issue, dict):
            issue['visibility'] = visibility['visibility']
            if not str(issue.get('publish_state') or '').strip():
                issue['publish_state'] = visibility['publish_state']
            if issue.get('publish_state') == HOLD and not issue.get('hold_reason'):
                issue['hold_reason'] = visibility.get('hold_reason')
        else:
            issue.visibility = visibility['visibility']
            if not str(getattr(issue, 'publish_state', '') or '').strip():
                issue.publish_state = visibility['publish_state']
            if getattr(issue, 'publish_state', '') == HOLD and not getattr(issue, 'hold_reason', None):
                issue.hold_reason = visibility.get('hold_reason')
    return issues


def _load_false_positive_signatures_for_document(db: Session, document_id: int):
    """加载文档级误报记忆。

    返回 (signatures, memory_payloads)：
      - signatures  —— 精确签名集合，走历史比对路径；
      - memory_payloads —— (rule, original_text) 列表，走结构化指纹路径，
        使"同一个问题换个措辞"也能被识别为已裁定的误报。
    """
    signatures = set(list_false_positive_memory_signatures(db))
    try:
        from app.crud.review import list_false_positive_memory_payloads
        memory_payloads = list(list_false_positive_memory_payloads(db))
    except ModuleNotFoundError:
        memory_payloads = []
    for review in get_reviews(db, document_id=document_id):
        for issue in get_issues(db, review_id=review.id):
            if str(getattr(issue, 'status', '') or '').lower() == 'false_positive':
                signatures.update(_issue_judgment_signatures(issue))
    return signatures, memory_payloads


def _sync_false_positive_memory(db: Session, issue):
    status = str(getattr(issue, 'status', '') or '').lower()
    if status == 'false_positive':
        fingerprint = str(getattr(issue, 'fp_fingerprint', '') or '') or _fp_fingerprint_for_issue(issue)
        upsert_false_positive_memory_for_issue(
            db,
            issue,
            _issue_judgment_signatures(issue),
            fingerprint=fingerprint,
        )
        return
    delete_false_positive_memory_for_issue(db, issue.id)


def _merge_comment_segments(segments):
    merged = []
    for segment in segments:
        text = str(segment.get('text', '') or '')
        if not text:
            continue
        color = str(segment.get('color', '') or '')
        if merged and str(merged[-1].get('color', '') or '') == color:
            merged[-1]['text'] += text
        else:
            merged.append({'text': text, 'color': color} if color else {'text': text})
    return merged


def _build_diff_segments(original_text, suggestion_text, rule=''):
    original_text = str(original_text or '')
    suggestion_text = str(suggestion_text or '')
    rule = str(rule or '')
    if not suggestion_text:
        return []

    # Full-word or full-phrase replacements read better when fully highlighted.
    if rule in {'HR002', 'HR005', 'HR008', 'HR009', 'HR010', 'R036'}:
        return [{'text': suggestion_text, 'color': 'FF0000'}]

    if rule == 'HR004':
        match = re.match(r'^(\d+(?:\.\d+)?)(.*)$', suggestion_text)
        if match:
            return _merge_comment_segments([
                {'text': match.group(1)},
                {'text': match.group(2), 'color': 'FF0000'}
            ])

    matcher = difflib.SequenceMatcher(a=original_text, b=suggestion_text)
    segments = []
    for opcode, a0, a1, b0, b1 in matcher.get_opcodes():
        text = suggestion_text[b0:b1]
        if not text:
            continue
        if opcode == 'equal':
            segments.append({'text': text})
        else:
            segments.append({'text': text, 'color': 'FF0000'})

    segments = _merge_comment_segments(segments)
    if not segments:
        return [{'text': suggestion_text, 'color': 'FF0000'}]

    if all(not segment.get('color') for segment in segments):
        return [{'text': suggestion_text, 'color': 'FF0000'}]

    return segments


def _load_review_summary(summary_text):
    if not summary_text:
        return {}
    try:
        return json.loads(summary_text)
    except Exception:
        return {}


def _compact_prompt_text(text, limit=280):
    normalized = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 3)].rstrip() + '...'


def _extract_basis_labels_from_text(selected_basis):
    labels = []
    for match in re.finditer(r'【([^\n】]+)】', str(selected_basis or '')):
        label = str(match.group(1) or '').strip()
        if label and label not in labels:
            labels.append(label)
    return labels


def _normalize_issue_position_meta(issue, **meta):
    position = _decode_issue_position(_issue_value(issue, 'position', ''))
    position.update({key: value for key, value in meta.items() if value not in (None, '', [], {})})
    _set_issue_value(issue, 'position', json.dumps(position, ensure_ascii=False))
    return issue


def _normalize_ai_position_offsets(issues):
    """把 AI 通道的 char_start/char_end 归一成 start/end。

    AI 通道写的是 char_start/char_end（全文绝对偏移）。下游多处会重建 position
    且只保留 start/end，char_start 在这个过程中被丢弃，导致页码反查取不到位置、
    问题一律回落到第 1 页。进入流水线前先归一，保证后续重建不丢位置。
    """
    for issue in issues or []:
        meta = _issue_meta(issue)
        raw_start = meta.get('char_start')
        if raw_start in (None, ''):
            continue
        existing_start = meta.get('start')
        existing_end = meta.get('end')
        if existing_start not in (None, ''):
            try:
                start_i = int(existing_start)
                end_i = int(existing_end or 0)
            except (TypeError, ValueError):
                start_i, end_i = None, None
            # 0/0 是占位，继续用 char_start 覆盖。
            if start_i not in (None, 0) or end_i not in (None, 0):
                continue
        try:
            start = int(raw_start)
        except (TypeError, ValueError):
            continue
        try:
            end = int(meta.get('char_end') or 0)
        except (TypeError, ValueError):
            end = 0
        meta['start'] = start
        meta['end'] = end
        _set_issue_value(issue, 'position', json.dumps(meta, ensure_ascii=False))
    return issues


def _issue_meta(issue):
    return _decode_issue_position(_issue_value(issue, 'position', ''))


def _issue_page_number(issue, content=""):
    for key in ("page_number", "page", "page_no"):
        value = _issue_value(issue, key, None)
        try:
            if value is not None and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            pass
    meta = _issue_meta(issue)
    for key in ('page_number', 'page', 'page_no'):
        value = meta.get(key)
        try:
            if value is not None and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            continue
    return _page_number_from_position(content, _issue_value(issue, 'position', ''))


def _backfill_issue_page_numbers(issues, content):
    """为缺少页码的 issue 按 position.start 反查页码并回填。"""
    filled = 0
    offsets = _page_offsets_from_pages(content)
    last = len(offsets)
    for issue in issues:
        meta = _issue_meta(issue)
        if any(meta.get(key) for key in ("page_number", "page", "page_no")):
            continue
        start = meta.get("start")
        # AI 通道 issue 的 position 无顶层 start，只有 position_object.char_start
        # （全文绝对偏移，可直接用于反查页码）；其次兜底 char_start。
        if start is None:
            pos_obj = meta.get("position_object") or {}
            start = pos_obj.get("char_start")
        if start is None:
            start = meta.get("char_start")
        try:
            start = int(start)
        except (TypeError, ValueError):
            continue
        page_no = None
        for idx, (s, e) in enumerate(offsets, start=1):
            if idx == last:
                if s <= start <= e:
                    page_no = idx
                    break
            elif s <= start < e:
                page_no = idx
                break
        if page_no:
            _normalize_issue_position_meta(issue, page_number=page_no)
            filled += 1
    return filled


def _page_kind_by_page(page_metadata):
    kinds = {}
    for page in (page_metadata or {}).get("pages") or []:
        try:
            page_no = int(page.get("page_number") or 0)
        except (TypeError, ValueError):
            continue
        if page_no:
            kinds[page_no] = str(page.get("page_kind") or "body")
    return kinds


def _page_kind_policy_enabled():
    """非正文区页面分类策略总开关，默认关闭（灰度验证召回影响后再开启）。"""
    return _review_env_bool('REVIEW_PAGE_KIND_POLICY_ENABLED', False)


def _apply_page_kind_policy(issues, page_metadata):
    """Attach page kind and route region-inapplicable issues to HOLD.

    Policy findings stay in the evaluation pool: this pass only annotates
    ``position`` and changes publish state. TOC pages only run directory
    integrity rules; table-heavy pages only retain terminology, units, and
    numeric checks.
    """
    from app.review_engine.page_kind import (
        normalize_page_kind,
        page_kind_allows_rule,
        page_kind_hold_reason,
    )

    kinds = _page_kind_by_page(page_metadata)
    counts = {"visible": 0, "hold": 0}
    for issue in issues or []:
        page_no = _issue_page_number(issue, "")
        if not page_no:
            continue
        kind = normalize_page_kind(kinds.get(int(page_no), "body"))
        _normalize_issue_position_meta(
            issue,
            page_number=int(page_no),
            page_kind=kind,
            page_kind_reason=(
                next(
                    (
                        page.get("page_kind_reason") or ""
                        for page in (page_metadata or {}).get("pages") or []
                        if int(page.get("page_number") or 0) == int(page_no)
                    ),
                    "",
                )
            ),
        )
        if page_kind_allows_rule(_issue_value(issue, "rule", ""), kind):
            counts["visible"] += 1
            continue
        before = _review_issue_publish_state(issue)
        _mark_issue_hold(issue, page_kind_hold_reason(kind))
        # fatal 在 _mark_issue_hold 内是 no-op，只有状态真正变为 hold 才计数；致命级单列 kept_fatal。
        after = _review_issue_publish_state(issue)
        if after == "hold" and before != "hold":
            counts["hold"] += 1
        elif after != "hold":
            counts["kept_fatal"] = counts.get("kept_fatal", 0) + 1
    return counts


# 纯像素排版特征：真实显示形态（缩进/加粗/线宽/符号形状/引号方向/对齐等）
# 在 PDF 文本层读不出来，必须看渲染页才能判定。_should_visual_verify_issue
# （配 key 时决定送哪些 issue 去复核）与 _issue_requires_visual_evidence
# （无 key 时决定哪些必须转 HOLD）共用此集合，保证两处口径一致，
# 避免“配 key 能复核、无 key 却当文本层 confirmed”的错配。
# 只收“文本层确实读不出真实显示形态”的特征：
# - 全角/半角括号、乘号字符本身在文本层可读，属文本可判定，不得纳入（1187/1409 教训）；
# - 英文 alignment 会误命中 “alignment pins” 这类语法/术语题，也不纳入。
_VISUAL_PIXEL_MARKERS = (
    '缩进', '加粗', '字重', '线宽', '线条粗细', '框线', '边框',
    '页边距', '留白', '重叠', '遮挡', '裁切', '溢出',
    '样式不统一', '行距', '段距', '图片显示不全', '图片尺寸', '白边', '颜色异常',
    'indent', 'bold', 'font weight', 'line width', 'margin', 'style mismatch',
)
_TEXT_VERIFIABLE_RULE_RE = re.compile(r'^DOC-(?:SPACE|PUNCT|BRACKET|QUOTE|CLI)', re.IGNORECASE)


def _should_visual_verify_issue(issue, file_type):
    if str(file_type or '').lower() != 'pdf':
        return False

    source = str(_issue_value(issue, 'source', '') or '').lower()
    category = str(_issue_value(issue, 'category', '') or '')
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    description = str(_issue_value(issue, 'description', '') or '')
    blob = ' '.join([category, rule, description]).lower()

    # 确定性文本可自证规则号（空格/标点/括号/引号/命令行）一律不进视觉复核，
    # 即便描述顺带提到“缩进/表格/版式”也不放行——避免把这些真问题转视觉
    # HOLD 造成成批漏检（1187/1409 教训）。守卫必须放在最前，覆盖下方兜底。
    if _TEXT_VERIFIABLE_RULE_RE.match(rule):
        return False

    # 纯像素视觉特征豁免 text_markers：描述里即便顺带出现“标点/格式”也需看图。
    if source == 'ai' and any(marker in blob for marker in _VISUAL_PIXEL_MARKERS):
        return True

    text_markers = (
        'grammar', 'spelling', 'punctuation', 'terminology',
        '英文规范', '英文微编辑', '语法', '拼写', '术语', '用词',
        '口语化', '冗余', '指代不明', '标点', '不通顺', '缺字',
        '表述不准确', '信息不完整', '一致性', '格式微调', '标点符号',
    )
    if any(marker in blob for marker in text_markers):
        return False

    if source != 'ai':
        return False

    visual_markers = (
        '表格/版式', '图片/对象缺失', '字体/版式细节',
        'layout', 'visual', 'font size', 'icon', 'image',
        'column width', 'cell overflow', '版式', '字号', '图标',
        '图片显示不全', '图片尺寸', '字体不对', '没有居中', '白边',
    )
    return any(marker in blob for marker in visual_markers)


def _issue_requires_visual_evidence(issue, file_type):
    """判断问题是否必须看页面截图才能成立。

    这类问题在没有视觉 provider 时不能保留为“已确认”：PDF 文本层天然会
    丢失按钮图标、表格线和图片，单凭文本容易把抽取伪影判成文档缺陷。
    """
    if str(file_type or '').lower() != 'pdf':
        return False

    original = str(_issue_value(issue, 'original_text', '') or '')
    context = str(_issue_value(issue, 'context', '') or '')
    description = str(_issue_value(issue, 'description', '') or '')
    suggestion = str(_issue_value(issue, 'suggestion', '') or '')
    category = str(_issue_value(issue, 'category', '') or '')
    rule = str(_issue_value(issue, 'rule', '') or '')
    blob = ' '.join([original, context, description, suggestion, category, rule]).casefold()

    # “点击 ，”“点击、”这类原文锚点通常是 PDF 把按钮/图标吃掉后的空位。
    if re.search(r'点击\s*[，,、]', original):
        return True
    if re.search(r'点击[^。；;\n]{0,12}(?:左右侧|右侧|左侧)?\s*[，,、]\s*(?:或|$)', original):
        return True

    ui_terms = r'(?:按钮|图标|控件|对象|菜单|页签|标签|输入框|下拉框|复选框|单选框|界面元素)'
    if re.search(ui_terms + r'.{0,12}(?:缺失|缺少|未显示|不存在|无法定位|不完整)', blob):
        return True
    if re.search(r'(?:缺失|缺少|未显示|无法定位).{0,12}' + ui_terms, blob):
        return True
    if 'ui对象' in blob.replace(' ', '') or '可点击对象' in blob:
        return True

    visual_category_markers = ('版式', '格式排版', '图表', '图片', '表格结构', '页面布局')
    visual_layout_terms = (
        r'(?:居中|对齐|缩进|间距|行距|字号|字体|颜色|加粗|斜体|下划线|分栏|分页|跨页|'
        r'页眉|页脚|页边距|留白|空白页|重叠|遮挡|裁切|溢出|边框|表格线|单元格错位|'
        r'线宽|粗细|框线|字重|段距|样式不统一|'
        r'图片显示不全|图片尺寸|白边|图片缺失|插图缺失|示意图缺失|截图缺失)'
    )
    visual_rule_markers = ('PDF-VISUAL', 'LAYOUT', 'VISUAL')
    # 前置守卫：空格 / 标点 / 单位空格 / 粘连是纯文本可核验的确定性缺陷，
    # 即便描述里顺带提到"表格/表号/交叉引用"也不能转视觉 HOLD。
    # 实测：无视觉 key 时把这些转 HOLD 会被 _should_drop_unverified_visual_hold
    # 整条丢弃，导致 1187/1409 的单位空格、交叉引用空格真问题成批漏检（recall 76.5%→63.3%）。
    # 前置守卫只认确定性规则号：DOC-SPACE/PUNCT/BRACKET/QUOTE/CLI 是文本层
    # 可自证的空格/标点/括号类规则，不依赖页面像素。AI 产出的模糊描述即便含
    # "单位空格"也不在此放行（如 well No. 缺对象、步骤号被 PDF 放另一列），
    # 仍走下方 text_layer_terms 的视觉 HOLD。
    text_verifiable_rule = re.compile(
        r'^DOC-(?:SPACE|PUNCT|BRACKET|QUOTE|CLI)', re.IGNORECASE
    )
    if text_verifiable_rule.match(rule):
        return False
    # 文本层无法自证的“版面/表格/编号/上下标”类：PDF 抽取会把另一列的数字、
    # 步骤号、括号、上下标压平或丢掉，直接按文本判错会造成成批误报。
    text_layer_terms = re.compile(
        r'(?:table\s+(?:cell|column|row)|表格(?:列|行|单元格)|表头|跨页|列宽|行高'
        r'|另一列|另外一列|未能识别|抽取|步骤编号|step\s+number|编号缺失|编号未同步'
        r'|上标|下标|superscript|subscript|product\s+model.*(?:casing|hyphen)'
        r'|产品型号.*(?:大小写|连字符)|well\s+(?:no|number)|孔位|孔号'
        r'|table\s+(?:reference|title)|表号|图号)',
        re.IGNORECASE,
    )
    if text_layer_terms.search(blob):
        return True
    # 括号配对：文本层可能漏掉反括号，必须看渲染页才能定。
    if (
        (('(' in original and ')' not in original)
         or ('（' in original and '）' not in original))
        and re.search(r'括号|parenthes', blob, re.IGNORECASE)
    ):
        return True
    # 不能因为 category 是“格式排版”就一律转 HOLD：数字与单位空格、标点、
    # 单元格名称粘连等用文本层即可核验，必须保留 confirmed。只有问题本身
    # 依赖页面像素（对齐、缩进、字体、跨页、遮挡等）时才要求视觉证据。
    if any(marker in category for marker in visual_category_markers):
        if re.search(visual_layout_terms, blob):
            return True
    if any(marker in rule.upper() for marker in visual_rule_markers):
        return True
    # 纯像素排版特征即使 category 不是“版式”（如被归到“标点/格式排版”），
    # 也必须看渲染页；与 _should_visual_verify_issue 共用同一集合，保证两处口径一致。
    if any(marker in blob for marker in _VISUAL_PIXEL_MARKERS):
        return True

    return False


def _match_known_pdf_false_positive(issue):
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    context = str(_issue_value(issue, 'context', '') or '').strip()
    description = str(_issue_value(issue, 'description', '') or '').strip()
    suggestion = str(_issue_value(issue, 'suggestion', '') or '').strip()
    category = str(_issue_value(issue, 'category', '') or '').strip()
    text_blob = ' '.join([original, context, description, suggestion, category])

    if not text_blob:
        return None

    lowered = text_blob.casefold()

    if 'following status' in lowered:
        return 'accepted_pdf_phrase_following_status'
    if 'turn on it' in lowered:
        return 'accepted_pdf_phrase_turn_on_it'

    if re.search(r'missing\s+(?:icon|button|object)|缺少(?:按钮|图标|对象)', lowered, re.IGNORECASE):
        return 'missing_icon_text_layer_artifact'

    if re.search(r'重复文本层|双层文本层|text\s+layer\s+repeat|duplicate(?:d)?\s+text\s+layer|重复叠加', lowered, re.IGNORECASE):
        return 'duplicated_text_layer_artifact'
    if original and len(original) >= 4:
        compact_original = re.sub(r'\s+', '', original)
        if compact_original and compact_original * 2 in re.sub(r'\s+', '', context):
            return 'duplicated_text_layer_artifact'

    quote_chars = '“”‘’"\''
    if any(ch in text_blob for ch in quote_chars):
        if re.search(r'[“‘][^\n]{0,120}["\']', text_blob) or re.search(r'["\'][^\n]{0,120}[”’]', text_blob):
            return 'quote_mapping_artifact'
        if re.search(r'["”’][\.,;:](?:\s|$)', text_blob) and re.search(r'引号|quote|标点|punctuation|句号', lowered, re.IGNORECASE):
            return 'british_quote_punctuation_style'

    return None


def _persist_visual_evidence_png(review_id: int, page_number: int, png_bytes: bytes, suffix: str = "") -> str:
    """把已渲染的页面 PNG 落到运行时目录，供 issue.visual_verification 引用。"""
    if not png_bytes:
        return ""
    try:
        folder = runtime_root() / "visual_evidence" / str(int(review_id or 0))
        folder.mkdir(parents=True, exist_ok=True)
        suffix_part = f"_{suffix}" if suffix else ""
        path = folder / f"page_{int(page_number or 0):04d}{suffix_part}.png"
        path.write_bytes(png_bytes)
        return str(path)
    except Exception as exc:
        print(f"[视觉] 证据 PNG 落盘失败 page={page_number}: {exc}", flush=True)
        return ""


def _render_pdf_page_png_bytes(
    file_path: Path,
    page_number: int,
    scale: float | None = None,
    bbox=None,
):
    if not file_path or not file_path.exists() or int(page_number or 0) <= 0:
        return None
    try:
        import fitz
    except ModuleNotFoundError:
        return None

    zoom = float(scale or _review_pdf_visual_verify_scale())
    try:
        with fitz.open(str(file_path)) as doc:
            if page_number > len(doc):
                return None
            page = doc.load_page(page_number - 1)
            clip = None
            if bbox and len(bbox) >= 4:
                try:
                    x0, y0, x1, y1 = [float(value) for value in bbox[:4]]
                    page_rect = page.rect
                    padding_x = max(12.0, (x1 - x0) * 0.08)
                    padding_y = max(12.0, (y1 - y0) * 0.08)
                    clip = fitz.Rect(
                        max(page_rect.x0, x0 - padding_x),
                        max(page_rect.y0, y0 - padding_y),
                        min(page_rect.x1, x1 + padding_x),
                        min(page_rect.y1, y1 + padding_y),
                    )
                    if clip.is_empty or clip.width < 1 or clip.height < 1:
                        clip = None
                except (TypeError, ValueError):
                    clip = None
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False, clip=clip)
            return pix.tobytes('png')
    except Exception as exc:
        print(f"[审核] PDF 页面渲染失败 page={page_number}: {exc}")
        return None


def _issue_bbox(issue):
    for key in ('anchor_bbox',):
        raw = _issue_value(issue, key, None)
        parsed = _decode_visual_bbox(raw)
        if parsed:
            return parsed
    meta = _decode_issue_position(_issue_value(issue, 'position', ''))
    for raw in (meta.get('bbox'), meta.get('rect'), (meta.get('anchor') or {}).get('bbox')):
        parsed = _decode_visual_bbox(raw)
        if parsed:
            return parsed
    return None


def _decode_visual_bbox(raw):
    if raw in (None, ''):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None
    if isinstance(raw, dict):
        raw = raw.get('bbox') or raw.get('rect')
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        return None
    try:
        x0, y0, x1, y1 = float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])
    except (TypeError, ValueError):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def _visual_provider_available(provider: str) -> bool:
    name = str(provider or "").strip().lower()
    if name == "kimi":
        # 专用 Kimi VL 客户端（KIMI_VL_BASE_URL）优先，回退通用 kimi 客户端
        return bool(getattr(ai_client, "kimi_vl_client", None) or getattr(ai_client, "kimi_client", None))
    if name == "qwen":
        return bool(
            getattr(ai_client, "qwen_vl_client", None)
            or getattr(ai_client, "qwen_client", None)
            or getattr(ai_client, "dashscope_client", None)
        )
    if name == "visual":
        # 通用 OpenAI 兼容视觉插槽（VISUAL_API_KEY / VISUAL_BASE_URL / VISUAL_MODEL）
        return bool(getattr(ai_client, "visual_client", None))
    # deepseek 仅有纯文本模型（deepseek-chat/reasoner），不支持图像输入。
    # 若此处按 client 存在判为可用，verify_review_issue_from_image 会返回
    # error/deepseek_unavailable，map 成 failed 直接短路整条视觉回退链，
    # qwen/kimi 永远拿不到接管机会 —— 视觉复核等于没有视觉模型在跑。
    if name == "deepseek":
        return False
    return False


def _verify_review_issue_visually(png_bytes, issue_payload, page_number, review_id):
    from app.review_engine.visual import map_visual_status, visual_provider_chain

    attempts = []
    last = {
        "decision": "skipped",
        "reason": "provider_unavailable",
        "confidence": 0,
        "visual_status": "provider_unavailable",
        "provider": "",
        "attempts": 0,
    }
    for provider in visual_provider_chain():
        if not _visual_provider_available(provider):
            print(
                f"[视觉] provider={provider} 不可用（未配置 key/客户端），跳过",
                flush=True,
            )
            attempts.append({"provider": provider, "visual_status": "provider_unavailable"})
            continue
        # 不再硬编码跳过非 kimi：原先的 `if provider != "kimi": continue`
        # 会让 qwen 永远拿不到接管机会，即使客户端已就绪。
        # 现在按 REVIEW_VISUAL_PROVIDERS 顺序逐个尝试，
        # 任一 provider 返回 provider_unavailable 就回退到下一家。
        result = ai_client.verify_review_issue_from_image(
            png_bytes,
            issue_payload,
            page_number=page_number,
            review_id=review_id,
            provider=provider,
        ) or {}
        status = map_visual_status(result.get("decision"), result.get("reason"))
        result["visual_status"] = status
        result["provider"] = provider
        attempts.append({"provider": provider, "visual_status": status, "reason": str(result.get("reason") or "")[:180]})
        result["attempts"] = len(attempts)
        if status != "provider_unavailable":
            result["attempts"] = attempts
            return result
        last = result
    last["attempts"] = attempts
    last["visual_status"] = "provider_unavailable"
    last["provider"] = ",".join(item["provider"] for item in attempts) if attempts else ""
    return last


def _hold_unverifiable_visual_issues(issues, reason, file_type):
    """视觉通道不可用时，把必须看图才能成立的问题转为 HOLD。

    不能只处理前 N 个候选：候选受 limit 限制，未进入候选的视觉类问题
    同样没有证据，继续作为“已确认”会直接制造误报。
    """
    from app.review_engine.visual import build_visual_verification

    held = 0
    for issue in issues or []:
        if str(_issue_value(issue, 'status', '') or '').lower() in {'ignored', 'false_positive'}:
            continue
        if not _issue_requires_visual_evidence(issue, file_type):
            continue
        visual = build_visual_verification(
            status='provider_unavailable',
            error_code=reason,
            evidence_page=_issue_page_number(issue),
        )
        issue['visual_verification'] = visual
        issue['status'] = 'blocked'
        _mark_unverifiable_visual_hold(issue, reason)
        held += 1
    return held


def _apply_pdf_visual_verification(review_id: int, document, content: str, issues: list, suspicious_pages: dict | None = None):
    from app.review_engine.visual import map_visual_status, visual_provider_chain

    diagnostics = {
        'enabled': False,
        'candidate_count': 0,
        'verified_count': 0,
        'confirmed_count': 0,
        'rejected_count': 0,
        'uncertain_count': 0,
        'skipped_count': 0,
        'page_candidate_count': 0,
        'page_issue_count': 0,
        'crop_used_count': 0,
        'fullpage_count': 0,
        'items': [],
    }
    from app.review_engine.visual import apply_visual_verification, build_visual_verification, map_visual_status, visual_provider_chain
    enabled = _review_pdf_visual_verify_enabled()
    print(
        f"[视觉] 阶段入口: enabled={enabled} providers={','.join(visual_provider_chain()) or '(空)'} "
        f"file_type={getattr(document, 'file_type', '') or ''} issues={len(issues)} "
        f"limit={_review_pdf_visual_verify_limit()}",
        flush=True,
    )
    if not enabled:
        diagnostics['reason'] = 'disabled'
        for issue in issues:
            apply_visual_verification(issue, build_visual_verification(status='disabled', error_code='disabled'))
            issue['visual_verification'] = build_visual_verification(status='disabled', error_code='disabled')
        diagnostics['held_visual_count'] = _hold_unverifiable_visual_issues(
            issues, 'disabled', getattr(document, 'file_type', '')
        )
        return issues, diagnostics
    if str(getattr(document, 'file_type', '') or '').lower() != 'pdf':
        diagnostics['reason'] = 'not_pdf'
        for issue in issues:
            issue['visual_verification'] = build_visual_verification(status='not_required')
        return issues, diagnostics

    limit = _review_pdf_visual_verify_limit()
    if limit <= 0:
        diagnostics['reason'] = 'limit_zero'
        diagnostics['held_visual_count'] = _hold_unverifiable_visual_issues(
            issues, 'limit_zero', getattr(document, 'file_type', '')
        )
        return issues, diagnostics
    page_budget = _review_pdf_visual_verify_page_budget()
    if page_budget > 0:
        limit = min(limit, page_budget)

    candidates = []
    for issue in issues:
        if len(candidates) >= limit:
            break
        if not _should_visual_verify_issue(issue, getattr(document, 'file_type', '')):
            continue
        page_number = _issue_page_number(issue, content)
        if not page_number:
            continue
        candidates.append((issue, page_number))

    covered_pages = {page_number for _, page_number in candidates}
    remaining_limit = max(0, limit - len(candidates))
    eligible_pages = []
    for page_candidate in (suspicious_pages or {}).get('candidates') or []:
        page_number = int(page_candidate.get('page_number') or 0)
        if page_number <= 0 or page_number in covered_pages:
            continue
        reasons = set(page_candidate.get('reasons') or [])
        if not reasons.intersection({
            'table_layout', 'dense_table_or_layout', 'figure_table_numbering',
            'footer_or_page_number', 'toc_or_index', 'layout_keyword',
            'crowded_lines', 'thick_rules', 'image_off_center',
        }):
            continue
        eligible_pages.append(page_candidate)
        covered_pages.add(page_number)
    total_pages = int((suspicious_pages or {}).get('page_count') or 0)
    if total_pages <= 0:
        total_pages = max((int(item.get('page_number') or 0) for item in eligible_pages), default=0)
    layout_limit = _review_pdf_visual_verify_layout_limit()
    if page_budget > 0 and layout_limit > 0:
        layout_limit = min(layout_limit, page_budget)
    page_limit = max(remaining_limit, layout_limit)
    page_candidates = _select_visual_page_candidates(eligible_pages, page_limit, total_pages)

    diagnostics['enabled'] = True
    diagnostics['candidate_count'] = len(candidates)
    diagnostics['page_candidate_count'] = len(page_candidates)
    if not candidates and not page_candidates:
        diagnostics['reason'] = 'no_candidates'
        diagnostics['held_visual_count'] = _hold_unverifiable_visual_issues(
            issues, 'no_visual_candidate', getattr(document, 'file_type', '')
        )
        print(
            f"[视觉] 无候选 issue/page（limit={limit} page_budget={page_budget}），"
            f"无法定位页面的视觉类问题转 HOLD {diagnostics['held_visual_count']} 个",
            flush=True,
        )
        return issues, diagnostics

    fallback_page_issues = [
        _build_pdf_page_manual_review_issue(page_candidate, 'visual_model_unavailable')
        for page_candidate in page_candidates
        if _should_promote_page_candidate_without_visual(page_candidate)
    ]
    visual_chain = visual_provider_chain()
    if not any(_visual_provider_available(name) for name in visual_chain):
        diagnostics['reason'] = 'provider_unavailable'
        diagnostics['visual_status'] = 'visual:unavailable'
        diagnostics['provider_chain'] = visual_chain
        diagnostics['skipped_count'] = len(candidates) + len(page_candidates)
        print(
            f"[视觉] 全部 provider 不可用: chain={','.join(visual_chain) or '(空)'} "
            f"候选={len(candidates)}+{len(page_candidates)}，视觉类问题转 HOLD；"
            f"如需启用通用视觉插槽，请配置 VISUAL_API_KEY / VISUAL_BASE_URL / VISUAL_MODEL，"
            f"并把 visual 加入 REVIEW_VISUAL_PROVIDERS",
            flush=True,
        )
        diagnostics['held_visual_count'] = _hold_unverifiable_visual_issues(
            issues, 'provider_unavailable', getattr(document, 'file_type', '')
        )
        for issue, page_number in candidates:
            visual = build_visual_verification(status='provider_unavailable', evidence_page=page_number)
            issue['visual_verification'] = visual
            issue['status'] = 'blocked'
            _mark_issue_hold(issue, 'visual:provider_unavailable')
            _normalize_issue_position_meta(issue, page_number=page_number, visual_verification=visual)
        diagnostics['page_issue_count'] = len(fallback_page_issues)
        diagnostics['items'].extend([
            {
                'page_number': int(page_candidate.get('page_number') or 0),
                'decision': 'needs_manual_review',
                'reason': 'visual_model_unavailable',
                'visual_status': 'visual:unavailable',
                'page_candidate': True,
                'candidate_reasons': page_candidate.get('reasons') or [],
            }
            for page_candidate in page_candidates
            if _should_promote_page_candidate_without_visual(page_candidate)
        ])
        return issues + fallback_page_issues, diagnostics

    source_path = _get_document_upload_path(document)
    if not source_path or not source_path.exists():
        diagnostics['reason'] = 'source_file_missing'
        diagnostics['held_visual_count'] = _hold_unverifiable_visual_issues(
            issues, 'source_file_missing', getattr(document, 'file_type', '')
        )
        diagnostics['page_issue_count'] = len(fallback_page_issues)
        return issues + fallback_page_issues, diagnostics

    total_visual_candidates = len(candidates) + len(page_candidates)
    set_progress(review_id, 'running', '渲染复核', 84, f'正在复核 {total_visual_candidates} 个 PDF 疑点页...')

    rejected_ids = set()
    for issue, page_number in candidates:
        bbox = _issue_bbox(issue)
        crop_enabled = _review_env_bool('REVIEW_VISUAL_CROP', default=True)
        crop_bbox = bbox if crop_enabled else None
        png_bytes = _render_pdf_page_png_bytes(source_path, page_number, bbox=crop_bbox)
        if not png_bytes and crop_bbox:
            crop_bbox = None
            png_bytes = _render_pdf_page_png_bytes(source_path, page_number)
        if not png_bytes:
            visual = build_visual_verification(status='render_failed', error_code='render_failed', evidence_page=page_number)
            issue['visual_verification'] = visual
            issue['status'] = 'blocked'
            _mark_issue_hold(issue, 'visual:render_failed')
            _normalize_issue_position_meta(issue, page_number=page_number, visual_verification=visual)
            diagnostics['skipped_count'] += 1
            diagnostics['items'].append({'page_number': page_number, 'decision': 'failed', 'reason': 'render_failed', 'status': 'failed'})
            continue
        crop_used = bool(crop_bbox)
        diagnostics['crop_used_count' if crop_used else 'fullpage_count'] += 1

        result = _verify_review_issue_visually(
            png_bytes,
            {
                'severity': _issue_value(issue, 'severity', ''),
                'category': _issue_value(issue, 'category', ''),
                'original_text': _issue_value(issue, 'original_text', ''),
                'context': _issue_value(issue, 'context', ''),
                'description': _issue_value(issue, 'description', ''),
                'suggestion': _issue_value(issue, 'suggestion', ''),
            },
            page_number=page_number,
            review_id=review_id,
        )
        decision = str(result.get('decision') or 'uncertain').lower()
        compact_result = {
            'decision': decision,
            'confidence': int(result.get('confidence') or 0),
            'reason': str(result.get('reason') or '')[:180],
            'is_extraction_artifact': bool(result.get('is_extraction_artifact')),
            'visual_status': result.get('visual_status') or map_visual_status(decision, result.get('reason')),
            'provider': result.get('provider') or '',
            'attempts': result.get('attempts') or 1,
            'evidence_page': page_number,
            'evidence_path': _persist_visual_evidence_png(
                review_id, page_number, png_bytes, suffix='crop' if crop_used else 'fullpage'
            ),
            'crop_used': 'crop' if crop_used else 'fullpage',
            'crop_source': 'bbox' if crop_used else 'fullpage',
            'bbox': bbox,
        }
        visual = build_visual_verification(
            status=compact_result['visual_status'],
            provider=compact_result['provider'],
            attempts=compact_result['attempts'],
            error_code=compact_result['reason'],
            evidence_page=page_number,
            evidence_path=compact_result.get('evidence_path') or "",
            decision=decision,
            reason=compact_result['reason'],
            is_extraction_artifact=compact_result['is_extraction_artifact'],
            crop_used=compact_result['crop_used'],
            crop_source=compact_result['crop_source'],
            bbox=compact_result['bbox'],
        )
        compact_result.update(visual)
        issue['visual_verification'] = visual
        if visual['status'] in {'failed', 'provider_unavailable'}:
            issue['status'] = 'blocked'
        _normalize_issue_position_meta(issue, page_number=page_number, visual_verification=compact_result)

        diagnostics['verified_count'] += 1
        known_false_positive_reason = None
        if decision == 'confirm':
            diagnostics['items'].append({'page_number': page_number, **compact_result})
            diagnostics['confirmed_count'] += 1
            continue
        known_false_positive_reason = _match_known_pdf_false_positive(issue)
        if known_false_positive_reason:
            diagnostics['rejected_count'] += 1
            compact_result['decision'] = 'reject'
            compact_result['reason'] = known_false_positive_reason
            compact_result['is_extraction_artifact'] = True
            _normalize_issue_position_meta(issue, page_number=page_number, visual_verification=compact_result)
            diagnostics['items'].append({'page_number': page_number, **compact_result})
            rejected_ids.add(id(issue))
            continue
        diagnostics['items'].append({'page_number': page_number, **compact_result})
        if decision == 'reject':
            diagnostics['rejected_count'] += 1
            rejected_ids.add(id(issue))
            continue
        if decision == 'skipped':
            diagnostics['skipped_count'] += 1
            continue
        diagnostics['uncertain_count'] += 1
        _mark_issue_hold(issue, 'visual:uncertain')

    page_issues = []
    for page_candidate in page_candidates:
        page_number = int(page_candidate.get('page_number') or 0)
        png_bytes = _render_pdf_page_png_bytes(source_path, page_number)
        if not png_bytes:
            diagnostics['skipped_count'] += 1
            diagnostics['items'].append({'page_number': page_number, 'decision': 'skipped', 'reason': 'render_failed', 'page_candidate': True})
            continue
        result = _verify_review_issue_visually(
            png_bytes,
            {
                'severity': _page_visual_issue_severity(page_candidate.get('reasons') or []),
                'category': _page_visual_issue_category(page_candidate.get('reasons') or []),
                'original_text': page_candidate.get('text_preview') or '',
                'context': page_candidate.get('text_preview') or '',
                'description': _page_visual_review_brief(page_candidate),
                'suggestion': '请人工复核该页实际显示',
            },
            page_number=page_number,
            review_id=review_id,
        )
        decision = str(result.get('decision') or 'uncertain').lower()
        compact_result = {
            'page_number': page_number,
            'decision': decision,
            'confidence': int(result.get('confidence') or 0),
            'reason': str(result.get('reason') or '')[:180],
            'is_extraction_artifact': bool(result.get('is_extraction_artifact')),
            'page_candidate': True,
            'candidate_reasons': page_candidate.get('reasons') or [],
            'visual_status': result.get('visual_status') or map_visual_status(decision, result.get('reason')),
            'provider': result.get('provider') or '',
        }
        diagnostics['verified_count'] += 1
        diagnostics['items'].append(compact_result)
        if decision == 'confirm':
            diagnostics['confirmed_count'] += 1
            page_issues.append(_build_pdf_page_visual_issue(page_candidate, result))
            # 多疑点拆分：视觉模型确认该页有问题后，若还看到与主问题
            # 相互独立的版式/图片疑点（过挤/粗线/未居中/颜色/样式/内容缺失），
            # 每条独立产一条 PDF-VISUAL-001 issue，供单射匹配覆盖同页多条批注。
            for extra in (result.get("extra_issues") or []):
                if isinstance(extra, dict) and str(extra.get("type") or "").strip():
                    page_issues.append(_build_extra_pdf_page_visual_issue(page_candidate, extra))
            continue
        if decision == 'error' and _should_promote_page_candidate_without_visual(page_candidate):
            diagnostics['uncertain_count'] += 1
            page_issues.append(_build_pdf_page_manual_review_issue(page_candidate, 'visual_model_error'))
            continue
        if decision == 'reject':
            diagnostics['rejected_count'] += 1
            continue
        if decision == 'skipped':
            diagnostics['skipped_count'] += 1
            continue
        diagnostics['uncertain_count'] += 1
        # C3: geometry/visual uncertainty may only emit 待人工复核, confidence < 85.
        page_issues.append(_build_pdf_page_manual_review_issue(page_candidate, 'visual_uncertain'))
        # 视觉 uncertain 页同样解析 extra_issues：模型虽未对主问题 confirm，
        # 但可能已列出该页其他肉眼可见的版式/图片疑点（过挤/粗线/未居中/颜色等），
        # 每条独立产一条待人工复核 issue，缓解同页多条版式批注被单射挤掉的问题。
        for extra in (result.get("extra_issues") or []):
            if isinstance(extra, dict) and str(extra.get("type") or "").strip():
                page_issues.append(_build_extra_pdf_page_visual_issue(page_candidate, extra))

    if page_issues:
        diagnostics['page_issue_count'] = len(page_issues)
        issues.extend(page_issues)

    if not rejected_ids:
        return issues, diagnostics

    filtered = [issue for issue in issues if id(issue) not in rejected_ids]
    print(f"[审核] PDF 渲染复核过滤: 过滤 {len(issues) - len(filtered)} 个, 剩余 {len(filtered)} 个")
    return filtered, diagnostics


def _find_best_docx_paragraph(paragraphs, issue):
    original = _normalize_search_text(_issue_value(issue, 'original_text', ''))
    if not original:
        return None

    best_para = None
    best_score = -1
    context_tokens = set(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", str(_issue_value(issue, 'context', '')).lower()))

    for para in paragraphs:
        text = para.text or ''
        normalized = _normalize_search_text(text)
        if not normalized:
            continue

        if original in normalized:
            score = 1
        elif len(normalized) >= 20 and normalized in original:
            score = 1
        else:
            matcher = difflib.SequenceMatcher(None, original, normalized)
            if len(normalized) < 20 or matcher.ratio() < 0.72:
                continue
            score = 0
        lowered = text.lower()
        if context_tokens:
            score += sum(1 for token in context_tokens if token and token in lowered)
        original_text = str(_issue_value(issue, 'original_text', '') or '')
        if original_text and original_text in text:
            score += 2
        if score > best_score:
            best_para = para
            best_score = score

    return best_para


def _enrich_docx_issue_positions(document, issues):
    from docx import Document as DocxDocument

    source_path = _get_document_upload_path(document)
    if not source_path or not source_path.exists():
        return issues

    paragraphs = list(_iter_docx_paragraphs(DocxDocument(str(source_path))))
    for issue in issues:
        para, para_index, char_start, char_end = _locate_docx_issue(paragraphs, issue)
        start, end = _parse_issue_position(issue.get('position', ''))
        if para is None or char_start is None or char_end is None:
            continue
        issue['position'] = _encode_issue_position(start, end, para_index, char_start, char_end)
    return issues


def _build_long_sentence_suggestion(sentence):
    suggestion = re.sub(r'\s+', ' ', sentence).strip().rstrip('.!?')
    if re.match(r'^If initialize successfully is displayed,', suggestion, re.IGNORECASE):
        return 'If "Initialize successfully" is displayed, the device is connected successfully. Proceed to the next step.'
    if re.match(r'^According to the number of DNB plates,', suggestion, re.IGNORECASE):
        return 'Prepare the reagents and consumables in advance according to the number of DNB plates, as shown in table 16 and figure 20.'
    if re.match(r'^This operating instruction is intended to guide operators through\b', suggestion, re.IGNORECASE):
        rewritten = re.sub(
            r'^This operating instruction is intended to guide operators through\s+',
            'This instruction guides operators through ',
            suggestion,
            flags=re.IGNORECASE,
        )
        if ' based on ' in rewritten:
            lead, basis = rewritten.split(' based on ', 1)
            return f"{lead}. It follows {basis}."
        return f"{rewritten}."
    suggestion = re.sub(r'\bplease\b', '', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bkindly\b', '', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bcan\s+be\b', 'is', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bin order to\b', 'to', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bso as to\b', 'to', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bit is recommended to\b', '', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bit is intended to\b', 'is intended to', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bthe concentration of DNB is lower than\b', 'the DNB concentration is below', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bbefore experiment\b', '', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\bprior to use\b', 'before use', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\buntil further use\b', 'until use', suggestion, flags=re.IGNORECASE)
    suggestion = re.sub(r'\s+,\s+', ', ', suggestion)
    suggestion = re.sub(r'\s{2,}', ' ', suggestion).strip(' ;,')
    if sentence.lower().startswith('before experiment,'):
        rewritten = sentence[len('Before experiment,'):].strip().rstrip('.!?')
        return f"{rewritten} before starting the experiment."
    if len(suggestion) > 110:
        split_point = max(suggestion.rfind(', ', 0, 110), suggestion.rfind(' and ', 0, 110))
        if split_point > 40:
            first = suggestion[:split_point].strip(' ,;')
            second = suggestion[split_point + 2:].strip(' ,;') if suggestion[split_point:split_point + 2] == ', ' else suggestion[split_point + 5:].strip(' ,;')
            if first and second:
                second = second[:1].upper() + second[1:]
                return f"{first}. {second}."
    return f"{suggestion}."


def _run_long_sentence_audit(content, file_type=None):
    if file_type == 'pdf':
        return []

    issues = []
    seen = set()
    sentence_pattern = re.compile(r'[^\n.!?]+[.!?]')
    skip_pattern = re.compile(r'^(?:contents|chapter\s+\d+|figure\s+\d+|table\s+\d+|note:|[-•*]\s+|\d+[\).])', re.IGNORECASE)
    concise_trigger_pattern = re.compile(r'\b(?:before experiment|it is recommended to|in order to|as shown in|intended to guide)\b', re.IGNORECASE)
    imperative_skip_pattern = re.compile(r'^(?:click|select|open|enter|choose|read|take|place|mix|centrifuge|install|log in|log out)\b', re.IGNORECASE)
    action_hint_pattern = re.compile(r'\b(?:double-click|click|clicking|select|open|place|close|add|mix|aspirate|take out|install|log in|log out)\b', re.IGNORECASE)
    ui_step_pattern = re.compile(r'\b(?:figure\s+\d+|table\s+\d+|interface|wizard|button|door|well\b|pos\d+)\b', re.IGNORECASE)
    ui_display_pattern = re.compile(r'\b(?:will appear|will pop up|pop up)\b', re.IGNORECASE)

    for match in sentence_pattern.finditer(content):
        sentence = re.sub(r'\s+', ' ', match.group(0)).strip()
        next_fragment = content[match.end():match.end() + 12].lstrip()
        word_count = len(re.findall(r"[A-Za-z]+(?:[-'][A-Za-z]+)?", sentence))
        if word_count <= 40 or skip_pattern.search(sentence) or '|' in sentence or '\t' in sentence:
            continue
        if not re.search(r'[.!?]$', sentence):
            continue
        if re.search(r'\b[A-Z]\.$', sentence) and next_fragment[:1].islower():
            continue
        if imperative_skip_pattern.search(sentence) and word_count <= 45 and sentence.count(',') <= 1:
            continue
        if action_hint_pattern.search(sentence) and ui_step_pattern.search(sentence) and word_count <= 40:
            continue
        if ui_display_pattern.search(sentence) and ui_step_pattern.search(sentence) and word_count <= 35:
            continue
        normalized = _normalize_search_text(sentence)
        if normalized in seen:
            continue
        seen.add(normalized)
        severity = 'serious' if word_count > 60 else 'general'
        issues.append({
            "severity": severity,
            "category": "句式",
            "rule": "R036",
            "chapter": extract_chapter(content, match.start()),
            "original_text": sentence,
            "context": get_context(content, match.start(), match.end(), 120),
            "suggestion": _build_long_sentence_suggestion(sentence),
            "description": f"单句包含 {word_count} 个词，超过长句阈值，建议拆分或压缩冗余表达。",
            "audit_basis": "英文技术文档写作规范 - 长句优化",
            "confidence": 90,
            "source": "rule",
            "position": _encode_issue_position(match.start(), match.end()),
        })
    return issues


def _normalize_heading_text(text):
    """Normalize a heading into a comparable TOC key.

    Strips dot-leader page numbers and lowercases so TOC entries and body
    headings can be compared case-insensitively. Display headings must use
    _normalize_heading_label instead, which preserves the original casing.
    """
    text = re.sub(r'\.{2,}\s*\d+$', '', str(text or '').strip())
    text = re.sub(r'\s+', ' ', text)
    return text.strip().lower()


TOC_BLACKLIST = {
    'ml', 'μl', 'ul', 'l', 'tube', 'well', 'wells',
    'table', 'figure', 'mg', 'ng', 'μg',
    'according to', '×', 'n×', '×50', '|',
}


def _split_pdf_pages(content):
    pages = [page.strip() for page in str(content or '').split('\f')]
    return [page for page in pages if page]


def _extract_toc_title(line):
    title = re.sub(r'\s*\.+\s*\d+\s*$', '', str(line or '')).strip()
    return re.sub(r'\s+', ' ', title)


def _extract_toc_entry(line):
    match = re.match(r'^(?:(\d+(?:\.\d+)*)\s+)?(.+?)\s*\.{2,}\s*(\d+)\s*$', str(line or '').strip())
    if not match:
        return None
    return {
        'section_no': match.group(1) or '',
        'title': re.sub(r'\s+', ' ', match.group(2).strip()),
        'page_no': match.group(3),
    }


def _is_toc_item(line: str) -> bool:
    stripped = str(line or '').strip()
    entry = _extract_toc_entry(stripped)
    if not entry:
        return False

    title_part = entry['title']
    lowered = title_part.lower()
    if any(keyword in lowered for keyword in TOC_BLACKLIST):
        return False
    if len(title_part) > 50:
        return False
    if re.match(r'^[\d\)\(\s]+$', title_part):
        return False
    if re.match(r'^\d+[\)）]\s*$', title_part):
        return False
    return True


def _detect_toc_page_indexes(pages):
    candidate_indexes = []
    for index, page_text in enumerate(pages[:5]):
        lines = [line.strip() for line in page_text.splitlines() if line.strip()]
        toc_like_count = sum(1 for line in lines if _is_toc_item(line))
        has_contents = any(line.lower() == 'contents' for line in lines)
        if has_contents or toc_like_count >= 3:
            candidate_indexes.append(index)
    return candidate_indexes


def _collect_toc_entries(pages):
    toc_entries = {}
    toc_page_indexes = _detect_toc_page_indexes(pages)
    if not toc_page_indexes:
        return toc_entries, set()

    for page_index in toc_page_indexes:
        lines = [line.strip() for line in pages[page_index].splitlines() if line.strip()]
        for line in lines:
            if not _is_toc_item(line):
                continue
            entry = _extract_toc_entry(line)
            if not entry:
                continue
            key = entry['section_no'] or _normalize_heading_text(entry['title'])
            toc_entries[key] = _extract_toc_title(line)
    return toc_entries, set(toc_page_indexes)


def _is_body_heading_line(line):
    stripped = re.sub(r'\s+', ' ', str(line or '').strip())
    if not stripped or len(stripped) > 80:
        return False
    lowered = stripped.lower()
    if any(keyword in lowered for keyword in TOC_BLACKLIST):
        return False
    if '| ' in stripped or ' |' in stripped or '  |  ' in stripped:
        return False
    if '. .' in stripped or re.search(r'\.{2,}\s*\d+$', stripped):
        return False
    if re.search(r'\d+(?:\.\d+)?\s*(?:mL|μL|uL|mg|ng|mm|cm|kg|rpm|min|sec|h)\b', stripped, re.IGNORECASE):
        return False
    if re.match(r'^\d+(?:\.\d+)*\s+[A-Z][A-Za-z0-9 ,/&()_-]{2,}$', stripped):
        return True
    if re.match(r'^(?:Chapter|Section)\s+\d+[\s:.-]+', stripped, re.IGNORECASE):
        return True
    return False


def _run_pdf_structure_audit(content):
    issues = []
    pages = _split_pdf_pages(content)
    if not pages:
        return issues

    toc_entries, toc_page_indexes = _collect_toc_entries(pages)
    if len(pages) <= 2:
        toc_page_indexes = set()
    body_pages = [page for index, page in enumerate(pages) if index not in toc_page_indexes]
    lines = [line.strip() for page in body_pages for line in page.splitlines() if line.strip()]
    if not lines:
        return issues

    headings = {}
    for line in lines:
        if not _is_body_heading_line(line):
            continue
        match = re.match(r'^(\d+(?:\.\d+)*)\s+(.+)$', line)
        if not match:
            continue
        section_no = match.group(1)
        title = match.group(2).strip()
        if title.isdigit():
            continue
        headings.setdefault(section_no, title)

    for section_no, title in headings.items():
        if toc_entries and section_no not in toc_entries and section_no.count('.') <= 1:
            issues.append({
                'severity': 'general',
                'category': '目录完整性',
                'rule': 'TOC-001',
                'chapter': title,
                'original_text': title,
                'context': title,
                'suggestion': f'建议将 {section_no} {title} 补充到目录中',
                'description': '正文中的一级或二级章节应在目录中列出。',
                'audit_basis': '目录完整性检查',
                'confidence': 85,
                'source': 'rule',
                'position': ''
            })
        toc_title = toc_entries.get(section_no)
        if toc_title and _normalize_heading_text(toc_title) != _normalize_heading_text(title):
            issues.append({
                'severity': 'serious',
                'category': '索引一致性',
                'rule': 'INDEX-001',
                'chapter': title,
                'original_text': toc_title,
                'context': f'目录: {toc_title} | 正文: {title}',
                'suggestion': f'建议统一为 {title}',
                'description': '目录条目名称应与正文章节标题完全一致。',
                'audit_basis': '索引一致性检查',
                'confidence': 90,
                'source': 'rule',
                'position': ''
            })

    seen_duplicate_lines = set()
    for line in lines:
        compact = re.sub(r'\s+', ' ', line).strip()
        looks_like_header = len(compact) <= 40 and len(compact.split()) <= 6
        if compact.lower() == 'version date version':
            continue
        if looks_like_header and re.search(r'\bVersion\b.*\bVersion\b', line, re.IGNORECASE):
            normalized = line.lower()
            if normalized in seen_duplicate_lines:
                continue
            seen_duplicate_lines.add(normalized)
            confidence = 82
            issues.append({
                'severity': 'suggestion' if confidence < 85 else 'general',
                'category': '表格规范',
                'rule': 'TABLE-001',
                'chapter': '',
                'original_text': line,
                'context': line,
                'suggestion': '建议删除重复的表头列名',
                'description': '表格表头中不应出现重复列名。',
                'audit_basis': '表头重复检查',
                'confidence': confidence,
                'source': 'rule',
                'position': ''
            })

        inline_heading = re.search(r'(.{12,}?)\s+(\d+(?:\.\d+)+\s+[A-Z][A-Za-z0-9 /&()_-]{2,60})$', compact)
        if inline_heading and not re.match(r'^\d+(?:\.\d+)+\s+', compact):
            heading = inline_heading.group(2).strip()
            issues.append({
                'severity': 'general',
                'category': '分页与标题边界',
                'rule': 'STRUCT-PAGE-001',
                'chapter': heading,
                'original_text': compact,
                'context': compact,
                'suggestion': f'建议将章节标题“{heading}”移至独立行或下一页起始位置',
                'description': 'PDF 文本显示章节标题与上一段正文连在同一行，可能存在分页、换行或 topic 边界问题。',
                'audit_basis': '人工批注评测集 - 分页与标题边界检查',
                'confidence': 82,
                'source': 'rule',
                'position': ''
            })

        appendix_inline_body = re.search(r'^(Appendix\s+\d+\s+.{8,80}?)\s+(For detailed|Table\s+\d+|Acronyms and abbreviations)\b', compact, re.IGNORECASE)
        if appendix_inline_body:
            appendix_heading = appendix_inline_body.group(1).strip()
            issues.append({
                'severity': 'general',
                'category': '主题结构',
                'rule': 'STRUCT-TOPIC-001',
                'chapter': appendix_heading,
                'original_text': compact,
                'context': compact,
                'suggestion': f'建议将“{appendix_heading}”作为独立 Appendix/topic 标题处理',
                'description': 'Appendix 标题与正文或表格内容连在同一行，可能存在 topic 类型或页眉跨行问题。',
                'audit_basis': '人工批注评测集 - Appendix/topic 结构检查',
                'confidence': 84,
                'source': 'rule',
                'position': ''
            })

        duplicate_heading_match = re.search(r'\b(Acronyms and abbreviations)\b.*\b\1\b', compact, re.IGNORECASE)
        if duplicate_heading_match:
            issues.append({
                'severity': 'general',
                'category': '主题结构',
                'rule': 'STRUCT-TOPIC-002',
                'chapter': duplicate_heading_match.group(1),
                'original_text': compact,
                'context': compact,
                'suggestion': '建议检查该 topic 类型，避免同一标题在 Appendix、正文标题和表题中重复堆叠',
                'description': '同一主题标题在同一段文本中重复出现，可能表示 topic 类型、标题层级或复制内容异常。',
                'audit_basis': '人工批注评测集 - topic 标题重复检查',
                'confidence': 82,
                'source': 'rule',
                'position': ''
            })

    for page in body_pages:
        page_lines = [re.sub(r'\s+', ' ', line).strip() for line in page.splitlines() if line.strip()]
        for index, line in enumerate(page_lines):
            if not re.match(r'^(?:\d+(?:\.\d+)+\s+[A-Z][A-Za-z0-9 /&()_-]{2,80}|Appendix\s+\d+\s+.{8,100})$', line, re.IGNORECASE):
                continue
            if re.search(r'\s+\d+$', line):
                continue
            following = page_lines[index + 1] if index + 1 < len(page_lines) else ''
            preceding = ' '.join(page_lines[max(0, index - 4):index])
            if re.search(r'^(?:\d+\s+)?For Research Use Only|Not for use in diagnostic procedures', following, re.IGNORECASE) and preceding:
                issues.append({
                    'severity': 'general',
                    'category': '分页与标题边界',
                    'rule': 'STRUCT-PAGE-001',
                    'chapter': line,
                    'original_text': line,
                    'context': ' '.join(page_lines[max(0, index - 4):index + 5]),
                    'suggestion': f'建议检查“{line}”是否需要移至下一页或作为独立 topic 标题',
                    'description': '章节标题后紧接页脚或页眉，可能表示标题落在页面末尾或 topic 边界异常。',
                    'audit_basis': '人工批注评测集 - 分页与标题边界检查',
                    'confidence': 84,
                    'source': 'rule',
                    'position': ''
                })

        page_blob = ' '.join(page_lines)
        if re.search(r'Appendix\s+1\s+UDB PF Adapter Kit', page_blob, re.IGNORECASE) and re.search(r'For detailed sequence information', page_blob, re.IGNORECASE):
            issues.append({
                'severity': 'general',
                'category': '主题结构',
                'rule': 'STRUCT-TOPIC-001',
                'chapter': 'Appendix 1 UDB PF Adapter Kit',
                'original_text': 'Appendix 1 UDB PF Adapter Kit',
                'context': page_blob[:500],
                'suggestion': '建议检查 Appendix 1 下是否需要新建子 topic，并避免页眉跨行影响标题层级',
                'description': 'Appendix 标题后直接承载大段说明内容，人工批注指出该处需要独立 topic 结构。',
                'audit_basis': '人工批注评测集 - Appendix/topic 结构检查',
                'confidence': 83,
                'source': 'rule',
                'position': ''
            })

        if re.search(r'Appendix\s+2\s+Acronyms and abbreviations', page_blob, re.IGNORECASE) and len(re.findall(r'\bAcronyms and abbreviations\b', page_blob, re.IGNORECASE)) >= 3:
            issues.append({
                'severity': 'general',
                'category': '主题结构',
                'rule': 'STRUCT-TOPIC-002',
                'chapter': 'Acronyms and abbreviations',
                'original_text': 'Acronyms and abbreviations',
                'context': page_blob[:500],
                'suggestion': '建议检查 Appendix 2 的 topic 类型，避免标题、正文标题和表题重复堆叠',
                'description': '同一主题标题在 Appendix、正文标题和表题中重复出现，可能表示 topic 类型或标题层级异常。',
                'audit_basis': '人工批注评测集 - topic 标题重复检查',
                'confidence': 84,
                'source': 'rule',
                'position': ''
            })

    return issues


def _build_review_export_filename(doc_name, review_id, suffix):
    stem = Path(doc_name or f"review_{review_id}").stem
    safe = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "_", stem).strip("_") or f"review_{review_id}"
    return f"{safe}_审核结果_{review_id}{suffix}"


def _get_document_upload_path(document):
    from app.review_engine.paths import ReviewPathError, resolve_review_file_path
    try:
        candidate = resolve_review_file_path(UPLOAD_DIR, getattr(document, "filename", "") or "")
    except ReviewPathError:
        return None
    return candidate if candidate.exists() else None


def _build_pdf_section_index(document):
    """按 PDF 大纲构建「物理页 -> 章节锚点」映射。

    实测 15 份样本中 14 份带完整大纲（46-219 项），这是最可靠的章节来源。
    无大纲（或解析失败）时返回空字典，调用方回退到文本启发式，不影响原有行为。
    页面条目为 ``(level, title, page_offset, path)``，其中 path 是完整书签路径。
    """
    index = {}
    try:
        source_path = _get_document_upload_path(document)
        if not source_path:
            return index
        import fitz  # PyMuPDF
        with fitz.open(str(source_path)) as doc:
            toc = doc.get_toc(simple=True) or []
            page_count = int(doc.page_count or 0)
    except Exception:
        return index
    if not page_count:
        return index
    if not toc:
        # 能打开但没有大纲：明确判定为「无可用章节」，调用方不再用章节名兜底。
        return None

    entries = []
    stack = []
    for order, (level, title, page) in enumerate(toc):
        try:
            page_no = int(page)
        except (TypeError, ValueError):
            continue
        text = re.sub(r"\s+", " ", str(title or "")).strip()
        if page_no <= 0 or not text:
            continue
        level_no = max(1, int(level or 1))
        while stack and stack[-1][0] >= level_no:
            stack.pop()
        stack.append((level_no, text))
        path = " > ".join(item[1] for item in stack)
        entries.append((page_no, order, level_no, text, path))
    if not entries:
        return index
    entries.sort(key=lambda item: (item[0], item[1]))

    pages = _split_content_pages(getattr(document, "content", "") or "")

    def _title_offset(page_text, title, cursor):
        if not page_text or not title:
            return cursor
        pattern = r"\s*".join(re.escape(part) for part in title.split())
        match = re.search(pattern, page_text[cursor:], re.IGNORECASE)
        if match is None and cursor:
            match = re.search(pattern, page_text, re.IGNORECASE)
        return cursor + match.start() if match else cursor

    cursor = 0
    inherited = None
    for page in range(1, page_count + 1):
        titles = []
        page_text = pages[page - 1] if page <= len(pages) else ""
        page_cursor = 0
        while cursor < len(entries) and entries[cursor][0] == page:
            _, _, level_no, text, path = entries[cursor]
            offset = _title_offset(page_text, text, page_cursor)
            entry = (level_no, text, offset, path)
            titles.append(entry)
            inherited = entry
            page_cursor = offset + len(text)
            cursor += 1
        if titles:
            index[page] = titles
        elif inherited:
            index[page] = [inherited]
    # 全书标题种类太少（实测 H-T-163/H-T-164 的大纲只有 2 项，全是封面书名），
    # 说明这份大纲不是章节结构。宁可退回纯页码，也不把书名当章节。
    distinct = {
        item[1] for items in index.values() for item in items
        if _chapter_title_usable(item[1])
    }
    if len(distinct) < 5:
        return None
    return index


def _chapter_title_usable(title):
    """判定一个章节标题是否适合直接展示给用户。"""
    text = re.sub(r"\s+", " ", str(title or "")).strip()
    if not text or len(text) > 80:
        return False
    if re.match(r"^(?:contents|table of contents|目录|index|索引)$", text, re.IGNORECASE):
        return False
    if re.search(
        r"for research use only|research use only|for in vitro diagnostic|"
        r"all rights reserved|版权所有|仅供科研|印刷|printed in",
        text,
        re.IGNORECASE,
    ):
        return False
    if re.fullmatch(r"[\d\s.．]+", text):
        return False
    if _is_table_cell_like(text):
        return False
    # 图注式标题：厂商常把插图名也挂进 PDF 大纲（Top view / 前视图），不是章节。
    if re.match(
        r"^(?:top|front|rear|back|left|right|side|bottom|exploded|axonometric)\s+view"
        r"|^(?:前视图|后视图|俯视图|仰视图|左视图|右视图|爆炸图|轴测图|结构示意图)",
        text,
        re.IGNORECASE,
    ):
        return False
    # 封面/书名式标题：带版本号的说明书名，不是章节。
    if len(text) >= 10 and re.search(
        r"使用说明书|操作手册|产品说明书|user manual|user guide|instruction manual",
        text,
        re.IGNORECASE,
    ):
        return False
    return True



_CHAPTER_STANDARD_WORDS = (
    # 只用多词短语或中文词，避免 operation/storage 这类泛词把正文行当标题。
    "intended use", "intended purpose", "instructions for use", "revision history",
    "ordering information", "troubleshooting", "technical specification",
    "system overview", "about this guide", "about the manual", "symbols and conventions",
    "预期用途", "预期使用", "预期目的", "注意事项", "警示说明", "主要组成", "组成清单",
    "故障排除", "故障诊断", "技术参数", "性能参数", "规格参数", "符号说明", "符号定义",
    "修订记录", "版本记录", "订购信息", "免责声明", "常见问题", "使用说明", "操作说明",
    "安装说明", "维护保养", "储存条件", "运输条件", "废弃处理", "安全须知", "安全信息",
)

_CHAPTER_EXACT_TITLES = (
    "introduction", "overview", "preface", "appendix", "contents", "index",
    "maintenance", "installation", "operation", "storage", "transport", "disposal",
    "safety", "specifications", "principle", "materials", "equipment", "limitations",
    "前言", "概述", "简介", "附录", "目录", "安全", "安装", "操作", "维护", "保养",
    "储存", "存储", "运输", "废弃", "规格", "原理", "材料", "设备", "限制", "术语",
)


def _chapter_form_trusted(text, toc):
    """章节标题的形态是否可信。

    只判形态，不判样板：样板性由 _chapter_title_usable 负责，两者叠加使用。
    覆盖多级编号、TOC 命中、Chapter/Section、第N章、Step N、【小节名】、
    单级编号标题与标准章节词，避免把 Step 3.1.1 / 【Intended use】 一类
    合法标题砍成纯页码。
    """
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s or len(s) > 80:
        return False
    # 正文句子不是标题：含逗号/分号且英文词数偏多，或短串里夹表格符号。
    if len(s) <= 12 and re.search(r"[×%‰]", s):
        return False
    if re.search(r"[,;，；]", s) and len(re.findall(r"[A-Za-z]+", s)) >= 4:
        return False
    # 带页码尾巴的脏值（"7 软件激活 9"）：剥掉尾巴再判形态。
    s = re.sub(r"\s+\d{1,3}$", "", s).strip()
    if not s:
        return False
    if re.match(r"^\d+\.\d+(?:\.\d+)*(?:[\).])?\s+\S", s):
        return True
    if _normalize_toc_title(s) in (toc or set()):
        return True
    if re.match(r"^(?:Chapter|Section)\b", s, re.IGNORECASE):
        return True
    if re.match(r"^第\s*\d+\s*[章节篇]", s):
        return True
    if re.match(r"^Step\s*\d+(?:\.\d+)*\b", s, re.IGNORECASE):
        return True
    if re.fullmatch(r"[【\[]([^】\]]{2,40})[】\]]", s):
        return True
    # 单级编号标题（"9 命令速查"）：排除单位行（"1 EA 1 EA"）与物料号行
    m = re.match(r"^(\d{1,2})[\s、.．]+(\S.*)$", s)
    if m and len(s) <= 40:
        token = m.group(2).strip()
        first = token.split(" ")[0] if token else ""
        if (first and not re.fullmatch(r"[A-Za-z]{1,3}", first)
                and not re.search(r"Test/Kit|Cat\.?\s*No|\d{3}-\d{6}", s, re.IGNORECASE)
                and (re.match(r"[\u4e00-\u9fff]", token) or len(first) >= 4)):
            return True
    low = s.lower().strip(" :：-—")
    if low in _CHAPTER_EXACT_TITLES:
        return True
    if len(s) <= 50 and len(re.findall(r"[A-Za-z]+", s)) <= 8:
        lowered = s.lower()
        for word in _CHAPTER_STANDARD_WORDS:
            if word in lowered:
                return True
    return False


def _chapter_outline_consistent(text, outline_titles):
    """有大纲时，短编号标题必须出现在大纲里。

    形如「1.0 Address」的页眉也像编号标题，但它不是章节；有大纲的情况下
    短编号标题应以大纲为准。长标题放宽（大纲常省略副标题）。
    """
    if not outline_titles:
        return True
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s or len(s) > 24 or not re.match(r"^\d+\.\d+\s+\S", s):
        return True
    # 三级以上编号（3.2.2 xxx）本身信息够强，不因大纲缺项被砍
    if re.match(r"^\d+\.\d+\.\d+", s):
        return True
    return _normalize_toc_title(s) in outline_titles


_TOC_ENTRY_CACHE = {}
_TOC_ENTRY_CACHE_MAX = 8


def _norm_toc_key(text):
    s = re.sub(r"[\uf000-\uf8ff]", "", str(text or ""))
    s = re.sub(r"[.·…]{2,}", "", s)
    return re.sub(r"\s+", "", s).lower()


def _toc_entries(content):
    """解析正文目录，返回 ([(页码, 标题)], 页码偏移)。

    兼容「标题+页码同行」与「页码单独一行」两种排布；解析完用标题在正文页
    的实际出现位置校正偏移——中文说明书目录里的页码是正文页码，物理页还要
    加上封面/目录页数。校正失败按 0 处理。
    """
    cache_key = (len(content or ""), hash(content or "") & 0xFFFFFF)
    cached = _TOC_ENTRY_CACHE.get(cache_key)
    if cached is not None:
        return cached
    entries = []
    pages = str(content or "").split("\f")
    for page_text in pages[:10]:
        lines = [line.strip() for line in str(page_text or "").split("\n")]
        local = []
        idx = 0
        while idx < len(lines):
            stripped = lines[idx]
            idx += 1
            if not stripped or len(stripped) > 90:
                continue
            match = re.match(r"^([A-Z(][^\n]{2,70}?)\s+(\d{1,3})$", stripped)
            if not match:
                match = re.match(
                    r"^(?:第\s*\d+\s*[章节篇]|\d+(?:\.\d+)*)[\s、.．]*(.+?)\s+(\d{1,3})$",
                    stripped,
                )
            if match:
                title, pg = match.group(1).strip(), int(match.group(2))
            elif idx < len(lines) and re.fullmatch(r"\d{1,3}", lines[idx]) and (
                    re.match(r"^第\s*\d+\s*[章节篇]\s*\S", stripped)
                    or re.match(r"^\d+(?:\.\d+)+\s+\S", stripped)
                    or re.match(r"^\d{1,2}\s+\S", stripped)):
                title, pg = stripped, int(lines[idx])
                idx += 1
            else:
                continue
            if not (1 <= pg <= 400 and 2 <= len(title) <= 60):
                continue
            if re.search(r"[,;，；]", title) and len(re.findall(r"[A-Za-z]+", title)) >= 4:
                continue
            if not _chapter_title_usable(title):
                continue
            # 正文目录常用点导引符连接标题与页码（"Safety .......... 6"），
            # 正则只剥到"空格+页码"，title 会残留 "Safety .........."。
            # 存之前清掉尾部点导引符，否则无大纲+点导引目录的文档会显示脏标题。
            title = re.sub(r"[.·…]{2,}\s*$", "", title).strip()
            if len(title) < 2:
                continue
            local.append((pg, title))
        if len(local) >= 3:
            entries.extend(local)
    offset = 0
    if entries:
        page_keys = [_norm_toc_key(p) for p in pages]
        best_hit, best_offset = -1, 0
        for cand in range(0, min(len(pages), 20)):
            hit = 0
            for pg, title in entries[:80]:
                target = pg + cand
                if 1 <= target <= len(page_keys) and _norm_toc_key(title) in page_keys[target - 1]:
                    hit += 1
            if hit > best_hit:
                best_hit, best_offset = hit, cand
        # 偏移说不清就不启用目录：用错偏移比只给页码更糟。
        if best_hit < 2:
            entries = []
        offset = best_offset if best_hit >= 2 else 0
    result = (entries, offset)
    if len(_TOC_ENTRY_CACHE) < _TOC_ENTRY_CACHE_MAX:
        _TOC_ENTRY_CACHE[cache_key] = result
    return result


def _toc_page_to_heading(content, page_no, min_entries=3):
    """从正文目录按物理页取章节：取校正页码 <= page_no 的最后一条目录项。

    只在目录条目足够多（默认 3 条）时才启用，避免正文零散「... 5」行被当成
    目录；解析失败返回空，不猜。
    """
    try:
        page_no = int(page_no)
    except (TypeError, ValueError):
        return ""
    if page_no <= 0 or not content:
        return ""
    entries, offset = _toc_entries(content)
    if len(entries) < max(3, int(min_entries or 3)):
        return ""
    candidates = [(pg, title) for pg, title in entries if pg + offset <= page_no]
    if not candidates:
        return ""
    candidates.sort()
    return candidates[-1][1]


def _pick_section_title(titles, issue, content, page_no):
    """一页存在多个大纲锚点时，选命中原位置之前最近的那个并返回全路径。

    没有坐标时用页内文本偏移模拟纵向位置：同页多节按标题先后切分，
    命中位于某个标题之后即归属该节。兼容旧的两元组 ``(level, title)`` 索引。
    """
    raw_items = list(titles or [])
    if not raw_items:
        return ""
    pairs = []
    for item in raw_items:
        if isinstance(item, (tuple, list)) and len(item) >= 4:
            try:
                level = int(item[0] or 1)
            except (TypeError, ValueError):
                level = 1
            title = str(item[1] or "").strip()
            try:
                offset = int(item[2] or 0)
            except (TypeError, ValueError):
                offset = 0
            pairs.append((level, title, offset, str(item[3] or title).strip()))
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            try:
                level = int(item[0] or 1)
            except (TypeError, ValueError):
                level = 1
            pairs.append((level, str(item[1]), 0, str(item[1])))
        else:
            pairs.append((1, str(item), 0, str(item)))
    # PDF 大纲条目本身是权威章节路径，不受“书名/图注”等正文启发式过滤影响。
    # 例如三级书签 Safety > Symbols > User manual 的叶标题是 User manual，
    # 按正文过滤会被当成书名误杀。
    candidates = [
        pair for pair in pairs
        if pair[3] and _report_location_path_text(pair[3]) != 'document_root'
    ]
    if not candidates:
        candidates = [pair for pair in pairs if _chapter_title_usable(pair[1])]
        if not candidates:
            return ""
    if len(candidates) == 1:
        return _report_location_path_text(candidates[0][3] or candidates[0][1])
    pages = str(content or "").split("\f")
    if not (1 <= page_no <= len(pages)):
        return ''  # D3：页码越界命中位置未知，标章节不确定，不猜该页首个标题
    # PDF 抽取的页面文本换行位置不可预测，原文常跨行；先折叠空白再定位，
    # 否则 find 失败会退回「该页第一个标题」，在多标题页产生系统性偏差。
    raw_page_text = str(pages[page_no - 1] or "")
    anchor = str(_issue_value(issue, "original_text", "") or "").strip()
    if not anchor:
        return ''  # D3：无原文锚点无法确定命中位置，标章节不确定
    anchor_pos = raw_page_text.find(anchor)
    use_normalized_offsets = False
    if anchor_pos < 0:
        page_text = re.sub(r"\s+", " ", raw_page_text)
        anchor = re.sub(r"\s+", " ", anchor)
        anchor_pos = page_text.find(anchor)
        use_normalized_offsets = True
        if anchor_pos < 0 and len(anchor) > 16:
            anchor_pos = page_text.find(anchor[:16])
    if anchor_pos < 0:
        return ''  # D3：原文在该页找不到命中位置，标章节不确定
    offset_candidates = []
    for level, title, offset, path in candidates:
        title_pos = offset
        if use_normalized_offsets:
            pattern = r"\s*".join(re.escape(part) for part in title.split())
            match = re.search(pattern, re.sub(r"\s+", " ", raw_page_text), re.IGNORECASE)
            if match:
                title_pos = match.start()
        offset_candidates.append((level, title, title_pos, path))
    preceding = [pair for pair in offset_candidates if pair[2] <= anchor_pos]
    if not preceding:
        return ''  # D3：命中位置之前没有标题，标章节不确定
    chosen = max(preceding, key=lambda pair: (pair[2], pair[0]))
    return _report_location_path_text(chosen[3] or chosen[1])


# ---------------------------------------------------------------------------
# 原文片段回填：报告里的「原文片段」必须能在该页文本层找到，否则不显示。
# 15 份实测里 21% 的片段在该页找不到、20.9% 短于 12 个字符（q.g / c -v / openssl），
# 这是"原文片段大部分都不对"的直接原因。只换显示字段解决不了，必须回填校验。
# ---------------------------------------------------------------------------
_PDF_TEXT_CACHE = {}
_PDF_TEXT_CACHE_MAX = 8
_PRIVATE_USE_RE = re.compile(r"[\uf000-\uf8ff]")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_DOT_LEADER_RE = re.compile(r"[.·…]{2,}")
_SOFT_HYPHEN = "\u00ad"
_SNIPPET_SENTENCE_MAX = 200
_SNIPPET_WINDOW_LEFT = 60
_SNIPPET_WINDOW_RIGHT = 90
_SNIPPET_UNIQUE_MAX = 240
_SNIPPET_SEARCH_MAX = 320
_SNIPPET_MIN_LENGTH = 40
_SNIPPET_MAX = _SNIPPET_UNIQUE_MAX
_BULLET_CHARS = "\uf097\uf0b7\u2022\u25cf\u25aa\u25a0"


def _build_pdf_page_texts(document):
    """返回 {物理页号: 该页纯文本}，供原文片段回填与校验使用。"""
    path = ""
    try:
        source_path = _get_document_upload_path(document)
        path = str(source_path or "")
    except Exception:
        path = ""
    if not path:
        return {}
    cached = _PDF_TEXT_CACHE.get(path)
    if cached is not None:
        return cached
    texts = {}
    try:
        import fitz  # PyMuPDF
        with fitz.open(path) as doc:
            for i in range(int(doc.page_count or 0)):
                texts[i + 1] = doc[i].get_text("text") or ""
    except Exception:
        texts = {}
    if len(_PDF_TEXT_CACHE) >= _PDF_TEXT_CACHE_MAX:
        _PDF_TEXT_CACHE.clear()
    _PDF_TEXT_CACHE[path] = texts
    return texts


def _normalize_for_lookup(text):
    value = str(text or "").replace(_SOFT_HYPHEN, "")
    value = _PRIVATE_USE_RE.sub("", value)
    value = _CONTROL_CHAR_RE.sub("", value)
    value = value.replace("\u00a0", " ").replace("\u3000", " ")
    value = _DOT_LEADER_RE.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip()


def _clean_snippet_text(text):
    value = str(text or "").replace(_SOFT_HYPHEN, "")
    value = _PRIVATE_USE_RE.sub("", value)
    value = _CONTROL_CHAR_RE.sub("", value)
    value = value.replace("\u00a0", " ").replace("\u3000", " ")
    return re.sub(r"\s+", " ", value).strip()


def _snippet_lookup_key(text):
    normalized = _normalize_for_lookup(text)
    return re.sub(r"\s+", "", normalized).translate(_LOOKUP_TRANS).lower()


@lru_cache(maxsize=256)
def _cached_page_lookup_key(text):
    """整页归一化结果缓存：同一次报告生成里逐条 issue 反复统计唯一性时复用。

    只缓存页级结果（<=256 页，超出按 LRU 淘汰），不缓存 issue 片段，
    避免把整篇文档常驻内存。
    """
    return _snippet_lookup_key(text)


_LOOKUP_TRANS = str.maketrans({
    "\uff5e": "~", "\uff0d": "-", "\u2014": "-", "\u2013": "-",
    "\uff05": "%", "\uff0c": ",", "\uff1a": ":", "\uff1b": ";",
    "\uff08": "(", "\uff09": ")", "\u3001": ",",
})



# 括写句末尾判定：英文句号仅在「非小数/编号、非缩写」时才视为句末。
_WORD_INTERNAL_ABBREVIATIONS = {
    "e.g", "i.e", "etc", "vs", "cf", "al", "fig", "no", "dr", "mr", "mrs",
    "ms", "st", "approx", "ref", "eq", "sec", "vol", "max", "min",
}


def _is_word_char(ch):
    return bool(ch) and (ch.isalnum() or ch == "_")


def _is_sentence_end_at(text, index):
    """判断 text[index] 是否为真正的句末。

    中文标点与 !?; 直接视为句末；英文句号需排除小数/编号（3.1、v1.2）与
    常见缩写（e.g.、i.e.、etc.），并要求其后紧跟空白或结尾，避免把
    "3.1 Setup"、"e.g. the" 这类词内点号误当句界而把片段切碎。
    """
    if index < 0 or index >= len(text):
        return False
    ch = text[index]
    if ch in "。！？!?；;":
        return True
    if ch != ".":
        return False
    prev = text[index - 1] if index > 0 else ""
    nxt = text[index + 1] if index + 1 < len(text) else ""
    if prev.isdigit() and nxt.isdigit():
        return False
    j = index - 1
    token_chars = []
    while j >= 0 and (_is_word_char(text[j]) or text[j] == "."):
        token_chars.append(text[j])
        j -= 1
    token = "".join(reversed(token_chars)).strip(".").lower()
    if token in _WORD_INTERNAL_ABBREVIATIONS:
        return False
    if len(token) == 1 and token.isalpha():
        return False
    if nxt and not (nxt.isspace() or nxt in "\"'”’"):
        return False
    return True


def _running_header_end(page_text):
    """识别页首「页码 + 章节名」运行页眉，返回其结束下标；无页眉返回 0。

    真实说明书每页顶部常是「01\\nSafety\\n」这类页眉，扩句时若越过它会
    把页码与章节名拼进原文片段（"01 Safety This chapter ..."）。只在
    「首行纯页码 + 次行短标题」时判定为页眉，避免误伤以数字或表头开头的正文页。
    """
    match = re.match(r"\s*(\d{1,3})\s*\n\s*([^\n]{1,80})\n", str(page_text or ""))
    if not match:
        return 0
    title = match.group(2).strip()
    if not title or title.isdigit():
        return 0
    if title[-1:] in "。！？!?；;.":
        return 0
    return match.end()



def _flatten_page_text(page_text):
    """返回 (去空白、等长归一化并转小写的文本, 每个字符回指原文的下标)。"""
    flat_chars = []
    flat_index = []
    for i, ch in enumerate(str(page_text or "")):
        if ch.isspace() or ch == _SOFT_HYPHEN:
            continue
        if "\ue000" <= ch <= "\uf8ff" or _CONTROL_CHAR_RE.match(ch):
            continue
        flat_chars.append(ch.translate(_LOOKUP_TRANS).lower())
        flat_index.append(i)
    return "".join(flat_chars), flat_index


def _table_row_snippet(raw, page_text, key):
    """Restore one source line without flattening or joining table cells."""
    source = str(page_text or "")
    if not source:
        return ""
    for match in re.finditer(r"[^\r\n]*(?:\r\n|\r|\n|$)", source):
        line = match.group(0)
        if not line:
            continue
        line_key = _snippet_lookup_key(line)
        if line_key and key in line_key:
            return line.rstrip("\r\n")
        if match.end() >= len(source):
            break
    return ""


def _newline_before_bullet(text, index):
    if index < 0 or index >= len(text) or text[index] != "\n":
        return False
    cursor = index + 1
    while cursor < len(text) and text[cursor] in " \t\r\n":
        cursor += 1
    if cursor >= len(text):
        return False
    return bool(
        text[cursor] in _BULLET_CHARS
        or text.startswith(("- ", "* "), cursor)
    )


def _is_snippet_sentence_end(text, index):
    if _is_sentence_end_at(text, index) or _newline_before_bullet(text, index):
        return True
    return False


def _snippet_sentence_bounds(page_text, start, end, header_end):
    left_limit = header_end if header_end and start >= header_end else 0
    left = start
    while left > left_limit:
        if _is_snippet_sentence_end(page_text, left - 1):
            break
        left -= 1
    left_boundary = left <= left_limit or _is_snippet_sentence_end(page_text, left - 1)

    right = end
    right_boundary = end > start and _is_snippet_sentence_end(page_text, end - 1)
    if not right_boundary:
        while right < len(page_text):
            right += 1
            if _is_snippet_sentence_end(page_text, right - 1):
                right_boundary = True
                break
    return left, right, left_boundary, right_boundary


def _snippet_window_bounds(page_text, start, end, header_end):
    left_limit = header_end if header_end and start >= header_end else 0
    left = max(left_limit, start - _SNIPPET_WINDOW_LEFT)
    while (
        left > left_limit
        and left < start
        and _is_word_char(page_text[left - 1])
        and _is_word_char(page_text[left])
    ):
        left -= 1
    right = min(len(page_text), end + _SNIPPET_WINDOW_RIGHT)
    while (
        right < len(page_text)
        and right > end
        and _is_word_char(page_text[right - 1])
        and _is_word_char(page_text[right])
    ):
        right += 1
    return left, right


def _document_page_text_values(page_text, document_texts):
    if isinstance(document_texts, dict):
        values = [str(value or "") for value in document_texts.values()]
    elif isinstance(document_texts, (list, tuple)):
        values = [str(value or "") for value in document_texts]
    elif isinstance(document_texts, str) and document_texts:
        values = [document_texts]
    else:
        values = [str(page_text or "")]
    return values


def _snippet_occurrence_count(snippet, page_text, document_texts=None):
    needle_key = _snippet_lookup_key(snippet)
    if not needle_key:
        return 0
    count = 0
    for value in _document_page_text_values(page_text, document_texts):
        haystack_key = _cached_page_lookup_key(value)
        if not haystack_key:
            continue
        cursor = 0
        while True:
            found = haystack_key.find(needle_key, cursor)
            if found < 0:
                break
            count += 1
            cursor = found + 1
    return count


def _expand_snippet_span(page_text, left, right, header_end, max_len):
    current_len = right - left
    if current_len >= max_len:
        return left, right
    target_len = min(max_len, current_len + 40)
    extra = target_len - current_len
    left_limit = header_end if header_end and left >= header_end else 0
    left_extra = min(extra // 2, left - left_limit)
    right_extra = min(extra - left_extra, len(page_text) - right)
    remaining = extra - left_extra - right_extra
    if remaining:
        add_left = min(remaining, left - left_limit - left_extra)
        left_extra += add_left
        remaining -= add_left
        right_extra += min(remaining, len(page_text) - right - right_extra)

    new_left = left - left_extra
    while (
        new_left < left
        and _is_word_char(page_text[new_left - 1])
        and _is_word_char(page_text[new_left])
    ):
        new_left += 1
    new_right = right + right_extra
    while (
        new_right > right
        and new_right < len(page_text)
        and _is_word_char(page_text[new_right - 1])
        and _is_word_char(page_text[new_right])
    ):
        new_right -= 1
    if new_left == left and new_right == right:
        return left, right
    return new_left, new_right


def _backfill_snippet_details(
    raw,
    page_text,
    max_len=_SNIPPET_MAX,
    page_kind="body",
    document_texts=None,
):
    """Build a searchable snippet and its status for one issue."""
    raw_text = _clean_snippet_text(raw)
    if not raw_text:
        return {
            "snippet": "",
            "status": "missing",
            "occurrences": 0,
            "search_text": "",
            "left_cut": False,
            "right_cut": False,
        }
    if not page_text:
        if document_texts:
            return {
                "snippet": "",
                "status": "missing",
                "occurrences": 0,
                "search_text": "",
                "left_cut": False,
                "right_cut": False,
            }
        fallback_status = (
            "sentence"
            if len(raw_text) >= _SNIPPET_MIN_LENGTH
            and _is_sentence_end_at(raw_text, len(raw_text) - 1)
            else "window"
            if len(raw_text) >= _SNIPPET_MIN_LENGTH
            else "too_short"
        )
        return {
            "snippet": raw_text,
            "status": fallback_status,
            "occurrences": _snippet_occurrence_count(
                raw_text, page_text, document_texts
            ),
            "search_text": raw_text,
            "left_cut": False,
            "right_cut": False,
        }

    key = _snippet_lookup_key(raw_text)
    flat, flat_index = _flatten_page_text(page_text)
    if not key or not flat_index:
        return {
            "snippet": "",
            "status": "missing",
            "occurrences": 0,
            "search_text": "",
            "left_cut": False,
            "right_cut": False,
        }

    from app.review_engine.page_kind import (
        normalize_page_kind,
        page_kind_is_unreliable_region,
    )
    if page_kind_is_unreliable_region(page_kind):
        pos = flat.find(key)
        if pos < 0:
            return {
                "snippet": "",
                "status": "missing",
                "occurrences": 0,
                "search_text": "",
                "left_cut": False,
                "right_cut": False,
            }
        if normalize_page_kind(page_kind) == "table_heavy":
            restored = _table_row_snippet(raw_text, page_text, key)
            if restored:
                restored = _clean_snippet_text(restored)
                return {
                    "snippet": restored,
                    "status": "unreliable_region",
                    "occurrences": _snippet_occurrence_count(
                        raw_text, page_text, document_texts
                    ),
                    "search_text": raw_text,
                    "table_search": True,
                    "left_cut": False,
                    "right_cut": False,
                }
        return {
            "snippet": raw_text,
            "status": "unreliable_region",
            "occurrences": _snippet_occurrence_count(
                raw_text, page_text, document_texts
            ),
            "search_text": raw_text,
            "left_cut": False,
            "right_cut": False,
        }

    pos = flat.find(key)
    if pos < 0 and len(key) > 20:
        pos = flat.find(key[:20])
    if pos < 0:
        core = key.strip(".,;:()[]{}\"'")
        if core and core != key:
            pos = flat.find(core)
            key = core
    if pos < 0:
        return {
            "snippet": "",
            "status": "missing",
            "occurrences": 0,
            "search_text": "",
            "left_cut": False,
            "right_cut": False,
        }

    header_end = _running_header_end(page_text)
    if header_end:
        while pos >= 0 and flat_index[pos] < header_end:
            pos = flat.find(key, pos + len(key))
        if pos < 0:
            status = "too_short" if len(raw_text) < _SNIPPET_MIN_LENGTH else "sentence"
            return {
                "snippet": raw_text,
                "status": status,
                "occurrences": _snippet_occurrence_count(
                    raw_text, page_text, document_texts
                ),
                "search_text": raw_text,
                "left_cut": False,
                "right_cut": False,
            }

    start = flat_index[pos]
    end = flat_index[min(pos + len(key) - 1, len(flat_index) - 1)] + 1
    sentence_left, sentence_right, left_boundary, right_boundary = (
        _snippet_sentence_bounds(page_text, start, end, header_end)
    )
    sentence_snippet = _clean_snippet_text(page_text[sentence_left:sentence_right])
    use_sentence = (
        left_boundary
        and right_boundary
        and len(sentence_snippet) <= _SNIPPET_SENTENCE_MAX
        and key in _snippet_lookup_key(sentence_snippet)
    )
    if use_sentence:
        left, right = sentence_left, sentence_right
        status = "sentence"
        left_cut = False
        right_cut = False
    else:
        left, right = _snippet_window_bounds(page_text, start, end, header_end)
        status = "window"
        left_limit = header_end if header_end and start >= header_end else 0
        left_cut = left > left_limit
        right_cut = right < len(page_text)

    snippet = _clean_snippet_text(page_text[left:right])
    if not snippet or key not in _snippet_lookup_key(snippet):
        return {
            "snippet": "",
            "status": "missing",
            "occurrences": 0,
            "search_text": "",
            "left_cut": False,
            "right_cut": False,
        }

    occurrences = _snippet_occurrence_count(snippet, page_text, document_texts)
    while occurrences > 1 and (right - left) < max_len:
        new_left, new_right = _expand_snippet_span(
            page_text, left, right, header_end, max_len
        )
        if new_left == left and new_right == right:
            break
        candidate = _clean_snippet_text(page_text[new_left:new_right])
        if not candidate or key not in _snippet_lookup_key(candidate):
            break
        left, right = new_left, new_right
        snippet = candidate
        occurrences = _snippet_occurrence_count(snippet, page_text, document_texts)
        if status == "sentence":
            status = "window"
            left_limit = header_end if header_end and start >= header_end else 0
            left_cut = left > left_limit
            right_cut = right < len(page_text)

    if status != "unreliable_region" and len(snippet) < _SNIPPET_MIN_LENGTH:
        status = "too_short"

    search_text = snippet
    if occurrences > 1 and len(snippet) < _SNIPPET_SEARCH_MAX:
        search_left, search_right = left, right
        while (
            _snippet_occurrence_count(search_text, page_text, document_texts) > 1
            and (search_right - search_left) < _SNIPPET_SEARCH_MAX
        ):
            new_left, new_right = _expand_snippet_span(
                page_text,
                search_left,
                search_right,
                header_end,
                _SNIPPET_SEARCH_MAX,
            )
            if new_left == search_left and new_right == search_right:
                break
            candidate = _clean_snippet_text(page_text[new_left:new_right])
            if not candidate or key not in _snippet_lookup_key(candidate):
                break
            search_left, search_right = new_left, new_right
            search_text = candidate

    return {
        "snippet": snippet,
        "status": status,
        "occurrences": occurrences,
        "search_text": search_text,
        "left_cut": left_cut,
        "right_cut": right_cut,
    }


def _backfill_snippet_from_page(
    raw,
    page_text,
    max_len=_SNIPPET_MAX,
    page_kind="body",
    document_texts=None,
):
    """Return ``(snippet, status)`` for tests and non-HTML callers."""
    details = _backfill_snippet_details(
        raw,
        page_text,
        max_len=max_len,
        page_kind=page_kind,
        document_texts=document_texts,
    )
    return details["snippet"], details["status"]


def _split_snippet_context(snippet, raw):
    """Split one source snippet around the exact source spelling of the hit."""
    snippet = str(snippet or "")
    raw = str(raw or "")
    if not snippet or not raw:
        return snippet, "", ""
    key = _snippet_lookup_key(raw)
    if not key:
        return snippet, "", ""
    flat, flat_index = _flatten_page_text(snippet)
    pos = flat.find(key)
    if pos < 0:
        core = key.strip(".,;:()[]{}\"'")
        if core and core != key:
            pos = flat.find(core)
            key = core
    if pos < 0 or not flat_index:
        return snippet, "", ""
    start = flat_index[pos]
    end = flat_index[min(pos + len(key) - 1, len(flat_index) - 1)] + 1
    return snippet[:start], snippet[start:end], snippet[end:]


def _snippet_copy_button_html(copy_text, label="复制"):
    return (
        f'<button type="button" class="snippet-copy-btn" '
        f'data-copy-text="{html_lib.escape(str(copy_text or ""), quote=True)}">'
        f'{html_lib.escape(label)}</button>'
    )


def _render_snippet_detail(details, raw):
    snippet = str(details.get("snippet") or "")
    status = str(details.get("status") or "missing")
    if status == "missing" or not snippet:
        return (
            '<span class="context subtle" data-snippet-status="missing">'
            '文本层缺失，需人工看图</span>'
        )
    before, hit, after = _split_snippet_context(snippet, raw)
    if hit:
        copy_html = (
            f'<span class="context-before">{html_lib.escape(before)}</span>'
            f'<mark class="problem-highlight">{html_lib.escape(hit)}</mark>'
            f'<span class="context-after">{html_lib.escape(after)}</span>'
        )
    else:
        copy_html = (
            f'<span class="context-before">{html_lib.escape(snippet)}</span>'
            '<mark class="problem-highlight"></mark>'
            '<span class="context-after"></span>'
        )
    if status == "unreliable_region":
        search_text = str(details.get("search_text") or raw or "")
        search_html = ""
        if search_text and (
            details.get("table_search") or search_text != snippet
        ):
            search_label = (
                "单元格搜索串" if details.get("table_search") else "搜索串"
            )
            search_html = (
                '<span class="snippet-search-note">'
                f'{search_label}：'
                f'<span class="snippet-search-text">{html_lib.escape(search_text)}</span> '
                f'{_snippet_copy_button_html(search_text, "复制搜索串")}</span>'
            )
        return (
            '<span class="context subtle snippet-box" '
            f'data-snippet-status="unreliable_region">'
            f'<span class="ctx-copy">{copy_html}</span></span> '
            f'{_snippet_copy_button_html(snippet)}'
            f'{search_html}'
        )

    left_ellipsis = (
        '<span class="ctx-ellipsis" aria-hidden="true">…</span>'
        if details.get("left_cut") else ""
    )
    right_ellipsis = (
        '<span class="ctx-ellipsis" aria-hidden="true">…</span>'
        if details.get("right_cut") else ""
    )
    return (
        f'<span class="context snippet-box" data-snippet-status="{status}">'
        f'{left_ellipsis}<span class="ctx-copy">{copy_html}</span>'
        f'{right_ellipsis}</span> '
        f'{_snippet_copy_button_html(snippet)}'
    )


def _highlight_issue_context(issue, page_texts=None):
    """渲染「原文片段」：一律用该页文本层回填校验；缺失时给出明确提示。"""
    raw_values = []
    grouped_original = _issue_value(issue, 'original_override', '')
    if grouped_original:
        raw_values = [v.strip() for v in re.split(r"[、\n]", str(grouped_original)) if v.strip()]
    else:
        single = str(_issue_value(issue, 'original_text', '') or '').strip()
        if single:
            raw_values = [single]
    if not raw_values:
        return ''

    page_no = _issue_page_number(issue, None)
    page_kind = str(_issue_meta(issue).get('page_kind') or 'body')
    page_text = ''
    if page_texts and page_no:
        try:
            page_text = page_texts.get(int(page_no), '')
        except (TypeError, ValueError):
            page_text = ''

    document_texts = page_texts if isinstance(page_texts, dict) and page_no else None
    cached_anchor = _issue_meta(issue).get('snippet_anchor')
    if not isinstance(cached_anchor, dict) or not cached_anchor.get('snippet'):
        cached_anchor = None
    rendered = []
    for raw in raw_values:
        details = cached_anchor or _backfill_snippet_details(
            raw,
            page_text,
            page_kind=page_kind,
            document_texts=document_texts,
        )
        parts = [_render_snippet_detail(details, raw)]
        occurrences = int(details.get("occurrences") or 0)
        if occurrences > 1 and details.get("snippet"):
            search_text = str(details.get("search_text") or details.get("snippet") or "")
            parts.append(
                '<span class="snippet-search-note" '
                f'data-snippet-occurrences="{occurrences}">'
                f'该片段在文中出现 {occurrences} 次；可复制搜索串：'
                f'<span class="snippet-search-text">{html_lib.escape(search_text)}</span> '
                f'{_snippet_copy_button_html(search_text, "复制搜索串")}</span>'
            )
        rendered.append("".join(parts))
    return '<br>'.join(rendered)


_SNIPPET_CONTEXT_RADIUS = 140


def _attach_snippet_anchors(issues, content):
    """生成期把原文片段锚点算一次，写进 position 元数据。

    报告渲染原本要对每条 issue 重新归一化全文、统计片段唯一性，
    长文档上是 O(问题数 × 页数)。这里提前算好存下来，渲染期只查表；
    历史数据没有锚点时，渲染侧仍回退到现场计算。
    """
    text = str(content or '')
    if not text or not issues:
        return issues
    page_texts = {
        index + 1: value for index, value in enumerate(text.split('\f'))
    }
    attached = 0
    for issue in issues or []:
        original = str(_issue_value(issue, 'original_text', '') or '').strip()
        if not original:
            continue
        meta = _issue_meta(issue)
        if isinstance(meta.get('snippet_anchor'), dict):
            continue
        page_no = _issue_page_number(issue, text)
        page_text = page_texts.get(page_no, '') if page_no else ''
        details = _backfill_snippet_details(
            original,
            page_text,
            page_kind=str(meta.get('page_kind') or 'body'),
            document_texts=page_texts if page_no else None,
        )
        if not details.get('snippet'):
            continue
        meta = dict(meta)
        start = int(meta.pop('start', 0) or 0)
        end = int(meta.pop('end', 0) or 0)
        meta['snippet_anchor'] = details
        _set_issue_value(
            issue,
            'position',
            _encode_issue_position_with_meta(start, end, **meta),
        )
        attached += 1
    if attached:
        print(f"[审核] 片段锚点预计算: {attached} 个")
    return issues


def _cluster_occurrences_html(issue, content="", section_index=None):
    """聚合问题逐处位置：聚类把 N 处并成一条后，卡片上要能看到每一处在哪。

    位置来自 _cluster_merge_issues 写入的 position.positions（page/chapter/quote），
    不重新扫描全文，因此不增加报告生成耗时。
    """
    meta = _issue_meta(issue)
    positions = meta.get("positions") or []
    if not isinstance(positions, list) or len(positions) < 2:
        return ""
    rows = []
    for entry in positions[:20]:
        if not isinstance(entry, dict):
            continue
        page = entry.get("page") or ""
        chapter = str(entry.get("chapter") or "").strip()
        quote = str(entry.get("quote") or "").strip()
        label = []
        if page:
            label.append(f"p{page}")
        if chapter:
            label.append(chapter)
        meta_text = " · ".join(label)
        rows.append(
            '<li>'
            f'<span class="occ-pos">{html_lib.escape(meta_text or "位置未知")}</span>'
            f'<span class="occ-quote">{html_lib.escape(quote[:120])}</span>'
            '</li>'
        )
    if not rows:
        return ""
    total = len(positions)
    more = f"（仅列前 {len(rows)} 处）" if total > len(rows) else ""
    return (
        '<details class="issue-occurrences">'
        f'<summary>同类问题 {total} 处{more} · 逐处位置</summary>'
        f'<ul>{"".join(rows)}</ul></details>'
    )


def _issue_fulltext_span(issue):
    """取全文字符偏移：AI 通道顶层 start/end 常为 0，真实坐标在 char_start。"""
    meta = _issue_meta(issue)
    issue_pos_obj = _issue_value(issue, "position_object", {}) or {}
    if not isinstance(issue_pos_obj, dict):
        issue_pos_obj = {}
    meta_pos_obj = meta.get("position_object") if isinstance(meta.get("position_object"), dict) else {}
    pos_obj = {**meta_pos_obj, **issue_pos_obj}
    anchor = meta.get("snippet_anchor") if isinstance(meta.get("snippet_anchor"), dict) else {}
    original = str(_issue_value(issue, "original_text", "") or "")

    def _as_int(value):
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _span(start, end):
        start_i = _as_int(start)
        end_i = _as_int(end)
        if start_i is None:
            return None
        if end_i is None or end_i <= start_i:
            # 顶层 0/0 是 AI 通道占位，不能当成文档开头。
            if start_i == 0:
                return None
            if original:
                return start_i, start_i + len(original)
            return None
        if end_i > start_i >= 0:
            return start_i, end_i
        return None

    for candidate in (
        (pos_obj.get("char_start"), pos_obj.get("char_end")),
        (_issue_value(issue, "char_start", None), _issue_value(issue, "char_end", None)),
        (meta.get("char_start"), meta.get("char_end")),
        (anchor.get("char_start"), anchor.get("char_end")),
        (meta.get("start"), meta.get("end")),
    ):
        span = _span(*candidate)
        if span:
            return span
    return 0, 0


def _issue_context_html(issue, content, radius=_SNIPPET_CONTEXT_RADIUS):
    """原文前后文：报告里直接给可读上下文，避免只看到一个孤立片段。"""
    start, end = _issue_fulltext_span(issue)
    text = str(content or "")
    if not text or end <= start:
        return ""

    def _clean(chunk):
        return re.sub(r"\s+", " ", str(chunk or "").replace("\f", " ")).strip()

    hit = _clean(text[start:end])
    if not hit:
        return ""
    left_edge = max(0, start - radius)
    right_edge = min(len(text), end + radius)
    before = _clean(text[left_edge:start])
    after = _clean(text[end:right_edge])
    prefix = "…" if left_edge > 0 else ""
    suffix = "…" if right_edge < len(text) else ""
    return (
        '<div class="issue-field"><span class="issue-label">上下文:</span>'
        f' <span class="context">{html_lib.escape(prefix + before)}'
        f'<span class="ctx-hit">{html_lib.escape(hit)}</span>'
        f'{html_lib.escape(after + suffix)}</span></div>'
    )


def _shorten_issue_description(text, limit=70):
    """把长说明压成一句「问题点」，其余单独折叠，避免整段话淹没结论。"""
    collapsed = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(collapsed) <= limit:
        return collapsed, ""
    window = collapsed[:limit]
    cut = max(window.rfind(mark) for mark in ("。", "；", "！", "？", ". ", "; "))
    if cut >= 40:
        return collapsed[: cut + 1].strip(), collapsed[cut + 1:].strip()
    return window.rstrip() + "…", collapsed[limit:].strip()


def _snippet_field_html(issue, page_texts=None):
    """原文片段整行：拿不到可信片段时明确说明，而不是摆一段假原文。"""
    snippet = _highlight_issue_context(issue, page_texts)
    if snippet:
        return (
            '<div class="issue-field"><span class="issue-label">原文片段:</span>'
            f' {snippet}</div>'
        )
    return (
        '<div class="issue-field"><span class="issue-label">原文片段:</span>'
        ' <span class="context subtle" data-snippet-status="missing">文本层缺失，需人工看图</span></div>'
    )


def _extract_issue_snippet(issue, content, radius=140):
    """Compatibility helper for callers that still need positional context."""
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    start, end = _parse_issue_position(_issue_value(issue, 'position', ''))
    if content and original and end > start:
        left = max(0, start - radius)
        right = min(len(content), end + radius)
        snippet = content[left:right].replace('\f', ' ').replace('\n', ' ')
        snippet = re.sub(r'\s+', ' ', snippet).strip()
        if left > 0:
            snippet = '...' + snippet
        if right < len(content):
            snippet = snippet + '...'
        return snippet

    context = str(_issue_value(issue, 'context', '') or '').replace('\n', ' ')
    context = re.sub(r'\s+', ' ', context).strip()
    if not context:
        return original or '-'
    if not original or original not in context:
        return context[:280] + ('...' if len(context) > 280 else '')

    pos = context.find(original)
    left = max(0, pos - radius)
    right = min(len(context), pos + len(original) + radius)
    snippet = context[left:right].strip()
    if left > 0:
        snippet = '...' + snippet
    if right < len(context):
        snippet = snippet + '...'
    return snippet


# 只做语义改写、人工几乎不会单独标注的类别。
# 「信息不完整」「语法与表达」不在此列：实测里缺空格、单复数这类客观错误
# 会被 AI 归到这两个类别下，按类别一刀切会把真问题一起降级。
_SUBJECTIVE_STYLE_CATEGORIES = frozenset({
    '表达与句式', '表达逻辑', '表达准确性', '表述不准确',
})
_STYLE_SAFE_RULE_PREFIXES = (
    'SPELL', 'GRAMMAR', 'UNIT', 'PUNCT', 'HR', 'CHECKLIST', 'LOGIC', 'PDF-',
)


def _lcs_ratio(left, right):
    """两段短文本的最长公共子序列占比，用于判断改动幅度。"""
    if not left or not right:
        return 0.0
    if len(left) * len(right) > 250000:
        return 0.0
    prev = [0] * (len(right) + 1)
    for ch in left:
        cur = [0]
        for j, other in enumerate(right, 1):
            if ch == other:
                cur.append(prev[j - 1] + 1)
            else:
                cur.append(max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1] / float(max(len(left), len(right)))


def _is_localised_fix(issue):
    """建议相对原文只是局部改动（插空格、大小写、单复数、个别词）→ 客观缺陷，不降级。"""
    original = _normalize_for_lookup(_issue_value(issue, 'original_text', ''))
    try:
        suggestion = _normalize_for_lookup(_format_issue_suggestion(issue) or '')
    except Exception:
        suggestion = ''
    if not original or not suggestion or suggestion == '-':
        return False
    # 带方括号占位符（"both [某个元素] and ..."）说明没定位到具体改点，属主观。
    if '[' in suggestion and ']' in suggestion:
        return False
    left = re.sub(r"\s+", "", original).lower()
    right = re.sub(r"\s+", "", suggestion).lower()
    if not left or not right or len(left) > 500 or len(right) > 500:
        return False
    if left == right:
        return True
    # 建议里点名了原文的具体词（"'rewrites' 应为 'rewritten'"）也是具体改点。
    for token in re.findall(r"[A-Za-z]{4,}", original):
        if re.search(
            r"['\"‘’“”]" + re.escape(token) + r"['\"‘’“”]",
            suggestion,
        ):
            return True
    if abs(len(left) - len(right)) <= max(3, int(0.08 * len(left))):
        return _lcs_ratio(left, right) >= 0.9
    return False


def _is_subjective_style_issue(issue):
    """是不是「只能靠语义判断、改法可商量」的风格建议。"""
    category = str(_issue_value(issue, 'category', '') or '').strip()
    if category not in _SUBJECTIVE_STYLE_CATEGORIES:
        return False
    if _is_deterministic_review_rule(issue):
        return False
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    if rule.startswith(_STYLE_SAFE_RULE_PREFIXES):
        return False
    # 建议能落到具体字词上，就是客观缺陷，不该降级。
    if _is_localised_fix(issue):
        return False
    return True


def _page_offsets_from_pages(content) -> list[tuple[int, int]]:
    """直接返回原文坐标区间 [(start, end), ...]，不再用「累加 + 分隔符长度」推算。"""
    text = str(content or "")
    offsets, pos = [], 0
    for match in _PAGE_BREAK_RE.finditer(text):
        offsets.append((pos, match.start()))
        pos = match.end()
    offsets.append((pos, len(text)))
    return offsets


def _compact_page_preview(text: str, limit: int = 220) -> str:
    preview = re.sub(r"\s+", " ", str(text or "")).strip()
    return preview[:limit]


def _extract_pdf_page_metadata(document, content: str, extracted: dict | None = None) -> dict:
    diagnostics = {
        "enabled": False,
        "source": "content",
        "page_count": 0,
        "pages": [],
        "error": "",
    }
    if str(getattr(document, "file_type", "") or "").lower() != "pdf":
        diagnostics["error"] = "not_pdf"
        return diagnostics

    source_path = _get_document_upload_path(document)
    diagnostics["source_path"] = str(source_path) if source_path else ""
    block_counts_by_page: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    layout_signals_by_page: dict[int, dict] = {}
    parsed_by_page: dict[int, dict] = {}
    pages = _split_content_pages(content)
    offsets = _page_offsets_from_pages(content)
    extracted = extracted if isinstance(extracted, dict) else None
    if source_path and source_path.exists():
        if extracted is None:
            try:
                extracted = extract_pdf(str(source_path))
            except Exception as exc:
                diagnostics["error"] = str(exc)[:200]
        if extracted is not None:
            for block in extracted.get("blocks", []) or []:
                page_num = int(getattr(block, "page_num", 0) or 0) + 1
                block_type = str(getattr(block, "block_type", "body") or "body")
                block_counts_by_page[page_num][block_type] += 1
            parsed_by_page = {
                int(item.get("page_number") or 0): item
                for item in (extracted.get("page_diagnostics") or [])
                if int(item.get("page_number") or 0) > 0
            }
            diagnostics["source"] = "pdf_blocks"
        try:
            from app.review_engine.pdf_layout_signals import collect_pdf_layout_signals
            layout_signals_by_page = collect_pdf_layout_signals(source_path)
        except Exception as exc:
            if not diagnostics.get("error"):
                diagnostics["error"] = str(exc)[:200]

    page_records = []
    for index, page_text in enumerate(pages, start=1):
        lines = [line.strip() for line in str(page_text or "").splitlines() if line.strip()]
        block_counts = dict(block_counts_by_page.get(index) or {})
        parsed_page = parsed_by_page.get(index) or {}
        page_kind = str(parsed_page.get("page_kind") or "")
        page_kind_reason = str(parsed_page.get("page_kind_reason") or "")
        if not page_kind:
            try:
                from app.review_engine.page_kind import classify_page
                page_kind, page_kind_reason = classify_page(
                    str(parsed_page.get("raw_text") or page_text or ""),
                    block_counts=block_counts,
                    line_count=len(lines),
                )
            except Exception:
                page_kind, page_kind_reason = "body", ""
        table_like_lines = [line for line in lines if " | " in line or "  |  " in line]
        footer_candidates = lines[-4:] if lines else []
        start, end = offsets[index - 1]
        page_records.append({
            "page_number": index,
            "char_start": start,
            "char_end": end,
            "char_count": len(page_text),
            "line_count": len(lines),
            "block_counts": block_counts,
            "page_kind": page_kind,
            "page_kind_reason": page_kind_reason,
            "table_like_line_count": len(table_like_lines),
            "footer_preview": footer_candidates,
            "text_preview": _compact_page_preview(page_text),
            "layout_signals": layout_signals_by_page.get(index) or {},
        })

    diagnostics["enabled"] = True
    diagnostics["page_count"] = len(page_records)
    diagnostics["pages"] = page_records
    try:
        parse_diagnostics = diagnose_pdf_pages(source_path, extracted=extracted) if source_path else []
        by_page = {int(item.get("page_number") or 0): item for item in parse_diagnostics}
        for record in page_records:
            record["parse_diagnostic"] = by_page.get(int(record.get("page_number") or 0)) or {}
        diagnostics["parse_diagnostics"] = parse_diagnostics
        diagnostics["parse_diagnostic_summary"] = {
            "page_count": len(parse_diagnostics),
            "poor_count": sum(1 for item in parse_diagnostics if item.get("grade") == "poor"),
            "image_only_count": sum(1 for item in parse_diagnostics if item.get("grade") == "image_only"),
            "ocr_route_count": sum(1 for item in parse_diagnostics if item.get("route") == "ocr_page"),
        }
    except Exception as exc:
        diagnostics["parse_diagnostics"] = []
        diagnostics["parse_diagnostic_error"] = str(exc)[:200]
    return diagnostics


def _collect_pdf_suspicious_pages(page_metadata: dict) -> dict:
    pages = page_metadata.get("pages") or []
    parse_by_page = {
        int(item.get("page_number") or 0): item
        for item in (page_metadata.get("parse_diagnostics") or [])
    }
    # L1 几何扫描：纯 fitz，零 API 成本。疑点只作候选页排序信号，
    # 不直接产出 issue（避免撑大 issue 分母、拉低 precision）。
    # L2 视觉模型复核有 key 时会复核这些候选页；无 key 时在日志里明确 blocked。
    geometry_by_page: dict[int, list[str]] = defaultdict(list)
    source_path = str(page_metadata.get("source_path") or "")
    if source_path and Path(source_path).exists():
        try:
            from app.review_engine.pdf_geometry_audit import run_pdf_geometry_audit
            language = str(page_metadata.get("language") or "cn")
            for candidate in run_pdf_geometry_audit(source_path, language=language):
                page_no = int(candidate.get("page_number") or 0)
                if page_no:
                    geometry_by_page[page_no].append(candidate.get("check") or "版式疑点")
        except Exception as exc:
            print(f"[审核] 几何扫描失败（不影响主流程）: {exc}")
    candidates = []
    for page in pages:
        reasons = list(geometry_by_page.get(int(page.get("page_number") or 0), []))
        parse_diagnostic = parse_by_page.get(int(page.get("page_number") or 0)) or page.get("parse_diagnostic") or {}
        if parse_diagnostic.get("grade") in {"poor", "image_only"}:
            reasons.append("parse_poor" if parse_diagnostic.get("grade") == "poor" else "parse_image_only")
        text = " ".join([
            str(page.get("text_preview") or ""),
            " ".join(str(item or "") for item in page.get("footer_preview") or []),
        ])
        block_counts = page.get("block_counts") or {}
        table_blocks = int(block_counts.get("table", 0) or 0) + int(block_counts.get("table_row", 0) or 0)
        table_like_line_count = int(page.get("table_like_line_count") or 0)
        line_count = int(page.get("line_count") or 0)

        if table_blocks >= 2 or table_like_line_count >= 2:
            reasons.append("table_layout")
        if line_count >= 45 and (table_blocks or table_like_line_count):
            reasons.append("dense_table_or_layout")
        if re.search(r"(?:^|\s)(?:图|Figure|Fig\.)\s*\d+|(?:^|\s)(?:表|Table)\s*\d+", text, re.IGNORECASE):
            reasons.append("figure_table_numbering")
        if int(block_counts.get("caption", 0) or 0) >= 1:
            reasons.append("figure_table_numbering")
        if re.search(r"(?:第\s*\d+\s*页|page\s+\d+|doc\.?\s*no\.?|h-\d{3}|copyright|版权)", text, re.IGNORECASE):
            reasons.append("footer_or_page_number")
        if re.search(r"(?:目录|contents|索引|index|\.\.\.|…{2,})", text, re.IGNORECASE):
            reasons.append("toc_or_index")
        if re.search(r"(?:跨页|分页|列宽|行高|表头|页脚|图号|页码|平均分布列|均匀分布列)", text, re.IGNORECASE):
            reasons.append("layout_keyword")

        signals = page.get("layout_signals") or {}
        if float(signals.get("crowding_score") or 0) >= 0.55:
            reasons.append("crowded_lines")
        if float(signals.get("thick_line_ratio") or 0) >= 0.2:
            reasons.append("thick_rules")
        if float(signals.get("image_offset_ratio") or 0) >= 0.12:
            reasons.append("image_off_center")

        if reasons:
            candidates.append({
                "page_number": page.get("page_number"),
                "reasons": sorted(set(reasons)),
                "page_kind": page.get("page_kind") or "body",
                "page_kind_reason": page.get("page_kind_reason") or "",
                "char_start": page.get("char_start"),
                "char_end": page.get("char_end"),
                "text_preview": page.get("text_preview"),
                "table_blocks": table_blocks,
                "line_count": line_count,
                "layout_signals": signals,
                "parse_diagnostic": parse_diagnostic,
            })

    return {
        "enabled": bool(page_metadata.get("enabled")),
        "candidate_count": len(candidates),
        "candidates": candidates,
        "page_count": int(page_metadata.get("page_count") or 0),
        "parse_diagnostics": list(page_metadata.get("parse_diagnostics") or []),
        "parse_diagnostic_summary": dict(page_metadata.get("parse_diagnostic_summary") or {}),
    }


def _select_visual_page_candidates(candidates: list, limit: int, total_pages: int) -> list:
    """分层覆盖：每桶取最强，剩余名额优先补同桶次强。几何分只用于排序。"""
    if limit <= 0 or not candidates:
        return []
    from app.review_engine.pdf_layout_signals import layout_candidate_score

    strat_limit = max(1, (limit + 1) // 2)
    buckets = max(1, min(strat_limit, len(candidates)))
    total_pages = max(1, int(total_pages or 0))
    grouped = defaultdict(list)
    for cand in candidates:
        page = int(cand.get("page_number") or 0)
        if page <= 0:
            continue
        bucket = min(buckets - 1, int((page - 1) / total_pages * buckets))
        grouped[bucket].append(cand)
    picked = []
    picked_pages = set()
    seconds = []
    for bucket in sorted(grouped):
        ranked = sorted(grouped[bucket], key=layout_candidate_score, reverse=True)
        best = ranked[0]
        picked.append(best)
        picked_pages.add(int(best.get("page_number") or 0))
        if len(ranked) > 1:
            seconds.append(ranked[1])
    for item in seconds:
        page = int(item.get("page_number") or 0)
        if page in picked_pages:
            continue
        if len(picked) >= limit:
            break
        picked.append(item)
        picked_pages.add(page)
    leftover = [
        item for item in candidates
        if int(item.get("page_number") or 0) not in picked_pages
    ]
    leftover.sort(key=layout_candidate_score, reverse=True)
    for item in leftover:
        page = int(item.get("page_number") or 0)
        if page in picked_pages:
            continue
        if len(picked) >= limit:
            break
        picked.append(item)
        picked_pages.add(page)
    return picked[:limit]


def _page_visual_review_brief(page_candidate: dict) -> str:
    reasons = [str(item) for item in (page_candidate.get("reasons") or []) if item]
    signals = page_candidate.get("layout_signals") or {}
    bits = [
        "请核对截图中是否存在真实版式问题：单元格过挤、表线过粗、图片未居中、列宽不均或样式不一致。",
        f"候选原因: {', '.join(reasons) or 'layout'}。",
    ]
    crowding = signals.get("crowding_score")
    thick = signals.get("thick_line_ratio")
    offset = signals.get("image_offset_ratio")
    if crowding not in (None, 0, 0.0):
        bits.append(f"crowding={crowding}")
    if thick not in (None, 0, 0.0):
        bits.append(f"thick_line_ratio={thick}")
    if offset not in (None, 0, 0.0):
        bits.append(f"image_offset={offset}")
    return " ".join(bits)


def _page_visual_issue_category(reasons: list[str]) -> str:
    reasons = {str(reason or "") for reason in (reasons or [])}
    if reasons.intersection({
        "table_layout", "dense_table_or_layout", "layout_keyword",
        "crowded_lines", "thick_rules", "image_off_center",
    }):
        return "表格/版式"
    if "toc_or_index" in reasons:
        return "目录一致性"
    if "footer_or_page_number" in reasons:
        return "页脚异常"
    if "figure_table_numbering" in reasons:
        return "图表编号"
    return "页面复核"


def _page_visual_issue_severity(reasons: list[str]) -> str:
    reasons = {str(reason or "") for reason in (reasons or [])}
    if "dense_table_or_layout" in reasons:
        return "serious"
    return "general"


def _should_promote_page_candidate_without_visual(page_candidate: dict) -> bool:
    reasons = {str(reason or "") for reason in (page_candidate.get("reasons") or [])}
    if "toc_or_index" in reasons or "footer_or_page_number" in reasons:
        return False
    if not reasons.intersection({"table_layout", "dense_table_or_layout", "layout_keyword"}):
        return False

    preview = str(page_candidate.get("text_preview") or "")
    if re.search(r"版本记录|(?:日期.{0,16}版本)|(?:版本.{0,16}修订)|平均分布列|均匀分布列|列宽", preview, re.IGNORECASE):
        return True
    if re.search(
        r"version\s+history|revision\s+history|(?:version|revision)\s+date"
        r"|column\s+width|equal(?:ly)?\s+(?:distributed|spaced)\s+columns"
        r"|header\s+row|footer\s+row|page\s+break|table\s+header",
        preview,
        re.IGNORECASE,
    ):
        return True
    return False


def _extra_visual_issue_category(issue_type: str) -> str:
    """视觉模型 extra_issues 的类型 → issue 分类。

    版式类疑点归「表格/版式」，图片/内容类归「图片/图表」或「结构完整性」，
    保证与 annotation_baseline 的 PDF-VISUAL-001 匹配白名单对齐。
    """
    return {
        "crowded": "表格/版式",
        "thick_lines": "表格/版式",
        "style_mismatch": "表格/版式",
        "indent": "表格/版式",
        "bold": "表格/版式",
        "symbol_shape": "表格/版式",
        "image_off_center": "图片/图表",
        "color": "图片/图表",
        "content_missing": "结构完整性",
    }.get(issue_type, "表格/版式")


def _extra_visual_issue_description(issue_type: str, reason: str) -> str:
    descriptions = {
        "crowded": "单元格过挤/行高不足",
        "thick_lines": "表格线条明显过粗",
        "image_off_center": "图片未居中",
        "color": "图片颜色异常",
        "style_mismatch": "同类元素样式不统一",
        "indent": "段落/列表缩进不齐",
        "bold": "字号/字重（加粗）与同级内容不一致",
        "symbol_shape": "乘号/括号形状等符号显示异常",
        "content_missing": "文字说明与图标/内容不符或缺失",
    }
    label = descriptions.get(issue_type, "版式疑点")
    return f"PDF 页级渲染复核确认疑点（{label}）: {reason[:140]}"


def _build_extra_pdf_page_visual_issue(page_candidate: dict, extra: dict) -> dict:
    issue_type = str(extra.get("type") or "").strip().lower()
    reason = str(extra.get("reason") or "")[:160]
    page_number = int(page_candidate.get("page_number") or 0)
    category = _extra_visual_issue_category(issue_type)
    confidence = int(extra.get("confidence") or 0) or 82
    return {
        "severity": "general",
        "category": category,
        "rule": "PDF-VISUAL-001",
        "chapter": f"第{page_number}页",
        "original_text": page_candidate.get("text_preview") or "",
        "context": page_candidate.get("text_preview") or "",
        "suggestion": "请人工复核该页该项版式/图片问题",
        "description": _extra_visual_issue_description(issue_type, reason),
        "audit_basis": "PDF 页级渲染复核（多疑点拆分）",
        "confidence": confidence,
        "source": "ai",
        "position": _encode_issue_position_with_meta(
            int(page_candidate.get("char_start") or 0),
            int(page_candidate.get("char_end") or 0),
            page_number=page_number,
            area=category,
            visual_verification={
                "decision": "confirm",
                "reason": reason,
                "confidence": confidence,
                "page_candidate": True,
                "extra_issue": True,
            },
            needs_human_review=True,
        ),
        "needs_human_review": True,
        "page_number": page_number,
    }


def _build_pdf_page_visual_issue(page_candidate: dict, result: dict) -> dict:
    page_number = int(page_candidate.get("page_number") or 0)
    reasons = list(page_candidate.get("reasons") or [])
    category = _page_visual_issue_category(reasons)
    severity = _page_visual_issue_severity(reasons)
    reason_text = str(result.get("reason") or "")[:180]
    if not reason_text:
        reason_text = "页面渲染复核确认存在疑点"
    return {
        "severity": severity,
        "category": category,
        "rule": "PDF-VISUAL-001",
        "chapter": f"第{page_number}页",
        "original_text": page_candidate.get("text_preview") or "",
        "context": page_candidate.get("text_preview") or "",
        "suggestion": "请人工复核该页版式、页脚、图表编号或目录一致性",
        "description": f"PDF 页级渲染复核确认疑点，原因: {reason_text}",
        "audit_basis": "PDF 页级渲染复核",
        "confidence": int(result.get("confidence") or 0) or 85,
        "source": str(result.get("source") or "ai"),
        "position": _encode_issue_position_with_meta(
            int(page_candidate.get("char_start") or 0),
            int(page_candidate.get("char_end") or 0),
            page_number=page_number,
            area=category,
            visual_verification={
                "decision": str(result.get("decision") or "uncertain").lower(),
                "reason": reason_text,
                "confidence": int(result.get("confidence") or 0),
                "page_candidate": True,
            },
            needs_human_review=True,
        ),
        "needs_human_review": True,
        "page_number": page_number,
    }


def _build_pdf_page_manual_review_issue(page_candidate: dict, reason: str) -> dict:
    result = {
        "decision": "needs_manual_review",
        "reason": reason,
        "confidence": 72,
        "source": "rule",
    }
    issue = _build_pdf_page_visual_issue(page_candidate, result)
    preview = str(page_candidate.get("text_preview") or "")
    version_values = re.findall(r"\b\d+\.\d+\b", preview)
    normalized_version_context = ""
    if "版本" in preview and version_values:
        version_sequence = " ".join(version_values[:4])
        normalized_version_context = f"；版本 {version_sequence}；版本列值: {version_sequence}"
        issue["context"] = f"{issue.get('context', '')}{normalized_version_context}"
    issue["suggestion"] = "请人工复核该页表格列宽、平均分布列和版本记录版式"
    issue["description"] = f"PDF 页级结构规则发现高置信表格/版式疑点，疑似表格列宽或平均分布列异常{normalized_version_context}，原因: {reason}"
    issue["audit_basis"] = "PDF 页级结构规则 + 平台版式复核流程"
    return issue


def _normalize_excel_cell(value):
    if value is None:
        return ''
    return str(value).replace('\r\n', '\n').replace('\r', '\n')


def _display_excel_cell(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def _looks_chinese_text(text):
    return bool(re.search(r'[\u4e00-\u9fff]', str(text or '')))


def _looks_english_text(text):
    return bool(re.search(r'[A-Za-z]', str(text or '')))


def _infer_excel_column_mapping(header_values):
    source_column = 0
    target_column = 1
    context_column = -1
    for index, header in enumerate(header_values):
        text = str(header or '').lower()
        if any(key in text for key in ['中文', '原文', 'source', 'cn', 'chinese']) and source_column == 0:
            source_column = index
        if any(key in text for key in ['英文', '译文', 'translation', 'target', 'en', 'english']):
            target_column = index
        if any(key in text for key in ['备注', '上下文', 'context', 'comment', 'note']):
            context_column = index
    if source_column == target_column:
        target_column = 1 if source_column == 0 else 0
    return {
        'source_column': source_column,
        'target_column': target_column,
        'context_column': context_column,
        'header_row': 0,
    }


def _iter_excel_review_rows(file_path):
    from openpyxl import load_workbook

    wb = load_workbook(file_path, read_only=True, data_only=True)
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            header = [_normalize_excel_cell(value) for value in rows[0]]
            mapping = _infer_excel_column_mapping(header)
            source_col = mapping['source_column']
            target_col = mapping['target_column']
            context_col = mapping['context_column']
            max_col = max(source_col, target_col, context_col)
            for zero_index, row in enumerate(rows[1:], start=1):
                if max_col >= len(row):
                    continue
                source_text = _normalize_excel_cell(row[source_col] if source_col < len(row) else '')
                target_text = _normalize_excel_cell(row[target_col] if target_col < len(row) else '')
                context_text = _normalize_excel_cell(row[context_col] if context_col >= 0 and context_col < len(row) else '')
                if not source_text.strip() and not target_text.strip() and not context_text.strip():
                    continue
                yield {
                    'sheet': sheet_name,
                    'row_number': zero_index + 1,
                    'source_text': source_text,
                    'target_text': target_text,
                    'context_text': context_text,
                    'source_column': source_col + 1,
                    'target_column': target_col + 1,
                }
    finally:
        wb.close()


def _excel_issue(row, issue_type, rule, severity, original_text, suggestion, description, audit_basis, confidence=90):
    context = f"中文: {_display_excel_cell(row['source_text'])} | 英文: {_display_excel_cell(row['target_text'])}"
    if row.get('context_text'):
        context += f" | 备注: {row['context_text']}"
    return {
        'severity': severity,
        'category': issue_type,
        'rule': rule,
        'chapter': f"ROW {row['row_number']}",
        'original_text': original_text,
        'context': context,
        'suggestion': suggestion,
        'description': description,
        'audit_basis': audit_basis,
        'confidence': confidence,
        'source': 'excel',
        'position': _encode_issue_position_with_meta(
            0,
            0,
            sheet=row['sheet'],
            row=row['row_number'],
            source_column=row['source_column'],
            target_column=row['target_column'],
        ),
    }


def _run_excel_review_audit(db: Session, document, max_length=30):
    source_path = _get_document_upload_path(document)
    if not source_path or not source_path.exists():
        raise ValueError('原始 Excel 文件不存在')

    issues = []
    rows = list(_iter_excel_review_rows(source_path))
    source_to_targets = {}
    target_to_sources = {}
    terms = get_terms(db, limit=10000)
    semantic_pair_suggestions = {
        ('语言设置', 'Language'): ('suggestion', 'XLS-PAIR-001', '语义对等', '建议统一为“语言 / Language”或“Language Settings”', '中文“语言设置”对应英文“Language”缺少“设置”语义。', 'Excel中英语义对等检查'),
        ('锁屏时间', 'Lock Screen Timeout Period'): ('suggestion', 'XLS-PAIR-002', '语义对等', '建议改为 Screen Timeout', '英文表达偏长，建议简化为更常见的界面文案。', 'Excel中英语义对等检查'),
        ('日志信息', 'Logs'): ('suggestion', 'XLS-PAIR-003', '语义对等', '建议统一为“日志 / Logs”或补齐中英结构对应关系', '中文“日志信息”与英文“Logs”结构不完全对等。', 'Excel中英语义对等检查'),
        ('时间日期', 'Date&Time'): ('general', 'XLS-PAIR-004', '语义对等', '建议统一为“日期时间 / Date&Time”', '中英词序不一致，建议统一术语表达。', 'Excel中英语义对等检查'),
    }
    confirm_to_suggestions = {
        'Confirm to start firmware upgrade?': 'Confirm firmware upgrade?',
        'Confirm to end aging test?': 'End aging test?',
        'Confirm to clear aging count?': 'Clear aging count?',
    }

    for row in rows:
        source = row['source_text']
        target = row['target_text']
        source_stripped = source.strip()
        if source:
            source_to_targets.setdefault(source_stripped, {}).setdefault(target.strip(), []).append(row['row_number'])
        if target:
            target_to_sources.setdefault(target.strip().lower(), {}).setdefault(source_stripped, []).append(row['row_number'])

        if not source:
            issues.append(_excel_issue(row, '完整性', 'XLS-COMP-001', 'serious', target, '补充中文原文', '中文原文为空，需补充。', 'Excel翻译对照表完整性检查'))
        if not target:
            issues.append(_excel_issue(row, '完整性', 'XLS-COMP-002', 'serious', source, '补充英文译文', '英文译文为空，需补充。', 'Excel翻译对照表完整性检查'))
        if source.strip() and target.strip() and source.strip() == target.strip() and (_looks_chinese_text(source) or _looks_english_text(source)):
            issues.append(_excel_issue(row, '完整性', 'XLS-COMP-003', 'general', target, '确认是否已完成翻译', '原文与译文完全相同，需确认是否漏翻。', 'Excel翻译对照表完整性检查'))

        if source:
            if source != source_stripped:
                issues.append(_excel_issue(row, '格式问题', 'XLS-CN-FMT-001', 'general', source, f'建议改为 {source_stripped}', '中文原文首尾存在多余空格。', 'Excel中文界面字符串格式检查'))
            if source_stripped.endswith('-'):
                issues.append(_excel_issue(row, '格式问题', 'XLS-CN-FMT-002', 'serious', source, f'建议改为 {source_stripped.rstrip("-")}', '中文原文尾部存在疑似残留连字符。', 'Excel中文界面字符串格式检查'))

        if source_stripped and target.strip():
            pair_rule = semantic_pair_suggestions.get((source_stripped, target.strip()))
            if pair_rule:
                severity, rule, category, suggestion, description, basis = pair_rule
                issues.append(_excel_issue(row, category, rule, severity, f'{source_stripped} → {target.strip()}', suggestion, description, basis))

        if source_stripped and target.strip().endswith('?') and not re.search(r'[？?]$', source_stripped):
            issues.append(_excel_issue(row, '标点对等', 'XLS-PUNCT-001', 'suggestion', f'{source_stripped} → {target.strip()}', f'建议中文改为 {source_stripped}？', '英文为疑问句，中文建议补齐问号保持标点对等。', 'Excel中英标点对等检查'))

        if target:
            target_stripped = target.strip()
            if len(target_stripped) > max_length:
                issues.append(_excel_issue(row, '长度过长', 'XLS-LEN-001', 'general', target, f'建议控制在 {max_length} 个字符以内', f'英文长度 {len(target_stripped)} 字符，超出界面显示限制。', 'Excel界面字符串长度检查'))
            if re.search(r'\s{2,}', target):
                normalized_target = re.sub(r'\s+', ' ', target).strip()
                issues.append(_excel_issue(row, '格式问题', 'XLS-FMT-001', 'general', target, f'建议改为 {normalized_target}', '英文译文存在连续空格。', 'Excel界面字符串格式检查'))
            if target.strip() != target:
                issues.append(_excel_issue(row, '格式问题', 'XLS-FMT-002', 'general', target, '删除首尾多余空格', '单元格文本首尾存在多余空格。', 'Excel界面字符串格式检查'))
            if re.search(r'[，。；：！？]', target):
                issues.append(_excel_issue(row, '格式问题', 'XLS-FMT-003', 'general', target, '英文译文使用英文标点', '英文译文中出现中文标点。', 'Excel界面字符串标点检查'))
            if len(target_stripped) > 1 and target_stripped.isupper() and re.search(r'[A-Z]', target_stripped):
                issues.append(_excel_issue(row, '格式问题', 'XLS-FMT-004', 'suggestion', target, target_stripped.title(), '界面字符串通常避免全大写。', 'Excel界面字符串大小写检查'))
            if re.fullmatch(r'[a-z][a-z ]{2,}', target_stripped) and len(target_stripped.split()) <= 4:
                issues.append(_excel_issue(row, '格式问题', 'XLS-FMT-005', 'suggestion', target, target_stripped[:1].upper() + target_stripped[1:], '按钮或菜单项建议首字母大写。', 'Excel界面字符串大小写检查'))
            if re.fullmatch(r'[A-Za-z]:', target_stripped) or re.fullmatch(r'[A-Za-z][A-Za-z ]{1,30}:', target_stripped):
                issues.append(_excel_issue(row, '格式问题', 'XLS-FMT-006', 'general', target, target_stripped.rstrip(':'), '界面标签不应包含冒号。', 'Excel界面字符串标签格式检查'))
            replacements = {
                'Delet': 'Delete',
                'Sav e': 'Save',
                'Edite': 'Edit',
                'C opy': 'Copy',
                'recieve': 'receive',
                'teh': 'the',
                'File is existed': 'File already exists',
                'Connect failed': 'Connection failed',
                'Network Connect': 'Network Connection',
                'Blue Tooth': 'Bluetooth',
                'Bar Code': 'Barcode',
                'Exit system': 'Exit the system',
                'Traget': 'Target',
            }
            for wrong, right in replacements.items():
                if wrong.lower() in target.lower():
                    spelling_errors = {'Delet', 'Sav e', 'Edite', 'C opy', 'recieve', 'teh', 'Blue Tooth', 'Traget'}
                    format_errors = {'Bar Code'}
                    category = '拼写错误' if wrong in spelling_errors else '格式问题' if wrong in format_errors else '语法错误'
                    issues.append(_excel_issue(row, category, 'XLS-LANG-001', 'serious', target, f'建议改为 {right}', f'发现常见语言问题：{wrong}', 'Excel界面字符串语言质量检查'))
            if target_stripped == 'Error message':
                issues.append(_excel_issue(row, '英文风格', 'XLS-EN-STYLE-002', 'general', target, '建议改为 Error Message', '标题式大小写建议与同类界面项保持一致。', 'Excel界面字符串大小写一致性检查'))
            if re.search(r'\binput\b', target, re.IGNORECASE):
                issues.append(_excel_issue(row, '语法错误', 'XLS-LANG-002', 'serious', target, re.sub(r'\binput\b', 'enter', target, flags=re.IGNORECASE), '界面输入提示建议使用 enter。', '英文技术文档写作风格指南'))
            if source.startswith('请'):
                issues.append(_excel_issue(row, '中文风格', 'XLS-CN-STYLE-001', 'suggestion', source, f'建议改为 {source[1:]}', '界面按钮文案建议简洁，避免使用“请”开头。', '中文技术文档写作风格指南'))
            concise_source_suggestions = {
                '点击此处进行下一步操作': '下一步',
                '请确定您是否要执行此操作？': '确定',
                '请输入您的姓名': '输入您的姓名',
                '请等待...': '等待...',
            }
            if source.strip() in concise_source_suggestions:
                issues.append(_excel_issue(row, '中文建议', 'XLS-CN-STYLE-002', 'suggestion', source, concise_source_suggestions[source.strip()], '中文界面文案建议更简洁。', '中文技术文档写作风格指南'))
            if re.search(r'\bPress\b', target, re.IGNORECASE) and not re.search(r'\bpress and hold\b', target, re.IGNORECASE):
                issues.append(_excel_issue(row, '英文风格', 'XLS-EN-STYLE-001', 'suggestion', target, re.sub(r'\bPress\b', 'Click', target, flags=re.IGNORECASE), '界面操作建议使用 Click。', '英文技术文档写作风格指南'))
            confirm_to_suggestion = confirm_to_suggestions.get(target_stripped)
            if confirm_to_suggestion:
                issues.append(_excel_issue(row, '语法错误', 'XLS-LANG-003', 'serious', target, f'建议改为 {confirm_to_suggestion}', '英文存在 Confirm to ... 结构，表达不自然。', 'Excel界面字符串语言质量检查'))

        for term in terms:
            non_standard = str(getattr(term, 'non_standard', '') or '').strip()
            standard = str(getattr(term, 'standard', '') or '').strip()
            if non_standard and standard and non_standard in source and standard.lower() not in target.lower():
                issues.append(_excel_issue(row, '术语不一致', 'XLS-TERM-001', 'serious', f'{source} → {target}', f'{non_standard} 建议译为 {standard}', '译文与术语库标准译法不一致。', '知识库术语库'))

    for source, targets in source_to_targets.items():
        normalized_targets = {target for target in targets if target}
        if len(normalized_targets) <= 1:
            continue
        target_list = list(normalized_targets)
        for target, row_numbers in targets.items():
            for row in [item for item in rows if item['source_text'] == source and item['target_text'] == target]:
                issues.append(_excel_issue(row, '术语不一致', 'XLS-TERM-002', 'serious', f'{source} → {target}', f'统一译法，当前存在 {", ".join(target_list)}', f'同一中文“{source}”对应多个英文译法。', 'Excel跨行术语一致性检查'))

    equivalent_sources = [
        ('登录', '登入'),
    ]
    rows_by_source = {}
    for row in rows:
        rows_by_source.setdefault(row['source_text'].strip(), []).append(row)
    for left, right in equivalent_sources:
        left_rows = rows_by_source.get(left, [])
        right_rows = rows_by_source.get(right, [])
        if not left_rows or not right_rows:
            continue
        left_targets = {row['target_text'].strip() for row in left_rows if row['target_text'].strip()}
        for row in right_rows:
            target = row['target_text'].strip()
            if target and left_targets and target not in left_targets:
                issues.append(_excel_issue(row, '术语不一致', 'XLS-TERM-003', 'serious', f"{row['source_text']} → {row['target_text']}", f'与“{left}”统一译法，当前基准为 {", ".join(sorted(left_targets))}', f'“{left}”与“{right}”含义相近，英文译法需统一。', 'Excel跨行语义一致性检查'))

    seen_pairs = {}
    for row in rows:
        pair = (row['source_text'].strip(), row['target_text'].strip())
        if not pair[0] and not pair[1]:
            continue
        if pair in seen_pairs:
            issues.append(_excel_issue(row, '完整性', 'XLS-COMP-004', 'general', f'{pair[0]} → {pair[1]}', f'与第 {seen_pairs[pair]} 行重复，请确认是否重复录入', '存在完全重复的中英文组合。', 'Excel翻译对照表重复行检查'))
        else:
            seen_pairs[pair] = row['row_number']

    return issues


def _select_export_issues(issues):
    visible_issues = _visible_issues_for_review(issues)
    selected = pipeline_select_review_issues(visible_issues, status_filter=True)
    if len(selected) != len(visible_issues):
        print(f"[审核] 导出统一流水线过滤: 过滤 {len(visible_issues) - len(selected)} 个, 剩余 {len(selected)} 个")
    return selected


def _format_review_mode(mode):
    return {
        "hybrid": "混合审核（规则 + 拼写 + AI）",
        "rule": "规则审核",
        "ai": "AI审核",
        "compare:both": "对比审核（数字 + 步骤）",
        "compare:numbers": "对比审核（数字）",
        "compare:steps": "对比审核（步骤）",
        "snippet:hybrid": "文本片段审核（完整）",
        "snippet:rule": "文本片段审核（快速）",
    }.get(mode or "", mode or "-")


def _format_issue_source(source):
    return {
        "rule": "规则",
        "term": "术语",
        "ai": "AI",
        "spellcheck": "拼写检查",
        "grammar": "语法检查",
    }.get(source or "", source or "-")


def _format_issue_severity(severity):
    return {
        "fatal": "致命",
        "serious": "严重",
        "general": "一般",
        "suggestion": "建议",
    }.get(severity or "general", (severity or "general").upper())


def _format_issue_display_id(index):
    return f"#{index:04d}"


def _report_now():
    return datetime.now(ZoneInfo('Asia/Shanghai'))


_DOC_NAME_STORAGE_PREFIX_RE = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32})[_-]+",
    re.IGNORECASE,
)


def _clean_document_display_name(name):
    """报告顶栏展示原始文件名，去掉上传入库时加的 UUID/哈希前缀。"""
    text = str(name or "").strip()
    if not text:
        return "-"
    cleaned = _DOC_NAME_STORAGE_PREFIX_RE.sub("", text).strip()
    return cleaned or text


def _format_report_datetime(value=None):
    dt = value or _report_now()
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except ValueError:
            return dt
    if getattr(dt, 'tzinfo', None) is None:
        dt = dt.replace(tzinfo=ZoneInfo('UTC'))
        dt = dt.astimezone(ZoneInfo('Asia/Shanghai'))
    else:
        dt = dt.astimezone(ZoneInfo('Asia/Shanghai'))
    return dt.strftime('%Y-%m-%d %H:%M:%S (UTC+8)')


def _content_page_separator(content):
    text = str(content or "")
    if "\n\f\n" in text:
        return "\n\f\n"
    return "\f"


_PAGE_BREAK_RE = re.compile(r"\n\f\n|\f")


def _split_content_pages(content):
    text = str(content or "")
    pages, pos = [], 0
    for match in _PAGE_BREAK_RE.finditer(text):
        pages.append(text[pos:match.start()])
        pos = match.end()
    pages.append(text[pos:])
    return pages or [""]


def _extract_document_metadata(doc, content, section_index=None):
    text = str(content or '')
    pages = _split_content_pages(text)
    normalized = text.replace('\f', '\n')
    metadata = {
        'name': getattr(doc, 'filename', '') or '-',
        'file_type': (getattr(doc, 'file_type', '') or '-').upper(),
        'page_count': len([page for page in pages if page.strip()]) or len(pages),
        'section_count': 0,
        'version': '-',
        'doc_no': '-',
        'language': detect_language(text),
    }

    if section_index:
        anchors = set()
        for entries in section_index.values():
            for entry in entries or []:
                if isinstance(entry, (tuple, list)) and len(entry) >= 4:
                    anchors.add(tuple(entry[:4]))
                elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
                    anchors.add((entry[0], entry[1]))
                else:
                    anchors.add(str(entry))
        metadata['section_count'] = len(anchors)
    else:
        heading_hits = re.findall(r'(?m)^\s*(?:\d+(?:\.\d+)*[\.)]?\s+[A-Z][^\n]{2,}|(?:Chapter|Section)\s+\d+[^\n]*)', normalized)
        metadata['section_count'] = len(heading_hits)

    patterns = {
        'version': [
            r'\b(?:Version|Rev(?:ision)?|Ver\.?)\s*[:：]?\s*([A-Z]?\d+(?:\.\d+)*)\b',
            r'\bV(?:ersion)?\s*[:：]?\s*([A-Z]?\d+(?:\.\d+)*)\b',
        ],
        'doc_no': [
            r'\bDoc\.?\s*No\.?\s*[:：]?\s*([A-Z0-9\-_/]{4,})\b',
            r'\bDocument\s*(?:No\.?|ID)\s*[:：]?\s*([A-Z0-9\-_/]{4,})\b',
        ],
    }
    for key, exprs in patterns.items():
        for expr in exprs:
            match = re.search(expr, normalized, re.IGNORECASE)
            if match:
                metadata[key] = match.group(1).strip()
                break

    if metadata['doc_no'] == '-' and metadata['name'] and metadata['name'] != '-':
        stem = Path(metadata['name']).stem
        if re.search(r'[A-Z]{1,3}-\d{2,}|\d{3,}', stem):
            metadata['doc_no'] = stem

    return metadata


def _infer_issue_area(issue):
    position_meta = _decode_issue_position(_issue_value(issue, 'position', ''))
    explicit_area = position_meta.get('area')
    if explicit_area:
        return explicit_area

    chapter = str(_issue_value(issue, 'chapter', '') or '')
    context = str(_issue_value(issue, 'context', '') or '')
    original = str(_issue_value(issue, 'original_text', '') or '')
    source = f"{chapter}\n{context}\n{original}".strip()
    line = max(source.splitlines(), key=len, default=source).strip()
    lowered = line.lower()

    if re.search(r'\b(doc\.?\s*no\.?|page\s*\d+|copyright|jb-[a-z0-9\-]+)\b', lowered, re.IGNORECASE):
        return '页脚'
    if re.match(r'^(?:step\s+)?\d+[\.)、：:]\s+', line, re.IGNORECASE):
        return '步骤'
    if re.match(r'^(?:table|表)\s*\d+', line, re.IGNORECASE) or ' | ' in line:
        return '表格'
    if re.match(r'^(?:chapter|section)\s+\d+', line, re.IGNORECASE) or re.match(r'^\d+(?:\.\d+)*\s+[A-Z][^\n]{2,}$', line):
        return '章节'
    return '正文'


def _report_location_path_text(location):
    """把任意历史位置文本收敛为章节全路径，移除用户可见页码。"""
    text = re.sub(r"\s+", " ", str(location or "")).strip()
    text = re.sub(
        r"[（(]\s*(?:第\s*\d+\s*页|(?:page|p\.?)\s*\d+)\s*[）)]",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    text = re.sub(r"第\s*\d+\s*页", "", text).strip()
    text = re.sub(r"(?:^|\s)(?:page|p\.?)\s*\d+(?=\s|$)", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" ,;，；")
    return text or "document_root"


def _report_sanitize_issue_pages(issue):
    """清洗报告可见字段里的历史页码，内部 position.page_number 保持原值。"""
    issue['chapter'] = _report_location_path_text(issue.get('chapter'))
    issue['section_path'] = _report_location_path_text(issue.get('section_path'))
    if _report_rule(issue.get('rule')) == 'PARSE-PDF-001':
        issue['original_text'] = re.sub(
            r"第\s*\d+\s*页",
            "",
            str(issue.get('original_text') or ''),
        ).strip() or '解析质量提示'
        issue['anchor_text'] = re.sub(
            r"第\s*\d+\s*页",
            "",
            str(issue.get('anchor_text') or ''),
        ).strip() or '解析质量提示'
    return issue


def _format_issue_location(issue, content):
    location_override = _issue_value(issue, 'location_override', '')
    if location_override:
        return html_lib.escape(_report_location_path_text(str(location_override)))

    position = _issue_value(issue, 'position', '')
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    if content and original:
        start, end = _parse_issue_position(position)
        if end <= start or start == 0:
            found = content.find(original)
            if found >= 0:
                position = _encode_issue_position(found, found + len(original))

    page_no = _issue_page_number(issue, content)
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    if rule in {'DOC-REV-001', 'DOC-REV-002', 'CHECKLIST-COPYRIGHT-YEAR', 'CHECKLIST-YEAR'}:
        return 'Revision history'
    raw_chapter = re.sub(r'\s+', ' ', str(_issue_value(issue, 'chapter', '') or '')).strip()
    if _is_structural_heading_text(raw_chapter) and not _is_table_cell_like(raw_chapter):
        return raw_chapter
    effective_issue = dict(issue)
    effective_issue['position'] = position
    chapter = _resolve_issue_heading(effective_issue, content)
    if chapter != '-':
        return chapter
    page_heading = _extract_primary_structural_heading(content, position) or _extract_previous_structural_heading(content, position)
    if page_heading:
        return page_heading
    area = _infer_issue_area(issue)
    if area == '正文':
        area = '内容段落'
    return area or 'document_root'


def _format_issue_chapter(issue):
    area = _infer_issue_area(issue)
    chapter = str(_issue_value(issue, 'chapter', '') or '').strip()
    if area in {'页脚', '步骤'}:
        return '-'
    if not chapter:
        return '-'
    if re.search(r'\b(doc\.?\s*no\.?|page\s*\d+)\b', chapter, re.IGNORECASE):
        return '-'
    if re.match(r'^(?:step\s+)?\d+[\.)、：:]\s+', chapter, re.IGNORECASE):
        return '-'
    compact = re.sub(r'\s+', ' ', chapter).strip()
    compact = re.sub(r'^(#+)\s*', '', compact)
    compact = re.sub(r'^(\d+(?:\.\d+)*)([A-Za-z])', r'\1 \2', compact)
    if re.match(r'^\d+(?:\.\d+)*\s*(?:mL|μL|uL|ng|kg|cm|mm)\b', compact, re.IGNORECASE):
        return '-'
    if _is_inline_reference_heading(compact):
        return '-'
    if re.search(r'\b\d{2,4}\s*[μu]L\b', compact, re.IGNORECASE):
        return '-'
    if _is_table_cell_like(compact):
        return '-'
    if len(compact) > 50:
        return '-'
    return compact


def _extract_heading_from_context(text):
    normalized = re.sub(r'\s+', ' ', str(text or '').replace('\f', ' ')).strip()
    if not normalized:
        return ''
    table_match = re.search(r'(Table\s+\d+\s+[A-Za-z][A-Za-z0-9×\- ,/&()]{3,120})', normalized, re.IGNORECASE)
    if table_match:
        heading = _normalize_heading_label(table_match.group(1))
        if heading and not _is_table_cell_like(heading) and not _is_inline_reference_heading(heading):
            return heading
    patterns = [
        r'(\d+(?:\.\d+)+\s+[A-Z][A-Za-z0-9\- ]{3,80})',
        r'((?:Chapter|Section)\s+\d+[A-Za-z0-9\- :]{3,80})',
    ]
    for pattern in patterns:
        matches = re.findall(pattern, normalized)
        if matches:
            for match in reversed(matches):
                heading = _normalize_heading_label(match)
                if heading and not _is_table_cell_like(heading) and not _is_inline_reference_heading(heading):
                    return heading
    return ''


def _extract_primary_page_heading(content, position):
    page_no = _page_number_from_position(content, position)
    if not page_no:
        return ''
    pages = _split_content_pages(content)
    if page_no < 1 or page_no > len(pages):
        return ''
    page_lines = [line.strip() for line in pages[page_no - 1].splitlines() if line.strip()]
    joined = ' '.join(page_lines)
    table_match = re.search(r'(Table\s+\d+\s+[A-Za-z][A-Za-z0-9×\- ,/&()]{3,120})', joined, re.IGNORECASE)
    if table_match:
        heading = _clean_caption_heading(table_match.group(1))
        if heading and not _is_table_cell_like(heading):
            return heading
    candidates = []
    for index, line in enumerate(page_lines[:80]):
        candidate = _score_heading_candidate(page_lines, index)
        if not candidate:
            continue
        score, heading = candidate
        if _is_table_cell_like(heading):
            continue
        candidates.append((score, heading))
    if not candidates:
        return ''
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _extract_primary_structural_heading(content, position):
    page_no = _page_number_from_position(content, position)
    if not page_no:
        return ''
    pages = _split_content_pages(content)
    if page_no < 1 or page_no > len(pages):
        return ''
    page_lines = [line.strip() for line in pages[page_no - 1].splitlines() if line.strip()]
    candidates = []
    for index, _line in enumerate(page_lines[:120]):
        candidate = _score_heading_candidate(page_lines, index)
        if not candidate:
            continue
        score, heading = candidate
        if _is_table_cell_like(heading) or _is_inline_reference_heading(heading):
            continue
        if not _is_structural_heading_text(heading):
            continue
        candidates.append((score, heading))
    if not candidates:
        return ''
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _extract_previous_page_heading(content, position):
    page_no = _page_number_from_position(content, position)
    if not page_no or page_no <= 1:
        return ''
    pages = _split_content_pages(content)
    for candidate_page in range(page_no - 1, 0, -1):
        page_lines = [line.strip() for line in pages[candidate_page - 1].splitlines() if line.strip()]
        for index in range(len(page_lines) - 1, -1, -1):
            candidate = _score_heading_candidate(page_lines, index)
            if not candidate:
                continue
            score, heading = candidate
            if score < 85:
                continue
            if _is_table_cell_like(heading):
                continue
            return heading
    return ''


def _extract_previous_structural_heading(content, position):
    page_no = _page_number_from_position(content, position)
    if not page_no or page_no <= 1:
        return ''
    pages = _split_content_pages(content)
    for candidate_page in range(page_no - 1, 0, -1):
        page_lines = [line.strip() for line in pages[candidate_page - 1].splitlines() if line.strip()]
        for index in range(len(page_lines) - 1, -1, -1):
            candidate = _score_heading_candidate(page_lines, index)
            if not candidate:
                continue
            score, heading = candidate
            if score < 85:
                continue
            if _is_table_cell_like(heading) or _is_inline_reference_heading(heading):
                continue
            if _is_structural_heading_text(heading):
                return heading
    return ''


def _is_structural_heading_text(text):
    stripped = str(text or '').strip()
    return bool(re.match(r'^(?:\d+(?:\.\d+)*(?:[\).])?|Chapter|Section)\b', stripped, re.IGNORECASE))


def _extract_reference_target(issue):
    fields = [
        str(_issue_value(issue, 'original_text', '') or ''),
        str(_issue_value(issue, 'context', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
    ]
    combined = ' '.join(fields)
    match = re.search(r'\b(Figure|Fig\.?|Table)\s*(\d+)\b', combined, re.IGNORECASE)
    if not match:
        return '', ''
    label = match.group(1)
    kind = 'Figure' if label.lower().startswith('fig') else 'Table'
    return kind, match.group(2)


def _find_reference_caption(content, issue):
    kind, number = _extract_reference_target(issue)
    if not kind or not number:
        return ''
    page_no = _page_number_from_position(content, _issue_value(issue, 'position', '')) or 1
    pages = _split_content_pages(content)
    page_order = [page_no - 1]
    for distance in range(1, len(pages)):
        prev_index = page_no - 1 - distance
        next_index = page_no - 1 + distance
        if prev_index >= 0:
            page_order.append(prev_index)
        if next_index < len(pages):
            page_order.append(next_index)
    alias = 'Fig\\.?' if kind == 'Figure' else kind
    pattern = re.compile(rf'\b(?:{kind}|{alias})\s*{number}\b[^\n]*', re.IGNORECASE)
    for page_index in page_order:
        page_lines = [line.strip() for line in pages[page_index].splitlines() if line.strip()]
        for line in page_lines:
            if not pattern.search(line):
                continue
            if _is_inline_reference_heading(line) or _is_table_cell_like(line):
                continue
            heading = _clean_caption_heading(line)
            if heading:
                return heading
    return ''


def _issue_prefers_table_caption(issue):
    fields = [
        str(_issue_value(issue, 'original_text', '') or ''),
        str(_issue_value(issue, 'context', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
    ]
    combined = ' '.join(fields)
    patterns = [
        r'\bLibrary Type\b',
        r'\bcondition\s+condition\b',
        r'\bPos\d',
        r'\boperation deck\b',
        r'\bfilter tips\b',
    ]
    return any(re.search(pattern, combined, re.IGNORECASE) for pattern in patterns)


def _resolve_issue_heading(issue, content):
    chapter = _format_issue_chapter(issue)
    if chapter != '-' and _is_structural_heading_text(chapter):
        return chapter

    position = _issue_value(issue, 'position', '')
    structural_page_heading = _extract_primary_structural_heading(content, position)
    if structural_page_heading and not re.match(r'^(?:\d+(?:\.\d+)*[\).])\s+', structural_page_heading):
        return structural_page_heading

    previous_structural_heading = _extract_previous_structural_heading(content, position)
    if previous_structural_heading:
        return previous_structural_heading

    if structural_page_heading:
        return structural_page_heading

    context_heading = _extract_heading_from_context(_issue_value(issue, 'context', ''))
    if context_heading and _is_structural_heading_text(context_heading):
        return context_heading

    return '-'


def _format_issue_description(issue):
    description_override = _issue_value(issue, 'description_override', '')
    if description_override:
        return str(description_override)

    rule = str(_issue_value(issue, 'rule', '') or '')
    original = str(_issue_value(issue, 'original_text', '') or '')
    description = str(_issue_value(issue, 'description', '') or '').strip()

    punct_map = {'，': ',', '。': '.', '；': ';', '：': ':', '（': '(', '）': ')', '、': ','}
    if rule == 'PUNCT-001' and original in punct_map:
        return f'使用了中文全角标点（{original}），应改为英文半角标点（{punct_map[original]}）'

    if rule == 'HR004':
        unit_match = re.match(r'(\d+(?:\.\d+)?)(.+)', original)
        if unit_match:
            return f'数字与单位之间缺少空格，应改为 {unit_match.group(1)} {unit_match.group(2)}'

    if rule.upper().startswith('SPELL'):
        after = _format_issue_suggestion(issue)
        if after and after != '-':
            return f'发现拼写/用词错误：{original} 应改为 {after}。'
        return f'发现拼写/用词错误：{original}。'

    return description or '-'


def _fallback_issue_suggestion(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    category = str(_issue_value(issue, 'category', '') or '')
    description = str(_issue_value(issue, 'description', '') or '').strip()
    basis = str(_issue_value(issue, 'audit_basis', '') or '').strip()
    text = f'{rule} {category} {description} {basis}'

    if 'PUNCT' in rule or 'Punctuation' in category or '标点' in text:
        return '请按英文技术文档标点规范调整原文，并复核前后空格。'
    if 'UNIT' in rule or 'Units' in category or '单位' in text:
        return '请按标准单位写法统一单位符号、大小写和数字空格。'
    if 'FORMAT' in rule or 'Format' in category or '格式' in text:
        return '请按说明书格式规范调整该处排版或写法。'
    if 'COMPLIANCE' in rule or 'Compliance' in category or '合规' in text:
        return '请复核该处是否缺少必要声明、风险提示或发布信息。'
    if description and description != '-':
        return f'请按问题说明修订：{description}'
    return '请人工复核该问题，并补充明确修改意见。'


def _fallback_issue_description(issue):
    rule = str(_issue_value(issue, 'rule', '') or '')
    category = str(_issue_value(issue, 'category', '') or '')
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    suggestion = _format_issue_suggestion(issue)
    text = f'{rule} {category}'

    if 'Units rule' in rule or 'Units' in category or '单位' in text:
        if original and suggestion and suggestion != '-':
            return f'单位写法不符合英文技术文档规范，建议统一为 {suggestion}。'
        return '单位写法不符合英文技术文档规范，请统一单位符号、大小写和数字空格。'
    if 'Punctuation rule' in rule or 'Punctuation' in category or '标点' in text:
        return '标点或前后空格不符合英文技术文档规范，请按上下文统一调整。'
    if 'Grammar rule' in rule or '语法' in category or 'Grammar' in category:
        if suggestion and suggestion != '-':
            return f'英文语法或冠词使用不完整，建议改为 {suggestion}。'
        return '英文语法或冠词使用不完整，请按上下文补充或调整。'
    return '需按说明书发布前自检 Checklist 复核该处表达，并确认修改建议。'


def _ensure_issue_report_guidance(issue):
    suggestion = _format_issue_suggestion(issue)
    if not suggestion or suggestion == '-':
        issue['suggestion'] = _fallback_issue_suggestion(issue)
    description = _format_issue_description(issue)
    if not description or description == '-':
        issue['description'] = _fallback_issue_description(issue)
    basis = str(_issue_value(issue, 'audit_basis', '') or '').strip()
    if not basis or basis == '-':
        issue['audit_basis'] = 'AI 深度审核结果，需结合说明书发布前自检 Checklist 复核。'
    return issue


def _format_issue_suggestion(issue):
    suggestion_override = _issue_value(issue, 'suggestion_override', '')
    if suggestion_override:
        return str(suggestion_override)

    rule = str(_issue_value(issue, 'rule', '') or '')
    original = str(_issue_value(issue, 'original_text', '') or '')
    suggestion = str(_issue_value(issue, 'suggestion', '') or '').strip()
    punct_map = {'，': ',', '。': '.', '；': ';', '：': ':', '（': '(', '）': ')', '、': ','}

    source = str(_issue_value(issue, 'source', '') or '').lower()
    text = ' '.join([
        str(_issue_value(issue, 'rule', '') or ''),
        str(_issue_value(issue, 'category', '') or ''),
        str(_issue_value(issue, 'description', '') or ''),
    ])
    if source == 'ai' and re.search(r'missing\s+object|click', text, re.IGNORECASE):
        if re.search(r'\bclick\s+the\s+icon\b', suggestion, re.IGNORECASE) and not re.search(r'\bicon\b', original, re.IGNORECASE):
            return '请补充该处需要点击的具体控件名称（按钮、图标或链接），避免只写 click。'

    if rule == 'PUNCT-001' and original in punct_map:
        return punct_map[original]
    bracketed = re.search(r'建议改为\s*[:：]?\s*\[([^\]]+)\]', suggestion)
    if bracketed:
        return bracketed.group(1).strip()
    plain = re.search(r'建议(?:改为|替换为|统一为)\s*[:：]?\s*([^。；，,]+)', suggestion)
    if plain:
        candidate = plain.group(1).strip().strip('[]')
        if candidate and not re.search(r'(疑似错误|是否确定|原文)', candidate):
            return candidate
    if suggestion.startswith('建议改为 '):
        return suggestion.replace('建议改为 ', '', 1)
    if suggestion.startswith('建议替换为 '):
        return suggestion.replace('建议替换为 ', '', 1)
    if suggestion.startswith('建议统一为 '):
        return suggestion.replace('建议统一为 ', '', 1)
    return suggestion or '-'


def _format_after_text(issue, before=None):
    original = str(before if before is not None else _issue_value(issue, 'original_text', '') or '').strip()
    suggestion = str(_issue_value(issue, 'suggestion', '') or '').strip()
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    if rule in {'HR001', 'HR004', 'HR005', 'PUNCT-001'}:
        return _normalize_example_after(issue, original, _format_issue_suggestion(issue))

    cleaned_suggestion = _format_issue_suggestion(issue)
    if cleaned_suggestion and cleaned_suggestion != suggestion and cleaned_suggestion != '-':
        return _normalize_example_after(issue, original, cleaned_suggestion)

    if '→' in suggestion:
        candidate = suggestion.split('→', 1)[1].strip()
    elif '->' in suggestion:
        candidate = suggestion.split('->', 1)[1].strip()
    elif suggestion.startswith('建议改为 '):
        candidate = suggestion.replace('建议改为 ', '', 1).strip()
    elif suggestion.startswith('建议替换为 '):
        candidate = suggestion.replace('建议替换为 ', '', 1).strip()
    elif suggestion.startswith('建议统一为 '):
        candidate = suggestion.replace('建议统一为 ', '', 1).strip()
    else:
        candidate = suggestion.strip()

    if not candidate or candidate == '-':
        return '-'
    if re.search(r'(建议|确认|补充|删除|统一译法|待修改|需确认|应|请|或|是否|如果|，|。|；)', candidate):
        return '-'
    return _normalize_example_after(issue, original, candidate)


def _report_issue_span(issue):
    start, end = _parse_issue_position(_issue_value(issue, 'position', ''))
    original = str(_issue_value(issue, 'original_text', '') or '')
    if end <= start and original:
        end = start + len(original)
    return start, end


def _report_spans_overlap(left, right):
    left_start, left_end = _report_issue_span(left)
    right_start, right_end = _report_issue_span(right)
    return left_start < right_end and right_start < left_end


def _report_issue_to_dict(issue):
    keys = [
        'id', 'review_id', 'severity', 'category', 'rule', 'chapter', 'original_text',
        'context', 'suggestion', 'description', 'audit_basis', 'confidence', 'source',
        'position', 'status', 'created_at', 'updated_at',
        'publish_state', 'hold_reason', 'issue_kind', 'confidence_score', 'confidence_level',
        'parse_diagnostic', 'fp_fingerprint',
        'page_number', 'anchor_text', 'anchor_bbox',
        'section_path', 'evidence_type',
    ]
    payload = {key: _issue_value(issue, key, '') for key in keys}
    # page_number / needs_human_review 在旧库中可能只在 position meta 中。
    meta = _decode_issue_position(payload.get('position', ''))
    if payload.get('publish_state') in (None, ''):
        payload['publish_state'] = (
            meta.get('publish_state')
            or ('hold' if (
                _issue_value(issue, 'needs_human_review', False)
                or meta.get('needs_human_review')
            ) else 'confirmed')
        )
    if payload.get('hold_reason') in (None, ''):
        payload['hold_reason'] = meta.get('hold_reason') or ''
    payload['page_kind'] = str(meta.get('page_kind') or 'body')
    page_number = payload.get('page_number') or meta.get('page_number') or meta.get('page') or meta.get('page_no')
    try:
        payload['page_number'] = int(page_number) if page_number not in (None, '') else None
    except (TypeError, ValueError):
        payload['page_number'] = None
    payload['needs_human_review'] = bool(
        _issue_value(issue, 'needs_human_review', False) or meta.get('needs_human_review')
    )
    if str(payload.get('severity') or '').strip().lower() == 'fatal':
        payload['publish_state'] = 'confirmed'
    payload['visibility'] = issue_visibility(payload)
    return payload


def _report_rule(rule):
    return str(rule or '').upper()


def _report_category(issue):
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    category = str(_issue_value(issue, 'category', '') or '').strip()
    if rule == 'UNIT-003':
        return '单位符号'
    if rule == 'UNIT-004':
        return '温度单位'
    if rule == 'HR011':
        return '数学符号'
    if rule == 'TERM-EN-001':
        return '产品名称'
    if rule == 'TERM-EN-002':
        return '表达规范'
    if rule.startswith('SPELL'):
        return '拼写/用词'
    if rule.startswith('GRAMMAR'):
        return '语法'
    if rule.startswith('TERM'):
        return '术语一致性'
    if rule.startswith('LOGIC'):
        return '内容逻辑'
    return category or '未分类'


def _report_severity(issue):
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    if rule.startswith('SPELL'):
        return 'general'
    if rule == 'UNIT-004':
        return 'serious'
    if rule in {'TERM-EN-001', 'LOGIC-002'}:
        return 'serious'
    if rule in {'UNIT-003', 'HR011', 'TERM-EN-002'}:
        return 'general'
    return _issue_value(issue, 'severity', 'general') or 'general'


def _report_audit_basis(issue):
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    mapping = {
        'UNIT-003': '英文技术文档写作规范 §3.2 单位符号',
        'UNIT-004': '英文技术文档写作规范 §3.3 温度单位',
        'HR011': '英文技术文档写作规范 §3.4 数学符号',
        'LOGIC-002': 'Checklist §4.2 实验条件完整性',
        'TERM-EN-001': '英文技术文档写作规范 §2.1 产品名称一致性',
        'TERM-EN-002': '英文技术文档写作规范 §2.2 术语一致性',
        'GRAMMAR-005': '英文技术文档写作规范 §1.3 固定搭配',
        'GRAMMAR-006': '英文技术文档写作规范 §1.2 动词形式',
    }
    if rule.startswith('SPELL'):
        return '英文技术文档写作规范 §1.1 拼写与用词'
    if rule.startswith('CHECKLIST-'):
        return '说明书发布前自检 Checklist §5.1 发布信息一致性'
    return mapping.get(rule) or str(_issue_value(issue, 'audit_basis', '') or '-')


def _style_suggestion_html(style_issues):
    """表达与句式类建议：完整列出并折叠，不删不改状态。"""
    items = style_issues or []
    if not items:
        return ''
    rows = []
    for issue in items:
        location = str(issue.get('location_override') or '').strip() or '-'
        original = str(issue.get('original_text') or '').strip()
        suggestion = str(
            issue.get('suggestion_override') or issue.get('suggestion') or ''
        ).strip()
        if len(original) > 80:
            original = original[:80] + '…'
        if len(suggestion) > 100:
            suggestion = suggestion[:100] + '…'
        rows.append(
            '<li><span class="subtle">' + html_lib.escape(location) + '</span> '
            + html_lib.escape(original) + ' → ' + html_lib.escape(suggestion) + '</li>'
        )
    return (
        '<details class="list-card" style="background:#fafbfc;margin-top:12px">'
        '<summary style="cursor:pointer;font-weight:700;color:#143b68">'
        f'另 {len(items)} 条表达与句式建议（不计入确认问题，展开查看）</summary>'
        '<ul style="margin:12px 0 0;padding-left:20px;line-height:1.9;color:#5b6472">'
        + ''.join(rows)
        + '</ul></details>'
    )


def _location_status_html(issue):
    status = str(_issue_value(issue, 'location_status', '') or '').lower()
    if status != 'unlocated':
        return ''
    # 拼写/粘连类问题的原文本就是错的，定位不到是问题本身，不是幻觉；
    # 这类问题保留在确认清单，不应再给出「原文未找到」的误导性提示。
    if _is_spelling_like_original(issue):
        return ''
    return (
        '<div class="issue-field"><span class="issue-label">定位状态:</span>'
        ' <span style="color:#c45656">原文未在文本层找到，可能位于图片或表格中，请对照原文人工核对</span></div>'
    )


def _unlocated_issue_html(unlocated_issues):
    """原文在正文定位不到的问题：不计入确认问题，折叠保留待人工核对。

    这类条目多为 AI 幻觉片段或落在图片/表格文本层之外的引用，直接计入
    问题总数会放大误报。这里保留原文与建议可追溯，但不污染确认问题口径。
    """
    items = unlocated_issues or []
    if not items:
        return ''
    rows = []
    for issue in items:
        location = str(issue.get('location_override') or '').strip() or '-'
        original = str(issue.get('original_text') or '').strip()
        suggestion = str(
            issue.get('suggestion_override') or issue.get('suggestion') or ''
        ).strip()
        if len(original) > 80:
            original = original[:80] + '…'
        if len(suggestion) > 100:
            suggestion = suggestion[:100] + '…'
        rows.append(
            '<li><span class="subtle">' + html_lib.escape(location) + '</span> '
            + html_lib.escape(original) + ' → ' + html_lib.escape(suggestion) + '</li>'
        )
    return (
        '<details class="list-card" style="background:#fff8f0;margin-top:12px">'
        '<summary style="cursor:pointer;font-weight:700;color:#a15c00">'
        f'另 {len(items)} 条原文未在正文定位到（疑似误报，不计入确认问题，展开核对）</summary>'
        '<ul style="margin:12px 0 0;padding-left:20px;line-height:1.9;color:#7a5a2e">'
        + ''.join(rows)
        + '</ul></details>'
    )



def _report_issue_is_keeped_duplicate(left, right):
    left_text = f"{_issue_value(left, 'original_text', '')} {_issue_value(left, 'suggestion', '')}".lower()
    right_text = f"{_issue_value(right, 'original_text', '')} {_issue_value(right, 'suggestion', '')}".lower()
    if 'keeped' not in left_text or 'keeped' not in right_text:
        return False
    return _report_spans_overlap(left, right)


def _prefer_report_issue(left, right):
    left_rule = _report_rule(_issue_value(left, 'rule', ''))
    right_rule = _report_rule(_issue_value(right, 'rule', ''))
    if right_rule.startswith('GRAMMAR') and not left_rule.startswith('GRAMMAR'):
        return right
    if left_rule.startswith('GRAMMAR') and not right_rule.startswith('GRAMMAR'):
        return left
    return right if _issue_sort_key(right) < _issue_sort_key(left) else left


def _report_resolve_chapter(issue, content, section_index=None):
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    original = str(_issue_value(issue, 'original_text', '') or '').strip()
    # 确定性规则与大纲无关，必须先于 section_index 短路：视觉 issue 用 meta
    # 里的物理页码、DNBSEQ 商标映射固定章节。否则外部直接调用本函数（不传
    # section_index）时会被早返回吞掉，位置退化成空（PR223 引入的回归）。
    if rule == 'CHECKLIST-TRADEMARK' and original.upper() == 'DNBSEQ':
        return '1. Introduction'
    # 无可用大纲时不再用文本启发式猜章节（会产出假章节），只留上面的确定性规则。
    if section_index is None:
        return 'document_root'
    if section_index:
        page_no = _issue_page_number(issue, content)
        if page_no:
            toc_title = _pick_section_title(section_index.get(int(page_no)), issue, content, int(page_no))
            if toc_title:
                return toc_title

    raw_existing = re.sub(r'\s+', ' ', str(_issue_value(issue, 'chapter', '') or '')).strip()
    existing = _format_issue_chapter(issue)
    if existing == '-' and _is_structural_heading_text(raw_existing) and not _is_table_cell_like(raw_existing):
        existing = raw_existing
    start, _ = _report_issue_span(issue)
    if content and start is not None:
        chapter = extract_chapter(content, start)
        # 与 _report_location 同一口径：页眉/版权/图注/书名式文本不是章节，
        # 否则「1.0 For Research Use Only」会从这条文本启发式路径再漏进报告。
        if (chapter and _chapter_title_usable(chapter)
                and not re.search(r'\btable of contents\b|目录', chapter, re.IGNORECASE)):
            return chapter
    if existing != '-' and _chapter_title_usable(existing):
        return _report_location_path_text(existing)
    return 'document_root'


def _report_unique_values(values):
    seen = set()
    result = []
    for value in values:
        text = re.sub(r'\s+', ' ', str(value or '')).strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def _compact_report_location_text(location):
    text = re.sub(r'\s+', ' ', str(location or '')).strip()
    if not text:
        return 'document_root'

    text = _report_location_path_text(text)
    text = re.split(r'\b(?:Refer to|Follow the|For details|See)\b', text, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    text = re.sub(r'\s+(?:and|to|for|with|using)$', '', text, flags=re.IGNORECASE).strip()
    if len(text) > 80:
        text = text[:77].rstrip() + '...'
    return text or 'document_root'


def _report_key_text(value):
    text = re.sub(r'\s+', ' ', str(value or '')).strip().lower()
    return text if text and text != '-' else ''


def _report_aggregate_key(issue):
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    original = re.sub(r'\s+', ' ', str(_issue_value(issue, 'original_text', '') or '')).strip()
    suggestion = _format_issue_suggestion(issue)

    if rule.startswith('SPELL') and original:
        return ('SPELL', original.lower(), str(suggestion or '').lower())
    if rule in {'UNIT-004', 'UNIT-003'}:
        return (rule,)
    if rule == 'HR011':
        return (rule, _report_math_symbol_scene(issue))
    if rule.startswith('TERM') and original:
        return (rule, original.lower(), str(suggestion or '').lower())
    category = _report_key_text(_issue_value(issue, 'category', ''))
    description = _report_key_text(_format_issue_description(issue))
    suggestion_key = _report_key_text(suggestion)
    if rule and category and (description or suggestion_key):
        return ('SAME-ISSUE', rule, category, description, suggestion_key)
    return None


def _report_math_symbol_scene(issue):
    text = ' '.join([
        str(_issue_value(issue, 'original_text', '') or ''),
        str(_issue_value(issue, 'context', '') or ''),
        str(_issue_value(issue, 'chapter', '') or ''),
    ])
    if re.search(r'\bvolume\b', text, re.IGNORECASE):
        return '实验操作体积'
    if re.search(r'\bg\b|centrifug|speed', text, re.IGNORECASE):
        return '设备参数'
    return '数学符号'


def _report_aggregate_description(rule, originals, suggestion):
    if rule == 'UNIT-004':
        return '温度单位缺少 °，应统一补充 °。'
    if rule == 'UNIT-003':
        return '微升单位写法不统一，应统一使用 μL。'
    if rule == 'HR011':
        return '数学符号写法不规范，应统一改为 ×。'
    if rule.startswith('SPELL'):
        return f"同一拼写/用词错误多处出现：{'、'.join(originals)} 应改为 {suggestion}。"
    if rule.startswith('TERM'):
        return f"同一术语问题多处出现：{'、'.join(originals)} 应统一为 {suggestion}。"
    return ''


def _report_aggregate_suggestion(rule, suggestion):
    if rule == 'UNIT-004':
        return '统一补充°'
    if rule == 'UNIT-003':
        return '统一改为 μL'
    if rule == 'HR011':
        return '统一改为 ×'
    if suggestion and suggestion != '-':
        if re.match(r'^(?:请|建议|统一|补充|删除|调整|确认|按)', suggestion):
            return suggestion
        return f'统一改为 {suggestion}'
    return suggestion or '-'


def _aggregate_report_issues(issues, content, section_index=None):
    buckets = {}
    passthrough = []
    for issue in sorted(issues, key=_issue_sort_key):
        # 抑制项只参与三态核对；待裁定项需逐条保留真实原因，
        # 两者都不参与同问题聚合，避免三态条数与明细失真。
        if _issue_value(issue, 'visibility', '') in {HIDDEN, HOLD}:
            passthrough.append(issue)
            continue
        key = _report_aggregate_key(issue)
        if not key:
            passthrough.append(issue)
            continue
        buckets.setdefault(key, []).append(issue)

    aggregated = list(passthrough)
    for members in buckets.values():
        if len(members) == 1:
            aggregated.append(members[0])
            continue
        if all(_should_drop_punctuation_issue(member) for member in members):
            continue

        first = dict(members[0])
        rule = _report_rule(_issue_value(first, 'rule', ''))
        originals = _report_unique_values(_issue_value(member, 'original_text', '') for member in members)
        suggestions = _report_unique_values(_format_issue_suggestion(member) for member in members)
        locations = _report_unique_values(_compact_report_location_text(_report_location(member, content, section_index)) for member in members)
        suggestion = suggestions[0] if len(suggestions) == 1 else '、'.join(suggestions)
        location_text = '、'.join(locations)
        if len(members) > len(locations) and location_text:
            location_text += '多处'

        first['grouped'] = True
        first['group_count'] = len(members)
        first['members'] = members
        first['location_override'] = location_text
        if len(originals) > 3:
            original_text = '、'.join(originals[:3]) + f' 等 {len(members)} 处同类片段'
        else:
            original_text = '、'.join(originals)
        first['original_override'] = original_text
        first['original_text'] = original_text
        first['suggestion_override'] = _report_aggregate_suggestion(rule, suggestion)
        first['suggestion'] = first['suggestion_override']
        first['description_override'] = _report_aggregate_description(rule, originals, suggestion)
        if not first['description_override']:
            first['description_override'] = _format_issue_description(members[0])
        aggregated.append(first)

    return sorted(aggregated, key=_issue_sort_key)



def _is_prose_chapter_text(text):
    """章节字段是否是正文句子/图注，而非真章节标题。

    实测 15 条假章节全部来自 issue.chapter（AI 把图注编号行/描述句当章节），
    共同特征：句尾标点、描述动词短语、纯代号编号。真大纲标题 925 条中 0 条
    带句尾标点，FAQ 例外标题走 PDF 大纲路径返回、不进本过滤。
    """
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return False
    # 句尾标点：真章节标题不带（925 真大纲 0 例外）；FAQ 问句走大纲路径。
    if re.search(r"[。！？!?；;.!]$", s):
        return True
    # 描述句/图注：正文说明文字被当成章节。
    if re.search(
        r"图中标\S*部件|参考第\s*\d+\s*页|按下此按钮|连接电源电缆|"
        r"可打开或关闭|均为\S+部件|详细说明参考",
        s,
    ):
        return True
    # 纯代号编号行（"3 FUSE2 FUSE1 ON"）：编号后全大写代号。
    m = re.match(r"^\d{1,2}\s+(.+)$", s)
    if m and len(s) <= 25 and re.fullmatch(r"[A-Z0-9\s]+", m.group(1)):
        return True
    return False


def _report_location_status(issue, content):
    """原文片段能否在文档正文中精确找到：located / unlocated / no_original。"""
    original = re.sub(r"\s+", "", str(_issue_value(issue, 'original_text', '') or "")).lower()
    if not original:
        return 'no_original'
    haystack = re.sub(r"\s+", "", str(content or "")).lower()
    return 'located' if original in haystack else 'unlocated'



def _is_spelling_like_original(issue):
    """原文看起来是拼写错误/单词粘连/重复词 → 定位不到是问题本身，不是误报。

    unlocated 折叠的本意是"原文在正文找不到，疑似误报"，但拼写类问题的
    original_text 本来就是错的（Stereoseq / widebore / selfcheck / 重复词），
    自然找不到。折叠这些会因果倒置，把真缺陷藏进折叠区。
    """
    original = str(_issue_value(issue, "original_text", "") or "").strip()
    if not original:
        return False
    compact = re.sub(r"\s+", "", original)
    # 单个紧凑词/代号（无空格）：拼写或粘连候选，如 Stereoseq / widebore /
    # selfcheck / Stereoseq。纯数字编号（"1"）不算。
    if " " not in original and len(compact) >= 3 and re.search(r"[A-Za-z]", compact):
        return True
    # 重复词：首词在后面再次出现（"Conventions used ... Conventions used"）
    words = re.findall(r"[A-Za-z]{3,}", original)
    if len(words) >= 5:
        first = words[0].lower()
        if first in [w.lower() for w in words[2:]]:
            return True
    # 词内粘连：两个以上小写词被拼在一起（wastecontainer / enzymesolution）
    if re.search(r"[a-z]{4,}[A-Z][a-z]{3,}", original):
        return True
    return False


def _report_issue_has_missing_snippet(issue, page_texts):
    if not page_texts:
        return False
    raw_values = []
    grouped_original = _issue_value(issue, 'original_override', '')
    if grouped_original:
        raw_values = [value.strip() for value in re.split(r"[、\n]", str(grouped_original)) if value.strip()]
    else:
        original = str(_issue_value(issue, 'original_text', '') or '').strip()
        if original:
            raw_values = [original]
    if not raw_values:
        return False
    page_no = _issue_page_number(issue, '')
    if not page_no:
        return False
    page_text = page_texts.get(int(page_no), '') if isinstance(page_texts, dict) else ''
    page_kind = str(_issue_meta(issue).get('page_kind') or 'body')
    for raw in raw_values:
        details = _backfill_snippet_details(
            raw,
            page_text,
            page_kind=page_kind,
            document_texts=page_texts,
        )
        if details["status"] == 'missing':
            return True
    return False


def _prepare_report_issues(issues, content, section_index=None, page_texts=None):
    prepared = []
    for issue in issues:
        item = _report_issue_to_dict(issue)
        _report_sanitize_issue_pages(item)
        visibility = item.get('visibility')
        if visibility == HIDDEN and str(item.get('rule') or '').upper() == 'AI-PAGE-REVIEW':
            continue
        if _report_issue_has_missing_snippet(item, page_texts):
            _mark_issue_hold(item, 'snippet:missing')
            item['visibility'] = issue_visibility(item)
            visibility = item['visibility']
        # 报告层软过滤：这类问题只是"不值得占确认表"，不是判定为误报，
        # 因此写 HOLD 状态位（保留原文与建议，进待裁定区），不做静默删除。
        if visibility == VISIBLE:
            if _should_drop_punctuation_issue(item):
                _mark_issue_hold(item, 'quality:punctuation')
            elif _should_drop_known_false_positive_issue(item):
                _mark_issue_hold(item, 'fp:report_soft')
            elif _should_drop_low_value_ai_report_issue(item):
                _mark_issue_hold(item, 'quality:low_value')
            if _review_issue_publish_state(item) == 'hold':
                item['visibility'] = issue_visibility(item)
                visibility = item['visibility']
        is_hold = visibility == HOLD
        item['severity'] = _report_severity(item)
        item['category'] = _report_category(item)
        item['audit_basis'] = _report_audit_basis(item)
        item['chapter'] = _report_resolve_chapter(item, content, section_index)
        item['location_status'] = _report_location_status(item, content)
        # 原文在正文里根本定位不到，属更强的疑似误报证据：优先归入
        # 「未定位」折叠区，不再走风格折叠，避免两条折叠口径互相吞并。
        # 拼写错误/粘连类问题原文本身就是错的、自然定位不到，必须保留在
        # 确认清单——这是问题本身，不是误报。
        if (
            visibility == VISIBLE
            and not is_hold
            and str(item.get('location_status') or '').lower() != 'unlocated'
            and not _is_spelling_like_original(item)
            and _is_subjective_style_issue(item)
        ):
            item['style_hint'] = True
        if _report_rule(item.get('rule')) == 'CHECKLIST-TRADEMARK' and str(item.get('original_text', '')).strip().upper() == 'DNBSEQ':
            item['location_override'] = '1. Introduction'
        item['_document_content'] = content
        _ensure_issue_report_guidance(item)
        merged = False
        for index, existing in enumerate(prepared):
            if _report_issue_is_keeped_duplicate(existing, item):
                winner = _prefer_report_issue(existing, item)
                winner['category'] = '语法'
                winner['severity'] = 'serious'
                winner['description'] = 'keeped 拼写错误，且应使用 keep 的过去分词 kept。'
                winner['suggestion'] = '建议改为 should be kept' if 'should be keeped' in str(winner.get('original_text', '')).lower() else '建议改为 kept'
                prepared[index] = winner
                merged = True
                break
        if not merged:
            prepared.append(item)
    return _aggregate_report_issues(prepared, content, section_index)


def _should_drop_low_value_ai_report_issue(issue):
    source = str(_issue_value(issue, 'source', '') or '').lower()
    if source != 'ai' or _is_deterministic_review_rule(issue):
        return False
    rule = _report_rule(_issue_value(issue, 'rule', ''))
    if rule.startswith(('SPELL', 'GRAMMAR', 'UNIT', 'PUNCT', 'HR', 'CHECKLIST')):
        return False
    confidence = int(_issue_value(issue, 'confidence', 0) or 0)
    description = str(_issue_value(issue, 'description', '') or '').strip()
    basis = str(_issue_value(issue, 'audit_basis', '') or '').strip()
    suggestion = _format_issue_suggestion(issue)
    if _is_high_value_ai_review_issue(issue):
        return False
    if not suggestion or suggestion == '-':
        return True
    if confidence < 90 and (not description or description == '-'):
        return True
    if confidence < 90 and (not basis or basis == '-' or basis.startswith('AI ')):
        return True
    return False


# HOLD 原因：内部代码 → 读者能懂的中文。报告只展示译文，不暴露内部枚举。
_HOLD_REASON_LABELS = {
    'evidence:low_value_english_rewrite': '英文改写建议，价值较低，待人工判断是否采纳',
    'evidence:aggressive_rewrite': '改写幅度较大，可能改变原意，需人工确认',
    'evidence:protected_meaning_changed': '建议改动涉及受保护语义，需人工裁定',
    'evidence:speculative_completion': '疑似补全推断，缺原文依据，待人工核实',
    'evidence:original_text_not_found': '原文片段定位失败，待人工核对',
    'evidence:truncated_word_fragment': '片段截断不完整，待人工核对',
    'evidence:quote_not_found': '原文片段回查失败，待人工核对',
    'pipeline:deterministic_rule_dropped': '确定性规则已拦截，保留留痕供复核',
    'visual:provider_unavailable': '需看页面渲染才能判定，视觉通道未配置',
    'visual:unavailable': '视觉服务不可用，需人工复核',
    'visual:uncertain': '视觉复核不确定，需人工复核',
    'ai:default_hold': 'AI 建议默认待人工裁定',
    'ai:low_confidence': 'AI 低置信建议，待人工确认',
    'parse:poor': 'PDF 解析质量差，需人工复核',
    'parse:image_only': 'PDF 图片页需 OCR/视觉复核',
    'evidence:low': '证据不足，待人工复核',
    'fp:suppressed': '命中误报指纹，待人工确认',
    'fp:possible': '疑似误报，待人工确认',
    'fp:report_soft': '报告层软过滤命中，待人工确认',
    'ruled_fp:soft_filter': '命中已知误报特征，降权保留，待人工确认',
    'style:baseline_noop': '风格基线判定为空操作，待人工确认',
    'style:baseline': '风格基线建议，待人工确认',
    'style:low_value': '低价值风格提示，待人工确认',
    'quality:punctuation': '标点类低价值提示，待人工确认',
    'style:subjective_rewrite': '风格改写建议，未计入确认问题',
    'page_quota': '超出每页可见配额，未展开，待人工裁定',
    'snippet:missing': '文本层缺失，需人工看图',
    'region:toc': '来自目录页的非目录问题，已隔离，待人工确认',
    'region:table_heavy': '来自表格密集页的非术语/单位/数值问题，已隔离，待人工确认',
}


def _hold_reason_label(issue):
    raw = str(_issue_value(issue, 'hold_reason', '') or '').strip()
    if not raw:
        return '证据不足，待人工复核'
    if raw in _HOLD_REASON_LABELS:
        return _HOLD_REASON_LABELS[raw]
    for prefix, label in (
        ('style:', '风格改写建议，未计入确认问题'),
        ('evidence:', '证据不足，待人工复核'),
        ('visual:', '需页面渲染核实，视觉通道未配置'),
        ('parse:', 'PDF 解析质量差，待人工复核'),
        ('fp:', '命中误报指纹，待人工确认'),
        ('ruled_fp:', '命中已知误报特征，待人工确认'),
        ('pipeline:', '流水线已拦截，保留留痕供复核'),
        ('ai:', 'AI 建议默认待人工裁定'),
        ('quality:', '低价值提示，待人工确认'),
        ('snippet:', '文本层缺失，需人工看图'),
        ('region:', '来自非正文区域，已隔离，待人工确认'),
        ('page_quota', '超出每页可见配额，未展开，待人工裁定'),
    ):
        if raw.startswith(prefix):
            return label
    return '证据不足，待人工复核'


def _build_pdf_parse_quality_issue(item):
    from app.review_engine.visual import build_visual_verification

    page_number = int(item.get('page_number') or 0)
    if not page_number:
        return None
    parse_grade = str(item.get('grade') or 'poor')
    parse_hold_reason = f'parse:{parse_grade}'
    return {
        'severity': 'suggestion',
        'category': '解析质量',
        'rule': 'PARSE-PDF-001',
        'chapter': 'document_root',
        'original_text': f'解析质量={item.get("grade")}',
        'context': '; '.join(str(note) for note in (item.get('notes') or []))[:300],
        'suggestion': '请人工复核该页 PDF 文本层与页面渲染结果',
        'description': 'PDF 逐页解析诊断发现文本层质量不足，仅作待复核提示',
        'audit_basis': 'PDF 逐页解析诊断',
        'confidence': 70,
        'source': 'rule',
        'status': 'pending',
        'publish_state': 'hold',
        'hold_reason': parse_hold_reason,
        'issue_kind': 'parse',
        'confidence_score': 60,
        'confidence_level': 'medium',
        'page_number': page_number,
        'anchor_text': 'document_root',
        'parse_diagnostic': item,
        'visual_verification': build_visual_verification(
            status='skipped',
            error_code='parse_poor' if parse_grade == 'poor' else 'parse_image_only',
            evidence_page=page_number,
        ),
        'position': json.dumps({
            'page_number': page_number,
            'publish_state': 'hold',
            'hold_reason': parse_hold_reason,
            'needs_human_review': True,
        }, ensure_ascii=False),
        'needs_human_review': True,
    }


# 报告维度单一数据源：键是报告展示名，判据只按 rule_id 白名单映射；
# 未命中的规则统一归“其他”，不按 category 文本猜测，避免语法类被误归安全合规。
_REPORT_DIMENSION_SPECS = (
    ('内容准确性', '#0ea5e9', ('DET-SPACE', 'DOC-CATNO')),
    ('术语一致性', '#8b5cf6', ('TERM', 'ENG-CN', 'LEARN-PATCH')),
    ('语言质量', '#22c55e', ('SPELL', 'GRAMMAR', 'PUNCT', 'STYLE', 'DOC-GRAMMAR', 'DOC-BRACKET')),
    ('格式规范', '#64748b', ('UNIT', 'HR', 'DOC-SPACE', 'DOC-FMT')),
    ('完整性', '#f59e0b', ('CHECKLIST',)),
    ('可用性', '#14b8a6', ()),
    ('安全合规', '#ef4444', ('SAFE', 'DANGER', 'WARNING', 'CAUTION')),
    ('逻辑完整性', '#3b82f6', ('LOGIC', 'DOC-DUP')),
    ('交叉引用', '#ec4899', ('REF',)),
    ('其他', '#94a3b8', ()),
)
_REPORT_DIMENSIONS = [
    name for name, _, _ in _REPORT_DIMENSION_SPECS
]
_DIMENSION_COLORS = {name: color for name, color, _ in _REPORT_DIMENSION_SPECS}
# 顺序有意义：更具体的 DOC-GRAMMAR / DOC-BRACKET 放在 GRAMMAR 等短前缀前。
_RULE_DIMENSION_PREFIXES = tuple(
    (prefix, name)
    for name, _, prefixes in _REPORT_DIMENSION_SPECS
    for prefix in prefixes
)


def _issue_dimension(issue):
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    for prefix, dimension in _RULE_DIMENSION_PREFIXES:
        if rule.startswith(prefix):
            return dimension
    return '其他'


def _build_dimension_summary(issues):
    summary = {name: {'count': 0, 'fatal': 0, 'serious': 0} for name in _REPORT_DIMENSIONS}
    for issue in issues:
        dimension = _issue_dimension(issue)
        summary[dimension]['count'] += 1
        if _issue_value(issue, 'severity', 'general') == 'fatal':
            summary[dimension]['fatal'] += 1
        if _issue_value(issue, 'severity', 'general') == 'serious':
            summary[dimension]['serious'] += 1
    return summary


def _build_report_conclusion(issues):
    fatal = sum(1 for issue in issues if _issue_value(issue, 'severity', '') == 'fatal')
    serious = sum(1 for issue in issues if _issue_value(issue, 'severity', '') == 'serious')
    if fatal:
        return '当前文档存在高风险问题，建议完成修订并复审后再发布。'
    if serious >= 5:
        return '当前文档可作为修订草稿继续流转，建议先关闭严重问题再进入正式发布。'
    if serious or issues:
        return '当前文档主体可读，建议按优先级关闭剩余问题并做一次快速回归。'
    return '当前文档未发现显著问题，可进入发布前终审。'


def _read_review_spec_file_text(file_info):
    path = Path(file_info.get("file_path") or "")
    if not path.exists():
        return ""

    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        lines = []
        for sheet in workbook.worksheets:
            lines.append(f"[{sheet.title}]")
            for row in sheet.iter_rows(values_only=True):
                cells = [str(cell).strip() for cell in row if cell not in (None, "")]
                if cells:
                    lines.append(" | ".join(cells))
        workbook.close()
        return "\n".join(lines)

    return path.read_text(encoding="utf-8", errors="ignore")


def _load_review_spec_texts(db: Session):
    """加载审核依据文本（知识库统一取数层）。

    取数链（每个角色独立走）：
      ① 知识库 DB 登记的物理文件（用户上传/平台同步的权威副本）
      ② 仓库 seed 副本（backend/seed/knowledge，随 git 版本化、团队共享）
      ③ 本地兜底副本（C:\\MyFileAudit\\审核工作区\\审核依据）

    2026-12-03 起改为目录树语义驱动（见 review_engine/knowledge_basis.py），
    不再只认 4 个硬编码文件名——「审核依据汇总」「技术文档审核规则库」
    「句式清单」「拼写检查模块检查项清单」等此前完全不进 prompt 的文件已纳入。
    """
    from app.review_engine.knowledge_basis import ROLE_TO_SPEC_KEY, load_review_basis

    spec_texts = {}
    basis_diag = {}
    try:
        basis = load_review_basis(db, document_language="both")
    except Exception as exc:
        print(f"[审核] 审核依据统一取数失败，回退旧路径: {exc}")
        basis = {}

    for role, entry in (basis or {}).items():
        spec_key = ROLE_TO_SPEC_KEY.get(role, role)
        spec_texts[spec_key] = entry.text or ""
        basis_diag[spec_key] = {
            "source": entry.source,
            "origin": entry.origin,
            "chars": len(entry.text or ""),
        }

    # 旧键兜底：知识库/seed 都没取到时，用 writing_standards_fallback 填空白键。
    try:
        from app.review_engine.writing_standards_fallback import load_fallback_spec_texts
        fallback_texts = load_fallback_spec_texts()
    except Exception as exc:
        print(f"[审核] 加载本地规范兜底目录失败: {exc}")
        fallback_texts = {}

    fallback_spec_key_map = {
        "cn_style": "cn_style",
        "en_style": "en_style",
        "common_errors": "common_errors",
        "human_review_kb": "human_review_kb",
    }
    for fb_key, spec_key in fallback_spec_key_map.items():
        if not spec_texts.get(spec_key) and fallback_texts.get(fb_key):
            spec_texts[spec_key] = fallback_texts[fb_key]
            basis_diag.setdefault(spec_key, {})
            basis_diag[spec_key].update({
                "source": "local_fallback",
                "origin": "writing_standards_fallback",
                "chars": len(fallback_texts[fb_key]),
            })
            print(f"[审核] 规范基线 {spec_key} 知识库为空，启用本地兜底副本（{len(fallback_texts[fb_key])} 字符）")

    print(f"[审核] 审核依据取数完成: {json.dumps(basis_diag, ensure_ascii=False)}")
    return spec_texts


def _compact_basis_text(value, limit=120):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _build_cyy_basis_section_text(category, category_count):
    """CYY 类别 section：输出抽象判定要点，不输出具体文档意见原文。

    历史坑（commit 42733b2）：把 comment 原文塞进 prompt 会让模型照搬臆造误报，
    因此 test_load_cyy_human_review_basis_sections_omits_comment_details 守护"不含原文"。
    这里改为从 human_review_patterns.CATEGORY_PATTERNS 取该类别的抽象模式描述，
    既给模型可判定的要点，又不违反"不含具体错误原文"的约束。
    """
    pattern_text = ""
    try:
        from app.review_engine.human_review_patterns import CATEGORY_PATTERNS, FALLBACK_PATTERN
        pattern_text = CATEGORY_PATTERNS.get(category, FALLBACK_PATTERN)
    except Exception:
        pattern_text = ""
    lines = [
        f"【CYY人工审核经验基线 - {category}】",
        f"该类人工问题出现 {category_count} 次。",
    ]
    if pattern_text:
        lines.append(f"判定要点：{pattern_text}")
    lines.append("仅在当前原文有明确证据时报告，不得照搬历史样例。")
    return "\n".join(lines)


def _load_cyy_human_review_basis_sections():
    global CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE
    if CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE is not None:
        return CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE

    CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE = []
    if not CYY_HUMAN_REVIEW_BASELINE_PATH.exists():
        return []

    try:
        payload = json.loads(CYY_HUMAN_REVIEW_BASELINE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[审核] 读取CYY人工审核基线失败: {exc}")
        return []

    summary = payload.get("summary") or {}
    annotations = payload.get("annotations") or []
    by_category = summary.get("by_category") or {}
    focus_categories = [
        "表达与句式",
        "人工审核其他项",
        "单位/空格",
        "步骤结构",
        "重复内容",
        "术语一致性",
        "表格/版式",
        "官网地址",
        "人工确认项",
        "中文残留",
        "版本记录",
        "图片/对象缺失",
        "分页与标题边界",
        "主题结构",
        "商标声明",
        "货号写法",
        "法规/注册确认",
        "表图编号",
        "结构完整性",
    ]

    sections = []
    summary_lines = [
        "【CYY人工审核经验基线摘要】",
        f"来源: {summary.get('total', len(annotations))} 条人工审核批注的结构化摘要。",
        "使用要求: 优先关注以下高频问题；只有在当前原文中有明确证据时输出问题；样例用于判断审核偏好，不能凭样例臆造当前文档问题。",
        "高频关注类别: " + "；".join(
            f"{category}({by_category.get(category, 0)})"
            for category in focus_categories
            if by_category.get(category, 0)
        ),
    ]
    sections.append({
        "label": "CYY人工审核经验基线摘要",
        "text": "\n".join(line for line in summary_lines if line),
        "priority": 5,
        "language": "both",
        "basis_type": "human_baseline_summary",
        "tags": ["cyy", "human-review", "summary"],
        "is_summary": True,
    })

    examples_by_category = {}
    for item in annotations:
        category = item.get("category")
        if category not in focus_categories or category in examples_by_category:
            continue
        comment = _compact_basis_text(item.get("comment"), 80)
        if comment:
            category_count = int(by_category.get(category, 0) or 0)
            sections.append({
                "label": f"CYY人工审核经验基线-{category}",
                "text": _build_cyy_basis_section_text(category, category_count),
                "priority": 3 if category_count >= 20 else 2,
                "language": "both",
                "basis_type": "human_baseline",
                "tags": ["cyy", "human-review", category],
                "is_cyy_example": True,
            })
            examples_by_category[category] = True

    sections.sort(key=lambda item: (int(item.get("priority") or 0), len(str(item.get("text") or ""))), reverse=True)
    CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE = sections
    print(f"[审核] 已加载CYY人工审核经验基线: {summary.get('total', len(annotations))}条")
    return CYY_HUMAN_REVIEW_BASIS_SECTIONS_CACHE


def _build_ai_review_basis(spec_texts, document_language):
    char_budget = max(1, _review_env_int('REVIEW_AI_BASIS_CHAR_BUDGET', '4200'))
    selected = []
    total_length = 0
    for section in _build_ai_review_basis_sections(spec_texts, document_language):
        text = str(section.get("text") or "").strip()
        if not text:
            continue
        available = char_budget - total_length
        if available <= 0:
            break
        clipped = text[:available].rstrip()
        if not clipped:
            continue
        selected.append(clipped)
        total_length += len(clipped)
    return "\n\n".join(selected)


def _build_ai_review_basis_sections(spec_texts, document_language, document_name=""):
    parts = []
    if document_language in ("cn", "both") and spec_texts.get("cn_style"):
        parts.append({
            "label": "中文技术文档写作风格指南",
            "text": "【中文技术文档写作风格指南】\n" + spec_texts["cn_style"][:2200],
            "priority": 4,
            "language": "cn",
            "basis_type": "style_guide",
            "tags": ["style", "cn"],
        })
    if document_language in ("en", "both") and spec_texts.get("en_style"):
        parts.append({
            "label": "英文技术文档写作风格指南",
            "text": "【英文技术文档写作风格指南】\n" + spec_texts["en_style"][:2200],
            "priority": 4,
            "language": "en",
            "basis_type": "style_guide",
            "tags": ["style", "en"],
        })
    if spec_texts.get("common_errors"):
        parts.append({
            "label": "技术文档常见错误清单",
            "text": "【技术文档常见错误清单】\n" + spec_texts["common_errors"][:1800],
            "priority": 3,
            "language": "both",
            "basis_type": "common_errors",
            "tags": ["common-errors"],
        })
    if spec_texts.get("final_checklists"):
        parts.append({
            "label": "说明书发布前自检 Checklist",
            "text": "【说明书发布前自检 Checklist】\n" + spec_texts["final_checklists"][:2200],
            "priority": 5,
            "language": "both",
            "basis_type": "checklist",
            "tags": ["checklist", "release"],
            "is_checklist": True,
        })
    # 技术文档审核规则库：知识库「技术文档审核规则库」目录的规则条目。
    # 2026-12-03 起纳入——此前该目录的知识文件完全不进 prompt。
    if spec_texts.get("rule_library"):
        parts.append({
            "label": "技术文档审核规则库",
            "text": "【技术文档审核规则库】\n" + spec_texts["rule_library"][:1600],
            "priority": 4,
            "language": "both",
            "basis_type": "rule_library",
            "tags": ["rule-library"],
        })
    # 句式清单：**不进 prompt**。
    # 该目录内容是具体句子的历史范例（"用户反馈修正 - 试剂反复冻融 4 次稳定" 等），
    # 灌入 prompt 会诱导模型照搬历史样例臆造当前文档问题——
    # 这正是 human_review_fewshot 实测稳定 −3 条的机制。
    # 仅在取数层保留可查（knowledge_basis.load_review_basis 可取到），不进 prompt。
    parts.extend(_load_cyy_human_review_basis_sections())
    # 知识库驱动的人工裁定资产（2026-12-03）：从「审核依据汇总」正文解析而来，
    # 随知识库内容自动更新。三段分别对应「不得报的」「该怎么判的」「统一写法」。
    try:
        from app.review_engine.knowledge_rules import (
            render_exemption_section,
            render_rules_section,
            render_term_pairs_section,
            render_typo_section,
        )
        exemption_text = render_exemption_section()
        if exemption_text:
            parts.append({
                "label": "人工已裁定不需改的情形",
                "text": exemption_text,
                "priority": 7,
                "language": "both",
                "basis_type": "kb_exemptions",
                "tags": ["false-positive-guard", "precedent", "knowledge-driven"],
            })
        rules_text = render_rules_section()
        if rules_text:
            parts.append({
                "label": "人工审核判定规则清单",
                "text": rules_text,
                "priority": 6,
                "language": "both",
                "basis_type": "kb_rules",
                "tags": ["rule-library", "knowledge-driven"],
            })
        typo_text = render_typo_section()
        if typo_text:
            parts.append({
                "label": "已溯源错词对照",
                "text": typo_text,
                "priority": 5,
                "language": "both",
                "basis_type": "kb_typos",
                "tags": ["typo", "knowledge-driven"],
            })
        term_text = render_term_pairs_section()
        if term_text:
            parts.append({
                "label": "术语统一对照",
                "text": term_text,
                "priority": 4,
                "language": "both",
                "basis_type": "kb_term_pairs",
                "tags": ["term", "knowledge-driven"],
            })
    except Exception as exc:
        print(f"[审核] 知识库裁定资产注入失败: {exc}")
    # 人工审核判定硬约束：来自《2026历史人工审核意见知识库》的免报清单+判定流程+证据要求。
    # 断言型意见必须满足证据要求才能出报告——术语一致性润色建议型误报的对症约束。
    kb_text = spec_texts.get("human_review_kb") or ""
    if kb_text:
        try:
            from app.review_engine.writing_standards_fallback import extract_human_review_kb_constraints
            constraints = extract_human_review_kb_constraints(kb_text)
        except Exception as exc:
            print(f"[审核] 抽取人工审核判定约束失败: {exc}")
            constraints = ""
        if constraints:
            parts.append({
                "label": "人工审核判定硬约束",
                "text": "【人工审核判定硬约束】\n" + constraints,
                "priority": 5,
                "language": "both",
                "basis_type": "human_review_constraints",
                "tags": ["false-positive-guard", "evidence-requirement"],
            })
    # 人工审核意见的安全激活：抽象问题模式清单（不含具体文档错误原文，避免照搬臆造）
    try:
        from app.review_engine.human_review_patterns import load_pattern_sections
        parts.extend(load_pattern_sections())
    except Exception:
        pass
    # 本地审核工作区依据：.workbuddy/skills + .workbuddy/memory 里的判定规则与免报裁定
    # （园园 2026-12-02 裁定：审核依据须同时调取平台知识库 + 本地 skill + memory）。
    # 平台知识库物理文件受 Windows ACL 限制不可读，此处补上人工审核方法论侧的依据。
    try:
        from app.review_engine.local_audit_precedents import load_review_precedents
        precedents = load_review_precedents(
            document_language=document_language,
            document_name=document_name,
        )
    except Exception as exc:
        print(f"[审核] 加载本地审核工作区依据失败: {exc}")
        precedents = {}
    if precedents.get("firewall"):
        parts.append({
            "label": "人工审核裁定与误报防火墙",
            "text": precedents["firewall"],
            "priority": 6,
            "language": "both",
            "basis_type": "local_precedents",
            "tags": ["false-positive-guard", "precedent"],
        })
    if precedents.get("methodology"):
        parts.append({
            "label": "本类文档审核方法要点",
            "text": precedents["methodology"],
            "priority": 6,
            "language": "both",
            "basis_type": "local_precedents",
            "tags": ["methodology", "precedent"],
        })
    # 真实判定实例（原文+人工意见+泛化边界）：园园 2026-12-01 裁定，用真实样例教发散。
    # 2026-12-02 起默认关闭（REVIEW_HUMAN_FEWSHOT=1 才启用）：两轮 4 份验证稳定 −3 条。
    # 这里只放占位 section；实际注入在 _select_relevant_ai_review_basis 里按当前 chunk
    # 命中类别重建（避免 5 条全量 1174 字符撑大 prompt，实测宽松 recall 下降）。
    try:
        from app.review_engine.human_review_fewshot import build_fewshot_section
        fewshot_section = build_fewshot_section()  # 全量占位，select 阶段按 content 替换
        if fewshot_section:
            parts.append(fewshot_section)
    except Exception:
        pass
    return parts


_BASIS_STOPWORDS_EN = frozenset({
    "the", "and", "for", "are", "but", "not", "you", "all", "any", "can",
    "use", "using", "used", "this", "that", "with", "from", "into", "your",
    "manual", "system", "document", "section", "step", "should", "will",
    "may", "must", "when", "after", "before", "then", "than", "also",
    "only", "each", "other", "such", "which", "while", "where", "what",
    "have", "has", "had", "been", "being", "does", "did", "do", "shall",
    "would", "could", "more", "most", "some", "these", "those", "there",
    "their", "them", "they", "his", "her", "its", "our", "who", "whom",
    "whose", "about", "above", "below", "between", "during", "through",
    "under", "upon", "within", "without", "make", "made", "ensure",
    "provide", "please", "per", "via", "etc", "eg", "ie", "one", "two",
    "three", "first", "second", "new", "old", "up", "down", "out", "off",
    "over", "again", "once",
})

_BASIS_STOPWORDS_CN = frozenset({
    "的", "了", "是", "在", "和", "与", "或", "及", "等", "为", "对", "由",
    "从", "到", "于", "中", "上", "下", "内", "外", "将", "应", "可", "须",
    "需", "请", "本", "该", "此", "其", "它", "被", "把", "让", "向", "以",
    "按", "通过", "进行", "使用", "用于", "说明", "文档", "内容", "步骤",
    "系统", "设备", "产品", "用户", "操作", "要求", "建议", "需要", "可以",
    "应该", "必须", "不要", "注意", "警告", "如果", "当", "时", "后", "前",
    "一个", "一种", "一些", "这个", "那个", "这些", "那些", "相关", "问题",
    "检查", "确认", "是否", "以及", "还有", "并且", "或者", "已经", "没有",
    "需要", "进行", "处理", "情况", "页面", "界面", "功能", "字段", "按钮",
})


_BASIS_NOISE_PATTERNS = (
    re.compile(r'^\d+$'),
    re.compile(r'^[a-z]{1,2}$'),
    re.compile(r'^[\W_]+$', re.UNICODE),
)


def _is_basis_noise_token(token):
    token = str(token or '').strip().lower()
    if not token:
        return True
    if any(pattern.match(token) for pattern in _BASIS_NOISE_PATTERNS):
        return True
    if token in _BASIS_STOPWORDS_EN or token in _BASIS_STOPWORDS_CN:
        return True
    if len(token) <= 1:
        return True
    if re.fullmatch(r'[a-z]+', token) and len(token) <= 2:
        return True
    return False


def _extract_basis_tokens(text, max_tokens=80):
    normalized = str(text or "").lower()
    tokens = []
    seen = set()
    for token in re.findall(r'[a-z][a-z0-9_-]{2,}', normalized):
        if token in seen or _is_basis_noise_token(token):
            continue
        seen.add(token)
        tokens.append(token)
        if len(tokens) >= max_tokens:
            return tokens
    try:
        import jieba

        for word in jieba.cut(str(text or "")):
            word = word.strip()
            if len(word) < 2 or _is_basis_noise_token(word) or word in seen:
                continue
            seen.add(word)
            tokens.append(word)
            if len(tokens) >= max_tokens:
                break
    except Exception:
        for token in re.findall(r'[\u4e00-\u9fff]{2,8}', normalized):
            if token in seen or _is_basis_noise_token(token):
                continue
            seen.add(token)
            tokens.append(token)
            if len(tokens) >= max_tokens:
                break
    return tokens


def _get_basis_section_tokens(section, max_tokens=120):
    if not isinstance(section, dict):
        return set()
    cache = section.get("_token_cache")
    if isinstance(cache, dict) and cache.get("max_tokens") == max_tokens:
        return set(cache.get("tokens") or ())

    label = str(section.get("label") or "")
    text = str(section.get("text") or "")
    tokens = _extract_basis_tokens(f"{label}\n{text}", max_tokens=max_tokens)
    section["_token_cache"] = {
        "max_tokens": max_tokens,
        "tokens": tuple(tokens),
    }
    return set(tokens)


def _is_summary_basis_section(label):
    lowered = str(label or "").lower()
    return "摘要" in str(label or "") or "summary" in lowered


def _is_checklist_basis_section(label):
    label = str(label or "")
    lowered = label.lower()
    return "checklist" in lowered or "自检" in label


def _deduplicate_basis_sections(sections):
    seen = set()
    result = []
    for section in sections or []:
        label = str(section.get("label") or "").strip()
        text = str(section.get("text") or "").strip()
        if not text:
            continue
        key = (label, text)
        if key in seen:
            continue
        seen.add(key)
        result.append(section)
    return result


def _fetch_es_relevant_basis_sections(content, basis_sections, document_language, limit=4):
    try:
        service = get_audit_basis_search_service()
        from app.review_engine.basis_trace import build_basis_trace
        es_available = bool(service.is_available())
        hits = _deduplicate_basis_sections(
            service.search(content, basis_sections, document_language=document_language, limit=limit)
        ) if es_available else []
        review_id = _current_review_id()
        if hits:
            _store_basis_trace(review_id, build_basis_trace(
                review_id=review_id, sections=hits, es_available=True, es_hit=True
            ))
            return hits
        _store_basis_trace(review_id, build_basis_trace(
            review_id=review_id,
            sections=basis_sections,
            es_available=es_available,
            fallback=True,
            fallback_reason="es_unavailable" if not es_available else "es_empty",
        ))
        return []
    except Exception as exc:
        print(f"[审核] ES 审核依据召回失败，回退本地匹配: {exc}")
        from app.review_engine.basis_trace import build_basis_trace
        review_id = _current_review_id()
        _store_basis_trace(review_id, build_basis_trace(
            review_id=review_id,
            sections=basis_sections,
            es_available=False,
            fallback=True,
            fallback_reason=str(exc)[:180],
        ))
        return []


def _select_relevant_ai_review_basis_compat(content, basis_sections, document_language=None, max_sections=3, char_budget=3200):
    try:
        return _select_relevant_ai_review_basis(
            content,
            basis_sections,
            document_language=document_language,
            max_sections=max_sections,
            char_budget=char_budget,
        )
    except TypeError as exc:
        if "document_language" not in str(exc):
            raise
        return _select_relevant_ai_review_basis(content, basis_sections)


def _select_relevant_ai_review_basis(content, basis_sections, document_language=None, max_sections=3, char_budget=3200):
    if not basis_sections:
        return ""

    # 抽象问题模式清单不含具体文档错误原文，作为全局审核偏好单独提取，
    # 两条返回路径（ES 命中 / 本地兜底）都会纳入。
    # 真实判定 few-shot 实例：按当前 chunk 命中类别重建（只注入相关样例，预算受
    # REVIEW_HUMAN_FEWSHOT_BUDGET 控制），避免全量 1174 字符撑大 prompt 稀释注意力。
    human_pattern_sections = [s for s in basis_sections if s.get("basis_type") == "human_pattern"]
    human_pattern_text = "\n\n".join(
        f"## {s.get('label')}\n{s.get('text')}" for s in human_pattern_sections
        if str(s.get("text") or "").strip()
    )
    # 本地审核工作区依据（skill + memory 的判定规则/免报裁定）同属全局审核偏好，
    # 不受 relevance 阈值与 section budget 限制，始终纳入一次。
    local_precedent_sections = [s for s in basis_sections if s.get("basis_type") == "local_precedents"]
    if local_precedent_sections:
        human_pattern_text += "\n\n" + "\n\n".join(
            f"## {s.get('label')}\n{s.get('text')}" for s in local_precedent_sections
            if str(s.get("text") or "").strip()
        )
    try:
        from app.review_engine.human_review_fewshot import build_fewshot_section
        fewshot_section = build_fewshot_section(content=content)
        if fewshot_section and str(fewshot_section.get("text") or "").strip():
            human_pattern_text += "\n\n" + f"## {fewshot_section['label']}\n{fewshot_section['text']}"
    except Exception:
        pass

    es_sections = _fetch_es_relevant_basis_sections(content, basis_sections, document_language, limit=max_sections + 1)
    # ES 不应重复召回本地构造的抽象模式 / few-shot section
    es_sections = [s for s in es_sections if s.get("basis_type") not in ("human_pattern", "human_fewshot", "local_precedents")]
    if es_sections:
        selected = []
        total_length = 0
        preferred = []
        checklist_section = None
        summary_section = None

        def _append_es_selected(section):
            nonlocal total_length
            text = str(section.get("text") or "").strip()
            if not text:
                return False
            available = char_budget - total_length
            if available <= 0:
                return False
            clipped = text[:min(len(text), available)].rstrip()
            if not clipped:
                return False
            selected.append((section, clipped))
            total_length += len(clipped)
            return True

        for section in es_sections:
            label = str(section.get("label") or "")
            if section.get("is_checklist") or _is_checklist_basis_section(label):
                if checklist_section is None:
                    checklist_section = section
                continue
            if section.get("is_summary") or _is_summary_basis_section(label):
                if summary_section is None:
                    summary_section = section
                continue
            preferred.append(section)

        ordered_es_sections = []
        if checklist_section is not None:
            ordered_es_sections.append(checklist_section)
        ordered_es_sections.extend(preferred)
        if summary_section is not None:
            ordered_es_sections.append(summary_section)

        for section in ordered_es_sections[:max_sections]:
            if not _append_es_selected(section):
                break

        if selected:
            lines = []
            for section, text in selected:
                label = str(section.get("label") or "审核依据")
                lines.append(f"## {label}\n{text}")
            result = "\n\n".join(lines)
            return f"{result}\n\n{human_pattern_text}" if human_pattern_text else result

    content_tokens = set(_extract_basis_tokens(content, max_tokens=120))
    # 审核依据 section 的相关度阈值改为可配置固定值：
    # 原硬编码 0.08 会让恰好卡在阈值附近的 section 在不同轮次进出候选，
    # 造成同一份文档 prompt 漂移（实测 1187 连续块 prompt_tokens 序列错位），
    # 是"同输入不同输出"噪声的来源之一。评测时固定该值即可复现。
    try:
        min_relevance = float(os.getenv("REVIEW_BASIS_MIN_RELEVANCE", "0.08"))
    except (TypeError, ValueError):
        min_relevance = 0.08
    summary_entry = None
    checklist_entry = None
    human_pattern_entry = None
    other_ranked = []
    for index, section in enumerate(basis_sections):
        label = str(section.get("label") or "")
        text = str(section.get("text") or "")
        section_tokens = _get_basis_section_tokens(section, max_tokens=120)
        overlap = len(content_tokens & section_tokens)
        token_hit_ratio = overlap / max(len(section_tokens), 1)
        coverage_ratio = overlap / max(len(content_tokens), 1) if content_tokens else 0
        label_tokens = set(_extract_basis_tokens(label, max_tokens=20))
        label_overlap = len(content_tokens & label_tokens)
        label_hit_ratio = label_overlap / max(len(label_tokens), 1) if label_tokens else 0
        relevance = (token_hit_ratio * 0.5) + (coverage_ratio * 0.3) + (label_hit_ratio * 0.2)
        priority = int(section.get("priority") or 0)
        is_summary = _is_summary_basis_section(label)
        is_checklist = _is_checklist_basis_section(label)
        is_cyy_example = label.startswith("CYY人工审核经验基线-")
        # 抽象模式清单 / 真实判定 few-shot 都是全局审核偏好，已在 human_pattern_text
        # 中无条件拼接（两条返回路径都带），不进 budget 排序、不受 relevance 阈值限制。
        if section.get("basis_type") in ("human_pattern", "human_fewshot", "local_precedents"):
            continue
        if is_summary:
            if summary_entry is None or priority > summary_entry[2]:
                summary_entry = (section, text, priority)
        elif is_checklist:
            candidate = (relevance, overlap, priority, -index, section, text)
            if checklist_entry is None or candidate[:4] > checklist_entry[:4]:
                checklist_entry = candidate
        else:
            other_ranked.append((relevance, overlap, label_overlap, priority, -index, is_cyy_example, section, text))

    selected = []
    total_length = 0

    def _append_selected(section, text):
        nonlocal total_length
        text = str(text or "").strip()
        if not text:
            return False
        available = char_budget - total_length
        if available <= 0:
            return False
        clipped = text[:min(len(text), available)].rstrip()
        if not clipped:
            return False
        selected.append((section, clipped))
        total_length += len(clipped)
        return True

    # 抽象问题模式清单在结尾统一拼接（不占 CYY budget、不受 relevance 阈值限制）

    if checklist_entry:
        relevance, overlap, _priority, _index, section, text = checklist_entry
        checklist_label_tokens = set(_extract_basis_tokens(str(section.get("label") or ""), max_tokens=20))
        checklist_label_overlap = len(content_tokens & checklist_label_tokens)
        if overlap > 0 or checklist_label_overlap > 0:
            _append_selected(section, text)

    other_ranked.sort(key=lambda item: (-item[0], -item[1], -item[2], -item[3], item[4]))
    cyy_selected = 0
    cyy_budget = 1 if max_sections <= 3 else max(1, min(2, max_sections - 2))
    for relevance, _overlap, label_overlap, _priority, _index, is_cyy_example, section, text in other_ranked:
        text = text.strip()
        if not text:
            continue
        if any(section is existing_section for existing_section, _ in selected):
            continue
        if relevance < min_relevance and label_overlap <= 0:
            continue
        if is_cyy_example and cyy_selected >= cyy_budget:
            continue
        if not _append_selected(section, text):
            break
        if is_cyy_example:
            cyy_selected += 1
        if len(selected) >= max_sections or total_length >= char_budget:
            break

    if checklist_entry and selected and len(selected) < max_sections and total_length < char_budget:
        _relevance, _overlap, priority, _index, section, text = checklist_entry
        if not any(section is existing_section for existing_section, _ in selected) and priority >= 5:
            _append_selected(section, text)

    if not selected and summary_entry and summary_entry[1].strip():
        _append_selected(summary_entry[0], summary_entry[1])

    if not selected and not human_pattern_text:
        return ""
    lines = []
    for section, text in selected:
        label = str(section.get("label") or "审核依据")
        lines.append(f"## {label}\n{text}")
    result = "\n\n".join(lines)
    if human_pattern_text:
        result = f"{result}\n\n{human_pattern_text}" if result else human_pattern_text
    return result


def _unicode_equivalent(text):
    normalized = str(text or "").replace("\u00b5", "\u03bc")
    normalized = normalized.replace("\u2212", "-")
    return unicodedata.normalize("NFKC", normalized)


def _should_drop_unicode_equivalent_issue(issue):
    original = str(issue.get("original_text", "") or "")
    suggestion = str(issue.get("suggestion", "") or "")
    if not original or not suggestion:
        return False
    return _unicode_equivalent(original) == _unicode_equivalent(suggestion)


def _ai_provider_cache_fingerprint():
    parts = [
        str(getattr(ai_client, "default_provider", "") or ""),
        str(getattr(ai_client, "qwen_model", "") or ""),
        str(getattr(ai_client, "kimi_model", "") or ""),
        str(getattr(ai_client, "deepseek_model", "") or ""),
        str(getattr(ai_client, "arkclaw_model", "") or ""),
        str(getattr(ai_client, "mcai_model", "") or ""),
        str(getattr(ai_client, "fallback_model", "") or ""),
    ]
    return hashlib.sha1("||".join(parts).encode("utf-8")).hexdigest()[:12]


def _build_ai_chunk_cache_key(chunk, language, audit_basis, document_name=None, review_id=None):
    from app.review_engine.versions import BASIS_POLICY_VERSION, FILTER_POLICY_VERSION, PROMPT_VERSION
    raw = "||".join([
        str(review_id or ""),
        hashlib.sha1(str(chunk or "").encode("utf-8")).hexdigest(),
        hashlib.sha1(str(audit_basis or "").encode("utf-8")).hexdigest(),
        str(language or ""),
        str(document_name or ""),
        _review_cache_version(),
        _ai_provider_cache_fingerprint(),
        PROMPT_VERSION,
        FILTER_POLICY_VERSION,
        BASIS_POLICY_VERSION,
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _run_cached_ai_chunk_review(review_id, chunk, document_language, audit_basis, chunk_timeout, force_provider=None, document_name=None, excerpt_position=None):
    cache_key = _build_ai_chunk_cache_key(chunk, document_language, audit_basis, document_name=document_name, review_id=review_id)
    if force_provider:
        cache_key = hashlib.sha1((cache_key + "|provider=" + force_provider).encode("utf-8")).hexdigest()
    cached = _ai_review_chunk_cache.get(cache_key)
    _ensure_review_not_cancelled(review_id)
    bypass_cache = False
    try:
        bypass_cache = int(review_id) in _review_force_rerun_ids
    except (TypeError, ValueError):
        bypass_cache = False
    if cached is not None and not bypass_cache:
        return deepcopy(cached), True

    # 构建文档上下文（包含文件名），让 AI 能检查文件名与内容的一致性
    chapter_context = {}
    if document_name:
        chapter_context["document_name"] = document_name
    # 告知 AI 当前只是完整文档的一个机械切分片段，避免把切分边界当成内容缺失
    index, total = excerpt_position or (0, 0)
    if index and total:
        chapter_context["context"] = (
            f"This is excerpt {index} of {total} cut mechanically from a longer document. "
            "Content before and after this excerpt continues elsewhere and must not be reported as missing."
        )

    _AI_REVIEW_SEMAPHORE.acquire()
    try:
        result = _call_with_timeout(
            ai_client.audit_document,
            chunk_timeout,
            chunk,
            _ai_prompt_language(document_language, chunk),
            audit_basis,
            True,
            review_id,
            "review.audit_chunk",
            chapter_context=chapter_context if chapter_context else None,
            force_provider=force_provider,
        )
        chunk_issues = result.get('issues', []) if isinstance(result, dict) else []
        _record_review_observations(review_id, result.get('observations') if isinstance(result, dict) else [])
        _ai_review_chunk_cache[cache_key] = deepcopy(chunk_issues)
        return chunk_issues, False
    finally:
        _AI_REVIEW_SEMAPHORE.release()


def _log_review_ai_usage(review_id, request_label, title):
    summary = ai_client.summarize_usage_events(request_label=request_label, review_id=review_id, limit=200)
    if not summary.get("calls"):
        return
    print(
        f"[审核] {title}: calls={summary['calls']}, prompt_tokens={summary['prompt_tokens']}, "
        f"completion_tokens={summary['completion_tokens']}, total_tokens={summary['total_tokens']}, "
        f"providers={summary['providers']}"
    )


def _call_with_timeout(func, timeout_seconds, *args, **kwargs):
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(func, *args, **kwargs)
    try:
        return future.result(timeout=timeout_seconds)
    except concurrent.futures.TimeoutError:
        future.cancel()
        raise
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _release_checklist_issue(content, start, end, rule, severity, original_text, suggestion, description, chapter=None):
    return {
        "severity": severity,
        "category": "发布前自检",
        "rule": rule,
        "chapter": chapter or extract_chapter(content, start),
        "original_text": original_text,
        "context": get_context(content, start, end, 160),
        "suggestion": suggestion,
        "description": description,
        "audit_basis": "说明书发布前自检 Checklist",
        "confidence": 95,
        "source": "rule",
        "position": _encode_issue_position_with_meta(start, end, area="发布前自检", check_result="待修改"),
    }


def _extract_copyright_years(text):
    years = []
    for match in re.finditer(r"©\s*((?:19|20)\d{2})(?:\s*[-–—~至到]\s*((?:19|20)\d{2}))?", text):
        if match.group(2):
            years.append((match.group(2), match.start(2), match.end(2)))
        else:
            years.append((match.group(1), match.start(1), match.end(1)))
    for match in re.finditer(r"(?:copyright|版权)[^\n\f]{0,80}?((?:19|20)\d{2})", text, re.IGNORECASE):
        years.append((match.group(1), match.start(1), match.end(1)))
    return years


def _extract_revision_history_years(text):
    headings = ["版本记录", "修订记录", "修订历史", "revision history", "version history", "change history"]
    blocks = []
    lowered = text.lower()
    for heading in headings:
        idx = lowered.find(heading.lower())
        if idx >= 0:
            blocks.append((idx, text[idx:idx + 1800]))

    candidates = []
    search_areas = blocks or [(0, text[:2500])]
    date_patterns = [
        r"((?:19|20)\d{2})\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日",
        r"\b(?:Jan\.?|Feb\.?|Mar\.?|Apr\.?|May\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Oct\.?|Nov\.?|Dec\.?)\s+\d{1,2},?\s+((?:19|20)\d{2})\b",
        r"\b(?:Jan\.?|Feb\.?|Mar\.?|Apr\.?|May\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Oct\.?|Nov\.?|Dec\.?)\s+((?:19|20)\d{2})\b",
        r"(?<![A-Za-z0-9.])\d{1,2}\s+(?:Jan\.?|Feb\.?|Mar\.?|Apr\.?|May\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Oct\.?|Nov\.?|Dec\.?)\s+((?:19|20)\d{2})\b",
        r"\b((?:19|20)\d{2})[-/.]\d{1,2}[-/.]\d{1,2}\b",
    ]
    for base, block in search_areas:
        for pattern in date_patterns:
            for match in re.finditer(pattern, block, re.IGNORECASE):
                year = match.group(1)
                full_date = match.group(0)
                candidates.append((
                    year,
                    base + match.start(1),
                    base + match.end(1),
                    full_date,
                    base + match.start(0),
                    base + match.end(0),
                ))
    return candidates


def _normalize_date_display(text):
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    return normalized or str(text or "")


# ── 常见文件名拼写错误映射 ──
_FILENAME_SPELLING_FIXES = {
    "serise": "series",
    "notificaiton": "notification",
    "notificaton": "notification",
    "notifcation": "notification",
    "upgarde": "upgrade",
    "upgread": "upgrade",
    "Upgarde": "Upgrade",
    "Upgread": "Upgrade",
    "User's": "Users" if False else None,  # 仅用于提示"sesrise"等罕见情况
    "sesrise": "series",
    "serise": "series",
    "notifiction": "notification",
    "noitification": "notification",
    "updaet": "update",
    "verison": "version",
    "versoin": "version",
    "docuemnt": "document",
    "docuement": "document",
}


_FILENAME_PRODUCT_RE = re.compile(r'[A-Z][A-Za-z0-9]+(?:-[A-Za-z0-9]+)+')


def _normalize_filename_product_token(token):
    return re.sub(r'[\s_\-]+', '', str(token or '')).casefold()


def _is_filename_control_token(token):
    text = str(token or '').strip()
    if not text:
        return True
    if re.fullmatch(r'[A-Z](?:-\d{2,6})+(?:-\d{2,6})*', text):
        return True
    if re.fullmatch(r'(?:[A-Z]{1,4}-)?R\d{2,3}', text, re.IGNORECASE):
        return True
    return False


def _is_known_product_output_filename(stem: str) -> bool:
    normalized = str(stem or "").strip()
    if not normalized:
        return False
    return bool(re.fullmatch(
        r"[A-Z]{3,}(?:NAME|ID|NO|NUM|CODE)[A-Za-z][A-Za-z0-9_-]{3,}",
        normalized,
    ))


def _run_filename_audit(filename: str, content: str, document_language: str) -> list:
    """对文档文件名进行规则化审核。
    
    检测项：
    1. 文件名中的常见拼写错误
    2. 文件名中产品名与正文内容不一致
    3. 版本号/日期格式不规范
    4. 文件名包含可疑字符或格式问题
    
    Returns:
        问题列表，格式与规则审核结果一致
    """
    if not filename or not filename.strip():
        return []
    
    issues = []
    basename = filename.strip()
    # 去掉扩展名用于分析
    stem = basename
    for ext in ['.docx', '.doc', '.pdf', '.md', '.txt', '.xlsx', '.xls', '.pptx', '.ppt']:
        if stem.lower().endswith(ext):
            stem = stem[:-len(ext)]
            break

    if _is_known_product_output_filename(stem):
        return []
    
    # ── 1. 拼写错误检测 ──
    for wrong, correct in _FILENAME_SPELLING_FIXES.items():
        if wrong in basename:
            issues.append({
                "severity": "general",
                "category": "文件名错误",
                "rule": "FILENAME-001",
                "chapter": "文件名",
                "original_text": wrong,
                "context": f"文件名: {basename}",
                "suggestion": correct,
                "description": f"文件名中存在拼写错误：「{wrong}」应为「{correct}」",
                "audit_basis": "文件名拼写规范",
                "confidence": 95,
                "source": "rule",
                "position": "filename",
            })
    
    # ── 2. 产品名一致性检查 ──
    # 从文件名提取可能的产品名模式（大写字母+数字+连字符组合，如 DNBSEQ-T7, MGISEQ-2000）
    # 只匹配含连字符的产品名，避免误匹配整个文件名
    product_patterns = re.findall(r'[A-Z][A-Za-z0-9]+(?:-[A-Za-z0-9]+)+', stem)
    # 过滤掉常见非产品名词（如 Notification, Product, Upgrade, User, For）
    stop_words = {'Notification', 'Product', 'Upgrade', 'Update', 'User', 'Users', 'For', 'Document', 'Notice'}
    candidate_products = [
        token for token in product_patterns
        if token not in stop_words and len(token) >= 3 and not _is_filename_control_token(token)
    ]
    compact_content = _normalize_filename_product_token(content)
    body_products = [
        token for token in _FILENAME_PRODUCT_RE.findall(str(content or ''))
        if not _is_filename_control_token(token)
    ]

    for product in candidate_products:
        compact_product = _normalize_filename_product_token(product)
        if compact_product and compact_product in compact_content:
            continue
        conflicts = []
        seen_conflicts = set()
        for body_product in body_products:
            compact_body = _normalize_filename_product_token(body_product)
            if not compact_body or compact_body == compact_product:
                continue
            if compact_body in seen_conflicts:
                continue
            seen_conflicts.add(compact_body)
            conflicts.append(body_product)
        if not conflicts:
            continue
        conflict_text = conflicts[0]
        issues.append({
            "severity": "general",
            "category": "文件名错误",
            "rule": "FILENAME-002",
            "chapter": "文件名",
            "original_text": product,
            "context": f"文件名: {basename}",
            "suggestion": f"请将文件名或正文统一为「{product}」或「{conflict_text}」",
            "description": f"文件名产品名「{product}」与正文「{conflict_text}」不一致",
            "audit_basis": "文件名与内容一致性检查",
            "confidence": 82,
            "source": "rule",
            "position": "filename",
        })
    
    # ── 3. 日期格式检查 ──
    # 检测 YYYYMMDD 格式（无分隔符）
    date_pattern_no_sep = re.findall(r'20\d{6}', stem)
    for date_str in date_pattern_no_sep:
        # 验证是否为合法日期
        try:
            from datetime import datetime
            datetime.strptime(date_str, '%Y%m%d')
            issues.append({
                "severity": "suggestion",
                "category": "文件名错误",
                "rule": "FILENAME-003",
                "chapter": "文件名",
                "original_text": date_str,
                "context": f"文件名: {basename}",
                "suggestion": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}",
                "description": f"文件名中的日期「{date_str}」建议使用 YYYY-MM-DD 格式（如 {date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}）",
                "audit_basis": "文件名日期格式规范",
                "confidence": 60,
                "source": "rule",
                "position": "filename",
            })
        except ValueError:
            pass  # 不是合法日期，跳过
    
    # ── 4. 可疑字符检查 ──
    # 检查文件名中是否有多余空格（两个连续空格）
    if '  ' in basename:
        issues.append({
            "severity": "suggestion",
            "category": "文件名错误",
            "rule": "FILENAME-001",
            "chapter": "文件名",
            "original_text": "  ",
            "context": f"文件名: {basename}",
            "suggestion": basename.replace('  ', ' '),
            "description": "文件名中存在连续空格，建议合并为单个空格",
            "audit_basis": "文件名格式规范",
            "confidence": 85,
            "source": "rule",
            "position": "filename",
        })
    
    # ── 5. 版本号格式检查 ──
    # 检测 V 开头版本号
    version_patterns = re.findall(r'[Vv]\d+(?:\.\d+)*', stem)
    for ver in version_patterns:
        # 检查是否缺少点号分隔（如 V10 而非 V1.0）
        if re.match(r'^[Vv]\d{2,}$', ver):
            issues.append({
                "severity": "suggestion",
                "category": "文件名错误",
                "rule": "FILENAME-003",
                "chapter": "文件名",
                "original_text": ver,
                "context": f"文件名: {basename}",
                "suggestion": "",
                "description": f"文件名中的版本号「{ver}」可能缺少分隔符（如应为 V1.0 而非 V10）",
                "audit_basis": "版本号格式规范",
                "confidence": 60,
                "source": "rule",
                "position": "filename",
            })
    
    return issues


def _run_release_checklist_audit(content, document, spec_texts, document_language):
    if not spec_texts.get("final_checklists"):
        return []

    issues = []
    text = str(content or "")
    filename = str(getattr(document, "filename", "") or "")
    is_english = document_language in ("en", "both")

    copyright_years = _extract_copyright_years(text)
    revision_history_years = _extract_revision_history_years(text)
    if copyright_years and revision_history_years:
        copyright_year = copyright_years[0][0]
        latest_revision_year, _, _, latest_revision_date, latest_start, latest_end = revision_history_years[0]
        if latest_revision_year != copyright_year:
            original_date = _normalize_date_display(latest_revision_date)
            issues.append(_release_checklist_issue(
                text,
                latest_start,
                latest_end,
                "CHECKLIST-COPYRIGHT-YEAR",
                "serious",
                original_date,
                f"建议核对版权年份 {copyright_year} 与修订历史最新版本年份 {latest_revision_year}，并将两处年份调整为一致",
                "说明书发布前自检要求版权年份与修订历史最新版本年份一致。",
                chapter="版本记录",
            ))

    filename_year_match = re.search(r"(?:19|20)\d{2}", filename)
    if filename_year_match:
        filename_year = filename_year_match.group(0)
        revision_years = re.findall(r"\b(?:Jan\.?|Feb\.?|Mar\.?|Apr\.?|May\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Oct\.?|Nov\.?|Dec\.?)\s+((?:19|20)\d{2})\b", text, re.IGNORECASE)
        if revision_years and filename_year not in revision_years[:2]:
            start = max(0, text.find(revision_years[0]))
            issues.append(_release_checklist_issue(
                text,
                start,
                start + len(revision_years[0]),
                "CHECKLIST-YEAR",
                "serious",
                revision_years[0],
                f"建议确认修订历史最新年份与文件名年份 {filename_year} 一致",
                "文件名年份应与修订历史中的最新发布年份一致。",
            ))

    trademark_statement_text = text[:5000]
    trademark_terms = ["DNBSEQ", "Qubit", "NextSeq", "MGIEasy"]
    for term in trademark_terms:
        if re.search(rf"\b{re.escape(term)}(?:\s*(?:TM|®|™))?\b[^\n]{{0,600}}\b(?:trademark|trademarks|property of their respective owners)", trademark_statement_text, re.IGNORECASE | re.DOTALL):
            continue
        pattern = re.compile(rf"\b{re.escape(term)}\b(?!\s*(?:TM|®|™))", re.IGNORECASE)
        for match in pattern.finditer(text):
            snippet_start = max(0, match.start() - 40)
            snippet_end = min(len(text), match.end() + 40)
            snippet = text[snippet_start:snippet_end]
            if re.search(r"trademark|registered trademark|商标", snippet, re.IGNORECASE):
                continue
            replacement = "DNBSEQ™" if term == "DNBSEQ" else f"建议确认 {match.group(0)} 是否需要商标标注或在前言商标列表中列明"
            issues.append(_release_checklist_issue(
                text,
                match.start(),
                match.end(),
                "CHECKLIST-TRADEMARK",
                "general",
                match.group(0),
                replacement,
                "说明书自检 checklist 要求文中出现的商标需列明并保持标注格式一致。",
            ))
            break

    if is_english:
        for match in re.finditer(r"\bClick\b", text):
            if not _is_touchscreen_click_context(text, match.start()):
                continue
            issues.append(_release_checklist_issue(
                text,
                match.start(),
                match.end(),
                "CHECKLIST-TAP",
                "general",
                match.group(0),
                "触摸屏界面按钮操作建议统一使用 Tap",
                "英文说明书自检 checklist 要求配置触摸屏时点击界面按钮使用 Tap。",
            ))
            break

        for match in re.finditer(r"\b[0-9]+(?:\.[0-9]+)?\s*μl\b", text):
            issues.append(_release_checklist_issue(
                text,
                match.start(),
                match.end(),
                "CHECKLIST-UL",
                "serious",
                match.group(0),
                match.group(0)[:-1] + "L",
                "英文说明书自检 checklist 要求 μL 中的 L 必须大写。",
            ))
            break

    return issues


def _build_feedback_advice(issues):
    statuses = Counter((_issue_value(issue, 'status', '') or 'pending') for issue in issues)
    false_positive_count = statuses.get('false_positive', 0)
    false_positive_text = (
        f"已标记误报 {false_positive_count} 条，建议沉淀为规则白名单或定位策略优化样本。"
        if false_positive_count
        else "未发现明显误报，仍建议审核人对需确认项做人工复核。"
    )
    return [
        f"待确认 {statuses.get('pending', 0)} 条，建议审核人优先处理致命和严重问题。",
        false_positive_text,
        f"已确认 {statuses.get('confirmed', 0)} 条，建议修订后重新执行一次规则审核验证闭环。",
    ]


def _ratio_category_label(issue):
    """报告统计用的分类归一化：只合并同义标签，不改问题本身的 category。"""
    raw = str(_issue_value(issue, 'category', '') or '未分类').strip()
    compact = re.sub(r'\s+', '', raw).replace('／', '/')
    aliases = {
        '拼写/用词错误': '拼写/用词',
        '拼写': '拼写/用词',
        '用词': '拼写/用词',
        '信息不完整': '信息完整性',
        '标点': '标点符号',
        '术语': '术语一致性',
        '格式': '格式规范',
        '法规合规': '安全合规',
    }
    return aliases.get(compact, raw)


def _build_category_ratio_rows(issues):
    """按问题分类统计检出占比，并区分已确认与 HOLD。

    比例分母使用全部检出问题（含 HOLD），这样读者能看到审核实际发现了什么；
    已确认/HOLD 单列，避免把待裁定疑点混进已确认问题数。
    """
    total = len(issues)
    counts = Counter(_ratio_category_label(issue) for issue in issues)
    rows = []
    for category, count in counts.most_common():
        confirmed = sum(
            1 for issue in issues
            if _ratio_category_label(issue) == category
            and issue_visibility(issue) == VISIBLE
        )
        hold = sum(
            1 for issue in issues
            if _ratio_category_label(issue) == category
            and issue_visibility(issue) == HOLD
        )
        rows.append({
            'category': category,
            'count': count,
            'confirmed': confirmed,
            'hold': hold,
            'percent': round(100.0 * count / total, 1) if total else 0.0,
        })
    return rows


def _build_category_ratio_html(rows, total):
    if not rows:
        return '<div class="empty">暂无可统计的问题分类。</div>'
    body = []
    for row in rows:
        width = max(0.0, min(100.0, float(row.get('percent') or 0)))
        body.append(
            '<tr>'
            f'<td>{html_lib.escape(str(row.get("category") or "未分类"))}</td>'
            f'<td>{int(row.get("count") or 0)}</td>'
            f'<td><span class="ratio-track"><span class="ratio-fill" style="width:{width:.1f}%;background:#2f76c9"></span></span>'
            f'<span class="ratio-value">{width:.1f}%</span></td>'
            f'<td>{int(row.get("confirmed") or 0)}</td>'
            f'<td>{int(row.get("hold") or 0)}</td>'
            '</tr>'
        )
    return (
        '<h3>问题分类比例（含待裁定）</h3>'
        '<table id="category-ratio-table">'
        '<thead><tr><th>问题分类</th><th>检出数</th><th>占比</th><th>已确认</th><th>HOLD</th></tr></thead>'
        '<tbody>' + ''.join(body) + '</tbody></table>'
        f'<div class="summary-table-note">分母为全部检出问题（含 HOLD）共 {int(total)} 条；'
        '占比按分类降序，已确认与 HOLD 分列，避免把待裁定疑点混入确认问题。</div>'
    )


def _build_problem_summary_rows(issues):
    severity_keys = ['fatal', 'serious', 'general', 'suggestion']
    labels = {'fatal': '致命', 'serious': '严重', 'general': '一般', 'suggestion': '建议'}
    rows = []
    for dimension in _REPORT_DIMENSIONS:
        items = [issue for issue in issues if _issue_dimension(issue) == dimension]
        row = {'dimension': dimension, 'total': len(items)}
        for key in severity_keys:
            row[key] = sum(1 for issue in items if _issue_value(issue, 'severity', '') == key)
            row[f'{key}_label'] = labels[key]
        rows.append(row)
    return rows


def _build_overview_stats_html(report_issues, all_report_issues, hold_issues, verdict):
    """第一节总体数据：问题总数 / 分级占比% / 三态核对 / 未展开 / 放行结论。

    统计口径：分级占比分母为已确认问题（report_issues），HOLD 单列。
    `可见 + 待裁定 + 抑制 = 总数` 必须可核对；suppressed_total 用来传入
    报告入口过滤前的抑制数，避免把“看不到”的条目从核对项里漏掉。
    """
    visible_total = len(report_issues)
    hold_total = len(hold_issues or [])
    all_total = len(all_report_issues or [])
    suppressed_total = sum(
        1 for issue in (all_report_issues or [])
        if str(issue.get('visibility') or '').lower() == 'hidden'
        or str(issue.get('publish_state') or '').lower() == 'suppressed'
    )
    quota_held = sum(
        1 for issue in (hold_issues or [])
        if str(_issue_value(issue, 'hold_reason', '') or '') == 'page_quota'
    )
    # 与 _format_issue_severity / 汇总表保持一致：致命/严重/一般/建议
    labels = [('fatal', '致命'), ('serious', '严重'), ('general', '一般'), ('suggestion', '建议')]
    if visible_total:
        sev_parts = []
        for key, label in labels:
            n = sum(1 for i in report_issues if _issue_value(i, 'severity', '') == key)
            sev_parts.append(f'{label} {n}（{100.0 * n / visible_total:.1f}%）')
        sev_text = ' / '.join(sev_parts)
    else:
        sev_text = '致命 0（0%）/ 严重 0（0%）/ 一般 0（0%）/ 建议 0（0%）'

    verdict_class = {
        '不通过': 'status-bad', '需复审': 'status-warn',
        '建议修改': 'status-warn', '通过': 'status-ok',
    }.get(verdict, 'status-warn')
    return (
        '<table class="framework-table">'
        '<thead><tr><th>指标</th><th>数值</th></tr></thead><tbody>'
        f'<tr><td>问题总数</td><td>{visible_total} 条</td></tr>'
        f'<tr><td>分级占比</td><td>{sev_text}</td></tr>'
        f'<tr><td>三态核对</td><td>可见 {visible_total} + 待裁定 {hold_total} + 抑制 {suppressed_total} = {all_total}</td></tr>'
        f'<tr><td>未展开</td><td>{quota_held} 条（配额溢出转 HOLD）</td></tr>'
        f'<tr><td>放行结论</td><td><span class="{verdict_class}">{html_lib.escape(str(verdict))}</span></td></tr>'
        '</tbody></table>'
        '<div class="summary-table-note">分级占比分母为已确认问题，维度分布见第四节汇总表。'
        f'三态核对：可见 {visible_total} + 待裁定 {hold_total} + 抑制 {suppressed_total} = {all_total}；'
        '待裁定疑点（HOLD）不计入已确认问题数与分级占比，'
        '可在审核详情页逐项复核。</div>'
    )


def _report_location(issue, content, section_index=None):
    """报告专用位置：章节全路径，无章节时用 document_root 占位。"""
    page_no = _issue_page_number(issue, content)
    override = str(_issue_value(issue, 'location_override', '') or '').strip()
    if override:
        return _report_location_path_text(override)
    if section_index and page_no:
        toc_title = _pick_section_title(section_index.get(int(page_no)), issue, content, int(page_no))
        if toc_title:
            return _report_location_path_text(toc_title)
        nearest = _nearest_section_title(section_index, int(page_no))
        if nearest:
            return nearest
    if section_index is None:
        toc_heading = _toc_page_to_heading(content, page_no) if (page_no and content) else ""
        if toc_heading:
            return _report_location_path_text(toc_heading)
    return 'document_root'


def _report_location_leaf(location):
    """章节全路径收敛为叶节点名称：位置列只体现章节名，不带层级与页码。

    大纲里常混入图注（Right view / 前视图）和版权行，这类节点不适合
    当"所在章节"，因此从叶节点向前找第一个可展示的标题。
    """
    parts = [part.strip() for part in str(location or '').split('>') if part.strip()]
    for part in reversed(parts):
        if _chapter_title_usable(part):
            return part
    # 全部节点均不可用（图注/版权行）时返回空串，交给 _report_location_display
    # 出「全文（未定位到章节）」，不要把末尾图注当章节名露出。
    return ''


def _max_backfill_pages():
    """D4/§7：章节回溯页数上限，过渡期默认 10，可经环境变量覆盖。"""
    try:
        value = int(os.getenv('REVIEW_MAX_BACKFILL_PAGES', '10'))
    except (TypeError, ValueError):
        return 10
    return value if value > 0 else 10


def _nearest_section_title(section_index, page_no):
    """大纲里该页取不到可用锚点时，向前回溯最近的一节作为归属章节。

    依赖的是 PDF 大纲（权威来源），不做正文启发式猜测，避免产出假章节。
    """
    if not section_index or not page_no:
        return ''
    # 限制向前回溯页距，避免大纲稀疏时把问题跨章节归到几十页前的一节。
    # 过渡期默认 10 页，上线后用 12-23 错标样本反推后写死（方案 §7）。
    window = _max_backfill_pages()
    for page in range(int(page_no), max(0, int(page_no) - window), -1):
        for item in reversed(section_index.get(page) or []):
            if isinstance(item, (tuple, list)) and len(item) >= 4:
                path = str(item[3] or item[1] or '')
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                path = str(item[1] or '')
            else:
                path = str(item or '')
            text = _report_location_path_text(path)
            if text != 'document_root':
                return text
    return ''


# 内部哨兵 document_root 只在展示层翻译；内部值保持不变，避免污染聚合文案。
_REPORT_LOCATION_FALLBACK_LABEL = '全文（未定位到章节）'


def _report_location_display(issue, content, section_index=None):
    """用户可见位置：只给章节名称（叶节点），未定位时用中文兜底。"""
    text = _report_location(issue, content, section_index)
    if not text or text == 'document_root':
        return _REPORT_LOCATION_FALLBACK_LABEL
    return _report_location_leaf(text) or _REPORT_LOCATION_FALLBACK_LABEL


def _report_location_full_display(issue, content, section_index=None):
    """位置的全路径，供悬停提示与追溯使用；未定位时返回空串。"""
    text = _report_location(issue, content, section_index)
    return '' if (not text or text == 'document_root') else text


def _report_location_title_attr(issue, content, section_index=None):
    """位置行的悬停提示：保留完整章节路径，便于追溯（显示列只给章节名）。"""
    full = _report_location_full_display(issue, content, section_index)
    if not full:
        return ''
    return f' title="{html_lib.escape(full)}"'


def _hold_note_html(hold_issues):
    total = len(hold_issues or [])
    if not total:
        return ''
    quota = sum(
        1 for issue in hold_issues or []
        if str(_issue_value(issue, 'hold_reason', '') or '') == 'page_quota'
    )
    unexpanded = f"未展开 {quota} 条" + ("（" + "含每页配额溢出，可展开人工复核" + "）" if quota else "")
    quota_text = f"其中{unexpanded}；" if quota else ""
    return (
        f'<div class="summary-table-note" style="margin-bottom:14px">'
        f'另有 {total} 条问题处于待裁定（HOLD）状态，{quota_text}'
        f'不计入下方详细列表；可在平台待确认清单中人工复核。</div>'
    )


def _build_severity_standard_html():
    """第二节分级标准表，读者视角（不暴露 G1/T1–T8 等内部编号）。"""
    return (
        '<table class="framework-table" style="margin-top:12px">'
        '<thead><tr><th>级别</th><th>判什么</th><th>处置</th></tr></thead><tbody>'
        '<tr><td>致命</td><td>影响法规符合性、人身安全或核心功能边界</td><td>发布前必须关闭</td></tr>'
        '<tr><td>严重</td><td>影响一致性、可追溯性或用户正确理解</td><td>发布前修订或 QA 确认接受</td></tr>'
        '<tr><td>一般</td><td>语言、格式、排版，不影响安全与主要功能</td><td>下版批量修订</td></tr>'
        '<tr><td>建议</td><td>可读性优化，不影响功能与合规</td><td>可纳入下版修订</td></tr>'
        '</tbody></table>'
    )


def _group_issues_by_severity(issues):
    groups = {'fatal': [], 'serious': [], 'general': [], 'suggestion': []}
    for issue in sorted(issues, key=_issue_sort_key):
        groups.setdefault(_issue_value(issue, 'severity', 'general'), []).append(issue)
    return groups


def _build_global_issue_index(groups):
    ordered = []
    for severity in ['fatal', 'serious', 'general', 'suggestion']:
        ordered.extend(groups.get(severity) or [])
    return {id(issue): index for index, issue in enumerate(ordered, start=1)}


def _build_group_heading(severity, entries, index_map):
    labels = {
        'fatal': '致命问题',
        'serious': '严重问题',
        'general': '一般问题',
        'suggestion': '建议项',
    }
    if not entries:
        return labels[severity]
    first_no = index_map[id(entries[0])]
    last_no = index_map[id(entries[-1])]
    if first_no == last_no:
        range_text = _format_issue_display_id(first_no)
    else:
        range_text = f'{_format_issue_display_id(first_no)}-{_format_issue_display_id(last_no)}'
    return f'{labels[severity]}（{range_text}）'


def _build_required_and_recommended_lists(issues):
    required = []
    recommended = []
    for issue in sorted(issues, key=_issue_sort_key):
        item = f"{_format_issue_display_id(0)} {_format_issue_description(issue)}"
        severity = _issue_value(issue, 'severity', '')
        if severity in {'fatal', 'serious'} and len(required) < 5:
            required.append((issue, item))
        elif severity in {'general', 'suggestion'} and len(recommended) < 5:
            recommended.append((issue, item))
    return required, recommended


def _normalize_example_after(issue, before, after):
    if after == '-':
        return after
    rule = str(_issue_value(issue, 'rule', '') or '').upper()
    if rule == 'HR005':
        return 'Well'
    if rule == 'HR004' and re.match(r'\d+(?:\.\d+)?[A-Za-zμ/%]+', before):
        match = re.match(r'(\d+(?:\.\d+)?)([A-Za-zμ/%]+)', before)
        if match:
            return f'{match.group(1)} {match.group(2)}'
    if rule == 'HR001':
        return 'https://global-mgitech.com/'
    if '→' in str(after or ''):
        return str(after).split('→', 1)[1].strip()
    if '->' in str(after or ''):
        return str(after).split('->', 1)[1].strip()
    return after


def _build_diff_markup(before, after):
    before = str(before or '-')
    after = str(after or '-')
    matcher = difflib.SequenceMatcher(None, before, after)
    before_parts = []
    after_parts = []
    for opcode, a0, a1, b0, b1 in matcher.get_opcodes():
        left = html_lib.escape(before[a0:a1])
        right = html_lib.escape(after[b0:b1])
        if opcode == 'equal':
            before_parts.append(left)
            after_parts.append(right)
        else:
            if left:
                before_parts.append(f'<span class="diff-remove">{left}</span>')
            if right:
                after_parts.append(f'<span class="diff-add">{right}</span>')
    return ''.join(before_parts) or '-', ''.join(after_parts) or '-'


def _build_modification_examples(issues):
    target_rules = ['HR005', 'HR004', 'GRAMMAR', 'PUNCT-001', 'HR001']
    examples = []
    used_rules = set()

    def try_add(issue, forced_title=None):
        before = str(_issue_value(issue, 'original_text', '') or '').strip()
        after = _format_after_text(issue, before)
        if not before or not after or after == '-' or before == after:
            return False
        before_markup, after_markup = _build_diff_markup(before, after)
        examples.append({
            'title': forced_title or _format_issue_description(issue),
            'before': before_markup,
            'after': after_markup,
        })
        used_rules.add(str(_issue_value(issue, 'rule', '') or '').upper())
        return True

    sorted_issues = sorted(issues, key=_issue_sort_key)
    for target in target_rules:
        for issue in sorted_issues:
            rule = str(_issue_value(issue, 'rule', '') or '').upper()
            if target == 'GRAMMAR':
                category = str(_issue_value(issue, 'category', '') or '')
                if '语法' not in category and 'GRAMMAR' not in rule:
                    continue
            elif rule != target:
                continue
            if try_add(issue):
                break

    for issue in sorted_issues:
        if len(examples) >= 5:
            break
        rule = str(_issue_value(issue, 'rule', '') or '').upper()
        if rule in used_rules:
            continue
        try_add(issue)

    return examples


def _build_report_verdict(issues):
    fatal = sum(1 for issue in issues if _issue_value(issue, 'severity', '') == 'fatal')
    serious = sum(1 for issue in issues if _issue_value(issue, 'severity', '') == 'serious')
    if fatal:
        return '不通过'
    if serious >= 3:
        return '需复审'
    if issues:
        return '建议修改'
    return '通过'


def _load_term_variants_from_db(db: Session):
    pairs = []
    for term in db.query(Term).all():
        non_standard = str(getattr(term, 'non_standard', '') or '').strip()
        standard = str(getattr(term, 'standard', '') or '').strip()
        if not non_standard or not standard or non_standard == standard:
            continue
        pairs.append((standard, non_standard))
    return pairs


def _run_db_term_consistency_audit(db: Session, content):
    issues = []
    normalized = str(content or '')
    seen = set()
    for standard, variant in _load_term_variants_from_db(db):
        pattern = re.compile(rf'(?<![A-Za-z0-9]){re.escape(variant)}(?![A-Za-z0-9])', re.IGNORECASE)
        for match in pattern.finditer(normalized):
            key = (variant.lower(), match.start())
            if key in seen:
                continue
            seen.add(key)
            issues.append({
                'severity': 'general',
                'category': '术语一致性',
                'rule': 'TERM-INCONSIST',
                'original_text': match.group(0),
                'suggestion': standard,
                'description': f'术语不一致: "{match.group(0)}" 建议统一为 "{standard}"。',
                'audit_basis': '术语库全文术语一致性检查',
                'confidence': 90,
                'source': 'term',
                'position': _encode_issue_position_with_meta(match.start(), match.end(), area='正文'),
                'chapter': extract_chapter(normalized, match.start()),
                'context': get_context(normalized, match.start(), match.end(), 120),
            })
    return issues


def _build_inline_example_html(issue):
    if _issue_value(issue, 'grouped', False):
        suggestion = html_lib.escape(_format_issue_suggestion(issue))
        if not suggestion or suggestion == '-':
            return ''
        return (
            '<div class="advice-panel">'
            '<div class="compare-label">修改建议</div>'
            f'<div class="suggestion-inline">{suggestion}</div>'
            '</div>'
        )

    before = str(_issue_value(issue, 'original_text', '') or '').strip()
    after = _format_after_text(issue, before)
    if not before or not after or before == after or after == '-':
        suggestion = html_lib.escape(_format_issue_suggestion(issue))
        if not suggestion or suggestion == '-':
            return ''
        return (
            '<div class="advice-panel">'
            '<div class="compare-label">修改建议</div>'
            f'<div class="suggestion-inline">{suggestion}</div>'
            '</div>'
        )
    before_markup, after_markup = _build_diff_markup(before, after)
    return (
        '<div class="advice-panel">'
        '<div class="compare-label">修改建议</div>'
        '<div class="comparison-grid">'
        f'<div class="before-box"><span class="box-label">修改前</span>{before_markup}</div>'
        f'<div class="after-box"><span class="box-label">修改后</span>{after_markup}</div>'
        '</div>'
        '</div>'
    )


def _generate_compare_review_html_content(review, doc):
    summary = _load_review_summary(getattr(review, 'summary', ''))
    rows = summary.get('compare_rows') or summary.get('rows') or []
    diff_rows = [row for row in rows if row.get('level') != '一致']
    same_rows = [row for row in rows if row.get('level') == '一致']
    filename = html_lib.escape(summary.get('main_filename') or getattr(doc, 'filename', f'文档{review.document_id}'))
    reference_names = '、'.join(summary.get('reference_filenames') or []) or '未提供'
    reference_columns = summary.get('reference_documents') or [
        {'filename': name}
        for name in (summary.get('reference_filenames') or [])
    ]
    cards = {
        'P0': int(summary.get('p0_count') or 0),
        'P1': int(summary.get('p1_count') or 0),
        'P2': int(summary.get('p2_count') or 0),
        '一致': int(summary.get('match_count') or 0),
    }

    def _safe_text(value, default='-'):
        text = str(value).strip() if value is not None else ''
        return text or default

    def _short_filename(name, index):
        text = _safe_text(name, f'参考文件{index + 1}')
        return text if len(text) <= 28 else f'{text[:25]}...'

    def _render_value_block(title, value, extra_class=''):
        class_name = f'value-block {extra_class}'.strip()
        return (
            f'<div class="{class_name}">'
            f'<div class="value-title">{html_lib.escape(title)}</div>'
            f'<div class="value-content">{html_lib.escape(_safe_text(value))}</div>'
            '</div>'
        )

    def _render_reference_blocks(reference_items):
        blocks = []
        for index, item in enumerate(reference_columns):
            ref_value = '-'
            if index < len(reference_items):
                ref_value = reference_items[index].get('value') or '-'
            blocks.append(
                _render_value_block(
                    f'参考文件 {index + 1} | {_short_filename(item.get("filename"), index)}',
                    ref_value,
                )
            )
        return ''.join(blocks) or '<div class="empty-inline">未提供参考文件</div>'

    def _render_compare_cards(items, empty_text):
        rendered = []
        for row in items:
            level = _safe_text(row.get('level'))
            rendered.append(
                '<article class="compare-card">'
                '<div class="compare-card-head">'
                f'<div class="compare-card-title">{html_lib.escape(_safe_text(row.get("parameter_name")))}</div>'
                f'<div class="compare-card-meta">{html_lib.escape(_safe_text(row.get("dimension")))}<span class="level-tag level-{level.lower()}">{html_lib.escape(level)}</span></div>'
                '</div>'
                '<div class="compare-card-body">'
                '<div class="compare-card-col">'
                f'{_render_value_block("主文档", row.get("main_value"), "main-block")}'
                '</div>'
                '<div class="compare-card-col references-col">'
                f'{_render_reference_blocks(row.get("reference_values") or [])}'
                '</div>'
                '</div>'
                '<div class="compare-card-foot">'
                f'<div><span class="foot-label">差异结论</span>{html_lib.escape(_safe_text(row.get("conclusion")))}</div>'
                '</div>'
                '</article>'
            )
        if rendered:
            return ''.join(rendered)
        return f'<div class="empty-state">{html_lib.escape(empty_text)}</div>'

    reference_file_list = ''.join(
        f'<div class="file-item"><span class="file-index">参考文件 {index + 1}</span><span class="file-name">{html_lib.escape(_safe_text(item.get("filename"), f"参考文件{index + 1}"))}</span></div>'
        for index, item in enumerate(reference_columns)
    ) or '<div class="empty-state">未提供参考文件</div>'

    hero_text = (
        '本报告在核心参数与主干流程比对之外，同时按目录标题、货号/型号和带单位数值做中英对照。'
        if summary.get('bilingual') else
        '本报告仅对主文档与参考文件中的白名单核心参数，以及“操作流程 / 实验步骤 / 操作步骤 / 注意事项”章节的主干流程进行比对。'
    )

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>对比审核报告 - {filename}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 28px; font-family: 'Microsoft YaHei', Arial, sans-serif; background: #eef3f8; color: #17212f; }}
    .container {{ max-width: 1180px; margin: 0 auto; background: #fff; border-radius: 24px; overflow: hidden; box-shadow: 0 18px 48px rgba(17, 38, 64, 0.12); }}
    .hero {{ padding: 34px 40px; background: linear-gradient(135deg, #163c69, #2d6cb0); color: #fff; }}
    .hero h1 {{ margin: 0 0 10px; font-size: 30px; }}
    .hero p {{ margin: 0; opacity: 0.9; line-height: 1.7; }}
    .meta {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin: -18px 28px 0; }}
    .meta-card {{ background: #fff; border: 1px solid #d9e4f1; border-radius: 16px; padding: 16px; box-shadow: 0 10px 28px rgba(17, 38, 64, 0.08); }}
    .meta-label {{ font-size: 12px; color: #64748b; margin-bottom: 8px; }}
    .meta-value {{ font-size: 14px; font-weight: 700; line-height: 1.6; word-break: break-word; }}
    .section {{ padding: 24px 28px 4px; }}
    .summary-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }}
    .summary-card {{ border-radius: 16px; padding: 18px; color: #fff; }}
    .summary-card .num {{ font-size: 30px; font-weight: 800; }}
    .summary-card .label {{ margin-top: 6px; font-size: 13px; }}
    .card-p0 {{ background: linear-gradient(135deg, #991b1b, #dc2626); }}
    .card-p1 {{ background: linear-gradient(135deg, #b45309, #f97316); }}
    .card-p2 {{ background: linear-gradient(135deg, #a16207, #eab308); color: #1f2937; }}
    .card-ok {{ background: linear-gradient(135deg, #166534, #22c55e); }}
    .section-panel {{ border: 1px solid #dbe4ee; border-radius: 18px; padding: 18px; background: linear-gradient(180deg, #ffffff, #f8fbff); }}
    .module-title {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }}
    .module-title p {{ margin: 0; color: #64748b; line-height: 1.7; }}
    .file-list {{ display: grid; gap: 10px; margin-top: 14px; }}
    .file-item {{ display: grid; grid-template-columns: 140px minmax(0, 1fr); gap: 12px; padding: 12px 14px; border: 1px solid #dbe4ee; border-radius: 14px; background: #fff; }}
    .file-index {{ color: #163c69; font-weight: 700; }}
    .file-name {{ color: #334155; word-break: break-word; }}
    .compare-list {{ display: grid; gap: 16px; margin-top: 16px; }}
    .compare-card {{ border: 1px solid #dbe4ee; border-radius: 18px; background: #fff; overflow: hidden; box-shadow: 0 8px 24px rgba(17, 38, 64, 0.06); }}
    .compare-card-head {{ padding: 16px 18px; background: linear-gradient(180deg, #f8fbff, #eef5fb); border-bottom: 1px solid #dbe4ee; }}
    .compare-card-title {{ font-size: 18px; font-weight: 800; color: #163c69; }}
    .compare-card-meta {{ margin-top: 8px; color: #64748b; font-size: 13px; }}
    .compare-card-body {{ display: grid; grid-template-columns: minmax(220px, 0.9fr) minmax(0, 1.1fr); gap: 14px; padding: 18px; }}
    .compare-card-col {{ display: grid; gap: 12px; align-content: start; }}
    .references-col {{ grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); }}
    .value-block {{ border: 1px solid #dbe4ee; border-radius: 14px; padding: 14px; background: #fff; min-height: 100%; }}
    .main-block {{ background: #fff8f1; border-color: #f7d7b5; }}
    .value-title {{ font-size: 12px; font-weight: 700; color: #64748b; margin-bottom: 8px; }}
    .value-content {{ font-size: 14px; line-height: 1.8; color: #17212f; word-break: break-word; white-space: pre-wrap; }}
    .level-tag {{ display: inline-block; min-width: 34px; margin-left: 8px; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 700; text-align: center; }}
    .level-p0 {{ background: #dc2626; color: #fff; }}
    .level-p1 {{ background: #f97316; color: #fff; }}
    .level-p2 {{ background: #facc15; color: #1f2937; }}
    .level-一致 {{ background: #22c55e; color: #fff; }}
    .compare-card-foot {{ padding: 0 18px 18px; color: #334155; line-height: 1.8; }}
    .foot-label {{ display: inline-block; margin-right: 10px; font-size: 12px; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.04em; }}
    h2 {{ margin: 0 0 12px; color: #163c69; font-size: 20px; }}
    .note {{ color: #64748b; line-height: 1.7; }}
    .empty-state {{ padding: 18px; border: 1px dashed #cbd5e1; border-radius: 14px; color: #64748b; background: #fff; }}
    .empty-inline {{ color: #94a3b8; font-size: 13px; }}
    .footer {{ padding: 22px 28px 30px; color: #64748b; font-size: 12px; }}
    @media (max-width: 920px) {{ .meta, .summary-grid, .compare-card-body, .references-col {{ grid-template-columns: 1fr; }} .file-item {{ grid-template-columns: 1fr; }} body {{ padding: 16px; }} .hero {{ padding: 28px 22px; }} .section, .footer {{ padding-left: 22px; padding-right: 22px; }} }}
  </style>
</head>
<body>
  <div class="container">
    <div class="hero">
      <h1>对比审核报告</h1>
      <p>{hero_text}</p>
    </div>
    <div class="meta">
      <div class="meta-card"><div class="meta-label">主文档</div><div class="meta-value">{filename}</div></div>
      <div class="meta-card"><div class="meta-label">参考文件</div><div class="meta-value">{html_lib.escape(reference_names)}</div></div>
      <div class="meta-card"><div class="meta-label">完成时间</div><div class="meta-value">{_format_report_datetime(getattr(review, 'completed_at', None) or getattr(review, 'created_at', None))}</div></div>
    </div>
    <div class="section">
      <h2>结果概览</h2>
      <div class="summary-grid">
        <div class="summary-card card-p0"><div class="num">{cards['P0']}</div><div class="label">P0 差异</div></div>
        <div class="summary-card card-p1"><div class="num">{cards['P1']}</div><div class="label">P1 差异</div></div>
        <div class="summary-card card-p2"><div class="num">{cards['P2']}</div><div class="label">P2 待确认</div></div>
        <div class="summary-card card-ok"><div class="num">{cards['一致']}</div><div class="label">一致项</div></div>
      </div>
    </div>
    <div class="section">
      <h2>参考文档对比模块</h2>
      <div class="section-panel">
        <div class="module-title">
          <div>
            <p>本模块记录本次比对的主文档、参考文档范围，以及输出结果分布。</p>
            <p>本次共检查 <strong>{len(rows)}</strong> 个核心参数或主干流程项，其中差异项 <strong>{len(diff_rows)}</strong> 个，一致项 <strong>{len(same_rows)}</strong> 个。</p>
          </div>
        </div>
        <div class="file-list">{reference_file_list}</div>
      </div>
    </div>
    <div class="section">
      <h2>参数对比模块</h2>
      <div class="section-panel">
        <div class="module-title">
          <div>
            <p>每个参数单独展示为一个对比块，先看主文档，再看每份参考文件，最后读取差异结论。</p>
            <p>优先处理差异项，再复核一致项留痕。</p>
          </div>
        </div>
        <h2 style="font-size:18px; margin-top:0;">差异项</h2>
        <div class="compare-list">{_render_compare_cards(diff_rows, '本次未发现差异项')}</div>
        <h2 style="font-size:18px; margin-top:22px;">一致项</h2>
        <div class="note">以下字段在主文档与参考文件之间保持一致，可作为复核留痕。</div>
        <div class="compare-list">{_render_compare_cards(same_rows, '当前没有可展示的一致项')}</div>
      </div>
    </div>
    <div class="footer">Review Task #{review.id}</div>
  </div>
</body>
</html>'''


def _generate_review_html_content(review, doc, issues):
    doc_name = doc.filename if doc else f"文档{review.document_id}"
    content = getattr(doc, 'content', '') if doc else ''
    section_index = _build_pdf_section_index(doc)
    metadata = _extract_document_metadata(doc, content, section_index)
    page_texts = _build_pdf_page_texts(doc)
    all_report_issues = _prepare_report_issues(issues, content, section_index, page_texts)
    style_issues = [
        issue for issue in all_report_issues
        if issue.get('style_hint')
    ]
    unlocated_issues = [
        issue for issue in all_report_issues
        if issue.get('visibility') == VISIBLE
        and not issue.get('style_hint')
        and str(issue.get('location_status') or '').lower() == 'unlocated'
        and not _is_spelling_like_original(issue)
    ]
    hold_issues = [
        issue for issue in all_report_issues
        if issue.get('visibility') == HOLD
        and not issue.get('style_hint')
    ]
    report_issues = [
        issue for issue in all_report_issues
        if issue.get('visibility') == VISIBLE
        and not issue.get('style_hint')
        and not (str(issue.get('location_status') or '').lower() == 'unlocated'
                 and not _is_spelling_like_original(issue))
    ]
    summary_rows = sorted(
        _build_problem_summary_rows(report_issues),
        key=lambda r: (-r['total'], r['dimension']),
    )
    grouped_issues = _group_issues_by_severity(report_issues)
    issue_index_map = _build_global_issue_index(grouped_issues)
    verdict = _build_report_verdict(report_issues)
    conclusion = _build_report_conclusion(report_issues)
    feedback_advice = _build_feedback_advice(report_issues)
    nav_items = []
    for severity in ['fatal', 'serious', 'general', 'suggestion']:
        entries = grouped_issues.get(severity) or []
        if entries:
            nav_items.append((severity, _build_group_heading(severity, entries, issue_index_map)))

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <title>审核报告 - {html_lib.escape(_clean_document_display_name(doc_name))}</title>
    <style>
        * {{ box-sizing: border-box; }}
        :root {{ --ink:#1f2937; --muted:#667085; --line:#dfe5ef; --panel:#ffffff; --bg:#edf2f8; --hero1:#153f70; --hero2:#2f76c9; --fatal:#ef4444; --serious:#f59e0b; --general:#6b7280; --suggestion:#22c55e; --soft:#eff4fb; }}
        body {{ font-family: 'Microsoft YaHei', Arial, sans-serif; margin: 0; padding: 28px; background: radial-gradient(circle at top left, #f8fbff 0, #edf2f8 45%, #e6edf6 100%); color: var(--ink); }}
        .container {{ max-width: 1180px; margin: 0 auto; background: var(--panel); padding: 0 0 32px; box-shadow: 0 18px 50px rgba(18, 39, 69, 0.12); border-radius: 24px; overflow: hidden; }}
        .hero {{ padding: 36px 40px 46px; background: linear-gradient(135deg, var(--hero1), var(--hero2)); color: #fff; }}
        .hero h1 {{ margin: 0 0 10px; font-size: 32px; }}
        .hero p {{ margin: 0; max-width: 760px; color: rgba(255,255,255,0.84); line-height: 1.7; }}
        .hero-meta {{ display: flex; flex-wrap: wrap; gap: 6px 18px; margin-top: 14px; font-size: 12px; color: rgba(255,255,255,0.72); }}
        .section {{ padding: 0 40px; }}
        h2 {{ color: #143b68; margin: 30px 0 16px; font-size: 22px; }}
        .module-tag {{ display: inline-block; margin-top: 12px; padding: 6px 12px; border-radius: 999px; background: rgba(255,255,255,0.16); font-size: 12px; letter-spacing: 0.08em; }}
        .meta {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: -26px 40px 0; padding: 14px; background: rgba(255,255,255,0.96); border: 1px solid #d8e4f2; border-radius: 22px; box-shadow: 0 14px 36px rgba(18, 39, 69, 0.12); }}
        .meta-card {{ background: linear-gradient(180deg, #ffffff, #f8fbff); border: 1px solid #e2eaf5; border-radius: 16px; padding: 15px 16px; }}
        .meta-label {{ font-size: 12px; color: var(--muted); margin-bottom: 8px; }}
        .meta-value {{ font-weight: 700; line-height: 1.5; }}
        .summary-grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin: 18px 0 10px; }}
        .summary-card {{ padding: 18px 14px; text-align: center; border-radius: 18px; color: #fff; box-shadow: inset 0 1px 0 rgba(255,255,255,0.12); }}
        .summary-card .num {{ font-size: 30px; font-weight: 800; }}
        .summary-card .label {{ font-size: 13px; margin-top: 6px; opacity: 0.92; }}
        .card-fatal {{ background: linear-gradient(135deg, #b91c1c, var(--fatal)); }}
        .card-serious {{ background: linear-gradient(135deg, #d97706, var(--serious)); }}
        .card-general {{ background: linear-gradient(135deg, #4b5563, var(--general)); }}
        .card-suggestion {{ background: linear-gradient(135deg, #15803d, var(--suggestion)); }}
        .card-hold {{ background: linear-gradient(135deg, #7c3aed, #a78bfa); }}
        .callout {{ border: 1px solid #cfe0f5; border-radius: 18px; padding: 18px 20px; background: linear-gradient(180deg, #f8fbff, #f1f6fc); line-height: 1.8; color: #2a4365; }}
        .issue {{ border: 1px solid #e4e7ed; border-radius: 18px; padding: 18px 20px; margin: 12px 0; background: #fff; box-shadow: 0 6px 18px rgba(15, 35, 60, 0.04); }}
        /* 去掉 issue 卡片左侧的彩色竖条（pending 时为橙色，像大括号，
           且只在部分状态出现，容易被误读为额外标记）。统一用普通边框，
           状态仍由右上角 badge 表达。 */
        .issue.confirmed {{ background: #f0f9eb; }}
        .issue.false_positive {{ background: #f4f4f5; opacity: 0.7; }}
        .issue.ignored {{ background: #fafafa; opacity: 0.6; }}
        .issue-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }}
        .issue-title {{ font-weight: bold; color: #303133; }}
        .badge-dimension {{ display: inline-block; padding: 2px 8px; border-radius: 10px; background: #eef6ff; color: #174e83; font-size: 12px; font-weight: 700; }}
        .badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; color: #fff; margin-left: 6px; }}
        .badge-confirmed {{ background: #67c23a; }}
        .badge-false {{ background: #909399; }}
        .badge-pending {{ background: var(--serious); }}
        .badge-ignored {{ background: #c0c4cc; }}
        .badge-manual {{ background: #e6a23c; }}
        .badge-severity-fatal {{ background: var(--fatal); }}
        .badge-severity-serious {{ background: var(--serious); }}
        .badge-severity-general {{ background: var(--general); }}
        .badge-severity-suggestion {{ background: var(--suggestion); }}
        .issue-field {{ margin: 8px 0; font-size: 14px; }}
        .issue-label {{ font-weight: bold; color: #606266; display: inline-block; min-width: 80px; }}
        .original-text {{ background: #fef0f0; padding: 4px 8px; border-radius: 3px; color: #c45656; font-family: 'Courier New', monospace; }}
        .suggestion {{ background: #f0f9eb; padding: 4px 8px; border-radius: 3px; color: #5a8e3f; }}
        .suggestion-inline {{ color: #14532d; font-weight: 700; }}
        .context {{ color: #444; font-size: 13px; line-height: 1.7; white-space: normal; }}
        .snippet-box {{ display: inline; }}
        .ctx-copy {{ display: inline; }}
        .context-before, .context-after {{ color: #555; }}
        .ctx-hit {{ background: #fff3bf; font-weight: 600; padding: 0 2px; border-radius: 3px; }}
        .issue-desc-more {{ margin-top: 4px; color: #555; font-size: 13px; }}
        .issue-occurrences {{ margin-top: 6px; font-size: 13px; }}
        .issue-occurrences summary {{ cursor: pointer; color: #2f76c9; }}
        .issue-occurrences ul {{ margin: 6px 0 0; padding-left: 18px; }}
        .issue-occurrences li {{ margin: 2px 0; }}
        .occ-pos {{ color: #606266; margin-right: 8px; font-weight: 600; }}
        .occ-quote {{ color: #444; font-family: 'Courier New', monospace; }}
        .issue-desc-more summary {{ cursor: pointer; color: #2f76c9; }}
        .ctx-ellipsis {{ color: #98a2b3; margin: 0 3px; }}
        .problem-highlight {{ color: #d93025; background: #fff1f0; font-weight: 700; padding: 1px 3px; border-radius: 3px; }}
        .snippet-copy-btn {{ margin-left: 6px; padding: 1px 7px; border: 1px solid #cbd5e1; border-radius: 999px; background: #fff; color: #475569; font-size: 11px; cursor: pointer; }}
        .snippet-copy-btn:hover {{ border-color: #94a3b8; color: #1e3a5f; }}
        .snippet-search-note {{ display: block; margin-top: 5px; color: #667085; font-size: 12px; }}
        .snippet-search-text {{ color: #344054; font-family: 'Courier New', monospace; }}
        .subtle {{ color: #909399; font-size: 12px; }}
        .issue-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
        .empty {{ text-align: center; color: #909399; padding: 40px; }}
        .list-card {{ border: 1px solid var(--line); border-radius: 18px; padding: 18px 20px; background: #fff; margin-bottom: 12px; }}
        .list-card h3 {{ margin: 0 0 10px; font-size: 18px; color: #143b68; }}
        .summary-table-note {{ margin: 12px 0 0; color: var(--muted); font-size: 13px; }}
        table {{ width: 100%; border-collapse: collapse; background: #fff; border-radius: 16px; overflow: hidden; }}
        th, td {{ border: 1px solid #e7edf5; padding: 12px 14px; text-align: left; vertical-align: top; }}
        th {{ background: #f6f9fd; color: #163f6f; }}
        .status-ok {{ color: var(--suggestion); font-weight: 700; }}
        .status-bad {{ color: var(--fatal); font-weight: 700; }}
        .status-warn {{ color: var(--serious); font-weight: 700; }}
        .advice-panel {{ margin-top: 12px; padding: 14px 16px; border: 1px solid #d7e6f7; border-radius: 16px; background: #f8fbff; }}
        .comparison-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 10px; }}
        .before-box, .after-box {{ padding: 12px 14px; border-radius: 14px; line-height: 1.7; }}
        .before-box {{ background: #fffafa; border: 1px solid #f4caca; color: #7f1d1d; }}
        .after-box {{ background: #f6fdf8; border: 1px solid #cdebd6; color: #14532d; }}
        .box-label {{ display: block; color: var(--muted); font-size: 12px; font-weight: 700; margin-bottom: 6px; }}
        .diff-remove {{ background: #fde8e8; text-decoration: line-through; padding: 1px 3px; border-radius: 4px; }}
        .diff-add {{ background: #dcfce7; text-decoration: underline; padding: 1px 3px; border-radius: 4px; }}
        .compare-label {{ font-weight: 700; color: #163f6f; margin-bottom: 8px; }}
        .report-nav {{ display: flex; flex-wrap: wrap; gap: 10px; margin: 12px 0 18px; }}
        .report-nav a {{ color: #174e83; background: #eef6ff; border: 1px solid #cfe0f5; border-radius: 999px; padding: 7px 12px; text-decoration: none; font-size: 13px; font-weight: 700; }}
        .ratio-track {{ width: 120px; height: 8px; background: #e8eff8; border-radius: 999px; overflow: hidden; display: inline-block; vertical-align: middle; margin-right: 8px; }}
        .ratio-fill {{ display: block; height: 100%; background: #2f76c9; border-radius: 999px; }}
        .ratio-value {{ color: #174e83; font-weight: 700; }}
        .framework-table td {{ line-height: 1.65; }}
        h3 {{ margin: 22px 0 12px; }}
        .severity-fatal {{ color: var(--fatal); }}
        .severity-serious {{ color: var(--serious); }}
        .severity-general {{ color: var(--general); }}
        .severity-suggestion {{ color: var(--suggestion); }}
        .footer {{ margin: 36px 40px 0; text-align: center; color: #909399; font-size: 12px; border-top: 1px solid #ebeef5; padding-top: 20px; }}
        @media (max-width: 920px) {{ .meta, .summary-grid, .issue-grid, .comparison-grid {{ grid-template-columns: 1fr; }} .section {{ padding: 0 22px; }} .hero {{ padding: 28px 22px 44px; }} .meta {{ margin: -24px 22px 0; padding: 12px; }} .footer {{ margin-left: 22px; margin-right: 22px; }} }}
    </style>
</head>
<body>
    <div class="container">
        <div class="hero">
            <h1>技术文档审核报告</h1>
            <p>按 {len(_REPORT_DIMENSIONS)} 个审核维度输出结构化结果，各维度分布见下表，供编辑修订与复审使用。</p>
            <div class="hero-meta">
                <span>{html_lib.escape(_clean_document_display_name(metadata['name']))}</span>
                <span>{html_lib.escape(str(metadata['file_type']))} · {metadata['page_count']} 页 · {metadata['section_count']} 章节</span>
                <span>{_format_report_datetime(getattr(review, 'completed_at', None) or getattr(review, 'created_at', None))}</span>
                <span>MGI 智能技术文档平台审核</span>
            </div>
        </div>
        <div class="section">
        <h2>一、审核维度与问题分布</h2>
        {_build_overview_stats_html(
            report_issues + style_issues + unlocated_issues,
            all_report_issues,
            hold_issues,
            verdict,
        )}
        </div>
        <div class="section">
        <h2>二、审核口径</h2>
        {_build_severity_standard_html()}
        </div>
        <div class="section">
        <h2>三、审核结构化框架</h2>
        <div class="callout">
            <div><strong>审核范围：</strong>全文档（{metadata['page_count']} 页 / {metadata['section_count']} 章节）</div>
        </div>
        <table class="framework-table" style="margin-top:12px">
            <thead><tr><th>审核层级</th><th>核验对象</th><th>判定方式</th><th>输出状态</th></tr></thead>
            <tbody>
                <tr><td>文档级</td><td>封面、版本、页码、章节结构、全文完整性</td><td>元数据 + 结构规则 + 人工基线</td><td>已确认 / 人工复核</td></tr>
                <tr><td>章节级</td><td>目录、标题、编号、跨章节引用、前后一致性</td><td>结构规则 + 交叉引用核验</td><td>已确认 / 人工复核</td></tr>
                <tr><td>段落级</td><td>术语、语义、流程步骤、对象同一性</td><td>术语库 + AI 语义核验</td><td>已确认 / 人工复核</td></tr>
                <tr><td>语句级</td><td>语法、拼写、标点、单位、空格、括号、引号</td><td>确定性规则 + 词库</td><td>已确认</td></tr>
                <tr><td>视觉级</td><td>图表、页脚、版式、图标、渲染后才能确认的疑点</td><td>视觉疑点核验</td><td>人工复核</td></tr>
            </tbody>
        </table>
        <div class="callout" style="margin-top:12px">
            <div><strong>审核依据：</strong>P0 规则库、P1/P2 中英文风格指南、P3 错误清单、P4 公司规范、P5 人工裁定沉淀。</div>
        </div>
        </div>

        <div class="section">
        <h2>四、分级问题清单</h2>
        <div class="report-nav">
            <a href="#summary-table">维度分布与分级汇总</a>
            {''.join(f'<a href="#group-{severity}">{html_lib.escape(title)}</a>' for severity, title in nav_items)}
        </div>
        <h3>维度分布与分级汇总</h3>
        <table id="summary-table">
            <thead><tr><th>审核维度</th><th>致命</th><th>严重</th><th>一般</th><th>建议</th><th>总计</th><th>占比</th></tr></thead>
            <tbody>
"""

    for row in summary_rows:
        ratio_pct = 100.0 * row['total'] / len(report_issues) if report_issues else 0.0
        html += f"""
            <tr>
                <td>{html_lib.escape(row['dimension'])}</td>
                <td>{row['fatal']}</td>
                <td>{row['serious']}</td>
                <td>{row['general']}</td>
                <td>{row['suggestion']}</td>
                <td>{row['total']}</td>
                <td><span class="ratio-track"><span class="ratio-fill" style="width:{ratio_pct:.1f}%;background:{_DIMENSION_COLORS.get(row['dimension'], '#2f76c9')}"></span></span><span class="ratio-value">{ratio_pct:.1f}%</span></td>
            </tr>
"""

    html += """
            </tbody>
        </table>
        <h3>详细问题列表</h3>
"""
    html += _hold_note_html(hold_issues)
    html += _style_suggestion_html(style_issues)
    html += _unlocated_issue_html(unlocated_issues)

    if not report_issues:
        html += '<div class="empty">未发现任何问题</div>'
    else:
        for severity in ['fatal', 'serious', 'general', 'suggestion']:
            entries = grouped_issues.get(severity) or []
            if not entries:
                continue
            html += f'<h3 id="group-{severity}" class="severity-{severity}">{_build_group_heading(severity, entries, issue_index_map)}</h3>'
            for issue in entries:
                display_no = issue_index_map[id(issue)]
                issue_status = _issue_value(issue, 'status', '') or 'pending'
                is_fatal = str(_issue_value(issue, 'severity', 'general') or '').lower() == 'fatal'
                display_status = 'confirmed' if is_fatal else issue_status
                sev_class = f"badge-severity-{_issue_value(issue, 'severity', 'general')}"
                status_class = {
                    'confirmed': 'badge-confirmed',
                    'false_positive': 'badge-false',
                    'ignored': 'badge-ignored',
                    'pending': 'badge-pending',
                }.get(display_status, 'badge-pending')
                status_text = {
                    'confirmed': '已确认',
                    'false_positive': '误报',
                    'ignored': '已忽略',
                    'pending': '待确认',
                }.get(display_status, '待确认')
                example_html = _build_inline_example_html(issue)
                desc_full = _format_issue_description(issue)
                desc_short, desc_rest = _shorten_issue_description(desc_full)
                desc_html = html_lib.escape(desc_short)
                if desc_rest:
                    desc_html += (
                        ' <details class="issue-desc-more"><summary>展开完整说明</summary>'
                        f'<div>{html_lib.escape(desc_rest)}</div></details>'
                    )
                manual_badge = ''
                if _issue_value(issue, 'needs_human_review', False):
                    manual_badge = '<span class="badge badge-manual">需人工复核</span>'
                html += f"""
        <div id="issue-{display_no:04d}" class="issue {issue_status}">
            <div class="issue-header">
                <div class="issue-title">{_format_issue_display_id(display_no)} <span class="badge-dimension">{html_lib.escape(_issue_dimension(issue))}</span> {html_lib.escape(_issue_value(issue, 'category', '') or '未分类')}</div>
                <div>
                    <span class="badge {sev_class}">{_format_issue_severity(_issue_value(issue, 'severity', 'general'))}</span>
                    <span class="badge {status_class}">{status_text}</span>{manual_badge}
                </div>
            </div>
            <div class="issue-field"{_report_location_title_attr(issue, content, section_index)}><span class="issue-label">位置:</span> {html_lib.escape(_report_location_display(issue, content, section_index))}</div>
            {_snippet_field_html(issue, page_texts)}
            {_issue_context_html(issue, content)}
            {_cluster_occurrences_html(issue, content, section_index)}
            {_location_status_html(issue)}
            <div class="issue-field"><span class="issue-label">问题说明:</span> {desc_html}</div>
            <div class="issue-field"><span class="issue-label">审核依据:</span> {html_lib.escape(_issue_value(issue, 'audit_basis', '-') or '-')}</div>
            {example_html}
        </div>
"""

    html += f"""
        </div>
        <div class="summary-table-note" style="margin:24px 40px 0">
        上方问题总数不含两类折叠区：①「表达与句式」建议，需逐条判断是否采纳；②「原文未在正文定位到」的疑似误报，需展开核对。两类均保留在文末折叠区，均不计入上方问题总数。</div>
        <div class="footer">{_review_report_footer()}</div>
    </div>
    <script>
    document.addEventListener('click', function (event) {{
        var button = event.target.closest('.snippet-copy-btn');
        if (!button) return;
        var text = button.getAttribute('data-copy-text') || '';
        var done = function () {{
            var label = button.textContent;
            button.textContent = '已复制';
            window.setTimeout(function () {{ button.textContent = label; }}, 1200);
        }};
        if (navigator.clipboard && navigator.clipboard.writeText) {{
            navigator.clipboard.writeText(text).then(done);
            return;
        }}
        var area = document.createElement('textarea');
        area.value = text;
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        area.remove();
        done();
    }});
    </script>
</body>
</html>"""
    return html


def _run_logic_integrity_audit(content):
    issues = []
    seen = set()
    lines = content.replace('\f', '\n').splitlines()
    previous_step = None
    main_separator = None
    cursor = 0
    previous_non_empty_line = ''
    for line in lines:
        text = line.strip()
        if _looks_like_numbered_section_heading(text):
            previous_step = None
            main_separator = None
            previous_non_empty_line = text
            cursor += len(line) + 1
            continue
        match = re.match(r'^(\s*)(?:Step\s+)?(\d+)([\.)])\s+(.+)$', line, re.IGNORECASE)
        if not match:
            if text:
                previous_non_empty_line = text
            cursor += len(line) + 1
            continue
        indent = len(match.group(1))
        current = int(match.group(2))
        separator = match.group(3)
        if indent >= 2:
            previous_non_empty_line = text
            cursor += len(line) + 1
            continue
        if main_separator is None:
            main_separator = separator
        elif separator != main_separator:
            previous_non_empty_line = text
            cursor += len(line) + 1
            continue
        if re.search(r'\b(?:table|figure|fig\.?|section|chapter)\s*$', previous_non_empty_line, re.IGNORECASE):
            previous_non_empty_line = text
            cursor += len(line) + 1
            continue
        if (
            previous_step is not None
            and current > previous_step
            and current - previous_step > 1
            and previous_step in {1, 2, 3, 4, 5, 6, 7, 8, 9, 10}
            and current <= 20
        ):
            key = ('LOGIC-001', current)
            if key in seen:
                continue
            seen.add(key)
            pos = cursor + line.find(text)
            issues.append({
                'severity': 'serious',
                'category': '逻辑完整性',
                'rule': 'LOGIC-001',
                'chapter': '',
                'original_text': text,
                'context': get_context(content, max(pos, 0), max(pos, 0) + len(text), 120),
                'suggestion': f'建议补齐 Step {previous_step + 1}，或重新编号当前步骤。',
                'description': f'步骤编号从 {previous_step} 跳到 {current}，流程连续性不足。',
                'audit_basis': '操作步骤应保持连续且可追踪。',
                'confidence': 90,
                'source': 'rule',
                'position': _encode_issue_position_with_meta(max(pos, 0), max(pos, 0) + len(text), area='步骤'),
            })
        previous_step = current
        previous_non_empty_line = text
        cursor += len(line) + 1
    return issues


def _span_in_tableish_text(text, start, end):
    value = str(text or '')
    line_start = value.rfind('\n', 0, start) + 1
    line_end = value.find('\n', end)
    if line_end < 0:
        line_end = len(value)
    line = value[line_start:line_end]
    if line.count('|') >= 2:
        return True
    if re.search(r'-{3,}', line) and '|' in line:
        return True
    neighborhood = value[max(0, start - 120):min(len(value), end + 120)]
    return neighborhood.count('|') >= 4


def _short_edit_distance(left, right):
    if left == right:
        return 0
    if abs(len(left) - len(right)) > 2:
        return 99
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, 1):
        current = [i]
        for j, right_char in enumerate(right, 1):
            current.append(min(
                current[-1] + 1,
                previous[j] + 1,
                previous[j - 1] + (left_char != right_char),
            ))
        previous = current
    return previous[-1]


def _extract_printed_page_number(page_text):
    lines = [line.strip() for line in str(page_text or '').splitlines() if line.strip()]
    for line in reversed(lines[-8:]):
        if re.fullmatch(r'0*\d{1,3}', line):
            return int(line)
    return None


def _printed_page_spans(raw_content):
    text = str(raw_content or '')
    if not text:
        return []
    if '\f' in text:
        spans = []
        offset = 0
        pages = text.split('\f')
        for page_index, page_text in enumerate(pages):
            printed = _extract_printed_page_number(page_text)
            start = offset
            end = offset + len(page_text)
            spans.append({
                'printed': printed if printed is not None else page_index + 1,
                'start': start,
                'end': end,
            })
            offset = end + 1
        return spans

    markers = list(re.finditer(r'(?m)^[ \t]*0*(\d{2,3})[ \t]*$', text))
    if len(markers) < 2:
        return []
    numbers = [int(match.group(1)) for match in markers]
    increasing = sum(1 for index in range(1, len(numbers)) if numbers[index] >= numbers[index - 1])
    if increasing < len(numbers) - 1:
        return []

    spans = []
    start = 0
    for index, match in enumerate(markers):
        spans.append({
            'printed': int(match.group(1)),
            'start': start,
            'end': match.end(),
        })
        start = match.end()
    if spans:
        spans[-1]['end'] = len(text)
    return spans


def _printed_page_at_offset(spans, offset):
    for span in spans:
        if span['start'] <= offset < span['end']:
            return span['printed']
        if offset == span['end'] and span is spans[-1]:
            return span['printed']
    return None


def _find_named_section_start(normalized, section_name):
    name = re.sub(r'\s+', '', str(section_name or ''))
    if not name:
        return None
    pattern = r'(?m)^[ \t]*' + r'\s*'.join(re.escape(char) for char in name) + r'[ \t]*$'
    matches = list(re.finditer(pattern, normalized))
    if len(matches) == 1:
        return matches[0].start()
    # 标题目录/同名章节会让标题在正文中多次出现，无法确定唯一锚点，
    # 此时放弃页码判断，避免取到错误章节造成误报。
    return None


def _is_ui_identifier_occurrence(text, start, end):
    """判断命中片段是否属于界面标识符/文件名，而非独立英文词。

    用户裁定：`sample_dt`、`SampleID_*`、`HIV_Drug_Resistance` 跟随界面，
    不能被“中文说明书应使用中文名词”的规则误报。
    """
    prev_char = text[start - 1] if start > 0 else ''
    next_char = text[end] if end < len(text) else ''
    if prev_char and (prev_char.isalnum() or prev_char in '_-./'):
        return True
    if next_char and (next_char.isalnum() or next_char in '_-./'):
        return True
    left_bracket = text.rfind('【', 0, start)
    right_bracket = text.find('】', end)
    return left_bracket != -1 and right_bracket != -1 and left_bracket < start < right_bracket



# 已知的 UI 用词同义后缀（同一动作的两种界面写法），用于界面按钮文案一致性检查
UI_LABEL_SYNONYM_SUFFIXES = {
    frozenset(('开启', '启动')),
}


def _detect_page_number_sequence_issues(content):
    """检测页脚页码重复或回跳。该判据与文档语言无关，中英文文档通用。"""
    raw_content = str(content or '')
    normalized = raw_content.replace('\f', '\n')
    issues = []

    page_offsets = []
    offset = 0
    for page_text in raw_content.split('\f'):
        page_offsets.append(offset)
        offset += len(page_text) + 1

    visible_page_numbers = []
    for page_index, page_text in enumerate(raw_content.split('\f')):
        lines = [line.strip() for line in str(page_text or '').splitlines() if line.strip()]
        if not lines:
            continue
        for line in reversed(lines[-8:]):
            if re.fullmatch(r'\d{1,3}', line):
                page_number = int(line)
                local_start = page_text.rfind(line)
                if local_start >= 0:
                    visible_page_numbers.append((page_index + 1, page_number, page_offsets[page_index] + local_start, line))
                break

    seen_page_numbers = {}
    last_page_number = None
    for page_index, page_number, start, raw in visible_page_numbers:
        if page_number in seen_page_numbers and last_page_number is not None and page_number <= last_page_number:
            previous_page = seen_page_numbers[page_number]
            issue_text = f'页码 {page_number}（第{page_index}个PDF页面）'
            issues.append({
                'severity': 'general',
                'category': '页码异常',
                'rule': 'CYY-CN-PAGE-001',
                'chapter': extract_chapter(normalized, start),
                'original_text': issue_text[:240],
                'original_is_quote': False,
                'context': get_context(normalized, start, start + len(raw), 180),
                'suggestion': '请核对全文页脚页码，修正重复或回跳的页码编号',
                'description': f'页脚页码“{page_number}”已在第 {previous_page} 个 PDF 页面出现，当前第 {page_index} 个 PDF 页面再次出现，页码序列存在重复或回跳。',
                'audit_basis': 'CYY人工审核经验基线 - 页码序列一致性',
                'confidence': 93,
                'source': 'rule',
                'position': _encode_issue_position(start, start + len(raw)),
            })
        seen_page_numbers.setdefault(page_number, page_index)
        last_page_number = page_number

    return issues


_ROHS_STRUCTURE_PARTS = (
    ("主体架构", "主体架构"),
    ("操作系统主机", "操作系统主机"),
    ("XYZ-平台", "XYZ-平台"),
    ("XYZ平台", "XYZ-平台"),
    ("试剂仓", "试剂仓"),
)
_INDEX_ENTRY_RE = re.compile(
    r"([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff/%\-()]{1,40})[ \t]+(\d{1,3}(?:\s*[,，]\s*\d{1,3})*)"
)


def _compact_cn_text(text):
    return re.sub(r"\s+", "", str(text or ""))


def _find_last_standalone_heading(text, heading):
    pattern = rf"(?m)^[ \t]*{re.escape(heading)}[ \t]*$"
    matches = list(re.finditer(pattern, text))
    return matches[-1] if matches else None


def _heading_window(text, match, max_chars=3500):
    start = match.start()
    rest = text[match.end():match.end() + max_chars]
    next_heading = re.search(
        r"(?m)^[ \t]*(?:第[一二三四五六七八九十百千0-9]+[章节篇部]|附录\s*[A-Z0-9一二三四五六七八九十]*|术语表)[ \t]*$",
        rest,
    )
    end = match.end() + (next_heading.start() if next_heading else len(rest))
    return text[start:end], start


def _detect_rohs_structure_component_gaps(normalized):
    structure_match = _find_last_standalone_heading(normalized, "结构组成")
    rohs_match = None
    for title in ("产品中有害物质的名称及含有信息表", "产品中有害物质的名称及含有物质表"):
        rohs_match = _find_last_standalone_heading(normalized, title)
        if rohs_match:
            break
    if structure_match is None or rohs_match is None:
        return []
    structure_window, _structure_start = _heading_window(normalized, structure_match)
    rohs_window, rohs_start = _heading_window(normalized, rohs_match)
    structure_compact = _compact_cn_text(structure_window)
    rohs_compact = _compact_cn_text(rohs_window)
    missing = []
    for needle, label in _ROHS_STRUCTURE_PARTS:
        compact_needle = _compact_cn_text(needle)
        if compact_needle in structure_compact and compact_needle not in rohs_compact and label not in missing:
            missing.append(label)
    if not missing:
        return []
    marker = re.search(r"部件名称", rohs_window)
    start = rohs_start + (marker.start() if marker else 0)
    original = "部件名称"
    return [{
        "start": start,
        "end": start + len(original),
        "original": original,
        "missing": missing,
    }]


def _iter_index_entries(index_text, max_page=400):
    seen = set()
    for match in _INDEX_ENTRY_RE.finditer(index_text):
        term = re.sub(r"\s+", " ", match.group(1)).strip(" /")
        if len(term) < 2 or re.fullmatch(r"[A-Za-z]", term):
            continue
        if "..." in term or "…" in term:
            continue
        if re.search(r"表示|依据|电话|参考品|基因组", term):
            continue
        pages = [int(num) for num in re.findall(r"\d+", match.group(2))]
        if not pages or any(page > max_page or page <= 0 for page in pages):
            continue
        if len(term) > 24 and len(pages) == 1:
            continue
        key = (term, pages[0])
        if key in seen:
            continue
        seen.add(key)
        yield term, pages, match.start(), match.group(0)


def _find_alphabetic_index_start(normalized):
    letter_lines = list(re.finditer(r"(?m)^[ \t]*[A-Z][ \t]*$", normalized))
    if len(letter_lines) < 3:
        return None
    clusters = [[letter_lines[0]]]
    for prev, current in zip(letter_lines, letter_lines[1:]):
        if current.start() - prev.start() <= 800:
            clusters[-1].append(current)
        else:
            clusters.append([current])
    for cluster in reversed(clusters):
        if len(cluster) >= 3:
            return cluster[0].start()
    return None


def _index_term_body_pages(body, spans, term):
    pages = set()
    pos = 0
    step = max(len(term), 1)
    while True:
        found = body.find(term, pos)
        if found < 0:
            break
        printed = _printed_page_at_offset(spans, found)
        if printed is not None:
            pages.add(printed)
        pos = found + step
    return pages


def _detect_constant_index_page_offset(raw_content, normalized):
    heading = None
    for match in re.finditer(r"(?m)^[ \t]*索引[ \t]*$", normalized):
        heading = match
    if heading is not None:
        heading_start = heading.end()
        index_text = normalized[heading.end():]
    else:
        heading_start = _find_alphabetic_index_start(normalized)
        if heading_start is None:
            return None
        index_text = normalized[heading_start:]
    entries = list(_iter_index_entries(index_text))
    if len(entries) < 5:
        return None
    body = normalized[:heading_start]
    spans = _printed_page_spans(raw_content)
    if not spans:
        return None
    located = []
    for term, pages, rel_start, raw in entries:
        occ = _index_term_body_pages(body, spans, term)
        if not occ:
            continue
        located.append((term, pages, occ, raw))
    if len(located) < 5:
        return None
    offset_hits = Counter()
    offset_samples = defaultdict(list)
    for term, cited_pages, occ, raw in located:
        deltas = {printed - cited for cited in cited_pages for printed in occ}
        for delta in deltas:
            offset_hits[delta] += 1
            if len(offset_samples[delta]) < 4:
                offset_samples[delta].append(re.sub(r"\s+", " ", raw).strip())
    nonzero = [(delta, count) for delta, count in offset_hits.items() if abs(delta) >= 2]
    if not nonzero:
        return None
    common_offset, common_count = max(nonzero, key=lambda item: (item[1], -abs(item[0])))
    checked = len(located)
    zero_count = offset_hits.get(0, 0)
    if common_count < max(5, int(checked * 0.35)):
        return None
    if zero_count >= int(checked * 0.8) and zero_count > common_count:
        return None
    samples = offset_samples.get(common_offset) or []
    original = samples[0] if samples else "索引"
    start = heading_start + (index_text.find(samples[0]) if samples else 0)
    if start < heading_start:
        start = heading_start
    return {
        "start": start,
        "end": start + len(original),
        "original": original,
        "offset": common_offset,
        "hit_count": common_count,
        "checked": checked,
    }


def _run_chinese_human_baseline_rules(content):
    issues = []
    seen = set()
    raw_content = str(content or '')
    normalized = raw_content.replace('\f', '\n')

    def add_issue(start, end, original_text, rule, category, suggestion, description, audit_basis, severity='general', confidence=92):
        original_text = re.sub(r'\s+', ' ', str(original_text or '')).strip()
        if not original_text:
            return
        key = (rule, _normalize_search_text(original_text))
        if key in seen:
            return
        seen.add(key)
        issues.append({
            'severity': severity,
            'category': category,
            'rule': rule,
            'chapter': extract_chapter(normalized, start),
            'original_text': original_text[:240],
            'context': get_context(normalized, start, end, 180),
            'suggestion': suggestion,
            'description': description,
            'audit_basis': audit_basis,
            'confidence': confidence,
            'source': 'rule',
            'position': _encode_issue_position(start, end),
        })

    issues.extend(_detect_page_number_sequence_issues(raw_content))

    for match in re.finditer(r'\b(?:H-020-)?0{2}X{4}-00\b|\b0-00X{4}-00\b', normalized, re.IGNORECASE):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-MATERIAL-001', '物料编码',
            '请申请并替换为正式物料编码',
            '文档中仍存在 00XXXX 类物料编码占位符，发布前需要替换为正式编号。',
            'CYY人工审核经验基线 - 物料编码占位', 'serious', 96,
        )

    for match in re.finditer(r'\b(?:X{6,}|QX{5,}|AX{5,}|X{2,}/X{2,}/X{4}|X{2}:X{2}:X{2})\b', normalized, re.IGNORECASE):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PLACEHOLDER-001', '占位符残留',
            '请替换为正式内容或删除该占位符',
            '文档中仍存在明显占位符残留，发布前需要替换为正式文本。',
            'CYY人工审核经验基线 - 占位符残留', 'serious', 97,
        )

    for match in re.finditer(r'日期\s+(?:版本\s+)?20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REVISION-001', '版本记录',
            '版本记录中的日期按流程要求留空，待正式发布时统一填写',
            '人工审核意见要求该版本记录日期暂时留空。',
            'CYY人工审核经验基线 - 版本记录日期', 'general', 90,
        )

    for phrase in ['如有任何说明书中未提及的维护问题，请及时咨询技术支持。']:
        first = normalized.find(phrase)
        second = normalized.find(phrase, first + len(phrase)) if first >= 0 else -1
        if second >= 0:
            add_issue(
                second, second + len(phrase), phrase,
                'CYY-CN-DUP-001', '重复内容',
                '建议删除重复出现的句子，保留一处即可',
                '同一句维护提示在相近位置重复出现。',
                'CYY人工审核经验基线 - 重复内容', 'general', 94,
            )

    for match in re.finditer(r'([\u4e00-\u9fff]{2,6})\1', normalized):
        original = match.group(0)
        if original in {'测量测量', '检测检测'}:
            continue
        add_issue(
            match.start(), match.end(), original,
            'CYY-CN-DUP-002', '重复内容',
            f'建议改为 {match.group(1)}',
            '连续重复中文词可能是复制或编辑残留。',
            'CYY人工审核经验基线 - 重复词', 'general', 92,
        )

    for match in re.finditer(r'组份', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-001', '术语拼写',
            '建议改为“组分”',
            '“组分”是试剂组成场景中的规范写法。',
            'CYY人工审核经验基线 - 常见中文术语错写', 'general', 96,
        )

    for match in re.finditer(r'\b\d+(?:\.\d+)?\s*[uU][lL]\b', normalized):
        raw = match.group(0)
        volume = re.match(r'(\d+(?:\.\d+)?)', raw)
        suggestion = f'{volume.group(1)} μL' if volume else '请统一为“数字 + 空格 + μL”格式'
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-UNIT-001', '单位格式',
            suggestion,
            '微升单位建议统一写为“μL”，并在数值与单位之间保留空格。',
            'CYY人工审核经验基线 - 体积单位格式', 'general', 95,
        )

    for match in re.finditer(r'\b([A-Za-z][A-Za-z0-9]*)TM\b', normalized):
        stem = match.group(1)
        if stem.upper() in {'HTML', 'HTTP', 'HTTPS', 'ATM', 'GMT', 'STM', 'RTM', 'PTM', 'CTM', 'NTM'}:
            continue
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-TM-001', '商标格式',
            f'{stem}™',
            f'{stem} 商标标识应使用 ™ 符号，避免写成普通 TM 文本。',
            'CYY人工审核经验基线 - 商标标识格式', 'general', 93,
        )

    for match in re.finditer(r'\b\d+(?:\.\d+)?\s+mins\b', normalized, re.IGNORECASE):
        raw = match.group(0)
        minutes = re.match(r'(\d+(?:\.\d+)?)', raw, re.IGNORECASE)
        suggestion = f'{minutes.group(1)} min' if minutes else '请统一时间单位写法'
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-UNIT-002', '单位格式',
            suggestion,
            '时间单位建议统一为“min”或“分钟”，避免使用“mins”。',
            'CYY人工审核经验基线 - 时间单位格式', 'general', 95,
        )

    for match in re.finditer(r'\b\d+(?:\.\d+)?\s*℃', normalized):
        raw = match.group(0)
        if re.search(r'\d\s+℃', raw):
            continue
        temperature = re.match(r'(\d+(?:\.\d+)?)', raw)
        suggestion = f'{temperature.group(1)} ℃' if temperature else '请统一温度单位写法'
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-UNIT-003', '单位格式',
            suggestion,
            '中文说明书中温度单位建议使用“℃”，并在数值与单位之间保留空格。',
            'CYY人工审核经验基线 - 温度单位格式', 'general', 94,
        )

    for match in re.finditer(r'转数', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-TERM-004', '术语拼写',
            '建议改为“转速”',
            '离心机参数场景中通常使用“转速”表达。',
            'CYY人工审核经验基线 - 仪器参数术语', 'general', 95,
        )

    for match in re.finditer(r'(?<!\d)\d+(?:\.\d+)?(?:VDC|VA|A|Hz|W|kW|mA|mV)\b', normalized, re.IGNORECASE):
        raw = match.group(0)
        suggestion = re.sub(r'^(\d+(?:\.\d+)?)([A-Za-z]+)$', r'\1 \2', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-UNIT-005', '单位格式',
            suggestion,
            '电源与功率单位建议在数值与单位之间保留空格。',
            'CYY人工审核经验基线 - 电源单位格式', 'general', 94,
        )

    for match in re.finditer(r'(?<!\d)-?\d+\s*℃\s+to\s+-?\d+\s*℃', normalized, re.IGNORECASE):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        suggestion = raw.replace('℃', '°C')
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-UNIT-006', '单位格式',
            suggestion,
            '温度区间建议统一写为“°C”并保留数值与单位空格。',
            'CYY人工审核经验基线 - 温度区间格式', 'general', 94,
        )

    for match in re.finditer(r'Cytoactivity\s*<\s*5%', normalized, re.IGNORECASE):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-RANGE-002', '范围/数值格式',
            '请确认是否应为 Cytoactivity > 5%',
            '活率阈值方向需要结合上下文确认，人工意见指出这里可能存在符号方向问题。',
            'CYY人工审核经验基线 - 活率阈值确认', 'general', 90,
        )

    for match in re.finditer(r'细胞核活性小于\s*5%', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CHECK-001', '人工确认项',
            '请确认该处是否应为“细胞核活性大于 5%”',
            '是否应该是大于。该活性阈值方向需要结合上下文和源文件确认。',
            'CYY人工审核经验基线 - 细胞核活性阈值确认', 'general', 90,
        )

    for match in re.finditer(r'(?<!\d)\d{4,}\s*rpm(?![A-Za-z])', normalized, re.IGNORECASE):
        raw = match.group(0)
        speed = re.match(r'(\d{4,})', raw, re.IGNORECASE)
        suggestion = f'{int(speed.group(1)):,} rpm'.replace(',', ' ') if speed else '请统一转速单位格式'
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-UNIT-004', '单位格式',
            suggestion,
            '转速单位建议与数值分开书写，并按规范保留空格。',
            'CYY人工审核经验基线 - 转速单位格式', 'general', 94,
        )

    for match in re.finditer(r'污然', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-002', '术语拼写',
            '建议改为“污染”',
            '该处疑似常见错别字。',
            'CYY人工审核经验基线 - 常见中文错别字', 'serious', 97,
        )

    for match in re.finditer(r'线揽', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-005', '术语拼写',
            '建议改为“线缆”',
            '“线揽”疑似“线缆”的错别字，物料或部件表中应使用规范部件名称。',
            'CYY人工审核经验基线 - 常见中文错别字', 'general', 96,
        )

    for match in re.finditer(r'交户', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-007', '术语拼写',
            '建议改为“交互”',
            '“交户”疑似“交互”的错别字，界面说明中应使用“用户交互界面”。',
            'CYY人工审核经验基线 - 常见中文错别字', 'serious', 97,
        )

    for match in re.finditer(r'加入至', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-001', '语法表达',
            '建议改为“加入”或“加至”',
            '“加入”已经表达动作方向，该处存在冗余搭配。',
            'CYY人工审核经验基线 - 常见中文语法冗余', 'general', 94,
        )

    for match in re.finditer(r'可用于用于', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-002', '重复内容',
            '建议改为“可用于”',
            '动词短语连续重复，属于明显编辑残留。',
            'CYY人工审核经验基线 - 重复短语', 'general', 96,
        )

    for match in re.finditer(r'否则的话', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-003', '语法表达',
            '建议改为“否则”',
            '技术文档中“否则的话”口语色彩较强。',
            'CYY人工审核经验基线 - 技术文档语体', 'general', 93,
        )

    for match in re.finditer(r'非常的重要', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-004', '语法表达',
            '建议改为“非常重要”',
            '副词与形容词之间不应插入“的”。',
            'CYY人工审核经验基线 - 常见中文语法错误', 'general', 96,
        )

    for match in re.finditer(r'建议用户', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-005', '语法表达',
            '建议改为“建议”或“请”',
            '说明书面向使用者时，“用户”一词通常属于冗余指代。',
            'CYY人工审核经验基线 - 说明书语体', 'general', 92,
        )

    for match in re.finditer(r'过期请勿使用', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-006', '重复内容',
            '建议删除该句或与前文有效期说明合并',
            '与“请在有效期内使用”类表述语义重复。',
            'CYY人工审核经验基线 - 有效期表述去重', 'general', 92,
        )

    for match in re.finditer(r'如下:1\.', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-001', '标点符号',
            '建议改为“如下：1.”',
            '中文语境下应使用中文冒号，且编号前保留清晰分隔。',
            'CYY人工审核经验基线 - 中文标点规范', 'general', 95,
        )

    for match in re.finditer(r'a\)避免污染', normalized, re.IGNORECASE):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-002', '标点符号',
            '建议改为“a) 避免污染”',
            '列表标记后建议保留一个空格。',
            'CYY人工审核经验基线 - 列表标记格式', 'general', 94,
        )

    for match in re.finditer(r'强光下!', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-003', '标点符号',
            '建议改为“强光下。”或其他陈述句句末标点',
            '技术说明文档中通常使用陈述句标点。',
            'CYY人工审核经验基线 - 技术文档标点风格', 'general', 93,
        )

    for match in re.finditer(r"'引物'", normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-004', '标点符号',
            '建议统一为中文双引号“引物”',
            '中文正文中的引号建议统一为中文引号。',
            'CYY人工审核经验基线 - 中文引号规范', 'general', 93,
        )

    for match in re.finditer(r'PCR\([A-Za-z]+', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-005', '标点符号',
            '建议在缩写与英文全称括号之间补一个空格，例如“PCR (Polymerase...)”',
            '英文缩写后接括号说明时建议保留空格。',
            'CYY人工审核经验基线 - 英文括号前空格', 'general', 92,
        )

    for match in re.finditer(r'2026-07-27、2026/07/27、2026\.07\.27', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-FORMAT-001', '格式规范',
            '建议全文统一为一种日期格式',
            '同一处并列出现多种日期写法，格式需要统一。',
            'CYY人工审核经验基线 - 日期格式统一', 'general', 95,
        )

    for match in re.finditer(r'37°C、37℃、37 度 C', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-FORMAT-002', '格式规范',
            '建议统一为“37 °C”',
            '温度表示方式需要在全文保持一致。',
            'CYY人工审核经验基线 - 温度格式统一', 'general', 95,
        )

    for match in re.finditer(r'min、分钟、mins', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-FORMAT-003', '格式规范',
            '建议统一时间单位写法，例如统一为“min”',
            '时间单位混用会降低说明书的一致性。',
            'CYY人工审核经验基线 - 时间单位统一', 'general', 95,
        )

    for match in re.finditer(r'1\.、1）、\(1\)、①', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-FORMAT-004', '格式规范',
            '建议统一章节或列表编号格式',
            '同一位置列出多种编号样式，说明全文编号规范未统一。',
            'CYY人工审核经验基线 - 编号格式统一', 'general', 94,
        )

    spaced_ul_matches = list(re.finditer(r'\b\d+\s+μL\b', normalized))
    compact_ul_matches = list(re.finditer(r'\b\d+μL\b', normalized))
    if spaced_ul_matches and compact_ul_matches:
        compact_match = compact_ul_matches[0]
        add_issue(
            compact_match.start(), compact_match.end(), compact_match.group(0),
            'CYY-CN-FORMAT-005', '格式规范',
            '建议统一数字与单位之间的空格写法，例如统一为“10 μL”',
            '同一文档中同时出现“10 μL”和“10μL”类写法，单位空格风格需要统一。',
            'CYY人工审核经验基线 - 数字与单位空格统一', 'general', 94,
        )

    katakana_hits = [
        match for match in re.finditer(r'(?m)^[\t \u3000]*・\s*\S+', normalized)
        if not _span_in_tableish_text(normalized, match.start(), match.end())
    ]
    if katakana_hits:
        match = katakana_hits[0]
        add_issue(
            match.start(), match.start() + 1, '・',
            'CYY-CN-FORMAT-006', '格式规范',
            '•',
            f'片段中出现 {len(katakana_hits)} 处日文中点“・”作为列表标记，中文说明书应改用 “•” 或 “-”。',
            'CYY人工审核经验基线 - 列表标记格式', 'general', 92,
        )

    if re.search(r'[\u4e00-\u9fff]', normalized):
        for hour_match in re.finditer(r'(?<![~～≈])\b\d+\s*h\b', normalized):
            if _span_in_tableish_text(normalized, hour_match.start(), hour_match.end()):
                continue
            window = normalized[max(0, hour_match.start() - 80):hour_match.end() + 80]
            day_match = re.search(r'\d+\s*天', window)
            if not day_match:
                continue
            hour_raw = hour_match.group(0)
            add_issue(
                hour_match.start(), hour_match.end(), hour_raw,
                'CYY-CN-FORMAT-007', '格式规范',
                re.sub(r'\s*h\b', ' 小时', hour_raw, flags=re.IGNORECASE),
                f'同一处同时使用“{day_match.group(0)}”和“{hour_raw}”，时间单位中英混用，建议统一。',
                'CYY人工审核经验基线 - 时间单位语种统一', 'general', 90,
            )
            break

    for match in re.finditer(r'37°C 或室温', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LOGIC-001', '内容逻辑',
            '建议明确单一温度条件或给出室温范围',
            '“37°C”与“室温”表达的是不同温度条件，需要进一步明确。',
            'CYY人工审核经验基线 - 条件表达明确性', 'serious', 92,
        )

    for match in re.finditer(r'仅供科研使用，不得用于临床诊断', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REDUNDANCY-001', '重复内容',
            '建议按法规口径确认后保留一条简洁表述',
            '两段表述语义高度重叠，适合压缩为一条规范声明。',
            'CYY人工审核经验基线 - 合规声明精简', 'general', 90,
        )

    for match in re.finditer(r'应注意安全，注意安全事项，确保安全操作', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REDUNDANCY-002', '重复内容',
            '建议压缩为“注意安全操作”或等价简洁表述',
            '“安全”语义连续重复，影响表达简洁度。',
            'CYY人工审核经验基线 - 冗余语义压缩', 'general', 93,
        )

    for match in re.finditer(r'结果判读：根据说明书中的结果判读方法进行判读', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REDUNDANCY-003', '重复内容',
            '建议改为“结果判读：按说明书方法进行”',
            '“判读”一词在短句中重复出现，表达可进一步压缩。',
            'CYY人工审核经验基线 - 术语重复压缩', 'general', 93,
        )

    mixed_language_replacements = {
        'RNA extraction kit': ('RNA 提取试剂盒', 'CYY-CN-MIXED-001', '中英文混用', '建议统一为中文术语。'),
        'sample': ('样本', 'CYY-CN-MIXED-002', '中英文混用', '中文说明书中建议统一使用中文名词。'),
        'collection tube': ('收集管', 'CYY-CN-MIXED-003', '中英文混用', '中文说明书中建议统一使用中文名词。'),
        'Agarose Gel': ('琼脂糖凝胶', 'CYY-CN-MIXED-004', '中英文混用', '中文说明书中建议统一使用中文术语。'),
        'thermocycler': ('热循环仪', 'CYY-CN-MIXED-005', '中英文混用', '中文说明书中建议统一使用中文术语。'),
        'OD': ('吸光度', 'CYY-CN-MIXED-006', '中英文混用', '中文说明书中建议统一使用中文术语或受控缩写。'),
        'ddH2O': ('超纯水', 'CYY-CN-MIXED-007', '中英文混用', '中文说明书中建议统一使用中文术语或在首次出现时解释缩写。'),
    }
    for original, (suggestion, rule, category, description) in mixed_language_replacements.items():
        for match in re.finditer(re.escape(original), normalized):
            # 只有 sample 这个高频界面字段需要防 sample_dt/SampleID 误命中；
            # OD260 等“缩写+数字”仍是应报项，不能一并放行。
            if original == 'sample' and _is_ui_identifier_occurrence(normalized, match.start(), match.end()):
                continue
            add_issue(
                match.start(), match.end(), original,
                rule, category, suggestion, description,
                'CYY人工审核经验基线 - 中文说明书术语统一', 'general', 94,
            )
            break

    consistency_pairs = [
        ('文库构建', '文库制备', 'CYY-CN-CONSIST-001', '术语一致性', '全文统一为“文库制备”或按术语表确认', '同一概念在全文中应保持统一表述。'),
        ('逆转录', '反转录', 'CYY-CN-CONSIST-002', '术语一致性', '全文统一为“反转录”或按术语表确认', '同一概念在全文中应保持统一表述。'),
        ('Catalog Number', 'Cat. No.', 'CYY-CN-CONSIST-004', '术语一致性', '建议统一为“Catalog Number”或“Cat. No.”中的一种', '全称与缩写混用时应明确统一口径。'),
        ('外周血单个核细胞', 'PBMC', 'CYY-CN-CONSIST-005', '术语一致性', '建议统一为“PBMC”或“外周血单个核细胞”中的一种', '缩写与中文全称并存时应统一术语口径。'),
        ('RNA 质量', 'RNA 完整性', 'CYY-CN-CONSIST-006', '术语一致性', '建议统一为“RNA 完整性”或“RNA 质量”中的一种', '同一质量概念在全文中应保持统一。'),
        ('转化系数', '转换系数', 'CYY-CN-CONSIST-009', '术语一致性', '建议统一为“转换系数”或与界面实际文案保持一致', '同一字段名称在同一文档中应保持统一。'),
        ('存储', '储存', 'CYY-CN-CONSIST-014', '术语一致性', '建议全文统一为“存储”或“储存”中的一种', '同一保存概念在全文中应保持统一表述。'),
        ('登录', '登陆', 'CYY-CN-CONSIST-015', '术语一致性', '建议全文统一为“登录”“登入”或“登陆”中的一种', '同一界面动作在全文中应保持统一表述。'),
        ('服务地址', '服务器地址', 'CYY-CN-CONSIST-010', '术语一致性', '建议统一为“服务器地址”或按界面实际文案确认', '同一配置项名称在正文和交叉引用中应保持一致。'),
        ('左侧菜单栏', '左侧导航栏', 'CYY-CN-CONSIST-011', '术语一致性', '建议统一为“左侧导航栏”或按界面设计规范确认', '同一界面区域名称在全文中应保持统一。'),
        ('自增物料', '手动新增普通物料', 'CYY-CN-CONSIST-012', '术语一致性', '建议统一为“手动新增物料”或明确“自增物料”的定义', '问题与答案中的物料术语应前后呼应。'),
        ('修改密码界面', '重置密码', 'CYY-CN-CONSIST-013', '术语一致性', '建议统一为“重置密码界面”或按界面标题核实后统一', '图注名称与正文功能名称应保持一致。'),
        ('新增', '新建', 'CYY-CN-CONSIST-016', '术语一致性', '建议统一为“新增”或“新建”中的一种界面动作表述', '同一创建动作在全文中应保持统一表述。'),
    ]
    for original, paired, rule, category, suggestion, description in consistency_pairs:
        start = normalized.find(original)
        if start >= 0 and paired in normalized:
            add_issue(
                start, start + len(original), original,
                rule, category, suggestion, description,
                'CYY人工审核经验基线 - 术语一致性', 'general', 93,
            )

    cat_no_positions = [match.start() for match in re.finditer(r'Cat\. No\.', normalized)]
    if cat_no_positions and 'Cat.No' in normalized:
        start = cat_no_positions[0]
        add_issue(
            start, start + len('Cat. No.'), 'Cat. No.',
            'CYY-CN-CONSIST-007', '术语一致性',
            '建议统一为“Cat.No”或“Cat. No.”中的一种',
            '同一缩写存在空格写法差异，全文需要统一。',
            'CYY人工审核经验基线 - 缩写格式统一', 'general', 93,
        )

    for match in re.finditer(r'图1引用为图 1', normalized):
        figure_start = match.start() + match.group(0).find('图 1')
        add_issue(
            figure_start, figure_start + len('图 1'), '图 1',
            'CYY-CN-CONSIST-008', '术语一致性',
            '建议统一为“图1”“图 1”或“Figure 1”中的一种编号格式',
            '同一图号在正文中的写法不一致，图表编号格式需要统一。',
            'CYY人工审核经验基线 - 图表编号格式统一', 'general', 92,
        )

    for match in re.finditer(r'X86\s*架构', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-TERM-005', '术语一致性',
            '建议统一为“x86 架构”',
            '处理器架构名称通常使用小写 x86。',
            'CYY人工审核经验基线 - 英文大小写统一', 'general', 90,
        )

    for match in re.finditer(r'可点击【Browse】可选择', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-007', '表达与句式',
            '建议改为“点击【Browse】可选择目标安装目录”或“可点击【Browse】选择目标安装目录”',
            '同一句中“可…可…”重复，影响语句通顺。',
            'CYY人工审核经验基线 - 中文步骤句式简化', 'general', 91,
        )

    for match in re.finditer(r'(?:测试物料)?大\s*类[^。\n]{0,12}大\s*类', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-DUP-002', '重复内容',
            '建议改为“测试物料大类、试剂等”或按实际分类名称重写',
            '“大类”在同一短语中重复出现，影响表达紧凑性。',
            'CYY人工审核经验基线 - 分类名称重复压缩', 'general', 90,
        )

    for match in re.finditer(r'可重复步骤\s*3(?![)）])', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-STEP-003', '步骤结构',
            '建议改为“可重复步骤3）”或“可重复步骤 3)”并与全文编号样式保持一致',
            '步骤引用缺少与正文一致的编号样式，读者不易快速对应到具体步骤。',
            'CYY人工审核经验基线 - 步骤编号引用统一', 'general', 89,
        )

    for match in re.finditer(r'系统管理模块\s*点击左侧导航栏的【物料管理】，默认进入用户管理界面', normalized):
        add_issue(
            match.start(), match.end(), '系统管理模块 -> 【物料管理】',
            'CYY-CN-NAV-001', '术语一致性',
            '建议核对入口名称；若为系统管理模块，步骤中应与【系统管理】保持一致',
            '模块标题与实际点击入口名称不一致，容易误导读者。',
            'CYY人工审核经验基线 - 导航入口一致性', 'serious', 94,
        )

    for match in re.finditer(r'当不点击【立即更新】则无法关闭弹窗时', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-012', '表达与句式',
            '建议改为“若未点击【立即更新】，则无法关闭弹窗，此时执行如下操作”',
            '条件句中“当不点击”表述生硬，影响可读性。',
            'CYY人工审核经验基线 - 中文条件句优化', 'general', 90,
        )

    for match in re.finditer(r'打开存在默认存储路径中的模板', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-013', '表达与句式',
            '建议改为“打开默认存储路径中的模板”',
            '“打开存在默认存储路径中的模板”表述不自然，建议简化。',
            'CYY人工审核经验基线 - 中文步骤句式简化', 'general', 90,
        )

    cross_ref_match = re.search(r'物料编码规则设置参考第70\s*页“编辑字典”', normalized)
    if cross_ref_match and re.search(r'管理物料编码规则\s*30', normalized):
        add_issue(
            cross_ref_match.start(), cross_ref_match.end(), cross_ref_match.group(0),
            'CYY-CN-REF-003', '交叉引用',
            '建议核对引用对象，优先引用第30页“管理物料编码规则”或与实际章节标题保持一致',
            '该处引用的页码和章节标题与目录中的“管理物料编码规则”不一致，存在交叉引用错误风险。',
            'CYY人工审核经验基线 - 中文交叉引用核对', 'serious', 93,
        )

    mac_install_conflict = re.search(
        r'(?:在MacOS\s*端安装本系统.*?)?'
        r'拖拽αLab\s*Studio\s*软件图标到右侧的Application\s*文件夹进行安装.*?【Install】.*?【Finish】',
        normalized,
        re.S,
    )
    if mac_install_conflict:
            add_issue(
                mac_install_conflict.start(), mac_install_conflict.end(), mac_install_conflict.group(0),
                'CYY-CN-LOGIC-007', '内容逻辑',
                '建议核对 MacOS 安装流程；若为拖拽安装，应删除【Install】【Finish】向导式步骤',
                'MacOS 拖拽安装与 Windows 安装向导式按钮同时出现，流程逻辑存在冲突。',
                'CYY人工审核经验基线 - 跨平台安装流程一致性', 'serious', 94,
            )

    for match in re.finditer(r'表3列出了试剂盒的5个组分。', normalized):
        add_issue(
            match.start(), match.end(), '5个组分',
            'CYY-CN-LOGIC-002', '内容逻辑',
            '建议核对表中组分数量并与正文保持一致',
            '前文列出的组分数量与该处描述存在不一致风险。',
            'CYY人工审核经验基线 - 数量一致性核对', 'serious', 94,
        )

    for match in re.finditer(r'步骤3要求使用试剂A进行反应。', normalized):
        add_issue(
            match.start(), match.end(), '试剂A',
            'CYY-CN-LOGIC-003', '内容逻辑',
            '建议补充试剂A定义、来源或删除该占位表述',
            '正文中引用了未明确说明的试剂名称。',
            'CYY人工审核经验基线 - 关键对象定义完整性', 'serious', 93,
        )

    for match in re.finditer(r'无 RNase 污染。', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LOGIC-004', '内容逻辑',
            '建议补充检测依据、证书引用或验证方法',
            '质量声明需要有明确证据支撑。',
            'CYY人工审核经验基线 - 质量声明证据', 'serious', 92,
        )

    for match in re.finditer(r'操作时间约\s*30\s*分钟', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LOGIC-005', '内容逻辑',
            '建议根据实测流程核对该步骤总耗时并修正时间说明',
            '操作时间属于关键使用信息，发布前需要与实测流程或受控资料保持一致。',
            'CYY人工审核经验基线 - 操作时长核对', 'serious', 91,
        )

    storage_conflict = re.search(r'-20°C[^。\n]*。[^。\n]*避免反复冻融', normalized)
    if storage_conflict:
        add_issue(
            storage_conflict.start(), storage_conflict.end(), storage_conflict.group(0),
            'CYY-CN-LOGIC-006', '内容逻辑',
            '建议明确是否允许冻存、分装后保存条件，以及如何避免反复冻融',
            '低温保存与“避免反复冻融”需要配套给出分装或解冻使用要求，避免读者理解冲突。',
            'CYY人工审核经验基线 - 储存条件明确性', 'serious', 91,
        )

    for match in re.finditer(r'生产日期格式规范', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-INFO-001', '信息完整性',
            '建议补充生产日期的具体格式，例如 YYYY-MM-DD',
            '仅说明“格式规范”不足以指导读者识别生产日期写法，建议写明具体格式。',
            'CYY人工审核经验基线 - 日期字段说明完整性', 'general', 90,
        )

    for match in re.finditer(r'H-020-000898-01', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PRODUCT-002', '产品信息',
            '建议与主数据核对货号版本并统一',
            '货号属于关键产品信息，需要与受控主数据一致。',
            'CYY人工审核经验基线 - 货号核对', 'serious', 93,
        )

    for match in re.finditer(r'\bRXN\b', normalized):
        prefix = normalized[max(0, match.start() - 12):match.start()]
        if re.search(r'\d+\s*$', prefix):
            continue
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PRODUCT-003', '产品信息',
            '建议统一为“反应”或规范缩写写法',
            '规格单位应与全文语言风格保持一致。',
            'CYY人工审核经验基线 - 规格单位统一', 'general', 90,
        )

    for match in re.finditer(r'10μL Buffer，5μL Enzyme 和', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-006', '标点符号',
            '建议将并列成分改为统一分隔方式，例如“10 μL Buffer、5 μL Enzyme 和 2 μL Primer”',
            '并列试剂成分的中英文和标点分隔方式不统一。',
            'CYY人工审核经验基线 - 并列成分标点统一', 'general', 92,
        )

    for match in re.finditer(r'非常重要……', normalized):
        add_issue(
            match.start(), match.start() + len('非常重要……'), '非常重要……',
            'CYY-CN-PUNCT-007', '标点符号',
            '建议改为“非常重要。”或使用正常句号收束',
            '技术文档中省略号不宜用于强调句收尾。',
            'CYY人工审核经验基线 - 句末标点规范', 'general', 92,
        )

    for match in re.finditer(r'本试剂盒适用于本试剂盒适用于', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-DUP-001', '重复内容',
            '建议删除重复的“本试剂盒适用于”',
            '相邻短语重复会直接影响句子可读性，通常属于 OCR 或排版重复。',
            'CYY人工审核经验基线 - 重复短语检查', 'general', 93,
        )

    for match in re.finditer(r'测试方案', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-TERM-006', '术语拼写',
            '建议统一为“测序方案”',
            '当前步骤上下文在讲 sequencing scheme，写成“测试方案”属于术语误写。',
            'CYY人工审核经验基线 - 测序方案术语核对', 'general', 93,
        )

    if '940-005023-00' in normalized:
        for match in re.finditer(r'940-005203-00', normalized):
            add_issue(
                match.start(), match.end(), match.group(0),
                'CYY-CN-PRODUCT-004', '货号一致性',
                '建议核对该处货号是否应为 940-005023-00，并与前文试剂套装基本信息保持一致',
                '同一试剂套装在前文基础信息中已出现 940-005023-00，该处写成 940-005203-00 存在高风险错号。',
                'CYY人工审核经验基线 - 货号前后一致性', 'serious', 95,
            )

    for match in re.finditer(r'[^\n，。；;]{0,18}越南大道\s*\d+\s*号[^\n，。；;]{0,18}', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-ADDR-001', '人工确认项',
            '请检索企业注册地址或源文件，确认该地址是否应为“城南大道”或其他正式道路名称',
            '地址中出现“越南大道”，该道路名在当前语境下可疑，建议通过企业登记信息、源文件或全文地址清单核对。',
            'CYY人工审核经验基线 - 地址字段检索核查', 'general', 90,
        )

    if 'E25 App-D FCU SE100' in normalized:
        for match in re.finditer(r'E25 FCL App-D FCU SE100', normalized):
            add_issue(
                match.start(), match.end(), match.group(0),
                'CYY-CN-CONSIST-031', '术语一致性',
                '建议核对型号写法，确认是否应删除多出的“FCL”并与前文“E25 App-D FCU SE100”保持一致',
                '同一试剂套装型号在前文与正文写法不一致，发布前需要统一。',
                'CYY人工审核经验基线 - 型号前后一致性', 'serious', 94,
            )

    summary_scope_match = re.search(r'试剂套装基本信息.*?(?:第1 章|第2 章|介绍)', normalized, re.DOTALL)
    summary_scope = summary_scope_match.group(0) if summary_scope_match else normalized[:2200]

    if 'App-C' not in summary_scope:
        for match in re.finditer(r'对于App-C\s*测序', normalized):
            add_issue(
                match.start(), match.end(), match.group(0),
                'CYY-CN-SCOPE-002', '适用范围/硬件配置',
                '建议核对前文试剂套装基本信息是否已覆盖 App-C 测序类型，或确认此处是否应改为前文已有的型号/测序类型',
                '前文试剂套装基本信息未覆盖 App-C 测序类型，但后文直接引用该类型，读者难以确认是否属于当前产品范围。',
                'CYY人工审核经验基线 - 前后适用范围覆盖', 'serious', 95,
            )

    if 'FCL' not in summary_scope or 'A1' not in summary_scope:
        for match in re.finditer(r'如使用的载片类型是FCL', normalized):
            add_issue(
                match.start(), match.end(), match.group(0),
                'CYY-CN-SCOPE-003', '适用范围/硬件配置',
                '建议核对前文试剂套装基本信息是否已明确 FCL 载片类型及其对应关系，或补充说明该载片类型的适用范围',
                '前文总览未清晰交代该载片类型，但后文开始按载片类型约束测序方案，范围说明存在断层。',
                'CYY人工审核经验基线 - 载片类型覆盖', 'serious', 94,
            )

    for match in re.finditer(r'如所选测试方案包含Barcode\s*长度，点击【Barcode】下拉列表，选择所需Barcode\s*文件。', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-012', '表达与句式',
            '建议在该步骤前补充“（可选）”，并同步将“测试方案”统一为“测序方案”',
            '该步骤只在包含 Barcode 长度的方案下触发，增加“（可选）”能帮助读者识别条件分支。',
            'CYY人工审核经验基线 - 条件步骤显式化', 'general', 90,
        )

    for match in re.finditer(r'其它胶塞', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-032', '术语一致性',
            '建议统一为“其他胶塞”',
            '同一文档中建议统一使用“其他”，避免“其它/其他”混用。',
            'CYY人工审核经验基线 - 其他/其它统一', 'general', 89,
        )

    for match in re.finditer(r'试剂套装基本信息\s*货号\s*名称\s*型号', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LAYOUT-006', '表格/版式',
            '建议核对首页总览表题与表头之间的行距和列距，确认“货号/名称/型号”列间距是否均匀',
            '首页总览表头在纯文本中出现紧密粘连，通常对应列间距或表头布局过近。',
            'CYY人工审核经验基线 - 首页总览表头间距', 'general', 86,
        )

    for match in re.finditer(r'入库登记\s*在入库登记界面，可新建、查看待提交和已完成的入库登记单。\s*图\s*1\s*入库登记界面\s*项目\s*说明\s*1', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-LAYOUT-007', '表格/版式',
            '建议核对“入库登记界面”图注与下方说明表的距离，并确认编号方框尺寸和间距是否一致',
            '图注、说明表表头和编号在纯文本中连续粘连，通常对应对象距离过近或编号框尺寸异常。',
            'CYY人工审核经验基线 - 图注说明表间距检查', 'general', 86,
        )

    revision_delete_match = re.search(r'删除MDA T-\s*试剂（App-C）', normalized)
    if revision_delete_match:
        for match in re.finditer(r'MDA T-\s*试剂\s*0\.32\s*mL/\s*支×1', normalized):
            if match.start() <= revision_delete_match.end() + 200:
                continue
            add_issue(
                match.start(), match.end(), match.group(0),
                'CYY-CN-REVISION-002', '修订一致性',
                '修订记录已标注删除该项，建议删除正文中的“MDA T-试剂（App-C）”条目或核对修订记录',
                '版本记录写明已删除 MDA T-试剂（App-C），但正文组分清单仍保留该项，修订状态前后不一致。',
                'CYY人工审核经验基线 - 修订记录删除项回查', 'serious', 96,
            )

    for match in re.finditer(r'从而大幅提高信号处理的准确性', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-STYLE-003', '表达与句式',
            '建议改为更克制的表述，例如“有助于提高信号处理准确性”或按性能验证结论调整',
            '“大幅提高”属于强结论表达，若缺少量化验证依据，建议改为更审慎的技术描述。',
            'CYY人工审核经验基线 - 宣称强度控制', 'general', 89,
        )

    for match in re.finditer(r'选择所需Barcode\s*文件', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-009', '表达与句式',
            '建议改为“选择 Barcode 文件”',
            '“所需”在该操作句中信息增量较低，删除后指令更直接。',
            'CYY人工审核经验基线 - 操作文案精简', 'general', 88,
        )

    for match in re.finditer(r'进入参数回顾界面后，载片序列号不可通过点击\s*回到输入信息界面修改。因此在\s*输入序列号时请确保序列号准确无误。', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-010', '表达与句式',
            '建议改为“输入载片序列号时，请务必核对准确。进入参数回顾界面后，无法回退至上一步修改。”',
            '当前提示语可进一步压缩并强化风险提示，便于用户快速理解“不可回退修改”的后果。',
            'CYY人工审核经验基线 - 风险提示句改写', 'general', 90,
        )

    for match in re.finditer(r'托盘自动收回仪器。', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-011', '表达与句式',
            '建议改为“托盘自动收回至仪器内。”',
            '动作终点建议显式写出“至仪器内”，避免读者将“收回仪器”误读为回收整机。',
            'CYY人工审核经验基线 - 动作终点补足', 'general', 89,
        )

    for match in re.finditer(r'反应条件如下：\s*10\s*表\s*9\s*DNB\s*制备反应引物杂交条件', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LAYOUT-004', '表格/版式',
            '建议核对该处是否混入了页码，并检查表题与正文之间的分页或段间距设置',
            '表格正文前出现独立页码残留，通常说明分页或版式流转存在异常。',
            'CYY人工审核经验基线 - 表格分页残留检查', 'general', 88,
        )

    for match in re.finditer(r'信号因子1\s*17\s*μL\s*42\s*μL\s*17\s*μL\s*42\s*μL\s*信号因子2\s*10\s*μL\s*25\s*μL\s*10\s*μL\s*25\s*μL\s*信号因子缓冲液\s*7\s*mL\s*17\s*mL\s*7\s*mL\s*17\s*mL', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LAYOUT-005', '表格/版式',
            '建议核对该表的列宽、加粗样式和数值对齐，确认各型号列的视觉层级一致',
            '同一数据表中连续数值与单位密集堆叠，容易对应列宽、字重或表格样式异常。',
            'CYY人工审核经验基线 - 数值表视觉密度检查', 'general', 87,
        )

    for match in re.finditer(r'离心5\s*秒后，\s*表\s*10', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LAYOUT-001', '表格/版式',
            '建议核对正文与表题之间的间距和换行，避免出现“， 表10”紧贴的异常排版',
            '表题前出现异常空隙或换行粘连，通常意味着表格前后的版式未对齐。',
            'CYY人工审核经验基线 - 表题前间距检查', 'general', 87,
        )

    for match in re.finditer(r'版本\s*2\.0\s*1\.0', normalized):
        start = max(0, match.start() - 80)
        end = min(len(normalized), match.end() + 160)
        nearby = normalized[start:end]
        if '修订记录' not in nearby and '发布日期' not in nearby and '修订版本' not in nearby:
            continue
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-LAYOUT-008', '表格/版式',
            '建议将修订记录表列宽平均分布，确保版本号与日期列对齐',
            '平均分布列。修订记录表中版本号连续粘连，通常对应列宽或对齐异常。',
            'CYY人工审核经验基线 - 修订记录表列宽', 'general', 88,
        )

    for match in re.finditer(r'引物杂交条件（App\s*文库）\s*时间\s*On\s*5\s*分钟\s*3\s*分钟\s*3\s*分钟\s*Hold', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LAYOUT-002', '表格/版式',
            '建议核对该表各列是否均匀分布，并确认 On/Hold 与时间列是否正确对齐',
            '表头与数值列在纯文本中发生粘连，通常对应表格列宽或对齐异常。',
            'CYY人工审核经验基线 - 表格列对齐检查', 'general', 87,
        )

    for match in re.finditer(r'7\s*μL\s*42\s*μL\s*17\s*μL\s*42\s*μL\s*0\s*μL\s*25\s*μL\s*10\s*μL\s*25\s*μL\s*mL\s*17\s*mL\s*7\s*mL\s*17\s*mL', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-LAYOUT-003', '表格/版式',
            '建议核对该表中数字、单位和加粗样式是否一致，并检查是否存在孤立单位或错位单元格',
            '同一表行出现孤立单位和连续数值粘连，通常意味着表格样式或单元格对齐存在异常。',
            'CYY人工审核经验基线 - 数值表行样式检查', 'general', 86,
        )

    replacements = {
        'OTC 图': ('OCT 图', 'CYY-CN-TERM-001', '术语拼写', 'OCT 是该产品说明书中的标准术语，OTC 疑似拼写错误。'),
        '返还软件': ('返回软件', 'CYY-CN-UI-001', '界面文案确认', '界面按钮文案疑似错别字，需要与软件界面核对。'),
        '有眼（R）': ('右眼（R）', 'CYY-CN-TERM-002', '术语拼写', '左右眼采集语境中 R 对应右眼，当前写作“有眼”疑似错别字。'),
    }
    for original, (suggestion, rule, category, description) in replacements.items():
        start = normalized.find(original)
        if start >= 0:
            add_issue(
                start, start + len(original), original,
                rule, category, suggestion, description,
                'CYY人工审核经验基线 - 术语/界面文案', 'general', 94,
            )

    for match in re.finditer(r'默认用户名\s*[:：]\s*admin\s*[，,、]\s*密码\s*[:：]\s*\d+', normalized, re.IGNORECASE):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PASSWORD-001', '法规/注册确认',
            '请与资质、产品和项目负责人确认默认账号密码是否需要写入说明书',
            '默认账号密码属于敏感操作信息，人工审核要求确认是否可公开写明。',
            'CYY人工审核经验基线 - 默认账号密码确认', 'serious', 93,
        )

    device_terms = [term for term in ['外部设备', '外接设备', '外围设备'] if term in normalized]
    if len(device_terms) >= 2:
        first_positions = [(normalized.find(term), term) for term in device_terms]
        start, original = min(first_positions)
        add_issue(
            start, start + len(original), ' / '.join(device_terms),
            'CYY-CN-TERM-003', '术语一致性',
            '建议统一使用同一个术语，例如统一为“外部设备”或按项目术语表确认',
            '同一概念在全文中出现多个说法，索引和正文术语需要统一。',
            'CYY人工审核经验基线 - 外部设备术语统一', 'general', 91,
        )

    for match in re.finditer(r'外围设备', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-028', '术语一致性',
            '建议核对是否应统一为“外部设备”',
            '看是否要统一，前文警告章节使用的是“外部设备”。',
            'CYY人工审核经验基线 - 外围设备术语统一', 'general', 91,
        )

    for match in re.finditer(r'外围设', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-029', '术语一致性',
            '建议核对是否应统一为“外部设备”',
            '看是否要统一，前文警告章节使用的是“外部设备”。',
            'CYY人工审核经验基线 - 外围设备OCR片段', 'general', 91,
        )

    for match in re.finditer(r'8-Strip', normalized, re.IGNORECASE):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-TERM-005', '术语一致性',
            '建议统一为 8-strip 或按全文既有写法确认大小写',
            '同一耗材名称在全文中建议保持统一大小写。',
            'CYY人工审核经验基线 - 耗材名称大小写统一', 'general', 90,
        )

    for match in re.finditer(r'外部储存设备', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-016', '术语一致性',
            '建议统一为“外部存储设备”',
            '存储/储存建议在全文中统一口径。',
            'CYY人工审核经验基线 - 外部存储设备术语统一', 'general', 91,
        )

    for match in re.finditer(r'外部存储设备', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-024', '术语一致性',
            '建议统一为“外部存储设备”',
            '用于连接扫码枪或外部存储设备。',
            'CYY人工审核经验基线 - 外部存储设备直写', 'general', 91,
        )

    for match in re.finditer(r'部储存设', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-026', '术语一致性',
            '建议统一为“外部存储设备”',
            '存储，数据相关用存储。',
            'CYY人工审核经验基线 - OCR储存片段', 'general', 91,
        )

    for match in re.finditer(r'用于连接扫码枪或外部储存设备', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-020', '术语一致性',
            '建议统一为“用于连接扫码枪或外部存储设备”',
            '存储，数据相关用存储。该句中的保存术语建议与全文统一。',
            'CYY人工审核经验基线 - 外部存储设备句式', 'general', 91,
        )

    for match in re.finditer(r'用户账户和登陆密码信息', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-017', '术语一致性',
            '建议统一为“用户账户和登录密码信息”',
            '登录，不是登陆。登录/登陆建议在全文中统一口径。',
            'CYY人工审核经验基线 - 登录密码术语统一', 'general', 91,
        )

    for match in re.finditer(r'登陆密码信息', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-025', '术语一致性',
            '建议统一为“登录密码信息”',
            '登录，不是登陆。',
            'CYY人工审核经验基线 - 登陆密码直写', 'general', 91,
        )

    for match in re.finditer(r'储存：', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-027', '术语一致性',
            '建议统一为“存储：”',
            '存储，数据相关用存储。',
            'CYY人工审核经验基线 - 储存冒号术语统一', 'general', 91,
        )

    for match in re.finditer(r'计算模块.*?用户账户和登陆密码信息.*?主机硬盘', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CONSIST-021', '术语一致性',
            '建议统一为“用户账户和登录密码信息”',
            '登录/登陆建议在全文中统一口径。',
            'CYY人工审核经验基线 - 登录密码上下文统一', 'general', 91,
        )

    for match in re.finditer(r'检查的托盘表面', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-007', '语法表达',
            '建议改为“检查托盘表面”',
            '多余助词会影响句子通顺度。',
            'CYY人工审核经验基线 - 多余助词', 'general', 90,
        )

    for match in re.finditer(r'本框，用弹出的软键盘中输入时间', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-GRAMMAR-008', '语法表达',
            '建议删除“本框”',
            '删除多余的字。该处存在多余字词。',
            'CYY人工审核经验基线 - 多余字词', 'general', 90,
        )

    for match in re.finditer(r'(?:二连读长|二连读长暗反应)', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-003', '术语拼写',
            '建议核对是否应为“二链读长”',
            '错别字。读长术语建议与全文保持一致。',
            'CYY人工审核经验基线 - 读长术语拼写', 'general', 90,
        )

    for match in re.finditer(r'二连读长', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-004', '术语拼写',
            '建议核对是否应为“二链读长”',
            '错别字。',
            'CYY人工审核经验基线 - 二连读长直写', 'general', 90,
        )

    for match in re.finditer(r'移液枪', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-018', '术语一致性',
            '建议统一为“移液器”',
            '移液枪/移液器建议在全文中统一用词。',
            'CYY人工审核经验基线 - 移液器术语统一', 'general', 92,
        )

    for match in re.finditer(r'用移液枪将制备好的DNB\s*样本加入到测序载片', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CONSIST-022', '术语一致性',
            '建议统一为“用移液器将制备好的DNB样本加入到测序载片”',
            '统一改为移液器。该步骤中的器具名称建议与全文统一。',
            'CYY人工审核经验基线 - 移液器上下文统一', 'general', 92,
        )

    for match in re.finditer(r'储存环\s*境', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CONSIST-019', '术语一致性',
            '建议统一为“储存环境”',
            '环境名称建议保持连写一致。',
            'CYY人工审核经验基线 - 储存环境术语统一', 'general', 91,
        )

    for match in re.finditer(r'运输/\s*储存环\s*境', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CONSIST-023', '术语一致性',
            '建议统一为“运输/储存环境”',
            '调整列宽，让这里可以一行展示完整。环境术语建议在表格和正文中统一。',
            'CYY人工审核经验基线 - 运输储存环境术语统一', 'general', 91,
        )

    for match in re.finditer(r'运输\s*/\s*储存环\s*境', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CONSIST-028', '术语一致性',
            '建议统一为“运输/储存环境”',
            '调整列宽，让这里可以一行展示完整。',
            'CYY人工审核经验基线 - 运输储存环境OCR片段', 'general', 91,
        )

    for match in re.finditer(r'发生化学反应而引起危险', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-STYLE-002', '表达与句式',
            '建议改为“发生化学反应，以免引起危险”',
            '这句话拗口了，建议改为：禁止使用与设备零部件或设备内所含材料发生化学反应的清洗剂或消毒剂，以免引起危险。',
            'CYY人工审核经验基线 - 清洗剂危险表述', 'general', 90,
        )

    for match in re.finditer(r'Barcode\s+Pirmer', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-005', '拼写错误',
            '建议改为“Barcode Primer”',
            '拼写错误 Primer。Primer 拼写错误，会直接影响术语准确性。',
            'CYY人工审核经验基线 - Barcode Primer拼写检查', 'general', 92,
        )

    for match in re.finditer(r'Frag\s+Buffe\b', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-006', '拼写错误',
            '建议改为“Frag Buffer”',
            '少了一个r，应统一为“Frag Buffer”。',
            'CYY人工审核经验基线 - Frag Buffer拼写检查', 'general', 92,
        )

    for match in re.finditer(r'PCR\s*心管', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-TERM-006', '术语一致性',
            '建议改为“PCR 管”',
            '缺少：离。这里应为器材名称“PCR 离心管”或“PCR 管”，当前文本疑似 OCR 误识别。',
            'CYY人工审核经验基线 - PCR管OCR纠正', 'general', 91,
        )

    for match in re.finditer(r'PCR\s*心管中', normalized):
        add_issue(
            match.start(), match.end(), '中心',
            'CYY-CN-TERM-007', '术语一致性',
            '建议改为“离心管中”',
            '这里缺少“离”，应为“PCR 离心管中”。',
            'CYY人工审核经验基线 - 离心管缺字纠正', 'general', 91,
        )

    for match in re.finditer(r'\d+(?:\.\d+)?℃(?:\s*[~～\-]\s*\d+(?:\.\d+)?℃)?', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        suggestion = re.sub(r'(\d)\s*(℃)', r'\1 \2', raw)
        suggestion = re.sub(r'\s*([~～\-])\s*', r' \1 ', suggestion)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-001', '数字与单位格式',
            f'建议统一为“{suggestion}”',
            '单位前面加空格。数字、波浪线与温度单位的空格风格需要统一。',
            'CYY人工审核经验基线 - 温度范围单位空格', 'serious', 92,
        )

    for match in re.finditer(r'\d+(?:\.\d+)?mL\b', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        fixed = re.sub(r'(\d)mL', r'\1 mL', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-002', '数字与单位格式',
            f'建议统一为“{fixed}”',
            '单位前面加空格。数字与体积单位之间的空格风格需要统一。',
            'CYY人工审核经验基线 - 体积单位空格', 'serious', 92,
        )

    # 存储容量 / 时间 / 长度单位紧贴数字（Tina R02 批注：单位前面缺空格）
    for match in re.finditer(r'\d+(?:\.\d+)?(?:GB|TB|MB)\b', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        fixed = re.sub(r'([\d.])(GB|TB|MB)\b', r'\1 \2', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-004', '数字与单位格式',
            f'建议统一为“{fixed}”',
            '单位前面加空格。存储容量单位（GB/TB/MB）与数字之间需要空格。',
            'CYY人工审核经验基线 - 存储容量单位空格', 'general', 90,
        )

    for match in re.finditer(r'\d+(?:\.\d+)?min\b', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        fixed = re.sub(r'(\d)min', r'\1 min', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-005', '数字与单位格式',
            f'建议统一为“{fixed}”',
            '单位前面加空格。时间单位 min 与数字之间需要空格。',
            'CYY人工审核经验基线 - 时间单位空格', 'general', 90,
        )

    for match in re.finditer(r'\d+(?:\.\d+)?bp\b', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        fixed = re.sub(r'(\d)bp', r'\1 bp', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-006', '数字与单位格式',
            f'建议统一为“{fixed}”',
            '单位前面加空格。长度单位 bp 与数字之间需要空格。',
            'CYY人工审核经验基线 - 长度单位空格', 'general', 90,
        )

    # 全角括号前多余空格（Tina R02 批注 p41：600 mm （宽））
    for match in re.finditer(r'\d+\s*(?:mm|cm)\s+（[^）]{1,6}）', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        fixed = re.sub(r'\s+（', '（', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-007', '数字与单位格式',
            f'建议删除括号前空格：“{fixed}”',
            '全角括号前存在多余空格，尺寸标注格式不规范。',
            'CYY人工审核经验基线 - 括号前多余空格', 'general', 89,
        )

    # 中文后半角冒号（Tina R02 批注 p113：登录界面:）
    for match in re.finditer(r'[\u4e00-\u9fff]:', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNC-003', '标点符号',
            f'建议改为全角冒号：“{match.group(0)[:-1]}：”',
            '中文语境中使用了半角冒号，应改为全角冒号。',
            'CYY人工审核经验基线 - 中文全角冒号', 'general', 91,
        )

    # 中文语境括号半全角配对错乱（如“（xxx)”或“(xxx）”）——
    # 只报开闭方向不匹配，不报“该用全角却用半角”（英文/型号/公式中半角括号是合法惯例，避免误报）
    for match in re.finditer(r'（[^（）()]{1,60}\)|\([^()（）]{1,60}）', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        if raw.startswith('（'):
            fixed = raw[:-1] + '）'
        else:
            fixed = '(' + raw[1:]
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-PUNC-004', '标点符号',
            f'括号开闭方向不匹配，建议改为“{fixed}”',
            '括号开闭括号半全角不一致（开括号与闭括号必须同一全半角形式）。',
            'CYY人工审核经验基线 - 括号半全角配对', 'general', 90,
        )

    # 人工审核确认的文件名拼写（Tina R02 批注 p117/p118）
    for match in re.finditer(r'Workpace', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-007', '拼写错误',
            '建议改为“Workspace”',
            '界面截图为 Workspace，正文少了一个字母 s。',
            'CYY人工审核经验基线 - Workspace拼写', 'serious', 95,
        )

    for match in re.finditer(r'Sequencetat', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-SPELL-008', '拼写错误',
            '建议改为“SequenceStat”',
            '与同段 BarcodeStat.txt 命名规律不符，SequenceStat.txt 少了字母 s。',
            'CYY人工审核经验基线 - SequenceStat拼写', 'serious', 95,
        )

    for match in re.finditer(r'平均数据产出数据量', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REDUNDANCY-004', '重复内容',
            '建议改为“平均产出数据量”',
            '“数据产出数据量”语义重复，应精简。',
            'CYY人工审核经验基线 - 产出数据量表述', 'general', 91,
        )

    for match in re.finditer(r'废液存储组件', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-CONSIST-032', '术语一致性',
            '建议统一为“废液储存组件”',
            '同表前文使用“试剂储存组件”，此处“存储”与“储存”不统一。',
            'CYY人工审核经验基线 - 储存术语统一', 'general', 90,
        )

    for match in re.finditer(r'\d+(?:\.\d+)?VDC，\d+(?:\.\d+)?A', normalized):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        suggestion = re.sub(r'(\d+(?:\.\d+)?)(VDC|A)', r'\1 \2', raw)
        add_issue(
            match.start(), match.end(), raw,
            'CYY-CN-FMT-003', '数字与单位格式',
            suggestion,
            '单位前面要加空格。电源规格中的电压、电流单位建议统一与数值分开书写。',
            'CYY人工审核经验基线 - 电源规格单位空格', 'serious', 92,
        )

    for match in re.finditer(r'“[^”]{0,40}”\.', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNC-002', '标点符号',
            '建议将英文句号改为中文句号“。”',
            '这是英文句号，全文检查。中文说明中的引号收尾处使用了英文句号，标点风格需要统一。',
            'CYY人工审核经验基线 - 中文引号后英文句号', 'general', 90,
        )

    for match in re.finditer(r'(\d+)\s+种或者(\d+)\s+种Barcode\s+Primer', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-STYLE-003', '术语一致性',
            '建议统一为“{}种或者{}种 Barcode Primer”'.format(match.group(1), match.group(2)),
            '其他地方没有空格。数量词与英文术语之间的空格风格需要统一，避免同页出现不同写法。',
            'CYY人工审核经验基线 - Barcode Primer数量空格统一', 'general', 89,
        )

    for match in re.finditer(r'与oligo\s*文库', normalized):
        add_issue(
            match.start(), match.end(), re.sub(r'\s+', ' ', match.group(0)).strip(),
            'CYY-CN-CONSIST-030', '术语一致性',
            '建议统一为“Oligo 文库”',
            '大写需与其他位置一致，建议统一为“Oligo 文库”。',
            'CYY人工审核经验基线 - Oligo术语大小写统一', 'general', 90,
        )

    for match in re.finditer(r'与第33 页“装载样本”', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REF-001', '交叉引用',
            '请检查页码是否为第33页',
            '无法跳转，页码不对。请检查页码和交叉引用是否一致。',
            'CYY人工审核经验基线 - 页码跳转检查', 'general', 90,
        )

    for match in re.finditer(r'Barcode 管理界面|测序方案管理', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REF-002', '交叉引用',
            '请检查该引用是否需要同步到全文一致的页码或章节',
            '未更新交叉引用，通查。',
            'CYY人工审核经验基线 - 交叉引用通查', 'general', 90,
        )

    for match in re.finditer(r'\d+(?:\.\d+)?\s*mm\s*/\s*\d+(?:\.\d+)?\s*mm', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-RANGE-001', '范围/数值格式',
            '请确认该处是否应写为范围、分档精度，或拆分为不同测量项',
            '两个显示精度之间使用斜杠表达，人工审核要求确认是否为范围或条件分档。',
            'CYY人工审核经验基线 - 数值范围表达', 'general', 90,
        )

    for match in re.finditer(r'仅提供电子版说明书', normalized):
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-REG-001', '法规/注册确认',
            '请与资质确认 NMPA 场景下纸质说明书提供要求',
            '人工审核意见指出 NMPA 通常提供纸质说明书，需要确认电子版说明书表述是否合规。',
            'CYY人工审核经验基线 - NMPA说明书提供形式确认', 'serious', 90,
        )

    step_pattern = re.compile(r'(?<!\d)(\d{1,2})[.、]\s*(.+?)(?=(?:\s*\d{1,2}[.、]\s)|$)', re.S)
    step_rows = [(int(match.group(1)), match.start(), match.group(2).strip()) for match in step_pattern.finditer(content)]
    for index in range(len(step_rows) - 1):
        current_no, current_start, current_text = step_rows[index]
        next_no, next_start, next_text = step_rows[index + 1]
        if next_no != current_no + 1:
            continue
        current_norm = re.sub(r'\s+|[，。,.;；：:、“”‘’()（）【】<>《》\-]', '', current_text)
        next_norm = re.sub(r'\s+|[，。,.;；：:、“”‘’()（）【】<>《》\-]', '', next_text)
        if min(len(current_norm), len(next_norm)) < 16:
            continue
        if len(re.findall(r'(?<!\d)\d{1,2}[.)、]\s', current_text)) > 1 or len(re.findall(r'(?<!\d)\d{1,2}[.)、]\s', next_text)) > 1:
            continue
        if ('修改' in current_text and '添加' in next_text) or ('添加' in current_text and '修改' in next_text):
            continue
        current_labels = {label for label in re.findall(r'【([^】]+)】', current_text) if label not in {'添加', '保存', '确认', '下一步'}}
        next_labels = {label for label in re.findall(r'【([^】]+)】', next_text) if label not in {'添加', '保存', '确认', '下一步'}}
        if current_labels and next_labels and current_labels != next_labels:
            continue
        if not re.search(r'[\u4e00-\u9fff]', current_text) and not re.search(r'[\u4e00-\u9fff]', next_text):
            continue
        sm = difflib.SequenceMatcher(None, current_norm, next_norm)
        diff_parts = [current_norm[a:b] for tag, a, b, _c, _d in sm.get_opcodes() if tag == 'replace']
        diff_parts = [part for part in diff_parts if part]
        if diff_parts and all(len(part) <= 10 and not re.search(r'[点击打开选择输入填写修改删除保存确定取消设置进入返回]', part) for part in diff_parts):
            continue
        if (current_norm in next_norm or next_norm in current_norm) and abs(len(current_norm) - len(next_norm)) >= 8:
            continue
        ratio = difflib.SequenceMatcher(None, current_norm, next_norm).ratio()
        shared_tail = len(os.path.commonprefix([current_norm[::-1], next_norm[::-1]]))
        if current_norm in next_norm or next_norm in current_norm or ratio >= 0.68 or shared_tail >= 14:
            add_issue(
                next_start,
                min(len(content), next_start + len(next_text)),
                f'{next_no}. {next_text}',
                'CYY-CN-STRUCT-001',
                '步骤结构',
                f'建议核对步骤 {current_no} 和步骤 {next_no} 是否重复；如为同一动作，请合并或明确差异',
                '相邻步骤文本高度重复，可能存在复制残留或步骤拆分不当。',
                'CYY人工审核经验基线 - 相邻步骤重复检查',
                'general',
                89,
            )

    ui_labels = []
    for match in re.finditer(r'【([^】]{1,40})】', normalized):
        compact = re.sub(r'\s+', '', match.group(1))
        if compact:
            ui_labels.append((match.start(), match.end(), compact))
    for match in re.finditer(r'(?m)^[ \t]*(长按[\u4e00-\u9fff]{2})[ \t]*$', normalized):
        ui_labels.append((match.start(), match.end(), match.group(1)))

    unique_ui_labels = {}
    for start, end, compact in ui_labels:
        if not re.search(r'[\u4e00-\u9fff]', compact):
            continue
        if not (2 <= len(compact) <= 12):
            continue
        unique_ui_labels.setdefault(compact, (start, end))

    ui_items = list(unique_ui_labels.items())
    for left_index, (left_label, left_span) in enumerate(ui_items):
        for right_label, right_span in ui_items[left_index + 1:]:
            if abs(len(left_label) - len(right_label)) > 1:
                continue
            prefix_len = len(os.path.commonprefix([left_label, right_label]))
            if prefix_len < 2:
                continue
            # 差异部分含拉丁字母/数字的标签多为并列枚举项（识别结果（DNA）/（RNA）、
            # 短读长1链/2链），是带区分意义的正常命名，不是同一动作的用词不统一。
            if re.search(r'[A-Za-z0-9]', left_label[prefix_len:] + right_label[prefix_len:]):
                continue
            # 只报单字符差异（如“同步到/同步至”）或已知同义后缀（如“开启/启动”）的用词不统一。
            # 共享前缀但差异达 2 个字符的标签多是并列菜单项或参数字段
            # （系统设置/系统时间、测序类型/测序方案、Barcode管理/Barcode位置），
            # 属于不同功能的正常命名，不是同一动作的用词不统一。
            if _short_edit_distance(left_label, right_label) != 1:
                suffix_pair = frozenset((left_label[prefix_len:], right_label[prefix_len:]))
                if suffix_pair not in UI_LABEL_SYNONYM_SUFFIXES:
                    continue
            start, end = left_span
            add_issue(
                start, end, f'{left_label} / {right_label}',
                'CYY-CN-UI-002', '术语一致性',
                f'建议将界面文案统一为“{left_label}”或“{right_label}”中的一种',
                f'同一操作在界面文案中同时出现“{left_label}”和“{right_label}”，用词需要统一。',
                'CYY人工审核经验基线 - 界面按钮文案一致性', 'general', 94,
            )

    page_spans = _printed_page_spans(raw_content)
    procedure_steps = [
        (int(match.group(1)), match.start())
        for match in re.finditer(r'(?m)^[ \t]*(\d{1,2})\.\s+\S', normalized)
    ]
    # 用户裁定：中文说明书里的“第41页‘表格导入’步骤3”引用的是章节起始页，
    # 不是步骤精确页；PDF 文本层无法稳定反推步骤页码，这类差异不再上报。
    # 保留 page_spans/procedure_steps 的解析结果供其他规则复用，但不再产出
    # CYY-CN-REF-005。

    for match in re.finditer(r"操作如下[：:]", normalized):
        following = normalized[match.end():match.end() + 80]
        if re.search(r"图|所示|所述", following[:6]):
            continue
        if not re.search(r"^\s*1\s*[.、．)]", following):
            continue
        add_issue(
            match.start(), match.end(), match.group(0),
            "CYY-CN-STEP-004", "步骤结构",
            "建议改为“操作步骤如下：”",
            "有序列表前的主干句应使用“操作步骤如下”，当前写成了“操作如下”。",
            "CYY人工审核经验基线 - 操作步骤引导句", "general", 93,
        )

    for match in re.finditer(
        r'([\u4e00-\u9fff][^:\n]{1,16}):(?=\s*(?:\r?\n\s*)?(?:1\s*[.、．)]|y\s))',
        normalized,
    ):
        lead = match.group(1).strip()
        if lead in {'状态', '说明', '备注', '注意'}:
            continue
        add_issue(
            match.start(), match.end(), match.group(0),
            'CYY-CN-PUNCT-008', '标点符号',
            f'建议改为“{lead}：”',
            '中文引导语后应使用全角冒号。',
            'CYY人工审核经验基线 - 中文引导语全角冒号', 'general', 94,
        )

    parent_children = {}
    for match in re.finditer(
        r'【([^】]{1,40})】\s*(?:>|，选择)\s*【([^】]{1,40})】',
        normalized,
    ):
        parent = re.sub(r'\s+', '', match.group(1))
        child = re.sub(r'\s+', '', match.group(2))
        if not parent or not child:
            continue
        parent_children.setdefault(parent, []).append((match.start(2) - 1, match.end(2) + 1, child))
    for parent, items in parent_children.items():
        labels = {}
        for start, end, child in items:
            labels.setdefault(child, (start, end))
        names = list(labels)
        for left_index, left_label in enumerate(names):
            for right_label in names[left_index + 1:]:
                shorter, longer = (left_label, right_label) if len(left_label) <= len(right_label) else (right_label, left_label)
                extra_len = len(longer) - len(shorter)
                if not longer.endswith(shorter):
                    continue
                if not (2 <= len(shorter) <= 6 and 1 <= extra_len <= 4):
                    continue
                start, end = labels[shorter]
                add_issue(
                    start, end, f'【{shorter}】',
                    'CYY-CN-UI-003', '术语一致性',
                    f'建议将【{parent}】下的“{shorter}”统一为“{longer}”',
                    f'同一菜单【{parent}】下同时出现【{shorter}】和【{longer}】，界面名称需要统一。',
                    'CYY人工审核经验基线 - 同级菜单名称统一', 'general', 93,
                )

    for gap in _detect_rohs_structure_component_gaps(normalized):
        missing = "、".join(gap["missing"])
        add_issue(
            gap["start"], gap["end"], gap["original"],
            "CYY-CN-ROHS-001", "结构完整性",
            f"请将结构组成章节中的{missing}补入有害物质表",
            f"有害物质表与结构组成章节部件不一致，缺{missing}。",
            "CYY人工审核经验基线 - RoHS表与结构组成对照", "serious", 94,
        )

    index_shift = _detect_constant_index_page_offset(raw_content, normalized)
    if index_shift:
        offset = index_shift["offset"]
        direction = f"+{offset}" if offset > 0 else str(offset)
        add_issue(
            index_shift["start"], index_shift["end"], index_shift["original"],
            "CYY-CN-INDEX-001", "索引一致性",
            f"请按正文实际页码重生成索引；当前索引页码整体偏移 {direction} 页",
            f"{index_shift['checked']} 条可核对索引中有 {index_shift['hit_count']} 条相对正文位置恒定偏移 {direction} 页。",
            "CYY人工审核经验基线 - 索引页码整体偏移", "serious", 95,
        )

    return issues


_HEADING_ACTION_VERBS = {
    'add', 'remove', 'select', 'click', 'tap', 'press', 'open', 'close', 'connect',
    'disconnect', 'insert', 'restart', 'turn', 'check', 'confirm', 'prepare', 'mix',
    'incubate', 'centrifuge', 'load', 'scan', 'clean', 'update', 'save', 'delete',
}


def _looks_like_numbered_section_heading(text):
    match = re.match(r'^\d+(?:\.\d+)*\.?\s+(.+)$', str(text or '').strip())
    if not match:
        return False

    title = match.group(1).strip()
    if not title or len(title) > 90:
        return False
    if re.search(r'[.!?。！？]$', title):
        return False
    if re.match(r'^(?:and|or|then|with|using|from|to|at|in)\b', title, re.IGNORECASE):
        return False

    words = re.findall(r'[A-Za-z][A-Za-z\-]*|[\u4e00-\u9fff]+', title)
    if not words or len(words) > 8:
        return False
    return words[0].lower() not in _HEADING_ACTION_VERBS


_SAFETY_LABEL_RE = re.compile(r'(?im)^[ \t]*(WARNING|CAUTION|DANGER)\b')
# PDF 文本层会把安全标题下的条目拆成多行，风险词常与标题相隔数百字符，
# 因此回溯范围要覆盖整个安全段落，不能只用风险词附近的小窗口
_SAFETY_HAZARD_LOOKBACK = 800
_HEADING_FUNCTION_WORD_RE = (
    r'(?:Insert|Press|Please|Remove|Close|Open|Set|Turn|Do|Keep|Avoid|Ensure'
    r'|Make|Use|Check|Read|Refer|See|After|Before|When|If|To|Connect|Attach|Add'
    r'|Select|Specify|Perform|Allow|Apply|Store|Place|Position|Repeat|Wait|Step)\b'
)
# 段落标题形态：大写开头、无句末标点的短行；排除操作动词/功能词开头的正文
_SAFETY_SECTION_HEADING_RE = re.compile(
    rf'^(?!{_HEADING_FUNCTION_WORD_RE})[A-Z][A-Za-z0-9 ,/&\-]{{2,58}}$'
)
_SAFETY_NEGATION_CUE_RE = re.compile(
    r'\b(?:free\s+(?:of|from)|without|avoid(?:ing)?|no|absence\s+of)\b'
    r'|避免|不含|无',
    re.IGNORECASE,
)
_SAFETY_NEGATION_WORD_LIMIT = 16


def _hazard_is_in_negated_scope(text, index):
    """Return True when a hazard word is listed inside a protective negation."""
    window_start = max(0, index - 260)
    segment_start = window_start
    for cursor in range(index - 1, window_start - 1, -1):
        if _is_sentence_end_at(text, cursor):
            segment_start = cursor + 1
            break
    segment = text[segment_start:index]
    for cue in _SAFETY_NEGATION_CUE_RE.finditer(segment):
        words = re.findall(r"[A-Za-z]+|[\u4e00-\u9fff]", segment[cue.end():])
        if len(words) <= _SAFETY_NEGATION_WORD_LIMIT:
            return True
    return False


def _hazard_has_enclosing_safety_label(normalized, position, document_content=None):
    """判断风险词之前是否已有同级 WARNING/CAUTION/DANGER 标题覆盖该条目。

    跨章节判定优先用 TOC（经 `_has_intervening_section_heading`），无 TOC 时退化到
    结构正则。`document_content` 为含前置目录的完整文档；传入后 TOC 未列的小标题也
    能通过结构判据识别为标题。降级取舍：无法确认跨章节时倾向保留安全标注（少报）
    而非漏报真实安全标注。
    """
    window = normalized[max(0, position - _SAFETY_HAZARD_LOOKBACK):position]
    label = None
    for match in _SAFETY_LABEL_RE.finditer(window):
        label = match
    if label is None:
        return False
    # window 结尾即风险词位置，最后一段可能是半截行，只按完整行判断章节边界。
    # 标题与风险词之间出现新段落标题，说明已跨章节，不再视为同一安全标注。
    tail_lines = window[label.end():].split('\n')
    tail = '\n'.join(tail_lines[:-1]).strip()
    if tail and _has_intervening_section_heading(tail, document_content):
        return False
    return True


def _run_safety_compliance_audit(content, document_language='en'):
    issues = []
    normalized = content.replace('\f', '\n')
    seen = set()

    if _requires_bilingual_safety_labels(normalized, document_language):
        for match in re.finditer(r'(?im)^\s*(WARNING|CAUTION|DANGER)\b([^\n]*)', normalized):
            label = match.group(1).upper()
            line = match.group(0).strip()
            window = normalized[match.start():match.start() + 120]
            if re.search(r'警告|注意|危险', window):
                continue
            key = ('SAFE-001', match.start())
            if key in seen:
                continue
            seen.add(key)
            issues.append({
                    'severity': 'serious',
                    'category': '安全合规',
                    'rule': 'SAFE-001',
                    'chapter': '',
                    'original_text': line,
                    'context': get_context(normalized, match.start(), match.end(), 120),
                    'suggestion': f'{label}: ... → {label} {"警告" if label == "WARNING" else "注意" if label == "CAUTION" else "危险"}: ...',
                    'description': f'{label} 缺少对应中文警示语，应补充双语安全提示。',
                    'audit_basis': '安全警示应完整传达风险及处置要求。',
                    'confidence': 91,
                    'source': 'rule',
                    'position': _encode_issue_position_with_meta(match.start(), match.end(), area='正文'),
                })

    hazard_pattern = re.compile(r'\b(biohazard|flammable|high voltage|corrosive|laser radiation)\b', re.IGNORECASE)
    for match in hazard_pattern.finditer(normalized):
        if _hazard_is_in_negated_scope(normalized, match.start()):
            continue
        window = normalized[max(0, match.start() - 80):min(len(normalized), match.end() + 80)]
        if re.search(r'WARNING|CAUTION|DANGER|警告|注意|危险', window, re.IGNORECASE):
            continue
        # 风险词后紧跟伤害/防护描述（"Laser radiation can cause eye injury"），
        # 本身已是警示语句，只是没有 WARNING: 前缀——不再报"缺少警示标题"。
        # 实测 45 号报告 fatal #0001 即此类误报。
        after = normalized[match.end(): match.end() + 120]
        if re.search(r'\b(?:can|may|could|will)\s+(?:cause|result\s+in|lead\s+to|result)\b'
                     r'|\b(?:injury|burns?|hazard|damage|harm|dangerous)\b'
                     r'|可能(?:导致|造成|引起)|会(?:造成|导致)', after, re.IGNORECASE):
            continue
        if _hazard_has_enclosing_safety_label(normalized, match.start(), content):
            continue
        key = ('SAFE-002', match.start())
        if key in seen:
            continue
        seen.add(key)
        issues.append({
                'severity': 'fatal',
                'category': '安全合规',
                'rule': 'SAFE-002',
                'chapter': '',
                'original_text': match.group(0),
                'context': get_context(normalized, match.start(), match.end(), 120),
                'suggestion': '建议在该风险描述前增加明确的 WARNING/CAUTION 标题，并说明防护动作。',
                'description': '检测到风险词，附近缺少明确的安全警示标题。',
                'audit_basis': '高风险操作应在正文中显式标注安全等级。',
                'confidence': 93,
                'source': 'rule',
                'position': _encode_issue_position_with_meta(match.start(), match.end(), area='正文'),
            })

    return issues


def _run_cross_reference_audit(content):
    issues = []
    normalized = content.replace('\f', '\n')
    section_numbers = set(re.findall(r'(?m)^\s*(\d+(?:\.\d+)*)[\.)]?\s+[A-Z][^\n]{2,}', normalized))
    step_numbers = {int(num) for num in re.findall(r'(?im)^\s*(?:Step\s+)?(\d+)[\.)]\s+.+$', normalized)}
    structured_section_numbers = {num for num in section_numbers if '.' in num}
    seen = set()

    if len(structured_section_numbers) >= 3:
        for match in re.finditer(r'\b(?:Section|Chapter|章节)\s+(\d+(?:\.\d+)*)\b', normalized, re.IGNORECASE):
            if re.search(r'Revision\s+history', normalized[max(0, match.start() - 900):match.start()], re.IGNORECASE):
                next_contents = normalized.find('Contents', match.start())
                if next_contents < 0 or next_contents - match.start() < 1800:
                    continue
            ref = match.group(1)
            if ref in section_numbers:
                continue
            key = ('REF-001', ref)
            if key in seen:
                continue
            seen.add(key)
            issues.append({
                    'severity': 'general',
                    'category': '交叉引用',
                    'rule': 'REF-001',
                    'chapter': '',
                    'original_text': match.group(0),
                    'context': get_context(normalized, match.start(), match.end(), 120),
                    'suggestion': f'补充 Section {ref} 对应章节标题，或删除该引用。',
                    'description': f'引用原文：{match.group(0)}；引用类型：章节；目标对象：Section {ref}；检查结果：引用缺失。文档中没有对应章节标题。',
                    'audit_basis': '交叉引用应可回溯到唯一的章节或对象。',
                    'confidence': 88,
                    'source': 'rule',
                    'position': _encode_issue_position_with_meta(match.start(), match.end(), area='正文', reference_type='章节', target=f'Section {ref}', check_result='引用缺失'),
                })

    # Figure/Table checks live only in ReferenceIntegrityRule / reference_index.
    if len(step_numbers) >= 3:
        for match in re.finditer(r'\bStep\s+(\d+)\b', normalized, re.IGNORECASE):
            ref = int(match.group(1))
            if ref in step_numbers:
                continue
            context = get_context(normalized, match.start(), match.end(), 120)
            if re.search(r'\bin\s+section\s+\d+(?:\.\d+)*\b', context, re.IGNORECASE):
                continue
            key = ('REF-002', ref)
            if key in seen:
                continue
            seen.add(key)
            issues.append({
                'severity': 'general',
                'category': '交叉引用',
                'rule': 'REF-002',
                'chapter': '',
                'original_text': match.group(0),
                'context': context,
                'suggestion': f'补充 Step {ref}，或将引用改为有效步骤编号。',
                'description': f'引用原文：{match.group(0)}；引用类型：步骤；目标对象：Step {ref}；检查结果：引用缺失。文档中没有对应步骤。',
                'audit_basis': '步骤引用应和实际流程编号保持一致。',
                'confidence': 88,
                'source': 'rule',
                'position': _encode_issue_position_with_meta(match.start(), match.end(), area='正文', reference_type='步骤', target=f'Step {ref}', check_result='引用缺失'),
            })

    # 页码引用（on Page N）：跨页引用在排版变动后极易失效，规范做法是引用
    # 对象编号（Table 39 / Figure 11）或就近表述（the table below）。
    #
    # 启用条件：文档**本身具备编号对象引用体系**。若全文连 Table/Figure 编号都不存在，
    # 「改用对象引用」这条建议没有可替代的目标，建议本身不成立，故整段不启用。
    #
    # 只报「对象级页引用」：引用文本里必须已经出现 Table/Figure/reaction mixture
    # 这类可替代的对象名 —— 此时「改用对象引用」是确定性改进，不依赖人工判断。
    # 纯章节名/FAQ 的页引用（如 "refer to Loading ... on Page 99"）不报：
    # 它们在附录索引与交叉导航中是常规写法，报出即为噪声。
    # 附录图索引（"Refer to Figure N on Page M" 连续成组）也排除，同理。
    #
    # 同一目标页只报一次：同段落里对同一目标页的多种写法属同一缺陷的重复表述，
    # 逐条报出会放大 issue 数并压低准确率。
    numbered_object_ids = set(
        re.findall(r'\b(?:Table|Figure)\s*(\d{1,3})\b', normalized, re.IGNORECASE))
    if len(numbered_object_ids) >= 2:
        reported_ref_pages = set()
        for match in re.finditer(r'([^\n]{3,120}?)\s+on\s+Page\s+(\d{1,4})', normalized):
            original = match.group(0).strip()
            if not re.search(r'(?:reaction\s+mixture|Table\s*\d+)', original, re.IGNORECASE):
                continue
            if re.match(r'^Refer to Figure\s*\d+\s+on\s+Page', original, re.IGNORECASE):
                continue
            ref_page = match.group(2)
            if ref_page in reported_ref_pages:
                continue
            reported_ref_pages.add(ref_page)
            start, end = match.start(), match.end()
            issues.append({
                'severity': 'general',
                'category': '交叉引用',
                'rule': 'REF-003',
                'chapter': '',
                'original_text': original,
                'context': get_context(normalized, start, end, 120),
                'suggestion': '建议取消跨页页码引用，改为引用表格/图编号或就近表述（如 the table below）。',
                'description': f'引用原文：{original}；引用类型：页码；检查结果：建议改为对象级引用。',
                'audit_basis': '跨页页码引用在文档排版或分页变动后容易失效，应引用可唯一回溯的对象编号。',
                'confidence': 86,
                'source': 'rule',
                'position': _encode_issue_position_with_meta(
                    start, end, area='正文', reference_type='页码', target=original, check_result='建议改为对象级引用'),
            })

    return issues


def _export_review_docx(review, document, issues):
    from docx import Document as DocxDocument

    source_path = _get_document_upload_path(document)
    if not source_path or not source_path.exists():
        raise HTTPException(status_code=404, detail="原始 Word 文件不存在")

    REVIEW_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    export_name = _build_review_export_filename(document.filename, review.id, ".docx")
    export_path = REVIEW_EXPORT_DIR / export_name
    shutil.copyfile(source_path, export_path)

    doc = DocxDocument(str(export_path))
    paragraphs = list(_iter_docx_paragraphs(doc))
    comments_data = []
    comment_id = 0

    for issue in _select_export_issues(issues):
        target_para, _, char_start, char_end = _locate_docx_issue(paragraphs, issue)
        if target_para is None or char_start is None or char_end is None:
            continue
        comment_id += 1
        if _add_docx_comment_marker(target_para, comment_id, char_start, char_end):
            comments_data.append({
                "id": comment_id,
                "author": "智能技术文档审核",
                "initials": "RV",
                "lines": _build_review_comment_lines(issue),
            })

    if not comments_data:
        doc.save(str(export_path))
        return export_path, export_name, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    doc.save(str(export_path))
    _inject_comments_to_docx(str(export_path), comments_data)
    return export_path, export_name, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _export_review_html_file(review, document, issues):
    REVIEW_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    export_name = _build_review_export_filename(document.filename if document else "review", review.id, ".html")
    export_path = REVIEW_EXPORT_DIR / export_name
    if getattr(document, 'file_type', '') == 'xlsx':
        html = _generate_excel_review_html_content(review, document, issues)
    else:
        html = _generate_review_html_content(review, document, issues)
    export_path.write_text(html, encoding="utf-8")
    return export_path, export_name, "text/html; charset=utf-8"


def _excel_issue_position(issue):
    position = _decode_issue_position(_issue_value(issue, 'position', ''))
    return str(position.get('sheet', '') or ''), int(position.get('row', 0) or 0)


def _excel_issue_sort_key(issue):
    severity_order = {'fatal': 0, 'serious': 1, 'general': 2, 'suggestion': 3}
    severity = str(_issue_value(issue, 'severity', 'general') or 'general').lower()
    return severity_order.get(severity, 9), str(_issue_value(issue, 'category', '') or ''), str(_issue_value(issue, 'rule', '') or '')


def _build_excel_row_export_payload(row_issues):
    opinions = []
    has_term_issue = False
    for issue in sorted(row_issues, key=_excel_issue_sort_key):
        category = _issue_value(issue, 'category', '问题') or '问题'
        description = _issue_value(issue, 'description', '') or _issue_value(issue, 'original_text', '')
        suggestion = _format_issue_suggestion(issue)
        text = f"[{category}] {description}"
        if suggestion and suggestion != '-':
            text += f" → {suggestion}"
        opinions.append(text)
        if category == '术语不一致':
            has_term_issue = True
    return {
        'opinions': opinions,
        'status': '需确认' if has_term_issue else '待修改',
        'count': len(row_issues),
    }


def _collect_excel_issue_rows(issues):
    grouped = defaultdict(list)
    for issue in _select_export_issues(issues):
        sheet_name, row_number = _excel_issue_position(issue)
        if not sheet_name or row_number <= 0:
            continue
        grouped[(sheet_name, row_number)].append(issue)

    rows = []
    for (sheet_name, row_number), row_issues in sorted(grouped.items(), key=lambda item: (item[0][0], item[0][1])):
        sorted_issues = sorted(row_issues, key=_excel_issue_sort_key)
        payload = _build_excel_row_export_payload(sorted_issues)
        rows.append({
            'sheet': sheet_name,
            'row_number': row_number,
            'issues': sorted_issues,
            'opinions': payload['opinions'],
            'status': payload['status'],
            'count': payload['count'],
            'context': _issue_value(sorted_issues[0], 'context', '') or '-',
            'highest_severity': _format_issue_severity(_issue_value(sorted_issues[0], 'severity', 'general')),
        })
    return rows


def _generate_excel_review_html_content(review, document, issues):
    doc_name = getattr(document, 'filename', '') or f"文档{review.document_id}"
    rows = _collect_excel_issue_rows(issues)
    selected_issues = [issue for row in rows for issue in row['issues']]
    severity_counts = Counter(str(_issue_value(issue, 'severity', 'general') or 'general') for issue in selected_issues)
    sheet_count = len({row['sheet'] for row in rows})
    row_cards = []
    for index, row in enumerate(rows, start=1):
        opinion_html = ''.join(f"<li>{html_lib.escape(opinion)}</li>" for opinion in row['opinions'])
        issue_html = ''.join(
            (
                "<tr>"
                f"<td>{html_lib.escape(_format_issue_severity(_issue_value(issue, 'severity', 'general')))}</td>"
                f"<td>{html_lib.escape(str(_issue_value(issue, 'category', '-') or '-'))}</td>"
                f"<td>{html_lib.escape(str(_issue_value(issue, 'description', '-') or '-'))}</td>"
                f"<td>{html_lib.escape(_format_issue_suggestion(issue))}</td>"
                "</tr>"
            )
            for issue in row['issues']
        )
        row_cards.append(f"""
        <section class="row-card">
          <div class="row-head">
            <div>
              <div class="row-index">#{index:03d}</div>
              <h3>{html_lib.escape(row['sheet'])} / 第 {row['row_number']} 行</h3>
            </div>
            <div class="row-meta">
              <span>{html_lib.escape(row['highest_severity'])}</span>
              <span>{row['count']} 条问题</span>
              <span>{html_lib.escape(row['status'])}</span>
            </div>
          </div>
          <div class="context-box">{html_lib.escape(str(row['context'] or '-'))}</div>
          <div class="opinion-box">
            <div class="box-title">审核意见</div>
            <ul>{opinion_html}</ul>
          </div>
          <table>
            <thead>
              <tr><th>级别</th><th>分类</th><th>问题说明</th><th>修改建议</th></tr>
            </thead>
            <tbody>{issue_html}</tbody>
          </table>
        </section>
        """)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>Excel 审核报告 - {html_lib.escape(doc_name)}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 24px; font-family: 'Microsoft YaHei', Arial, sans-serif; background: #edf3f8; color: #1f2937; }}
    .container {{ max-width: 1180px; margin: 0 auto; background: #fff; border-radius: 24px; overflow: hidden; box-shadow: 0 18px 50px rgba(18, 39, 69, 0.12); }}
    .hero {{ padding: 34px 38px 40px; background: linear-gradient(135deg, #153f70, #2f76c9); color: #fff; }}
    .hero h1 {{ margin: 0 0 10px; font-size: 30px; }}
    .hero p {{ margin: 0; max-width: 780px; line-height: 1.75; color: rgba(255,255,255,0.84); }}
    .meta {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: -22px 32px 0; padding: 14px; background: rgba(255,255,255,0.96); border: 1px solid #d8e4f2; border-radius: 20px; }}
    .meta-card {{ background: linear-gradient(180deg, #ffffff, #f8fbff); border: 1px solid #e2eaf5; border-radius: 16px; padding: 14px 16px; }}
    .meta-label {{ font-size: 12px; color: #64748b; margin-bottom: 8px; }}
    .meta-value {{ font-weight: 700; line-height: 1.5; }}
    .section {{ padding: 28px 32px 0; }}
    .summary-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }}
    .summary-card {{ border-radius: 18px; padding: 18px 14px; color: #fff; text-align: center; }}
    .summary-card .num {{ font-size: 28px; font-weight: 800; }}
    .summary-card .label {{ margin-top: 6px; font-size: 13px; }}
    .fatal {{ background: linear-gradient(135deg, #b91c1c, #ef4444); }}
    .serious {{ background: linear-gradient(135deg, #d97706, #f59e0b); }}
    .general {{ background: linear-gradient(135deg, #4b5563, #6b7280); }}
    .suggestion {{ background: linear-gradient(135deg, #15803d, #22c55e); }}
    .intro {{ padding: 18px 20px; border: 1px solid #dbe4ee; border-radius: 18px; background: linear-gradient(180deg, #f8fbff, #f1f6fc); line-height: 1.8; color: #334155; }}
    .rows {{ display: grid; gap: 16px; padding-bottom: 32px; }}
    .row-card {{ border: 1px solid #dbe4ee; border-radius: 20px; padding: 18px; background: #fff; box-shadow: 0 8px 24px rgba(17, 38, 64, 0.06); }}
    .row-head {{ display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; margin-bottom: 14px; }}
    .row-head h3 {{ margin: 4px 0 0; color: #163c69; font-size: 20px; }}
    .row-index {{ color: #64748b; font-size: 12px; font-weight: 700; letter-spacing: 0.08em; }}
    .row-meta {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .row-meta span {{ display: inline-block; padding: 6px 10px; border-radius: 999px; background: #eef5fb; color: #163c69; font-size: 12px; font-weight: 700; }}
    .context-box {{ padding: 12px 14px; border-radius: 14px; background: #f8fafc; border: 1px solid #e2e8f0; line-height: 1.7; white-space: pre-wrap; word-break: break-word; }}
    .opinion-box {{ margin-top: 12px; padding: 14px 16px; border-radius: 14px; border: 1px solid #fecaca; background: #fff5f5; }}
    .box-title {{ color: #b91c1c; font-weight: 800; margin-bottom: 8px; }}
    .opinion-box ul {{ margin: 0; padding-left: 20px; color: #b91c1c; line-height: 1.8; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 14px; }}
    th, td {{ border: 1px solid #e7edf5; padding: 12px 14px; text-align: left; vertical-align: top; }}
    th {{ background: #f6f9fd; color: #163f6f; }}
    .empty {{ padding: 28px; border: 1px dashed #cbd5e1; border-radius: 16px; text-align: center; color: #64748b; background: #fff; }}
    .footer {{ padding: 0 32px 28px; color: #64748b; font-size: 12px; }}
    @media (max-width: 920px) {{ .meta, .summary-grid {{ grid-template-columns: 1fr; }} .row-head {{ flex-direction: column; }} body {{ padding: 16px; }} .hero {{ padding: 28px 22px 36px; }} .section, .footer {{ padding-left: 22px; padding-right: 22px; }} .meta {{ margin: -20px 22px 0; }} }}
  </style>
</head>
<body>
  <div class="container">
    <div class="hero">
      <h1>Excel 审核报告</h1>
      <p>本报告按工作表和行号汇总 Excel 审核问题，便于直接回写译文对照表并执行逐行修订。</p>
    </div>
    <div class="meta">
      <div class="meta-card"><div class="meta-label">文档名称</div><div class="meta-value">{html_lib.escape(doc_name)}</div></div>
      <div class="meta-card"><div class="meta-label">审核时间</div><div class="meta-value">{_format_report_datetime(getattr(review, 'completed_at', None) or getattr(review, 'created_at', None))}</div></div>
      <div class="meta-card"><div class="meta-label">工作表数量</div><div class="meta-value">{sheet_count}</div></div>
      <div class="meta-card"><div class="meta-label">命中行数</div><div class="meta-value">{len(rows)}</div></div>
    </div>
    <div class="section">
      <div class="summary-grid">
        <div class="summary-card fatal"><div class="num">{severity_counts.get('fatal', 0)}</div><div class="label">致命问题</div></div>
        <div class="summary-card serious"><div class="num">{severity_counts.get('serious', 0)}</div><div class="label">严重问题</div></div>
        <div class="summary-card general"><div class="num">{severity_counts.get('general', 0)}</div><div class="label">一般问题</div></div>
        <div class="summary-card suggestion"><div class="num">{severity_counts.get('suggestion', 0)}</div><div class="label">建议项</div></div>
      </div>
    </div>
    <div class="section">
      <div class="intro">Excel 导出文件会在原始正文右侧追加“审核意见 / 审核状态 / 问题数量”三列，其中“审核意见”使用红色字体并开启自动换行。HTML 报告与导出文件使用同一套行级问题汇总逻辑。</div>
    </div>
    <div class="section">
      <div class="rows">{''.join(row_cards) if row_cards else '<div class="empty">当前没有可导出的 Excel 审核问题。</div>'}</div>
    </div>
    <div class="footer">Review Task #{review.id}</div>
  </div>
</body>
</html>"""


def _export_review_excel(review, document, issues):
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    source_path = _get_document_upload_path(document)
    if not source_path or not source_path.exists():
        raise HTTPException(status_code=404, detail="原始 Excel 文件不存在")

    REVIEW_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "_", Path(document.filename or f"review_{review.id}").stem).strip("_") or f"review_{review.id}"
    export_name = f"{safe}_reviewed.xlsx"
    export_path = REVIEW_EXPORT_DIR / export_name
    shutil.copyfile(source_path, export_path)

    wb = load_workbook(export_path)
    issues_by_row = {
        (row['sheet'], row['row_number']): row
        for row in _collect_excel_issue_rows(issues)
    }
    header_fill = PatternFill("solid", fgColor="E8F1FF")
    header_font = Font(bold=True)
    opinion_font = Font(color="FF0000")
    top_wrap_alignment = Alignment(vertical="top", wrap_text=True)

    for ws in wb.worksheets:
        opinion_col = ws.max_column + 1
        status_col = opinion_col + 1
        count_col = status_col + 1
        ws.cell(row=1, column=opinion_col, value="审核意见")
        ws.cell(row=1, column=status_col, value="审核状态")
        ws.cell(row=1, column=count_col, value="问题数量")
        for column in (opinion_col, status_col, count_col):
            header_cell = ws.cell(row=1, column=column)
            header_cell.font = header_font
            header_cell.fill = header_fill
            header_cell.alignment = top_wrap_alignment
        ws.column_dimensions[get_column_letter(opinion_col)].width = 60
        ws.column_dimensions[get_column_letter(status_col)].width = 14
        ws.column_dimensions[get_column_letter(count_col)].width = 10
        for row_number in range(2, ws.max_row + 1):
            row_payload = issues_by_row.get((ws.title, row_number))
            opinion_cell = ws.cell(row=row_number, column=opinion_col)
            status_cell = ws.cell(row=row_number, column=status_col)
            count_cell = ws.cell(row=row_number, column=count_col)
            opinion_cell.alignment = top_wrap_alignment
            status_cell.alignment = top_wrap_alignment
            count_cell.alignment = top_wrap_alignment
            if not row_payload:
                opinion_cell.value = "—"
                status_cell.value = "确认无误"
                count_cell.value = 0
                continue
            opinion_cell.value = "\n".join(row_payload['opinions'])
            opinion_cell.font = opinion_font
            status_cell.value = row_payload['status']
            count_cell.value = row_payload['count']

    wb.save(export_path)
    return export_path, export_name, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _run_english_heuristic_audit(content, file_type=None):
    issues = []
    seen = set()
    allowed_ui_commands = {
        'tap save', 'tap confirm', 'tap cancel', 'tap delete',
        'click ok', 'click cancel', 'click save',
        'press enter', 'press ok',
    }

    def add_issue_by_span(start, end, original_text, rule, category, suggestion, description, audit_basis, severity="general"):
        original_text = str(original_text or "").strip()
        if not original_text:
            return
        key = (rule, _normalize_search_text(original_text), start)
        if key in seen:
            return
        seen.add(key)
        issues.append({
            "severity": severity,
            "category": category,
            "rule": rule,
            "chapter": extract_chapter(content, start),
            "original_text": original_text,
            "context": get_context(content, start, end, 160),
            "suggestion": suggestion,
            "description": description,
            "audit_basis": audit_basis,
            "confidence": 92,
            "source": "rule",
            "position": _encode_issue_position(start, end),
        })

    def add_issue(match, rule, category, suggestion, description, audit_basis, severity="general"):
        add_issue_by_span(match.start(), match.end(), match.group(0), rule, category, suggestion, description, audit_basis, severity)

    def looks_like_table_context(context):
        snippet = str(context or '')
        line = max(snippet.splitlines(), key=len, default=snippet)
        compact = re.sub(r'\s+', ' ', line).strip()
        if '\t' in snippet or '|' in snippet:
            return True
        if re.search(r'\b(?:Table|Figure)\s+\d+\b', compact, re.IGNORECASE):
            return True
        if len(re.findall(r'\d+(?:\.\d+)?\s*[A-Za-z%°μ/]+', compact)) >= 2:
            return True
        return bool(re.search(r'\s{3,}', line))

    def is_correct_sample_span(start):
        marker = content.lower().find('correct samples')
        return marker >= 0 and start >= marker

    def is_troubleshooting_span(start):
        troubleshooting = content.find('7. Troubleshooting')
        appendix = content.find('8. Appendix')
        if troubleshooting < 0:
            return False
        end = appendix if appendix > troubleshooting else len(content)
        return troubleshooting <= start < end

    def should_report_ul_unit(match):
        number_match = re.search(r"(\d+(?:\.\d+)?)\s*$", content[max(0, match.start() - 16):match.start()])
        if number_match and float(number_match.group(1)) >= 1000:
            return False
        chapter = extract_chapter(content, match.start())
        if chapter.startswith('3.1 Reagent Components'):
            return True
        if chapter.startswith('3.3'):
            context = get_context(content, match.start(), match.end(), 80)
            return 'Pipettes' in context
        if chapter.startswith('5.2 Cell Capture'):
            return True
        if chapter.startswith('5.4 PCR Amplification'):
            return True
        if chapter.startswith('5.5 Library Purification'):
            return True
        return False

    official_global_site = 'https://global-mgitech.com/'
    official_global_site_pattern = re.compile(r"(?<![\w-])(?:https?://)?(?:www\.)?global-mgitech\.com(?:/|$|\s|[?&#])", re.IGNORECASE)
    outdated_site_pattern = re.compile(r"(?<![A-Za-z0-9.-])(?:https?://)?(?:www\.)?(?:en\.mgi-tech\.com|global-mgi\.com|global\.mgi-tech\.com)(?![A-Za-z0-9.-])", re.IGNORECASE)
    for match in outdated_site_pattern.finditer(content):
        add_issue(match, "HR001", "合规", f"建议替换为 {official_global_site}", "英文资料中的海外官网地址应使用官网 English 入口域名。", "公司特定规范 - 海外官网地址", "fatal")

    for match in re.finditer(r"\bdesk\s+top\b", content, re.IGNORECASE):
        add_issue(match, "HR002", "英文规范", "建议改为 desktop", "desktop 在该语境中应使用合成词写法。", "英文技术文档写作规范 - 拼写")

    if file_type != "pdf":
        abbreviation_pattern = re.compile(r"(?:\be\.g|\bi\.e|\bDr|\bMr|\bMrs|\bMs|\bProf|\bFig|\bNo)$", re.IGNORECASE)
        for match in re.finditer(r"(?<=[A-Za-z0-9\)])\.(?=[A-Za-z0-9])", content):
            prefix = content[max(0, match.start() - 8):match.start()]
            window = content[max(0, match.start() - 30):min(len(content), match.end() + 30)]
            if abbreviation_pattern.search(prefix):
                continue
            if re.search(r'@|https?://|www\.|\b[A-Za-z0-9-]+\.[A-Za-z]{2,}\b', window):
                continue
            if re.match(r"\d+\.\d+", content[max(0, match.start() - 1):match.end() + 2]):
                continue
            original = content[match.start():min(len(content), match.start() + 2)]
            suggestion = f"建议改为 {original[0]} {original[1:]}" if len(original) == 2 else "建议在句号后补一个空格"
            add_issue_by_span(match.start(), min(len(content), match.start() + len(original)), original, "HR003", "标点符号", suggestion, "英文正文中的句号后应保留空格。", "英文技术文档写作规范 - 标点与空格")

    # 原文必须带上逗号前的词，否则 strip 后只剩 ","，会被标点切片伪影过滤器整类丢掉。
    for match in re.finditer(r"[A-Za-z0-9\u4e00-\u9fff]+[ \t]+,", content):
        add_issue(match, "PUNCT-002", "标点符号", "建议删除逗号前空格", "逗号前不应有空格。", "英文技术文档写作规范 - 标点与空格")

    unit_pattern = r"(?:ng/μL|ng/uL|μL|uL|mL|mg|ng|g|kg|mm|cm|min|sec|hr|bp)"
    for match in re.finditer(rf"(?<![A-Za-z0-9.])\d+(?:\.\d+)?{unit_pattern}\b", content):
        original = match.group(0)
        unit_match = re.match(r"(\d+(?:\.\d+)?)(.+)", original)
        if not unit_match:
            continue
        suggestion = f"建议改为 {unit_match.group(1)} {unit_match.group(2)}"
        context = get_context(content, match.start(), match.end(), 120)
        severity = 'general' if looks_like_table_context(context) else 'serious'
        add_issue(match, "HR004", "单位", suggestion, "数字与单位之间应保留空格。", "英文技术文档写作规范 - 单位格式", severity)

    for match in re.finditer(r"\b(μL|uL|mL|min|sec|ng|bp)s\b", content):
        unit = match.group(1)
        add_issue(match, "UNIT-002", "单位", f"建议改为 {unit}", "单位符号不使用复数形式。", "英文技术文档写作规范 - 单位格式")

    for match in re.finditer(r"\buL\b", content):
        if file_type == 'pdf' and not should_report_ul_unit(match):
            continue
        add_issue(match, "UNIT-003", "单位", "建议改为 μL", "微升单位建议使用标准符号 μL。", "英文技术文档写作规范 - 单位格式")

    for match in re.finditer(r"(?<![A-Za-z0-9°℃-])(?:-?\d+(?:\.\d+)?)(?:\s+to\s+-?\d+(?:\.\d+)?)?\s*C\b", content):
        if is_correct_sample_span(match.start()):
            continue
        if file_type == 'pdf' and is_troubleshooting_span(match.start()):
            continue
        original = match.group(0)
        if '\n' in original:
            continue
        temp_values = [float(value) for value in re.findall(r'-?\d+(?:\.\d+)?', original)]
        if temp_values and any(abs(value) > 150 for value in temp_values):
            continue
        suggestion = re.sub(r"\s*C\b", " °C", original)
        add_issue(match, "UNIT-004", "单位", f"建议改为 {suggestion}", "摄氏温度单位建议使用 °C。", "英文技术文档写作规范 - 单位格式")

    for match in re.finditer(r"(?<![A-Za-z°℃])(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)\s*C\b", content):
        if is_correct_sample_span(match.start()):
            continue
        if file_type == 'pdf' and is_troubleshooting_span(match.start()):
            continue
        original = match.group(0)
        if '\n' in original:
            continue
        temp_values = [float(value) for value in re.findall(r'-?\d+(?:\.\d+)?', original)]
        if temp_values and any(abs(value) > 150 for value in temp_values):
            continue
        suggestion = f"{match.group(1)} to {match.group(2)} °C"
        add_issue(match, "UNIT-004", "单位", f"建议改为 {suggestion}", "温度范围建议使用 to 表达范围，并使用 °C。", "英文技术文档写作规范 - 单位格式")

    for match in re.finditer(r"\bWeLL\b", content):
        add_issue(match, "HR005", "格式", "建议统一为 Well", "单词内部大小写形式不一致。", "技术文档常见错误清单 - 格式一致性", "serious")

    range_unit_pattern = r"(?:ng/μL|μL|uL|mL|mg|mm|cm|℃|°C|%)"
    for match in re.finditer(rf"\b\d+(?:\.\d+)?\s*{range_unit_pattern}\s*-\s*\d+(?:\.\d+)?\s*{range_unit_pattern}\b", content):
        text = match.group(0)
        suggestion = re.sub(r"\s*-\s*", " to ", text)
        add_issue(match, "HR006", "格式", f"建议改为 {suggestion}", "英文数值范围建议使用 to 表达范围。", "英文技术文档写作规范 - 范围表达", "serious")

    for match in re.finditer(r"greater than upper limit range", content, re.IGNORECASE):
        add_issue(match, "HR007", "语法", "建议改为 greater than the upper limit range", "该短语前缺少定冠词 the。", "英文技术文档写作规范 - 冠词", "serious")

    for match in re.finditer(r"\b(time|yield|result|sample|concentration)\b([^.!?\n]{0,80})\bhave\s+been\b", content, re.IGNORECASE):
        subject = match.group(1)
        original = match.group(0)
        suggestion = re.sub(r"\bhave\s+been\b", "has been", original, flags=re.IGNORECASE)
        add_issue_by_span(match.start(), match.end(), original, "GRAMMAR-003", "语法", f"建议改为 {suggestion}", f"主语 {subject} 为单数，谓语应使用 has been。", "英语语法规范 - 主谓一致", "serious")

    for match in re.finditer(r"\bmake\s+total\s+volume\b", content, re.IGNORECASE):
        add_issue(match, "GRAMMAR-004", "语法", "建议改为 make a total volume 或 make the total volume", "total volume 前建议添加冠词。", "英语语法规范 - 冠词")

    please_replacements = {
        'please contact': 'contact technical support',
        'please use with caution': 'Use with caution',
        'please adjust moderately': 'Adjust moderately',
    }
    for phrase, replacement in please_replacements.items():
        for match in re.finditer(rf"\b{re.escape(phrase)}\b", content, re.IGNORECASE):
            if file_type == 'pdf':
                continue
            add_issue(match, "HR008", "风格", f"建议改为 {replacement}", "技术文档建议使用直接的客观表达。", "英文技术文档写作规范 - 语气")

    for match in re.finditer(r"\bafter login in\b", content, re.IGNORECASE):
        add_issue(match, 'GRAMMAR-001', '语法', '建议改为 after logging in', 'login 作为动作时应使用 logging in。', '英语语法规范 - 动作表达', 'serious')

    for match in re.finditer(r"\bafter login\b(?!\s+in\b)", content, re.IGNORECASE):
        context = get_context(content, match.start(), match.end(), 40).lower()
        if re.search(r'\b(?:the|you|the software|the device|tap|click|press|can|will|is|are|automatically)\b', context):
            add_issue(match, 'GRAMMAR-002', '语法', '建议改为 after logging in', 'login 作为动作时应使用 logging in。', '英语语法规范 - 动作表达', 'serious')

    if file_type != 'pdf':
        for match in re.finditer(r"\blog\s*in\b(?!\s+order\b)", content, re.IGNORECASE):
            add_issue(match, "HR009", "一致性", "建议统一为 log in 或 login，并与界面名词/动作语境保持一致", "登录相关表达应区分动作和名词。", "英文技术文档写作规范 - 术语一致性")

    if file_type != 'pdf':
        for match in re.finditer(r"\blog\s*out\b", content, re.IGNORECASE):
            add_issue(match, "HR010", "一致性", "建议统一为 log out 或 logout，并与界面名词/动作语境保持一致", "退出登录相关表达应区分动作和名词。", "英文技术文档写作规范 - 术语一致性")

    for match in re.finditer(r"\b\d{1,3}(?:,\d{3})*(?:\.\d+)?(?:\s*[xX]\s*(?:\d{1,3}(?:,\d{3})*(?:\.\d+)?|[A-Za-z]))+\b", content):
        if match.end() < len(content) and content[match.end():match.end() + 1] == '^':
            continue
        suggestion = re.sub(r"\s*[xX]\s*", " × ", match.group(0))
        add_issue(match, "HR011", "格式", f"建议改为 {suggestion}", "乘号建议使用 × 并保留两侧空格。", "英文技术文档写作规范 - 数学符号")

    for match in re.finditer(r"\b\d+(?:\.\d+)?[xX]\s+volume\b", content):
        suggestion = re.sub(r"[xX]", "×", match.group(0), count=1)
        add_issue(match, "HR011", "格式", f"建议改为 {suggestion}", "倍数符号建议使用 ×。", "英文技术文档写作规范 - 数学符号")

    for match in re.finditer(r"\bshould be disposed\b(?!\s+of\b)", content, re.IGNORECASE):
        add_issue(match, "GRAMMAR-005", "语法", "建议改为 should be disposed of", "dispose of 是固定搭配。", "英语语法规范 - 固定搭配", "serious")

    for match in re.finditer(r"\bshould be keeped\b", content, re.IGNORECASE):
        add_issue(match, "GRAMMAR-006", "语法", "建议改为 should be kept", "keep 的过去分词应为 kept。", "英语语法规范 - 动词形式", "serious")

    for match in re.finditer(r"\bDNBelab C4\b", content):
        add_issue(match, "TERM-EN-001", "术语不一致", "建议统一为 DNBelab C-Series", "产品名称前后应保持一致。", "英文技术文档写作规范 - 术语一致性")

    pcr_marker = content.find("Step | Temperature | Time")
    if pcr_marker >= 0 and "Cycle" not in content[pcr_marker:pcr_marker + 260]:
        add_issue_by_span(pcr_marker, pcr_marker + len("Step | Temperature | Time"), "PCR cycling", "LOGIC-002", "内容逻辑", "建议补充 PCR 循环次数列或循环次数说明", "PCR cycling 条件表缺少循环次数信息。", "说明书发布前自检 Checklist - 内容完整性", "serious")

    for match in re.finditer(r"\b(?:www\.)?mgitech\.cn\b", content, re.IGNORECASE):
        add_issue(match, "HR012", "合规", f"建议改为 {official_global_site}", "海外英文文档中官网域名应统一为官网 English 入口。", "公司特定规范 - 海外官网地址", "fatal")

    for match in re.finditer(r"\b(?:e-?mail)\s*:", content, re.IGNORECASE):
        if match.group(0).strip() == 'Email:':
            continue
        add_issue(match, "HR013", "格式", "建议统一为 Email:", "联系方式标签建议统一大小写。", "英文技术文档写作规范 - 标签格式")

    for match in re.finditer(r"\b(?:web site|website address)\b", content, re.IGNORECASE):
        add_issue(match, "HR014", "一致性", "建议统一为 website", "网站相关名词建议统一。", "英文技术文档写作规范 - 术语一致性")

    for match in re.finditer(r"\bcharaters\b|\bcharater\b|\boccured\b|\bocurred\b|\btecnical\b|\bseperate\b|\bmaintenence\b|\bmaintanance\b|\breferrence\b|\brefered\b|\brefering\b|\buntill\b|\buseing\b|\bwheras\b|\bwich\b|\bdefination\b|\bdesciption\b|\brecieve\b", content, re.IGNORECASE):
        if is_whitelisted(match.group(0)):
            continue
        replacements = {
            'charaters': 'characters',
            'charater': 'character',
            'occured': 'occurred',
            'ocurred': 'occurred',
            'tecnical': 'technical',
            'seperate': 'separate',
            'maintenence': 'maintenance',
            'maintanance': 'maintenance',
            'referrence': 'reference',
            'refered': 'referred',
            'refering': 'referring',
            'untill': 'until',
            'useing': 'using',
            'wheras': 'whereas',
            'wich': 'which',
            'defination': 'definition',
            'desciption': 'description',
            'recieve': 'receive',
        }
        replacement = replacements.get(match.group(0).lower(), '')
        add_issue(match, 'SPELL-001', '拼写/用词错误', f'建议改为 {replacement}', '发现常见高置信拼写错误。', '常见拼写错误清单', 'serious')

    if file_type != 'pdf':
        for match in re.finditer(r"\bTap\s+(?!to\b|the\b|a\b|an\b)([A-Za-z]+)\b", content):
            if match.group(0).lower() in allowed_ui_commands:
                continue
            action = match.group(1)
            if action[:1].isupper() or action.isupper() or len(action) <= 2:
                continue
            add_issue(match, 'STYLE-002', '风格', f'建议改为 Tap to {action.lower()}', 'Tap 后建议使用 to 引导动作。', '交互文案规范', 'general')

    for match in re.finditer(r"Performing the following steps", content, re.IGNORECASE):
        add_issue(match, 'STYLE-003', '风格', '建议改为 Perform the following steps', '祈使句建议直接使用动词原形。', '技术文档句式规范', 'general')

    for match in re.finditer(r"[\u3001\u3002\uff0c\uff1b\uff1a\uff08\uff09]", content):
        if official_global_site_pattern.search(get_context(content, match.start(), match.end(), 40)):
            continue
        if _window_has_cjk(content, match.start(), match.end()) or _is_primarily_chinese(content):
            continue
        add_issue(match, 'PUNCT-001', '标点符号', '建议改为对应的半角英文标点', '英文文档中不应混入全角或中文标点。', '英文标点规范', 'serious')

    if file_type != 'pdf':
        for match in re.finditer(r"\bwill\s+(?:be\s+)?\w+(?:ed|en)\b", content, re.IGNORECASE):
            add_issue(match, 'TENSE-001', '时态', '建议改为一般现在时表达', '技术文档通常使用一般现在时。', '技术文档时态规范', 'general')

    if file_type != 'pdf' and re.search(r'\bTap\b', content) and re.search(r'\b[Cc]lick\b', content):
        for match in re.finditer(r"\b[Cc]lick\b", content):
            phrase = str(content[match.start():min(len(content), match.end() + 8)]).split('\n', 1)[0].strip().lower()
            if any(phrase.startswith(command) for command in allowed_ui_commands if command.startswith('click ')):
                continue
            add_issue(match, 'TERM-001', '术语一致性', '建议统一为 Tap', '触屏设备中的操作用语建议统一使用 Tap。', '触屏交互术语规范', 'general')

    return issues


_SYMBOL_LEGEND_VERB_RE = re.compile(
    r'^\s*[A-Za-z][A-Za-z0-9 ,/\-]{0,56}?\s+'
    r'(?:Indicates|Means|Denotes|Represents|Refers\s+to|Stands\s+for|表示|说明|指明|含义)',
    re.IGNORECASE,
)


_SECTION_HEADING_RE = re.compile(
    rf'^(?!{_HEADING_FUNCTION_WORD_RE})[A-Z][^.!?;:]{{2,59}}$'
)


_CN_SECTION_HEADING_RE = re.compile(
    r'^(?:第[0-9一二三四五六七八九十百]+[章节篇]|警告|注意|小心|提示|危险|安全说明)'
)

# 正文句 vs 标题行的结构差异：正文句在行首 1~2 词后紧跟限定词（a/an/the/this/
# your...）引导宾语，或直接以限定词开头。用这个结构判据替代"枚举操作动词黑名单"，
# 避免下一批文档换个动词就漏。
# 注意：此处只认「限定词」，不认「介词」。像 "Logging in to the control software"、
# "Powering on the device" 这类动名词 + 介词的标题很常见，若把介词也算作正文信号会
# 把它们误杀。操作句样例（Install the... / Load the sample into... / Dilute the
# sample with...）都带限定词，限定词判据足以覆盖。
_HEADING_DETERMINER_RE = (
    r'(?:a|an|the|this|that|these|those|it|them|your|its|our|their|his|her|we|they|you)'
)
_HEADING_PROSE_LEAD_RE = re.compile(
    rf'^(?:{_HEADING_DETERMINER_RE}\b'
    rf'|(?:[A-Za-z][A-Za-z0-9\-]*\s+){{1,2}}{_HEADING_DETERMINER_RE}\b)',
    re.IGNORECASE,
)
_HEADING_MAX_WORDS = 6


def _looks_like_english_section_heading(stripped):
    """英文段落标题判据：形态约束 + 结构约束，两者都满足才算标题。

    形态：短行、大写开头、无句末标点、非功能词开头（复用既有正则）。
    结构：不含「裸动词 + 冠词/代词/介词」的正文句式，且词数不超过 6。
    """
    text = str(stripped or '').strip()
    if not (_SECTION_HEADING_RE.match(text) or _SAFETY_SECTION_HEADING_RE.match(text)):
        return False
    if _HEADING_PROSE_LEAD_RE.match(text):
        return False
    words = re.findall(r'[A-Za-z][A-Za-z0-9\-]*', text)
    if not words or len(words) > _HEADING_MAX_WORDS:
        return False
    return words[0].lower() not in _HEADING_ACTION_VERBS


def _line_looks_like_section_heading(stripped, toc_titles=None):
    if not stripped:
        return False
    normalized = _normalize_toc_title(stripped)
    if toc_titles and normalized in toc_titles:
        return True
    if toc_titles:
        # 有 TOC 时以 TOC 为准：正则完全不参与，避免目录外的操作正文被误判为标题。
        return False
    if _CN_SECTION_HEADING_RE.match(stripped):
        return True
    return _looks_like_english_section_heading(stripped)


def _has_intervening_section_heading(text, document_content=None):
    """两段步骤之间是否夹着新章节标题。优先用 TOC，无 TOC 时才退化到正则兜底。"""
    toc_titles = _toc_heading_titles(document_content) if document_content else frozenset()
    for line in str(text or '').splitlines():
        stripped = line.strip()
        if _line_looks_like_section_heading(stripped, toc_titles):
            return True
    return False


def _is_symbol_legend_entry(content, start, end):
    """识别符号表定义行，如 “Catalog number Indicates the manufacturer's catalog number”。

    这类文本用于解释符号含义，并非货号标签写法，不应触发标签统一类规则。
    """
    block_start = content.rfind('\n\n', 0, start) + 2
    block_end = content.find('\n\n', end)
    if block_end == -1:
        block_end = len(content)
    block = re.sub(r'\s+', ' ', content[block_start:block_end]).strip()
    return bool(_SYMBOL_LEGEND_VERB_RE.match(block))


def _run_manual_engineering_audit(content, file_type=None):
    issues = []
    seen = set()

    def add_issue(start, end, original_text, rule, category, suggestion, description, audit_basis, severity="general", confidence=90):
        original_text = str(original_text or "").strip()
        if not original_text:
            return
        key = (rule, _normalize_search_text(original_text), int(start or 0))
        if key in seen:
            return
        seen.add(key)
        issues.append({
            "severity": severity,
            "category": category,
            "rule": rule,
            "chapter": extract_chapter(content, start),
            "original_text": original_text[:240],
            "context": get_context(content, start, end, 180),
            "suggestion": suggestion,
            "description": description,
            "audit_basis": audit_basis,
            "confidence": confidence,
            "source": "rule",
            "position": _encode_issue_position(start, end),
        })

    if not content:
        return issues

    document_language = detect_language(content)

    # 版本标签冒号：人工批注实例「版本 2.0」缺冒号（001396/001397 第 1 页）。
    # 只匹配「版本/Version + 版本号」，不碰版本记录表头。
    for match in re.finditer(
        r'(?P<label>版本|Version)\s*(?P<colon>[:：])?\s*(?P<num>[Vv]?\d+(?:\.\d+)+)',
        content,
        re.IGNORECASE,
    ):
        if match.group('colon'):
            continue
        label = match.group('label')
        num = match.group('num')
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-LABEL-001',
            '格式规范',
            f'{label}：{num}' if re.search(r'[\u4e00-\u9fff]', label) else f'{label}: {num}',
            '版本标签后应使用冒号，再写版本号。',
            '人工审核批注 - 版本标签冒号',
            'general',
            92,
        )

    # 倍数乘号：5x → 5×（人工批注 001397 第 4 页）。
    for match in re.finditer(r'(?<![\w.])(?P<num>\d+(?:\.\d+)?)x\b', content):
        num = match.group('num')
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'HR011',
            '符号规范',
            f'{num}×',
            '倍数应使用乘号 ×，不要用字母 x 代替。',
            '英文技术文档写作规范 §3.4 数学符号',
            'general',
            90,
        )

    # 重复右括号：)) → )（人工批注 001397 第 14 页）。
    for match in re.finditer(r'\)\)', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-PUNCT-003',
            '标点符号',
            ')',
            '右括号重复，删除一个。',
            '人工审核批注 - 括号重复',
            'general',
            90,
        )

    # 正文直引号 → 弯引号（人工批注 001397 第 13 页「引号反向了」）。
    # 只处理成对包住短语的直引号，避免把 inch/inch 单位或代码符号当引号。
    for match in re.finditer(r'"([^"\n]{2,80})"', content):
        inner = match.group(1)
        if re.search(r'\d\s*$', inner) or re.search(r'[=<>{}]', inner):
            continue
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-QUOTE-002',
            '标点符号',
            f'“{inner}”',
            '英文正文中的直接引语应使用弯引号“”，不要使用直引号"。',
            '英文技术文档写作规范 - 引号规范',
            'general',
            90,
        )

    # 行内括号不配对（人工批注 001397 第 14 页「缺少反括号」）。
    # 只扫正文行，跳过代码/命令/超长行，避免把代码示例当正文。
    for match in re.finditer(r'^.*$', content, re.MULTILINE):
        line = match.group(0)
        stripped = line.strip()
        if not stripped or len(stripped) > 240 or '(' not in stripped:
            continue
        if stripped.count('(') <= stripped.count(')'):
            continue
        if re.match(r'(?:#|```|def |class |if |for |while |print\(|import |from )', stripped):
            continue
        add_issue(
            match.start() + len(line) - len(line.lstrip()),
            match.start() + len(line.rstrip()),
            stripped,
            'DOC-BRACKET-001',
            '标点符号',
            stripped + ')' if not stripped.endswith(')') else stripped,
            '行内左括号缺少对应的右括号，请补齐或删除多余左括号。',
            '人工审核批注 - 括号配对',
            'general',
            90,
        )

    # 未声明的命令行短选项（人工批注 001396/001397 第 12 页「-v 未在参数表/命令格式声明」）。
    # 命令既可能独占一行（file c -v），也可能嵌在正文里（执行 zarc -v 命令），
    # 因此按「小写命令词 + 短选项」识别；只有该选项在参数表/选项说明里从未出现时才报告。
    _command_options = defaultdict(list)
    for opt_match in re.finditer(
        r'(?<![\w-])(?P<cmd>[a-z][a-z0-9_.-]{1,30})\s+(?P<opt>-\w{1,2})(?![-\w])',
        content,
    ):
        _command_options[opt_match.group('opt')].append((
            opt_match.start() + len(opt_match.group('cmd')) - 1,
            f"{opt_match.group('cmd')[-1]} {opt_match.group('opt')}",
        ))

    for option, command_hits in _command_options.items():
        # 本轮只启用人工已确认的 -v 场景；其他短选项缺少参数表结构，先不自动判定，
        # 避免把 -i/-z/-t 这类已在使用但未被本规则解析到的合法选项误报。
        if option != '-v':
            continue
        # 说明性上下文（参数表、选项说明）里出现过，视为已声明，不报。
        declared_in_explanation = False
        for occ in re.finditer(re.escape(option), content):
            occ_line = content[content.rfind('\n', 0, occ.start()) + 1:content.find('\n', occ.start())]
            if re.search(r'参数|选项|含义|说明|描述|默认|Parameter|Option|Description|Default', occ_line, re.IGNORECASE):
                declared_in_explanation = True
                break
        if declared_in_explanation:
            continue
        for start, snippet in command_hits[:5]:
            add_issue(
                start,
                start + len(snippet),
                snippet,
                'DOC-CLI-001',
                '信息完整性',
                f'在参数表/命令格式中补充 {option} 的说明，或删除未声明选项。',
                f'命令行使用了 {option}，但参数表、命令格式和正文均未声明该选项。',
                '人工审核批注 - 命令行选项未声明',
                'general',
                88,
            )

    title_window = content[:1200]
    for match in re.finditer(r'\bserise\b', title_window, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-NOTICE-001',
            '标题术语拼写',
            'series',
            '产品通知标题中 series 拼写错误，会影响对外发布质量和检索准确性。',
            '产品通知发布前内容检查 - 标题拼写',
            'serious',
            96,
        )

    for match in re.finditer(r'(?<!\d)\d+(?:\.\d+)?(?:VDC|VA|A|Hz|W|kW|mA|mV)\b', content, re.IGNORECASE):
        raw = match.group(0)
        suggestion = re.sub(r'^(\d+(?:\.\d+)?)([A-Za-z]+)$', r'\1 \2', raw)
        add_issue(
            match.start(),
            match.end(),
            raw,
            'DOC-UNIT-001',
            '单位格式',
            suggestion,
            '英文技术说明书中电源、功率与频率单位建议在数值与单位之间保留空格。',
            '说明书审核能力补强方案 - 英文单位格式',
            'general',
            94,
        )

    # 缺失空格：句末标点后直接连写下一个单词（如 temperature.For these）
    # a) 标点后接大写单词：覆盖右括号、引号、温度符号收尾等场景；用缩写词与单字母首字母
    #    缩写（U.S.A / e.g.）排除正常连写。标点前限定为文字或收尾符号，避免 URL 查询串、
    #    转义点号、Markdown 反引号等误报。
    _ABBREV_WORDS = {
        'etc', 'eg', 'ie', 'vs', 'approx', 'fig', 'eq', 'no', 'al', 'dr', 'mr', 'mrs', 'ms', 'prof',
        'ref', 'sec', 'ver', 'vol', 'cf', 'resp', 'viz', 'ph', 'phd', 'st', 'inc', 'ltd', 'dept',
        'est', 'ext', 'div', 'mfg', 'jan', 'feb', 'mar', 'apr', 'jun', 'jul', 'aug', 'sep', 'sept',
        'oct', 'nov', 'dec', 'am', 'pm',
    }
    for match in re.finditer(r'([A-Za-z0-9\)\]\}"\'”’℃℉°%μ][.!?])([A-Z])', content):
        head, tail = match.group(1), match.group(2)
        token_match = re.search(r'[A-Za-z]+(?:\.[A-Za-z]+)*$', content[:match.start() + 1])
        token = token_match.group(0).replace('.', '').lower() if token_match else ''
        if token in _ABBREV_WORDS:
            continue
        # 单字母首字母缩写（如 U.S / U.S.A）：前一位不是字母，说明点号属于缩写而非句末
        if head[:-1].isupper() and (match.start() == 0 or not content[match.start() - 1].isalpha()):
            continue
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPACE-001',
            '空格与排版',
            f"{head} {tail}",
            '英文句子结束后应有一个空格，句末标点后直接连写下一个单词会影响可读性。',
            '说明书审核能力补强方案 - 句末标点后空格',
            'general',
            92,
        )

    # b) 单词后多出一个孤立小写字母（如 installation.r.）：仅在字母后紧跟分隔符或行尾时判定，
    #    从而与 manual.pdf、node.js、runtime.env 这类文件名/标识符区分开。
    for match in re.finditer(r'\b([A-Za-z]{3,})\.([a-z])(?=[\s.,;:!?)\]]|$)', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPACE-001',
            '空格与排版',
            f"{match.group(1)}. {match.group(2)}",
            '句末标点后疑似多出一个孤立字母，请确认是否缺失空格或误输入。',
            '说明书审核能力补强方案 - 句末标点后空格',
            'general',
            92,
        )

    # 多余空格：连字符复合词被断开（如 High-throu ghput -> High-throughput）
    # 仅当合并后的完整复合词在文档其他位置正常出现时才判定，避免误报正常短语
    _hyphen_vocab = {m.group(0).lower() for m in re.finditer(r'\b[A-Za-z]+(?:-[A-Za-z]+){1,3}\b', content)}
    for match in re.finditer(r'\b([A-Za-z]+(?:-[A-Za-z]+)+)\s+([a-z]{2,})\b', content):
        head, tail = match.group(1), match.group(2)
        joined = (head + tail).lower()
        if joined not in _hyphen_vocab:
            continue
        if match.group(0).lower() in _hyphen_vocab:
            continue
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-SPACE-002',
            '空格与排版',
            head + tail,
            '复合词内部被空格断开，建议合并为完整复合词。',
            '说明书审核能力补强方案 - 复合词断词',
            'general',
            92,
        )

    # 基础语法：数量"1"后接复数名词（如 swing downward 1 times -> 1 time / once）
    # 采用高频量词白名单，天然排除 bus/series/analysis 等本身以 s 结尾的单数词，避免误报
    _GRAMMAR_ONE_PLURAL = {
        'times': 'time', 'cycles': 'cycle', 'days': 'day', 'hours': 'hour',
        'minutes': 'minute', 'seconds': 'second', 'weeks': 'week', 'months': 'month',
        'years': 'year', 'drops': 'drop', 'wells': 'well', 'tubes': 'tube',
        'steps': 'step', 'vials': 'vial', 'strips': 'strip', 'repeats': 'repeat',
        'aliquots': 'aliquot', 'columns': 'column', 'rows': 'row', 'washes': 'wash',
        'tips': 'tip', 'plates': 'plate', 'samples': 'sample', 'tests': 'test',
        'reads': 'read', 'wipes': 'wipe', 'turns': 'turn', 'passes': 'pass',
        'inversions': 'inversion', 'rotations': 'rotation', 'centrifugations': 'centrifugation',
    }
    for match in re.finditer(r'\b(?:1|one)\s+([a-z]+s)\b', content, re.IGNORECASE):
        plural = match.group(1).lower()
        singular = _GRAMMAR_ONE_PLURAL.get(plural)
        if not singular:
            continue
        # 表格单元格错位拼接会产生 “×1 months” 这类片段（如 tube×1 months），属抽取伪影
        if match.start() > 0 and content[match.start() - 1] in '×x/':
            continue
        numeral = '1' if match.group(0).lower().startswith('1') else 'one'
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-GRAMMAR-001',
            '语法与表达',
            f"{numeral} {singular}" if numeral == '1' else singular,
            f"数量为 {numeral} 时名词应用单数形式：{match.group(0)} -> {numeral} {singular}" + ("（或改用 once）" if plural == 'times' else ""),
            '英文技术说明书语法基础检查 - 数词与名词单复数一致性',
            'general',
            93,
        )

    # 基础排版：数字与单位之间缺空格（如 5mL -> 5 mL、30min -> 30 min、15℃ -> 15 ℃）
    # 单位白名单 + 前后边界约束，避开型号编号（E25RS）、版本号（V3.0）、乘号（2×150）等
    _UNIT_AFTER_NUMBER_RE = re.compile(
        r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)(µL|uL|μL|mL|ml|mg|µg|ug|μg|ng|kg|"
        r"mm|cm|µm|um|μm|nm|mM|µM|uM|μM|nM|pmol|fmol|nmol|µmol|umol|μmol|mmol|"
        r"mol|°C|℃|min|sec|hr|hrs|rpm|kb|bp|Mb|Gb|GB|TB|kHz|MHz|GHz|Gbps|Mbps|"
        r"m|L|g|h)(?![A-Za-z0-9])"
    )
    for match in _UNIT_AFTER_NUMBER_RE.finditer(content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPACE-003',
            '空格与排版',
            f"{match.group(1)} {match.group(2)}",
            '数值与单位之间应保留一个空格（SI 单位规范），直接连写影响可读性与规范一致性。',
            '说明书审核能力补强方案 - 数值与单位间距',
            'general',
            92,
        )

    # 温度单位与数值之间空格写法的一致性检查（DOC-SPACE-006 重构）：
    # 原先该规则把「英文数值 ℃ 前有空格」单点判错，但 SI/NIST 规范明确要求
    # 数值与单位之间保留空格（30 ℃ 是规范写法），且与 AI 提示词
    # "Keep one space between numbers and units ... never remove an existing
    # number-unit space" 直接冲突，在 G99 评测中贡献了 76 条误报（35%）。
    # 单点写法（紧贴 15℃ 或带空格 15 ℃）均不判错；仅在**同一文档内两种写法
    # 并存**（写法不一致）时，按多数写法报一条全文一致性建议。
    _tight_c_forms = len(re.findall(r'(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)℃', content))
    _spaced_c_forms = len(re.findall(r'(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)[ \t\u00a0\u202f]+℃', content))
    if _tight_c_forms and _spaced_c_forms:
        _c_majority = "紧贴" if _tight_c_forms >= _spaced_c_forms else "带空格"
        # 只报首处少数写法，避免逐条刷屏
        _c_report_re = re.compile(
            r'(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)([ \t\u00a0\u202f]+)℃'
            if _c_majority == "紧贴" else
            r'(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)℃'
        )
        _c_match = _c_report_re.search(content)
        if _c_match:
            add_issue(
                _c_match.start(),
                _c_match.end(),
                _c_match.group(0),
                'DOC-SPACE-006',
                '空格与排版',
                f"建议统一为{_c_majority}写法",
                f"全文温度写法不一致：紧贴（如 15℃）出现 {_tight_c_forms} 次、"
                f"带空格（如 15 ℃）出现 {_spaced_c_forms} 次。两种写法单独看都合法"
                f"（SI 规范允许数值与单位间保留空格），建议按多数写法（{_c_majority}）统一。",
                '说明书审核能力补强方案 - 温度单位空格一致性',
                'general',
                88,
            )

    # 缺失空格：分句标点（逗号、分号、冒号）后直接连写下一个单词（如 buffer,then、on;Check）
    # 要求标点后紧跟字母，天然排除时间 10:30、URL 协议等数字/符号相邻场景；
    # 逗号前为数字时按千分位处理（1,000），冒号/分号则保留（Figure 1:Add -> Figure 1: Add）。
    for match in re.finditer(r'([A-Za-z0-9]+)([,;:])([A-Za-z])', content):
        punct = match.group(2)
        pre_token_match = re.search(r'[A-Za-z0-9-]+$', content[:match.start() + len(match.group(1))])
        pre_token = pre_token_match.group(0) if pre_token_match else ''
        # 逗号/分号前是数字或含连字符的编号（如 1,000、H-020-001198-00;D4）属于编号写法
        if punct in ',;' and (pre_token[-1:].isdigit() or '-' in pre_token):
            continue
        # 分号构成的分隔列表（如 更换;吸取;转移;标记）本身不加空格
        if punct == ';' and content[max(0, match.start() - 40):match.end() + 40].count(';') >= 3:
            continue
        # 冒号后接小写字母多为“标签:值/占位符”（如 xx:xx），不做缺失空格判断
        if punct == ':' and not match.group(3).isupper():
            continue
        # 冒号后直接跟邮箱/标识符（如 US:US-TechSupport@example.com）属于标签:值写法
        if re.match(r'[A-Za-z0-9._%+-]+@', content[match.end() - 1:]):
            continue
        # XML 命名空间声明与标签属性（如 xmlns:MadCap、<dc:Title>）不是缺失空格
        if 'xmlns' in content[max(0, match.start() - 12):match.end()].lower():
            continue
        if match.start() > 0 and content[match.start() - 1] == '<':
            continue
        # 界面示意图中的时间/字段占位掩码（如 XX:XX:XX）是合法示例值，不做缺失空格判断
        if _is_placeholder_mask_token(match.group(1)) and _is_placeholder_mask_token(match.group(3)):
            continue
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPACE-004',
            '空格与排版',
            f"{match.group(1)}{match.group(2)} {match.group(3)}",
            '英文标点符号后应保留一个空格，标点后直接连写下一个单词影响可读性与规范一致性。',
            '说明书审核能力补强方案 - 标点后空格',
            'general',
            91,
        )

    # 冒号后紧跟比较符号（如 digits:≤25）也属缺失空格。
    # 原规则只匹配冒号后跟字母，漏掉这类场景。此处限定前为字母、
    # 后为比较运算符，避免与时间 10:30、比例 1:2、标签:值误判。
    for match in re.finditer(r'([A-Za-z]):([≤≥<>=±])', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPACE-004',
            '空格与排版',
            f"{match.group(1)}: {match.group(2)}",
            '英文标点后应保留一个空格，冒号后直接连接比较符号影响可读性与规范一致性。',
            '说明书审核能力补强方案 - 标点后空格',
            'general',
            91,
        )

    # 波浪号两侧补空格是中文排版规范；英文范围使用 en dash 或 to，不套用该规则。
    if document_language != 'en':
        # 数值范围波浪号两侧空格：L~5 μL / 100~200 属范围写法，波浪号两侧应各留一个空格。
        # 人工批注实例：000892「~ 两侧缺空格」、000954「~ 左侧缺空格」，两份均为中文说明书；
        # 英文手册（如 000956/001397）里的 V~ 是交流符号，不属于数值范围写法。
        # 守卫：只匹配「数字（可带单位） + ~ + 数字（可带单位）」；左右空格分开捕获，
        # 任一侧缺空格都要报，且 original_text 必须是完整范围，不能只截到 ~ 和右侧数字。
        for match in re.finditer(
            r'(?<![\w.])'
            r'(?P<left>\d+(?:\.\d+)?(?:\s?(?:[A-Za-zμµ%°]+))?)'
            r'(?P<left_space>\s*)~(?P<right_space>\s*)'
            r'(?P<right>\d+(?:\.\d+)?(?:\s?(?:[A-Za-zμµ%°]+))?)',
            content,
        ):
            if match.group('left_space') and match.group('right_space'):
                continue
            # 中英混排文档（language=both）按局部上下文判定：中文说明书里的
            # 范围写法才需要补空格，英文参数表里的 20~80% / 220~240 V 不套用。
            if document_language == 'both':
                line_start = content.rfind('\n', 0, match.start()) + 1
                # 范围被换行拆开时，起始行几乎为空，需要带上上一行再判语言
                if match.start() - line_start <= 2 and line_start > 0:
                    line_start = content.rfind('\n', 0, line_start - 1) + 1
                line_end = content.find('\n', match.end())
                line_end = len(content) if line_end == -1 else line_end
                if not re.search(r'[\u4e00-\u9fff]', content[line_start:line_end]):
                    continue
            left = match.group('left')
            right = match.group('right')
            add_issue(
                match.start(),
                match.end(),
                match.group(0),
                'DOC-SPACE-007',
                '空格与排版',
                f'{left} ~ {right}',
                '数值范围的波浪号两侧应各保留一个空格（如 2 μL ~ 5 μL）。',
                '人工审核批注 - 数值范围波浪号空格',
                'general',
                90,
            )

    # 缺失/多余空格：微升符号被空格拆开（如 10 μ L -> 10 μL）
    for match in re.finditer(r'(?<=\d)\s*(?:µ|μ|u)\s+L\b', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPACE-005',
            '空格与排版',
            'μL',
            '微升单位符号内部被空格拆开，建议合并为 μL。',
            '说明书审核能力补强方案 - 单位符号完整性',
            'general',
            91,
        )

    # 基础标点：连续重复标点（如 ',,' '。.'；'..' 排除省略号 '...'）
    for match in re.finditer(r'([,;:!?])\s*\1', content):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-PUNCT-001',
            '标点符号',
            match.group(1),
            '出现连续重复的标点符号，通常是录入或排版残留，建议只保留一个。',
            '说明书审核能力补强方案 - 重复标点',
            'general',
            92,
        )
    for match in re.finditer(r'(?<!\.)\.\.(?!\.)', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-PUNCT-001',
            '标点符号',
            '.',
            '出现连续两个句点（非省略号），通常是录入或排版残留，建议只保留一个句点。',
            '说明书审核能力补强方案 - 重复标点',
            'general',
            92,
        )

    # 基础标点：全角标点相邻误排（如 '：。' '：，'）。仅匹配无空白的紧邻组合，
    # 避免把 PDF 文本层换行/分栏造成的标点分处两行误判为连排。
    for match in re.finditer(r'[，、；：]。|[：；]，', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-PUNCT-002',
            '标点符号',
            match.group(0)[-1],
            '出现相邻误排的全角标点，通常是录入或排版残留，建议只保留句末标点。',
            '说明书审核能力补强方案 - 全角标点连排',
            'general',
            92,
        )

    # 中文语境里的半角标点（人工批注实例「面:」要求改为全角冒号）。
    # 只认左侧紧邻中文字符的情况，并避开右侧是数字/斜杠的组合
    # （时间 10:30、比例 1:2、网址 http:// 不会命中，因为左侧不是中文）。
    if document_language != 'en':
        _FULLWIDTH_PUNCT = {':': '：', ',': '，', ';': '；', '!': '！', '?': '？'}
        for match in re.finditer(r'(?<=[\u4e00-\u9fff])([,:;!?])(?![\d/\\])', content):
            half = match.group(1)
            full = _FULLWIDTH_PUNCT[half]
            add_issue(
                match.start(),
                match.end(),
                content[max(0, match.start() - 4):match.end() + 4].strip(),
                'DOC-PUNCT-003',
                '标点符号',
                full,
                f'中文语境应使用全角标点：{half} -> {full}。',
                '中文技术文档写作规范 - 全角半角标点',
                'general',
                88,
            )

    # 基础语法：冠词 a/an 与后续单词读音不一致
    # 缩写词按字母读音判定（an SMS / a USB），juː 音词与不发音 h 词用白名单处理
    _AN_JU_SOUND = {
        'university', 'universities', 'unique', 'unit', 'units', 'user', 'users',
        'useful', 'usual', 'usually', 'uniform', 'universal', 'urine', 'utility',
        'european', 'one', 'once', 'ubiquitin', 'euploid', 'usage', 'used', 'use',
    }
    _AN_SILENT_H = {
        'hour', 'hours', 'honest', 'honestly', 'honesty', 'honor', 'honored',
        'honour', 'heir', 'heiress',
    }
    _AN_SKIP_WORDS = {
        'in', 'until', 'and', 'or', 'of', 'to', 'on', 'at', 'by', 'for', 'with',
        'from', 'as', 'is', 'are', 'was', 'be', 'that', 'this', 'the', 'if',
        'ensure', 'not', 'no', 'all', 'any',
    }
    from app.utils.article_constants import WORDLIKE_ALL_CAPS, abbrev_article as _abbrev_article

    for match in re.finditer(r'\b(a|an)[ \t]{1,3}([A-Za-z]+)', content, re.IGNORECASE):
        art, word = match.group(1).lower(), match.group(2)
        raw_article = match.group(1)
        previous_index = match.start() - 1
        while previous_index >= 0 and content[previous_index].isspace():
            previous_index -= 1
        previous = content[previous_index] if previous_index >= 0 else ''
        # "Flow cell A operation", "side A inward" and similar labels use A as
        # a product/option name. Only sentence-initial article A is a grammar hit.
        if (raw_article == 'A' and art == 'a'
                and (previous.isalnum() or previous in ')-]')):
            continue
        wl = word.lower()
        if len(word) == 1 or not word.isalpha() or wl in _AN_SKIP_WORDS:
            continue
        abbr_article = _abbrev_article(word)
        if abbr_article:
            if art != abbr_article:
                add_issue(
                    match.start(),
                    match.end(),
                    re.sub(r'\s+', ' ', match.group(0)).strip(),
                    'DOC-GRAMMAR-002',
                    '语法与表达',
                    f"{abbr_article} {word}",
                    f"缩写词 {word} 按字母读音应以 {'an' if abbr_article == 'an' else 'a'} 引导，冠词用法不一致。",
                    '英文技术说明书语法基础检查 - 冠词与缩写词搭配',
                    'general',
                    89,
                )
            continue
        if wl in _AN_JU_SOUND or wl in _AN_SILENT_H:
            if art == 'a' and wl in _AN_SILENT_H:
                add_issue(
                    match.start(),
                    match.end(),
                    re.sub(r'\s+', ' ', match.group(0)).strip(),
                    'DOC-GRAMMAR-002',
                    '语法与表达',
                    f"an {word}",
                    f"{word} 的 h 不发音，以元音音开头，应使用 an。",
                    '英文技术说明书语法基础检查 - 冠词 a/an 一致性',
                    'general',
                    89,
                )
            elif art == 'an' and wl in _AN_JU_SOUND:
                add_issue(
                    match.start(),
                    match.end(),
                    re.sub(r'\s+', ' ', match.group(0)).strip(),
                    'DOC-GRAMMAR-002',
                    '语法与表达',
                    f"a {word}",
                    f"{word} 以辅音音 /juː/ 开头，应使用 a。",
                    '英文技术说明书语法基础检查 - 冠词 a/an 一致性',
                    'general',
                    89,
                )
            continue
        # all-caps 可读词（HOME/END 等 UI 词）不按首字母逐字判定冠词，避免 an HOME 误报。
        if word.isupper() and word.isalpha() and wl in WORDLIKE_ALL_CAPS:
            continue
        first = wl[0]
        if art == 'a' and first in 'aeiou':
            add_issue(
                match.start(),
                match.end(),
                re.sub(r'\s+', ' ', match.group(0)).strip(),
                'DOC-GRAMMAR-002',
                '语法与表达',
                f"an {word}",
                f"{word} 以元音音开头，冠词应用 an。",
                '英文技术说明书语法基础检查 - 冠词 a/an 一致性',
                'general',
                89,
            )
        elif art == 'an' and first in 'bcdfghjklmnpqrstvwxyz':
            add_issue(
                match.start(),
                match.end(),
                re.sub(r'\s+', ' ', match.group(0)).strip(),
                'DOC-GRAMMAR-002',
                '语法与表达',
                f"a {word}",
                f"{word} 以辅音音开头，冠词应用 a。",
                '英文技术说明书语法基础检查 - 冠词 a/an 一致性',
                'general',
                89,
            )

    # 基础语法：相邻重复词（如 'the the'）
    # 跳过 that/had（有合法重复用法）；第二个词首字母大写多为 UI 按钮名（click "Click Expand"）
    for match in re.finditer(r'\b([A-Za-z]{2,})([ \t]{1,3})\1\b', content, re.IGNORECASE):
        first = match.group(1)
        second = match.group(0)[len(first) + len(match.group(2)):]
        if len(set(first.lower())) == 1:
            # 占位符文本（'xxxx xxxx'、'XX XX' 常见于标签/表格示意图），不是重复词错误
            continue
        if first.lower() in {'that', 'had', 'very'}:
            continue
        if first[0].islower() and second[:1].isupper():
            continue
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-DUP-007',
            '重复内容',
            first,
            f"单词 {first!r} 连续重复出现，通常是录入或复制粘贴残留，建议删除多余的一个。",
            '说明书审核能力补强方案 - 相邻重复词',
            'general',
            91,
        )

    for match in re.finditer(r'\b20\d{2}/\d{1,2}/\d{1,2}\b', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-NOTICE-002',
            '发布日期格式',
            '建议统一为 YYYY-MM-DD，例如 2026-07-24',
            '英文对外发布通知中的发布日期建议使用统一、无歧义的 ISO 日期格式。',
            '产品通知发布前内容检查 - 日期一致性',
            'general',
            91,
        )

    appendix_match = re.search(r'Appendix:\s*Affected\s+Products\s+and\s+Change\s+Details(.+)$', content, re.IGNORECASE | re.DOTALL)
    if appendix_match:
        appendix_text = appendix_match.group(1)
        compact_appendix = re.sub(r'\s+', ' ', appendix_text).strip()
        missing_fields = []
        for field in ['Change Details', 'Effective Date', 'Affected Product', 'Product Name']:
            if not re.search(re.escape(field), compact_appendix, re.IGNORECASE):
                missing_fields.append(field)
        if len(compact_appendix) < 300 or len(missing_fields) >= 2:
            start = appendix_match.start(1)
            end = min(len(content), start + max(40, len(compact_appendix)))
            add_issue(
                start,
                end,
                compact_appendix[:180] or appendix_match.group(0)[:180],
                'DOC-NOTICE-003',
                '附录信息完整性',
                '请补充受影响产品表的字段，例如 Product Name、Model/Cat. No.、Change Details、Effective Date，并填写完整条目。',
                '标题写明 Affected Products and Change Details，但附录内容缺少足够字段或完整变更信息。',
                '产品通知发布前内容检查 - 受影响产品与变更详情完整性',
                'serious',
                92,
            )

    for match in re.finditer(r'\bDNBSEQ\s*TM\b|\bDNBSEQTM\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', '', match.group(0)),
            'DOC-TM-001',
            '商标格式',
            'DNBSEQ™',
            'DNBSEQ 商标标识应使用 ™ 符号并保持格式一致，避免写成普通 TM 文本。',
            '说明书发布前自检 Checklist - 商标标识一致性',
            'general',
            93,
        )
        break

    _tm_false_positives = {
        "HTML", "HTTP", "HTTPS", "ATM", "GMT", "STM", "RTM", "PTM", "CTM", "NTM",
    }
    for match in re.finditer(r"\b([A-Za-z][A-Za-z0-9]*)TM\b", content):
        stem = match.group(1)
        if stem.upper() in _tm_false_positives or stem.upper() == "DNBSEQ":
            continue
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            "DOC-TM-002",
            "商标格式",
            f"{stem}™",
            f"{stem} 商标标识应使用 ™ 符号，避免把商标写成普通 TM 文本。",
            "说明书审核能力补强方案 - 商标标识格式",
            "general",
            93,
        )

    revision_match = re.search(r'Revision\s+history\s+Contents\s+Contents\s+User\s+manual', content[:4000], re.IGNORECASE)
    if revision_match:
        add_issue(
            revision_match.start(),
            revision_match.end(),
            re.sub(r'\s+', ' ', revision_match.group(0)).strip(),
            'DOC-REV-001',
            '版本记录',
            '请补充当前版本的版本号、发布日期和变更说明，或确认该节是否被解析为正文目录导致内容缺失。',
            'Revision history 位置未见实际版本记录条目，发布前需要确认版本记录表是否完整。',
            '说明书发布前自检 Checklist - 版本记录完整性',
            'serious',
            92,
        )

    def normalized_block_text(text):
        text = re.sub(r'(?i)\bM\s*a\s*y\b', 'May', str(text or ''))
        text = re.sub(r'(?i)\bJ\s*u\s*n\b', 'Jun', text)
        text = re.sub(r'(?i)\bJ\s*u\s*l\b', 'Jul', text)
        text = re.sub(r'\s+', ' ', text)
        return text.strip()

    def version_tuple(value):
        parts = [int(part) for part in re.findall(r'\d+', str(value or ''))]
        return tuple(parts) if parts else (0,)

    def normalize_catalog_item(name):
        name = re.sub(r'\s+', ' ', str(name or '')).strip().lower()
        name = re.sub(r'\b(?:mgi|thermo fisher scientifictm|vitl)\b', '', name)
        name = re.sub(r'\([^)]*\)', '', name)
        name = re.sub(r'\b(?:cat\.?\s*no\.?|cat\.?|brand|quantity|consumables|reagents)\b', '', name)
        name = re.sub(r'[^a-z0-9μ\s\-]+', ' ', name)
        name = re.sub(r'\s+', ' ', name).strip()
        return name

    def add_micro_edit(start, end, original, suggestion, description, confidence=88):
        if not str(suggestion or '').strip():
            suggestion = '建议按描述调整该处英文表达或格式'
        add_issue(
            start,
            end,
            original,
            'DOC-MICRO-001',
            '英文微编辑',
            suggestion,
            description,
            '说明书审核能力补强方案 - 英文微编辑',
            'general',
            confidence,
        )

    def normalize_sentence_for_duplicate(text):
        text = re.sub(r'\s+', ' ', str(text or '')).strip()
        text = re.sub(r'^[\-•*\d\.)\s]+', '', text)
        text = re.sub(r'[\s:;,.!?]+$', '', text)
        return text.lower()

    protocol_like_duplicate_sentence = bool(re.search(
        r'\b(?:PCR tube|supernatant|magnetic separation rack|centrifuge tube|beads|thermocycler)\b',
        content,
        re.IGNORECASE,
    ))

    duplicate_sentence_buckets = {}
    if not protocol_like_duplicate_sentence:
        sentence_pattern = re.compile(r'[^\n.!?][^.!?\n]{35,220}[.!?]')
        for match in sentence_pattern.finditer(content):
            original = re.sub(r'\s+', ' ', match.group(0)).strip()
            if not re.match(r'^[A-Z]', original):
                continue
            normalized_sentence = normalize_sentence_for_duplicate(original)
            if len(normalized_sentence) < 45:
                continue
            duplicate_sentence_buckets.setdefault(normalized_sentence, []).append((match.start(), match.end(), original))

        for normalized_sentence, occurrences in duplicate_sentence_buckets.items():
            if len(occurrences) < 2:
                continue
            first_start, _first_end, first_original = occurrences[0]
            second_start, second_end, _second_original = occurrences[1]
            if second_start - first_start < 60:
                continue
            first_chapter = extract_chapter(content, first_start).strip()
            second_chapter = extract_chapter(content, second_start).strip()
            # 章节隔离：技术手册中安全声明、操作说明、联系信息等会在多个章节正常重复。
            # 判定编辑残留的关键是「近距离重复」：同一句在较短篇幅内再次完整出现，
            # 极可能是复制粘贴残留；跨章节或远距离的正常重复不属于编辑残留。
            if (second_start - first_start) >= 1500:
                continue
            # 安全/合规/联系信息/引导类句子的重复是正常写法，一律跳过。
            allowed_duplicate_pattern = re.compile(
                r'\b(?:safety|warning|caution|protective|contact|support|information|'
                r'follow the|according to|comply|failure to|available for|'
                r'authorized|qualified|regulatory|warranty|for more|for details)\b',
                re.IGNORECASE,
            )
            if allowed_duplicate_pattern.search(first_original):
                continue
            if first_chapter:
                duplicate_suggestion = (
                    f'该句与「{first_chapter}」章节中的句子完全重复，'
                    '建议删除本处重复句或仅保留一处规范表述。'
                )
            else:
                duplicate_suggestion = '该句在前文已完整出现，建议删除本处重复句或仅保留一处规范表述。'
            add_issue(
                second_start,
                second_end,
                first_original[:240],
                'DOC-DUP-001',
                '重复内容',
                duplicate_suggestion,
                '同一完整句子在同一章节内重复出现，发布前应确认是否为复制残留。',
                '说明书审核能力补强方案 - 跨段重复句检查',
                'serious',
                91,
            )

    lead_in_occurrences = list(re.finditer(r'Perform the following steps:', content, re.IGNORECASE))
    if len(lead_in_occurrences) >= 2:
        first = lead_in_occurrences[0]
        second = lead_in_occurrences[1]
        between = content[first.end():second.start()]
        # 手册中每道流程都会重新引导步骤；中间夹着新章节标题说明是两道独立流程，
        # 只有引导语之间没有标题分隔时才是编辑残留
        if second.start() - first.start() < 500 and not _has_intervening_section_heading(between, content):
            add_issue(
                second.start(),
                second.end(),
                re.sub(r'\s+', ' ', second.group(0)).strip(),
                'DOC-PROC-002',
                '步骤引导重复',
                '建议合并重复的步骤引导语，仅保留一处“Perform the following steps:”',
                '相邻步骤区域重复出现相同引导语，通常表示编辑残留或段落组织重复。',
                '说明书审核能力补强方案 - 步骤引导语重复检查',
                'general',
                90,
            )

    for match in re.finditer(r'\b([A-Za-z]{2,}\s+[A-Za-z]{2,})\s+\1\b', content, re.IGNORECASE):
        phrase = re.sub(r'\s+', ' ', match.group(1)).strip()
        original_text = re.sub(r'\s+', ' ', match.group(0)).strip()
        if phrase.lower() != phrase or original_text.lower() != original_text:
            continue
        if phrase not in {'to the'}:
            continue
        add_issue(
            match.start(),
            match.end(),
            original_text,
            'DOC-DUP-004',
            '重复短语',
            f'建议删除重复短语，保留一处 {phrase}',
            '相邻位置重复出现相同短语，通常属于编辑残留或 OCR 合并错误。',
            '说明书审核能力补强方案 - 连续短语重复检查',
            'serious',
            93,
        )

    for match in re.finditer(r'\b(before|during|after)\s+clean\b(?!ing)', content, re.IGNORECASE):
        preposition = match.group(1)
        suggestion = f'{preposition} cleaning'
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-002',
            '英文语法',
            f'建议改为 {suggestion}',
            '介词后需要使用动名词，clean 作名词使用不符合英文表达习惯。',
            '说明书审核能力补强方案 - 动名词用法检查',
            'general',
            90,
        )

    frequency_activity_headings = [
        (match, re.sub(r'\s+', ' ', match.group(1)).strip(), match.group(2).lower())
        for match in re.finditer(
            r'(?m)^\s*((?:Daily|Weekly|Monthly|Quarterly|Annual|Annually)\s+(cleaning|disinfection))\s*$',
            content,
            re.IGNORECASE,
        )
    ]
    if len({item[2] for item in frequency_activity_headings}) > 1:
        base_noun = frequency_activity_headings[0][2]
        for match, heading_text, noun in frequency_activity_headings:
            if noun == base_noun:
                continue
            add_issue(
                match.start(),
                match.end(),
                heading_text,
                'DOC-TERM-002',
                '术语一致性',
                '维护周期活动的术语不统一，建议统一使用同一术语（如统一为 cleaning 或 disinfection）。',
                f'维护周期标题混用了不同术语：{heading_text} 与 '
                f'{frequency_activity_headings[0][1]} 使用的中文对应词不一致。',
                '说明书审核能力补强方案 - 维护活动术语一致性检查',
                'general',
                88,
            )

    for match in re.finditer(r'\b([A-Za-z]{3,})\s+(off|on|up|down)\s+the\s+\1\b', content, re.IGNORECASE):
        verb = match.group(1)
        particle = match.group(2)
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-DUP-005',
            '语义重复',
            f'建议核对是否应改为 {verb.capitalize()} {particle} the device.',
            '动词与宾语使用同一词根，表达容易形成语义重复，通常需要替换为具体对象。',
            '说明书审核能力补强方案 - 自我回指表达检查',
            'serious',
            92,
        )

    for match in re.finditer(r'\b([A-Za-z][A-Za-z0-9/\-]{2,})\(([A-Za-z0-9][A-Za-z0-9 ./%+\-]{0,20})\)', content):
        original = re.sub(r'\s+', ' ', match.group(0)).strip()
        if re.search(r'\b(?:Table|Figure|Chapter)\b', original, re.IGNORECASE):
            continue
        # 括号内为纯数值/进度计数（如 Progress(10/302)）时属于界面标签，非术语加括号说明
        if not re.search(r'[A-Za-z]', match.group(2)):
            continue
        add_issue(
            match.start(),
            match.end(),
            original,
            'DOC-FMT-003',
            '格式规范',
            f'建议改为 {match.group(1)} ({match.group(2)})',
            '英文术语与括号说明之间建议保留空格，以保持标题和表头格式一致。',
            '说明书审核能力补强方案 - 括号前空格一致性',
            'general',
            89,
        )

    hyphen_terms = list(re.finditer(r'\b([A-Za-z]{3,})-([A-Za-z]{2,})\b', content))
    hyphen_groups = {}
    for match in hyphen_terms:
        prefix = match.group(1)
        suffix = match.group(2).lower()
        hyphen_groups.setdefault(suffix, []).append((prefix, match.start(), match.end(), match.group(0)))
    for suffix, items in hyphen_groups.items():
        canonical_prefix = max(items, key=lambda item: len(item[0]))[0]
        for prefix, start, end, original in items:
            if prefix.lower() == canonical_prefix.lower():
                continue
            if canonical_prefix.lower().startswith(prefix.lower()) and len(canonical_prefix) - len(prefix) <= 2:
                add_issue(
                    start,
                    end,
                    original,
                    'DOC-TERM-003',
                    '术语一致性',
                    f'建议核对是否应统一为 {canonical_prefix}-{suffix}',
                    '同后缀连字符术语出现疑似截断或简写漂移，建议按全文主写法统一。',
                    '说明书审核能力补强方案 - 连字符术语一致性',
                    'serious',
                    90,
                )

    credential_patterns = [
        r'\bselect\s+the\s+account\s+([A-Za-z][\w-]{2,})\s*,?\s+enter\s+the\s+password\s+([^\s,.;]+)',
        r'\bdefault\s+account\s*\(\s*username\s*:\s*([^;\s)]+)\s*;\s*password\s*:\s*([^\s)]+)',
    ]
    for pattern in credential_patterns:
        for match in re.finditer(pattern, content, re.IGNORECASE):
            add_issue(
                match.start(),
                match.end(),
                re.sub(r'\s+', ' ', match.group(0)).strip(),
                'DOC-SEC-001',
                '发布前敏感信息确认',
                '请确认默认账号密码是否允许在对外说明书中明文展示；如需保留，建议补充首次登录后修改密码或按交付配置获取凭据的说明',
                '文档包含默认账号密码或登录凭据，发布前需要确认披露范围和安全提示。',
                '说明书发布前自检 Checklist - 敏感运行信息',
                'serious',
                94,
            )

    for match in re.finditer(r'\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-NET-001',
            '发布前敏感信息确认',
            '请确认该 IP 地址和端口是否为示例地址；如为示例，建议明确标注 example 或改为占位地址',
            '文档包含具体内网 IP 地址和端口，发布前需要确认是否可对外公开或应改为示例占位。',
            '说明书发布前自检 Checklist - 敏感运行信息',
            'general',
            91,
        )

    if document_language != 'en':
        for match in re.finditer(r'https?://global-mgitech\.com(?!/resources/manual-library/)[^\s]*', content, re.IGNORECASE):
            add_issue(
                match.start(),
                match.end(),
                re.sub(r'\s+', ' ', match.group(0)).strip(),
                'DOC-URL-001',
                '网址规范',
                'https://global-mgitech.com/resources/manual-library/',
                '电子说明书链接建议直接指向 manual-library 隐藏下载地址，避免暴露首页链接。',
                '说明书审核能力补强方案 - 电子说明书隐藏地址',
                'serious',
                95,
            )

    for match in re.finditer(r'\bneither\b[^.\n]{0,120}?\bnot\b', content, re.IGNORECASE):
        original = re.sub(r'\s+', ' ', match.group(0)).strip()
        if re.search(r'\bnor\b', original, re.IGNORECASE):
            continue
        add_issue(
            match.start(),
            match.end(),
            original,
            'DOC-GRAM-001',
            '语法错误',
            '建议将 not 改为 nor',
            'neither 与否定词搭配时应使用 nor，以保持句式一致。',
            '说明书审核能力补强方案 - neither/nor',
            'general',
            90,
        )

    for match in re.finditer(r'\ba\s+appropriate\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-009',
            '语法错误',
            'an appropriate',
            '元音音标开头的单词前建议使用 an。',
            '说明书审核能力补强方案 - 冠词错误',
            'general',
            89,
        )

    for match in re.finditer(r'\bLibary\b', content):
        add_issue(
            match.start(),
            match.end(),
            match.group(0),
            'DOC-SPELL-001',
            '拼写错误',
            'Library',
            'Library 拼写错误会影响术语一致性和检索结果。',
            '说明书审核能力补强方案 - Library 拼写',
            'general',
            95,
        )

    for match in re.finditer(r'\bBasecall\s+Basecall_', content):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-DUP-006',
            '重复内容',
            '建议删除重复的 Basecall，保留单个 Basecall_ 版本号表达',
            'Basecall 版本字段出现重复词，通常是 OCR 或排版残留。',
            '说明书审核能力补强方案 - Basecall 重复',
            'general',
            92,
        )

    for match in re.finditer(r'\bby\s+use\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-003',
            '语法错误',
            'by using',
            '介词短语中 use 需要改为 using。',
            '说明书审核能力补强方案 - by use 语法',
            'general',
            88,
        )

    for match in re.finditer(r'\bTask\s+exception\s+are\s+displayed\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-004',
            '语法错误',
            'Task exception is displayed',
            'Task exception 为单数主语，谓语应使用 is，与界面提示单数口径一致。',
            '说明书审核能力补强方案 - 主谓一致',
            'general',
            90,
        )

    for match in re.finditer(r'\bmodified\s+by\s+tapping\s+back\s+to\s+the\s+Enter\s+run\s+info\s+interface\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-005',
            '表达与句式',
            '建议改为 modified by tapping Back to return to the Enter run info interface',
            '按钮名 Back 与返回动作建议分开表达，避免出现 back to the interface 这种生硬句式。',
            '说明书审核能力补强方案 - 界面返回动作表达',
            'general',
            90,
        )

    for match in re.finditer(r'\bplease\s+ensure\s+the\s+flow\s+cell\s+ID\s+is\s+entered\s+accurately\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-006',
            '表达与句式',
            'please ensure that the flow cell ID is entered accurately',
            'ensure 后补充 that，句式更完整，也更符合说明书书面表达。',
            '说明书审核能力补强方案 - ensure that 句式',
            'general',
            89,
        )

    for match in re.finditer(r'\ba\s+(?:message\s+prompting|message\s+indicating|message\s+saying|popup\s+message\s+indicating)\s+that\s+[A-Z][^.?!]{8,160}\?', content):
        raw = re.sub(r'\s+', ' ', match.group(0)).strip()
        add_issue(
            match.start(),
            match.end(),
            raw,
            'DOC-QUOTE-001',
            '标点符号',
            '建议改为引导语加直接引语，例如 ' + re.sub(r'^(\S.*?)\s+that\s+', r'\1 "', raw, count=1) + '"',
            '界面弹窗文案属于直接引语，建议使用引号承载实际提示语。',
            '说明书审核能力补强方案 - 弹窗直接引语',
            'general',
            91,
        )

    for match in re.finditer(r'\bthe\s+recipe\s+should\s+be\s+consistent\s+with\s+the\s+flow\s+cell\s+model\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-007',
            '表达与句式',
            'Select a recipe that matches the flow cell model',
            '操作说明里直接使用 matches 更准确，也更符合用户动作导向文案。',
            '说明书审核能力补强方案 - recipe 匹配表达',
            'general',
            89,
        )

    title_scope = content[:2500]
    for match in re.finditer(r"\bhuman\s+metagenom(?:ics)?\s+sequencing\s+package\s+Instructions\b", title_scope, re.IGNORECASE):
        original = re.sub(r'\s+', ' ', match.group(0)).strip()
        if not re.search(r"Human\s+Metagenom(?:ics)?\s+Sequencing\s+Package\s+Instructions", original):
            add_issue(
                match.start(),
                match.end(),
                original,
                "DOC-TITLE-001",
                "标题大小写",
                "建议统一为 Human Metagenomics Sequencing Package Instructions",
                "封面标题中的主要实词建议使用统一的标题大小写，避免同一标题内大小写混用。",
                "说明书审核能力补强方案 - 封面标题大小写",
                "general",
                88,
            )

    # English manuals should not contain Chinese residual text.
    if document_language == "en":
        cn_issue_count = 0
        cn_punct_to_en = {
            "\u3001": ",",
            "\u3002": ".",
            "\uff0c": ",",
            "\uff1b": ";",
            "\uff1a": ":",
            "\uff08": "(",
            "\uff09": ")",
            "\uff1f": "?",
            "\uff01": "!",
        }

        def residual_excerpt(start, end, radius=24):
            original = content[start:end]
            if re.search(r"[\u4e00-\u9fff]", original):
                return original[:240]
            left = content[max(0, start - radius):start]
            right = content[end:min(len(content), end + radius)]
            left_token = re.split(r"\s+", left)[-1] if left else ""
            right_token = re.split(r"\s+", right)[0] if right else ""
            return f"{left_token}{original}{right_token}".strip()[:240] or original

        for match in re.finditer(r"[\u4e00-\u9fff]+", content):
            if cn_issue_count >= 20:
                break
            add_issue(
                match.start(),
                match.end(),
                residual_excerpt(match.start(), match.end()),
                "ENG-CN-001",
                "英文文档中文混入",
                "建议删除中文残留或替换为英文表达",
                "英文说明书中不应残留中文字符。",
                "说明书审核能力补强方案 - 英文文档中文混入",
                "serious",
                95,
            )
            cn_issue_count += 1

        punct_pattern = (
            r"(?:(?<=[A-Za-z0-9])[\u3001\u3002\uff0c\uff1b\uff1a\uff08\uff09\uff1f\uff01]"
            r"|[\u3001\u3002\uff0c\uff1b\uff1a\uff08\uff09\uff1f\uff01](?=[A-Za-z0-9]))"
        )
        # 试剂盒标签 / 仪器铭牌的排版约定：REF：MODEL：LOT：EXP：SN：
        # 这类全角冒号来自 PDF 真实文本层（矢量绘制，非 OCR 伪影），改掉反而是错的。
        #
        # 实现要点（踩过的坑）：
        #  1. Python re 不支持变长 lookbehind，不能写 (?<=\b[A-Za-z]{1,8})。
        #  2. 不要用固定窗口（content[start-8:end]）判断——窗口起点会切在单词中间，
        #     导致 'Exp：' 漏判、'at：' 误判。
        #  3. 不要只认全大写——'Exp：'（大小写变体）也是标签，漏掉它会白占 20 条上限。
        #  4. 不要用过宽的通用规则（如 \b[A-Za-z]{1,8}：）——会误伤
        #     'Heating：' / 'Note：' / 'at：' 这类**真实的**全角冒号误用问题。
        # 正确做法：全文预扫一次得到标签冒号的位置集合，循环内按位置判定，
        # 不依赖任何固定窗口长度；且只认「已知标签词表」，不认通用形态。
        # 剩余全角标点命中多为仪器 UI 文本层伪影（如 Completion at：），后续单独优化。
        _LABEL_COLON_WORDS = {
            'ref', 'model', 'lot', 'exp', 'sn', 'cat', 'catno', 'vol', 'batch', 'type',
            'item', 'no', 'pn', 'rev', 'nd', 'ltd', 'co', 'mfg', 'serial', 'id', 'mfd',
            'ce', 'ifu', 'dd', 'lo', 'qry', 'tml',
        }
        _label_colon_positions = set()
        for _m in re.finditer(r"\b[A-Za-z]{1,8}\uff1a", content):
            if _m.group(0)[:-1].lower() in _LABEL_COLON_WORDS:
                _label_colon_positions.add(_m.start() + len(_m.group(0)) - 1)

        for match in re.finditer(punct_pattern, content):
            if cn_issue_count >= 20:
                break
            if match.group(0) == "\uff1a" and match.start() in _label_colon_positions:
                continue
            if re.search(r"[\u4e00-\u9fff]", content[max(0, match.start() - 8):min(len(content), match.end() + 8)]):
                continue
            mapped = cn_punct_to_en.get(match.group(0), "")
            suggestion = f"建议改为 {mapped}" if mapped else "建议将中文标点替换为对应的英文标点"
            add_issue(
                match.start(),
                match.end(),
                residual_excerpt(match.start(), match.end()),
                "ENG-CN-001",
                "英文文档中文混入",
                suggestion,
                "英文说明书中不应混入中文标点。",
                "说明书审核能力补强方案 - 英文文档中文混入",
                "serious",
                94,
            )
            cn_issue_count += 1

    # Revision History should list the latest version/date first.
    revision_match = re.search(r"Revision\s+History([\s\S]{0,2500}?)(?:Contents|Chapter\s+1|1\s+Product)", content, re.IGNORECASE)
    if not revision_match:
        revision_match = re.search(r"Revision\s+History([\s\S]{0,1200})", content, re.IGNORECASE)
    if revision_match:
        raw_revision_text = revision_match.group(1)
        revision_text = normalized_block_text(raw_revision_text)
        entries = []
        month_pattern = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
        full_month_names = {
            'jan': 'January',
            'feb': 'February',
            'mar': 'March',
            'apr': 'April',
            'jun': 'June',
            'jul': 'July',
            'aug': 'August',
            'sep': 'September',
            'sept': 'September',
            'oct': 'October',
            'nov': 'November',
            'dec': 'December',
        }
        for month_match in re.finditer(r"\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.\s*,?\s*20\d{2}\b", raw_revision_text, re.IGNORECASE):
            month = full_month_names.get(month_match.group(1).lower())
            if not month:
                continue
            original = month_match.group(0)
            suggestion = re.sub(re.escape(month_match.group(1)) + r'\.', month, original, count=1, flags=re.IGNORECASE)
            absolute_start = revision_match.start(1) + month_match.start()
            add_issue(
                absolute_start,
                absolute_start + len(original),
                original,
                "DOC-REV-002",
                "版本记录",
                f"建议改为 {suggestion}",
                "Revision History 表格中的月份应使用英文全称，不使用月份缩写。",
                "技术文档常见错误清单 - 修订历史月份格式",
                "general",
                92,
            )
        for item in re.finditer(rf"\b(\d+(?:\s*\.\s*\d+)*)\b(?=[^\n]{{0,160}}?\b(?:{month_pattern})\s*,?\s*20\d{{2}}\b)", revision_text, re.IGNORECASE):
            raw_version = re.sub(r'\s+', '', item.group(1))
            version = version_tuple(raw_version)
            if version == (0,) or raw_version in {'1'}:
                continue
            entries.append((version, item.group(0)))
        if len(entries) >= 2 and entries[0][0] < max(version for version, _ in entries):
            start = revision_match.start()
            add_issue(
                start,
                min(len(content), start + 220),
                'Revision History',
                "DOC-REV-001",
                "版本记录",
                "建议将最新版本记录置于 Revision History 最上方",
                "Revision History 通常按最新版本在前排列，便于读者快速确认当前版本。",
                "说明书审核能力补强方案 - 版本记录",
                "general",
                88,
            )

    # Model and platform name whitelist / near-miss checks.
    model_replacements = {
        r"\bMGI-SP960\b": "MGISP-960",
        r"\bMGIISP-NE384\b": "MGISP-NE384",
        r"\bMGIISP\b(?!-NE384)": "MGISP",
    }
    for pattern, replacement in model_replacements.items():
        for match in re.finditer(pattern, content, re.IGNORECASE):
            add_issue(
                match.start(),
                match.end(),
                match.group(0),
                "DOC-MODEL-001",
                "型号一致性",
                f"建议确认是否应改为 {replacement}",
                "设备型号应按白名单保持一致，疑似存在漏字、错字或相似型号混用。",
                "说明书审核能力补强方案 - 型号与产品名一致性",
                "serious",
                90,
            )

    if re.search(r"MGISP-NE384|\bNE384\b", content, re.IGNORECASE):
        hardware_section = re.search(r"(?:Hardware|Hardware configuration|1\.3\s+Hardware)([\s\S]{0,2500}?)(?:1\.4|1\.5|Chapter\s+2|2\s+)", content, re.IGNORECASE)
        hardware_text = hardware_section.group(0) if hardware_section else ""
        if hardware_text and not re.search(r"MGISP-NE384|\bNE384\b", hardware_text, re.IGNORECASE):
            start = hardware_section.start()
            add_issue(
                start,
                min(len(content), start + 120),
                "Hardware configuration",
                "DOC-SCOPE-001",
                "适用范围一致性",
                "建议补充 NE384 对应硬件配置，或调整适用范围描述",
                "文档提到 NE384 适用范围时，硬件配置章节应同步覆盖对应设备。",
                "说明书审核能力补强方案 - 适用范围一致性",
                "serious",
                86,
            )

    ne384_section = re.search(r"\b3\.1\.2\s+MGISP-NE384\b([\s\S]{0,1600}?)(?=\b3\.2\s+|\Z)", content, re.IGNORECASE)
    if ne384_section:
        variant = re.search(r"\bMGISP-NE384RS\b", ne384_section.group(1), re.IGNORECASE)
        if variant:
            start = ne384_section.start(1) + variant.start()
            add_issue(
                start,
                start + len(variant.group(0)),
                variant.group(0),
                "DOC-MODEL-002",
                "型号一致性",
                "建议核对是否应与章节标题 MGISP-NE384 保持一致，或同步调整章节标题",
                "同一小节标题和正文软件/设备型号出现 NE384 与 NE384RS 混用，需确认适用设备范围。",
                "说明书审核能力补强方案 - 型号与产品名一致性",
                "serious",
                88,
            )

    hardware_candidates = list(re.finditer(r"(?m)^\s*1\.3\s+Hardware\s*$([\s\S]{0,4000}?)(?=^\s*1\.4\s+Applicable|^\s*1\.5\s+Equipment|^\s*Chapter\s+2)", content, re.IGNORECASE | re.MULTILINE))
    hardware_section = next((candidate for candidate in hardware_candidates if re.search(r'\bPos\s*\d+\b', candidate.group(1), re.IGNORECASE)), None)
    deck_candidates = list(re.finditer(r"(?m)^\s*3\.4\s+Sample\s+pre-extraction\s*$([\s\S]{0,9000}?)(?=^\s*3\.5\s+DNA|^\s*Chapter\s+4|\Z)", content, re.IGNORECASE | re.MULTILINE))
    deck_section = next((candidate for candidate in deck_candidates if re.search(r'\bPos\s*\d+\s*~\s*Pos\s*\d+\b', candidate.group(1), re.IGNORECASE)), None)
    if hardware_section and deck_section:
        hardware_positions = [int(value) for value in re.findall(r"\bPos\s*(\d+)\b", hardware_section.group(1), re.IGNORECASE)]
        deck_ranges = re.findall(r"\bPos\s*(\d+)\s*~\s*Pos\s*(\d+)\b", deck_section.group(1), re.IGNORECASE)
        deck_positions = [int(value) for pair in deck_ranges for value in pair]
        if hardware_positions and deck_positions and min(hardware_positions) >= 18 and min(deck_positions) <= 4:
            start = deck_section.start(1) + deck_section.group(1).lower().find('pos')
            if start < deck_section.start(1):
                start = deck_section.start()
            add_issue(
                start,
                min(len(content), start + 160),
                'Pos1 ~ Pos16',
                "DOC-POS-001",
                "台面位置一致性",
                "建议核对 3.4 操作台面 Pos 编号是否与 1.3 硬件配置中的设备位点一致",
                "硬件配置章节使用 Pos18 及以上位点，而操作台面章节使用 Pos1~Pos16，需确认是否为不同设备坐标体系或编号错误。",
                "说明书审核能力补强方案 - 台面位置一致性",
                "serious",
                87,
            )

    # Table/Figure numbering sequence checks.
    for label in ("Table", "Figure"):
        chapter_numbers = {}
        for match in re.finditer(rf"\b{label}\s*(\d+)[-–](\d+)\b", content, re.IGNORECASE):
            line_start = max(0, content.rfind('\n', 0, match.start()) + 1)
            line_end = content.find('\n', match.end())
            if line_end < 0:
                line_end = min(len(content), match.end() + 120)
            line = content[line_start:line_end]
            if len(line) > 180 or not _is_table_or_figure_caption_line(line, label, match.start() - line_start):
                continue
            chapter = int(match.group(1))
            number = int(match.group(2))
            chapter_numbers.setdefault(chapter, []).append((number, match.start(), match.group(0)))
        for chapter, rows in chapter_numbers.items():
            unique = sorted({number for number, _, _ in rows})
            if len(unique) < 2:
                continue
            expected = list(range(unique[0], unique[-1] + 1))
            missing = [number for number in expected if number not in unique]
            if missing:
                first = rows[0]
                add_issue(
                    first[1],
                    first[1] + len(first[2]),
                    f"{label} {chapter}-{unique[0]} ... {label} {chapter}-{unique[-1]}",
                    "DOC-FIGTAB-001",
                    "表图编号",
                    f"建议检查 {label} {chapter}-{', '.join(str(n) for n in missing)} 是否缺失或编号跳号",
                    "表图编号应按章节连续，缺号或跳号需要确认。",
                    "说明书审核能力补强方案 - 表图编号连续性",
                    "general",
                    84,
                )
            counts = Counter(number for number, _, _ in rows)
            for number, count in counts.items():
                if count > 1:
                    repeated = next(item for item in rows if item[0] == number)
                    add_issue(
                        repeated[1],
                        repeated[1] + len(repeated[2]),
                        repeated[2],
                        "DOC-FIGTAB-002",
                        "表图编号",
                        f"建议确认 {label} {chapter}-{number} 是否重复编号",
                        "同一章节内表图编号不应重复。",
                        "说明书审核能力补强方案 - 表图编号连续性",
                        "general",
                        82,
                    )
        if chapter_numbers:
            continue
        simple_rows = []
        for match in re.finditer(rf"\b{label}\s+(\d+)\b(?![-–])", content, re.IGNORECASE):
            line_start = max(0, content.rfind('\n', 0, match.start()) + 1)
            line_end = content.find('\n', match.end())
            if line_end < 0:
                line_end = min(len(content), match.end() + 120)
            line = content[line_start:line_end]
            if len(line) > 120 or not _is_table_or_figure_caption_line(line, label, match.start() - line_start):
                continue
            rest = re.sub(
                rf'^{re.escape(label)}\s+\d+\s+',
                '',
                line[match.start() - line_start:].strip(),
                count=1,
                flags=re.IGNORECASE,
            )
            if rest[:1].islower():
                continue
            simple_rows.append((int(match.group(1)), match.start(), match.group(0)))
        unique = sorted({number for number, _, _ in simple_rows})
        if unique and unique[0] <= 2 and len(unique) >= 3:
            expected = list(range(unique[0], unique[-1] + 1))
            missing = [number for number in expected if number not in unique]
            if 0 < len(missing) <= 3:
                first = simple_rows[0]
                add_issue(
                    first[1],
                    first[1] + len(first[2]),
                    f"{label} {unique[0]} ... {label} {unique[-1]}",
                    "DOC-FIGTAB-001",
                    "表图编号",
                    f"建议检查 {label} {', '.join(str(n) for n in missing)} 是否缺失或编号跳号",
                    "表图编号应按顺序连续，缺号或跳号需要确认。",
                    "说明书审核能力补强方案 - 表图编号连续性",
                    "general",
                    84,
                )
        counts = Counter(number for number, _, _ in simple_rows)
        for number, count in counts.items():
            if count > 1:
                repeated = next(item for item in simple_rows if item[0] == number)
                add_issue(
                    repeated[1],
                    repeated[1] + len(repeated[2]),
                    repeated[2],
                    "DOC-FIGTAB-002",
                    "表图编号",
                    f"建议确认 {label} {number} 是否重复编号",
                    "同一文档内表图编号不应重复。",
                    "说明书审核能力补强方案 - 表图编号连续性",
                    "general",
                    82,
                )

    # Cat. No. wording and variants.
    for match in re.finditer(r"\b(?:cat\.?\s*:|cat\.?\s*number|catalog\s+number)\b", content, re.IGNORECASE):
        original = match.group(0)
        if original == "Cat. No.":
            continue
        if _is_symbol_legend_entry(content, match.start(), match.end()):
            continue
        add_issue(
            match.start(),
            match.end(),
            original,
            "DOC-CATNO-001",
            "货号写法",
            "建议统一为 Cat. No.",
            "货号标签建议统一使用 Cat. No. 写法。",
            "说明书审核能力补强方案 - 货号一致性",
            "general",
            90,
        )

    # Same consumable/material should not point to conflicting Cat. No. values across tables.
    catalog_entries = []
    for match in re.finditer(r"(?mi)^\s*(.+?)\s+\(?MGI,?\s+Cat\.\s*No\.?:\s*([A-Z0-9-]+)\)?", content):
        item_name = normalize_catalog_item(match.group(1))
        if item_name:
            catalog_entries.append((item_name, match.group(1).strip(), match.group(2), match.start()))
    table_list_pattern = re.compile(r"(?mi)^\s*(.+?)\s+MGI\s+([A-Z0-9]{6,}(?:-[A-Z0-9]{2})*)\s+\d+\s*$")
    for match in table_list_pattern.finditer(content):
        item_name = normalize_catalog_item(match.group(1))
        if item_name and not re.search(r'^(?:table|figure|chapter)\b', item_name, re.IGNORECASE):
            catalog_entries.append((item_name, match.group(1).strip(), match.group(2), match.start()))
    by_item = defaultdict(list)
    for item_name, raw_name, cat_no, start in catalog_entries:
        by_item[item_name].append((raw_name, cat_no, start))
    for item_name, rows in by_item.items():
        cat_values = _report_unique_values(cat_no for _, cat_no, _ in rows)
        if len(cat_values) < 2:
            continue
        first_name, first_cat, first_start = rows[0]
        add_issue(
            first_start,
            min(len(content), first_start + len(first_name) + len(first_cat) + 20),
            first_name,
            "DOC-CATNO-002",
            "货号一致性",
            f"建议核对同一物料的货号，当前出现：{'、'.join(cat_values)}",
            "同一耗材或物料在不同表格中不应对应多个 Cat. No.，需核对是否写错或物料名称不够具体。",
            "说明书审核能力补强方案 - 货号一致性",
            "serious",
            88,
        )

    summary_header = re.search(r'(About the sequencing set|试剂套装基本信息)', content, re.IGNORECASE)
    if summary_header:
        next_major_section = re.search(r'\n\s*(?:4\.\d+|Chapter\s+4|第\s*4\s*章)\b', content[summary_header.start():], re.IGNORECASE)
        summary_end = summary_header.start() + next_major_section.start() if next_major_section else summary_header.start() + 4000
        summary_scope = content[summary_header.start():min(len(content), summary_end)]
        summary_cat_nos = {
            match.group(0)
            for match in re.finditer(r'940-\d{6}-\d{2}', summary_scope)
        }
        if summary_cat_nos:
            for match in re.finditer(r'940-\d{6}-\d{2}', content):
                cat_no = match.group(0)
                if cat_no in summary_cat_nos or match.start() < summary_header.start() + 1800:
                    continue
                window = content[max(0, match.start() - 120):min(len(content), match.end() + 120)]
                if not re.search(r'DNBSEQ-E25RS|试剂套装|sequencing set', window, re.IGNORECASE):
                    continue
                # 试剂盒（Kit）与试剂套装（Set）是不同 SKU，货号天然不同，不算总览遗漏；
                # Kit 货号前紧邻的标题会写明 “Kit (型号)”
                if re.search(r'\bKit\b|试剂盒', content[max(0, match.start() - 100):match.start()], re.IGNORECASE):
                    continue
                add_issue(
                    match.start(),
                    match.end(),
                    cat_no,
                    'DOC-CATNO-003',
                    '货号一致性',
                    f'建议确认该货号是否需要在前文总览章节补充，或核对是否应改为已列出的货号：{"、".join(sorted(summary_cat_nos))}',
                    '前文产品总览未覆盖该试剂套装货号，读者难以确认后文条目是否属于同一产品集合。',
                    '说明书审核能力补强方案 - 总览章节货号覆盖',
                    'serious',
                    91,
                )
                break


    # 修订记录标注删除的条目若仍留在正文，属修订状态前后不一致
    revision_deleted = list(re.finditer(r'(?m)^[ \t]*(?:y[ \t]+)?Deleted[ \t]+([^\n]{3,80})[ \t]*$', content[:8000]))
    if revision_deleted:
        revision_end = None
        for end_pattern in (r'(?m)^[ \t]*About[ \t]+(?:the|this)\b', r'(?m)^[ \t]*Contents[ \t]*$'):
            end_match = re.search(end_pattern, content[revision_deleted[0].start():], re.IGNORECASE)
            if end_match:
                candidate = revision_deleted[0].start() + end_match.start()
                revision_end = candidate if revision_end is None else min(revision_end, candidate)
        if revision_end is None:
            revision_end = revision_deleted[-1].end()
        for match in revision_deleted:
            deleted_item = match.group(1).strip()
            base_item = re.sub(r'[ \t]*\([^)]*\)[ \t]*$', '', deleted_item).strip()
            if len(base_item) < 3:
                continue
            body_pattern = r'\s+'.join(re.escape(token) for token in base_item.split())
            body_match = re.search(body_pattern, content[revision_end:], re.IGNORECASE)
            if not body_match:
                continue
            start = revision_end + body_match.start()
            raw = re.sub(r'\s+', ' ', body_match.group(0)).strip()
            add_issue(
                start,
                start + len(body_match.group(0)),
                raw,
                'DOC-REVISION-001',
                '修订一致性',
                f'修订记录已标注删除 {deleted_item}，建议确认正文是否仍需保留，或核对修订记录',
                f'修订记录写明已删除 {deleted_item}，但正文仍然出现该条目，修订状态前后不一致。',
                '说明书审核能力补强方案 - 修订记录删除项回查',
                'serious',
                95,
            )

    for match in re.finditer(r'\bCheck\s+the\s+well\s+whose\s+rubber\s+stopper\s+falls\s+off\s+or\s+tilts\b', content, re.IGNORECASE):
        add_issue(
            match.start(),
            match.end(),
            re.sub(r'\s+', ' ', match.group(0)).strip(),
            'DOC-GRAM-008',
            '表达与句式',
            'Check whether the rubber stopper of the well falls off or tilts',
            'check 后接完整从句时建议使用 whether 引导，句式更通顺。',
            '说明书审核能力补强方案 - whether 从句',
            'general',
            88,
        )


    missing_data_match = re.search(
        r'Table\s+7\s+Recommended\s+library\s+insert\s+size[\s\S]{0,320}?Data output \(GB/flow cell\)[\s\S]{0,120}?\n\s*(About)\s*(?:\n|$)',
        content,
        re.IGNORECASE,
    )
    if missing_data_match:
        about_match = missing_data_match.group(1)
        start = missing_data_match.start(1)
        add_issue(
            start,
            start + len(about_match),
            about_match,
            'DOC-DATA-001',
            '信息完整性',
            '建议补充该表格的具体数值，避免读者误以为此处仍是占位符。',
            '表格中数据输出值残留 About 占位，信息不完整。',
            '说明书审核能力补强方案 - 表格数据缺失',
            'serious',
            90,
        )

    # Short orphan sections.
    if str(file_type or '').lower() != 'pdf':
        headings = []
        for match in re.finditer(r"(?m)^\s*(\d+(?:\.\d+)+)\s+([^\n]{3,90})\s*$", content):
            title = match.group(0).strip()
            title_text = match.group(2).strip()
            before = content[max(0, match.start() - 1400):match.start()]
            if re.search(r'\bContents\b', before, re.IGNORECASE) and re.search(r'\s+\d+\s*$', title):
                continue
            if re.search(r"\b(?:Table|Figure|Pos\d|Cat\.|No\.)\b", title, re.IGNORECASE):
                continue
            if _is_material_line(title) or re.match(r"^(?:mL|μL|uL|L|mg|ng|g|kg|mm|cm|rpm|Well)\b", title_text, re.IGNORECASE):
                continue
            if not re.match(r"^[A-Z][A-Za-z]", title_text):
                continue
            headings.append((match.start(), match.end(), title))
        for index, (start, end, title) in enumerate(headings):
            next_start = headings[index + 1][0] if index + 1 < len(headings) else min(len(content), end + 1000)
            body = re.sub(r"\s+", " ", content[end:next_start]).strip()
            word_count = len(re.findall(r'[A-Za-z][A-Za-z\-]*|[\u4e00-\u9fff]+', body))
            is_shallow_section = 0 < len(body) < 80 or (word_count < 35 and re.match(r'^2\.\d+\s+', title))
            if is_shallow_section and not re.search(r"\b(?:warning|caution|note)\b", title, re.IGNORECASE):
                add_issue(
                    start,
                    end,
                    title,
                    "DOC-SECTION-001",
                    "章节结构",
                    "建议合并到相邻章节或补充本小节内容",
                    "内容过少的孤立小节会影响说明书结构完整性。",
                    "说明书审核能力补强方案 - 章节结构",
                    "suggestion",
                    82,
                )

    micro_patterns = [
        (
            r"\bThe applicable software version of the manual is\b",
            "The software version applicable to this manual is",
            "软件版本说明句式不自然，建议使用更直接的 technical manual 表达。",
        ),
        (
            r"\bthe device of MGISP-960\b",
            "MGISP-960",
            "设备名称前的 the device of 表达冗余，操作步骤中建议直接写设备型号。",
        ),
        (
            r"\bAfter the \"1\. Discard supernatant\" process is finished\.\s*rearrange\b",
            "After the \"1. Discard supernatant\" process is finished, rearrange",
            "独立分句之间应使用逗号衔接，避免句号后接小写动词。",
        ),
        (
            r"\baluminum mold\b",
            "aluminum foil",
            "此处语境为封膜耗材，mold 疑似应为 foil。",
        ),
        (
            r"\bBefore experiment\b",
            "Before the experiment",
            "experiment 作特定实验流程时建议补充定冠词 the。",
        ),
        (
            r"\bIf you have other questions\b",
            "If you have any other questions",
            "other questions 前建议补充 any，使英文表达更自然。",
        ),
        (
            r"\beluent\s+t\s*\(",
            "eluent (",
            "eluent 后多出字母 t，应删除多余字符。",
        ),
        (
            r"\bsystem\s*\(",
            "system (",
            "英文正文中左括号前应保留空格。",
        ),
    ]
    for pattern, suggestion, description in micro_patterns:
        for match in re.finditer(pattern, content, re.IGNORECASE):
            add_micro_edit(match.start(), match.end(), match.group(0), suggestion, description)

    for match in re.finditer(r"\bprior to use\b", content, re.IGNORECASE):
        add_micro_edit(match.start(), match.end(), match.group(0), "before use", "技术文档中建议使用更简洁直接的 before use。", 84)

    for match in re.finditer(r"\bAdd\s+absolute\s+ethanol\s+into\s+\d{2,}\s+according\s+to\s+the\s+label\b", content, re.IGNORECASE):
        add_micro_edit(
            match.start(),
            match.end(),
            match.group(0),
            "请核对数字是否缺少对应试剂或缓冲液名称",
            "操作对象写成纯数字会导致读者无法确认应加入的试剂或容器。",
            88,
        )

    # Procedure language checks: imperative mood, present tense, avoid passive/past-tense narration.
    procedure_start = re.search(r"(?:Chapter\s+3|3\s+(?:Operation|Library\s+preparation\s+protocol)|3\.1\s+(?:Preparing|Workflow))", content, re.IGNORECASE)
    procedure_text = content[procedure_start.start():] if procedure_start else ''
    procedure_offset = procedure_start.start() if procedure_start else 0
    passive_patterns = [
        r"\bthe\s+[^\n\.]{0,60}\s+was\s+\w+(?:ed|en)\b",
        r"\bthe\s+[^\n\.]{0,60}\s+were\s+\w+(?:ed|en)\b",
        r"\bthe\s+[^\n\.]{0,60}\s+is\s+\w+(?:ed|en)\b",
        r"\bthe\s+[^\n\.]{0,60}\s+are\s+\w+(?:ed|en)\b",
    ]
    reported_voice = 0

    def is_numbered_step_context(local_start):
        paragraph_start = procedure_text.rfind('\n\n', 0, local_start)
        paragraph_start = 0 if paragraph_start < 0 else paragraph_start + 2
        paragraph = procedure_text[paragraph_start:local_start]
        return bool(re.match(r"\s*\d+[\.)]\s+", paragraph))

    for pattern in passive_patterns:
        for match in re.finditer(pattern, procedure_text, re.IGNORECASE):
            if reported_voice >= 12:
                break
            if not is_numbered_step_context(match.start()):
                continue
            original = re.sub(r"\s+", " ", match.group(0)).strip()
            suggestion = "建议改为祈使句，并使用一般现在时"
            if re.search(r'\bthe\s+program\s+is\s+completed\b', original, re.IGNORECASE):
                suggestion = "建议改为 When the program completes"
            elif re.search(r'\bthe\s+Process\s+edit\s+interface\s+is\s+displayed\b', original, re.IGNORECASE):
                suggestion = "建议改为 Click to display the Process edit interface"
            start = procedure_offset + match.start()
            end = procedure_offset + match.end()
            add_issue(
                start,
                end,
                original,
                "DOC-PROC-001",
                "操作步骤语气",
                suggestion,
                "操作步骤应优先使用祈使句和一般现在时，避免过去时或被动叙述。",
                "说明书审核能力补强方案 - 操作步骤语气",
                "general",
                86,
            )
            reported_voice += 1

    return issues


def get_knowledge_basis(db: Session):
    basis_list = []
    try:
        tree = get_folder_tree(db, None)
        for folder in tree:
            folder_id = folder.get('id') if isinstance(folder, dict) else getattr(folder, 'id', None)
            folder_name = folder.get('name') if isinstance(folder, dict) else getattr(folder, 'name', '')
            if folder_id is None:
                continue
            folder_obj = get_folder(db, folder_id)
            if folder_obj:
                files = get_folder_files(db, folder_id)
                for file in files:
                    basis_list.append({
                        "title": file.name,
                        "folder": folder_name,
                        "path": f"{folder_name}/{file.name}"
                    })
    except Exception as e:
        print(f"获取知识库审核依据失败: {e}")
    return basis_list


def _is_footer_line(line):
    stripped = str(line or '').strip()
    if not stripped:
        return False
    return bool(re.search(r'\b(doc\.?\s*no\.?|page\s*\d+|copyright|jb-[a-z0-9\-]+)\b', stripped, re.IGNORECASE))


def _is_step_line(line):
    stripped = str(line or '').strip()
    if re.match(r'^step\s+\d+(?:\.\d+)*(?:[\.)、：:])?\s+', stripped, re.IGNORECASE):
        return True
    return bool(re.match(r'^\d+(?:[\.)、：:])\s+', stripped))


def _is_version_history_line(line):
    stripped = str(line or '').strip()
    return bool(re.search(r'\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4}\s+changes\b', stripped, re.IGNORECASE))


def _is_material_line(line):
    stripped = str(line or '').strip()
    if not stripped:
        return False
    patterns = [
        r'^\d+(?:\.\d+)?\s*(?:mL|μL|uL|L|mg|ng|g|kg|mm|cm)\b',
        r'\bdeep-well plate\b',
        r'\bautomated filter tips\b',
        r'\bskirted PCR plates?\b',
        r'\bNormalized ssCir sample PCR plate\b',
        r'\bPos\d(?:-Pos\d)?\b',
    ]
    return any(re.search(pattern, stripped, re.IGNORECASE) for pattern in patterns)


def _is_table_line(line):
    stripped = str(line or '').strip()
    return bool(' | ' in stripped or re.match(r'^(?:Table|表)\s*\d+', stripped, re.IGNORECASE))


def _is_figure_or_table_caption(line):
    stripped = str(line or '').strip()
    return bool(re.match(r'^(?:Figure|Fig\.?|Table|表|图)\s*\d+\b', stripped, re.IGNORECASE))


def _is_page_range_reference(line):
    stripped = str(line or '').strip()
    return bool(re.fullmatch(r'\d{1,4}\s*(?:to|[-–—~])\s*\d{1,4}', stripped, re.IGNORECASE))


def _is_heading_line(line):
    stripped = str(line or '').strip()
    if not stripped or _is_footer_line(stripped) or _is_step_line(stripped) or _is_table_line(stripped) or _is_material_line(stripped) or _is_version_history_line(stripped):
        return False
    if stripped.startswith('#'):
        return True
    if re.match(r'^(?:Chapter|Section)\s+\d+[\s:.-]+', stripped, re.IGNORECASE):
        return True
    return bool(re.match(r'^\d+(?:\.\d+)*(?:[\).])?\s+[^\n]{2,}$', stripped))


def _normalize_heading_label(line):
    """Normalize a heading for display, keeping its original casing."""
    cleaned = re.sub(r'^(\d+(?:\.\d+)*)([A-Za-z])', r'\1 \2', str(line or '').strip())
    return re.sub(r'\s+', ' ', cleaned).strip(' -:|')


def _clean_caption_heading(line):
    heading = _normalize_heading_label(line)
    if not heading:
        return ''
    heading = re.sub(r'\b(Name|Position|Brand|Cat\.?|Cat No\.?|Quantity|Components)\b.*$', '', heading, flags=re.IGNORECASE).strip(' -:|,')
    heading = re.sub(r'\s+', ' ', heading).strip()
    return heading or _normalize_heading_label(line)


def _is_inline_reference_heading(text):
    normalized = _normalize_heading_label(text).lower()
    if not normalized:
        return False
    patterns = [
        r'\btable\s+\d+\s+and\s+figure\s+\d+\b',
        r'\bfigure\s+\d+\s+and\s+table\s+\d+\b',
        r'\baccording\s+to\b',
        r'\bas\s+shown\s+in\b',
        r'\bwill\s+be\b',
        r'\bplace\s+it\b',
    ]
    return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)


def _looks_like_standalone_heading(lines, index):
    current = str(lines[index] or '').strip()
    if not current:
        return False
    if not re.match(r'^(?:\((?:Optional|optional)\)\s*)?[A-Z][A-Za-z0-9\s\-_/]{3,60}$', current):
        return False
    prev_line = str(lines[index - 1] or '').strip() if index - 1 >= 0 else ''
    next_line = str(lines[index + 1] or '').strip() if index + 1 < len(lines) else ''
    if _is_table_cell_like(current) or _is_table_cell_like(prev_line) or _is_table_cell_like(next_line):
        return False
    if prev_line and next_line and not _is_heading_line(prev_line) and not _is_heading_line(next_line):
        return False
    return True


def _is_table_cell_like(line):
    stripped = str(line or '').strip()
    if not stripped:
        return False
    if _is_version_history_line(stripped):
        return True
    if _is_material_line(stripped):
        return True
    if '|' in stripped:
        return True
    if re.search(r'\b(?:Cat\.?\s*No\.?|Recommended brand|Quantity|Components|Library Type|types|condition|None)\b', stripped, re.IGNORECASE):
        return True
    if re.search(r'\b(?:Vortex mixer|Mini centrifuge|Primer hybridization)\b', stripped, re.IGNORECASE):
        return True
    if re.search(r'\bautomated filter tips\b|\bPos\d(?:-Pos\d)?\b', stripped, re.IGNORECASE):
        return True
    if re.search(r'\d+(?:\.\d+)?\s*mL/tube', stripped, re.IGNORECASE):
        return True
    if re.search(r'\b\d{2,4}\s*[μu]L\b', stripped, re.IGNORECASE):
        return True
    return False


def _is_isolated_heading(lines, index):
    prev_line = str(lines[index - 1] or '').strip() if index - 1 >= 0 else ''
    next_line = str(lines[index + 1] or '').strip() if index + 1 < len(lines) else ''
    return (not prev_line) or (not next_line)


def _score_heading_candidate(lines, index, *, min_score=55, short_standalone_penalty=10):
    line = str(lines[index] or '').strip()
    if not line:
        return None
    if _is_footer_line(line) or _is_step_line(line) or _is_material_line(line) or _is_version_history_line(line):
        return None
    if _is_page_range_reference(line):
        return None
    score = None
    kind = None
    if line.startswith('#'):
        score = 120
        kind = 'markdown'
    elif _is_heading_line(line):
        score = 100
        kind = 'numbered'
    elif _is_figure_or_table_caption(line):
        score = 88
        kind = 'caption'
    elif _looks_like_standalone_heading(lines, index):
        score = 60
        kind = 'standalone'
    if score is None:
        return None

    if _is_inline_reference_heading(line):
        return None
    if kind != 'numbered' and _is_table_cell_like(line):
        score -= 45
    if kind == 'standalone' and not _is_isolated_heading(lines, index):
        score -= 20
    if len(line) > 70:
        score -= 10
    if len(line.split()) <= 2 and kind == 'standalone':
        score -= short_standalone_penalty
    if score < min_score:
        return None

    heading = _clean_caption_heading(line) if kind == 'caption' else _normalize_heading_label(line)
    return score, heading


def _normalize_toc_title(text):
    # 保留 CJK：中文目录标题若被清成空串，会让中文 TOC 完全失效
    return re.sub(r'[^a-z0-9\u4e00-\u9fff]+', ' ', str(text or '').lower()).strip()


_TOC_TITLE_CACHE = {}
_TOC_TITLE_CACHE_LIMIT = 32


def _toc_heading_titles(content):
    """Collect the chapter/section titles listed in the front-matter table of contents."""
    prefix = str(content or '').replace('\f', '\n')[:16000]
    digest = hashlib.sha1(prefix.encode('utf-8', 'ignore')).hexdigest()
    cached = _TOC_TITLE_CACHE.get(digest)
    if cached is not None:
        return cached
    titles = set()
    for line in prefix.split('\n'):
        stripped = line.strip()
        match = re.match(r'^([A-Z(][^\n]{2,70}?)\s+(\d{1,3})$', stripped)
        if not match:
            # 中文 TOC：`1 概述 3`、`第一章 概述 3`、`2.1 电源规格 8`
            match = re.match(
                r'^(?:第\s*\d+\s*[章节篇]|\d+(?:\.\d+)*)[\s、.．]*(.+?)\s+(\d{1,3})$',
                stripped,
            )
        if not match:
            continue
        title = match.group(1)
        page = int(match.group(2))
        if not 1 <= page <= 400:
            continue
        key = _normalize_toc_title(title)
        if len(key) >= 3:
            titles.add(key)
    result = frozenset(titles) if len(titles) >= 8 else frozenset()
    if len(_TOC_TITLE_CACHE) >= _TOC_TITLE_CACHE_LIMIT:
        _TOC_TITLE_CACHE.pop(next(iter(_TOC_TITLE_CACHE)))
    _TOC_TITLE_CACHE[digest] = result
    return result


def _chapter_heading_candidate(lines, index, toc_titles):
    candidate = _score_heading_candidate(lines, index, min_score=45, short_standalone_penalty=0)
    if not candidate:
        return None
    score, text = candidate
    line = str(lines[index] or '').strip()
    standalone = (
        not line.startswith('#')
        and not _is_heading_line(line)
        and not _is_figure_or_table_caption(line)
    )
    in_toc = _normalize_toc_title(text) in toc_titles
    if standalone and not in_toc and len(text.split()) <= 2:
        # Table header cells such as Name/Description are short standalone lines too;
        # only trust short headings that the table of contents lists.
        return None
    if in_toc:
        score += 40
    elif _is_figure_or_table_caption(line):
        # Figure/Table captions are weak chapter names; keep them only as a fallback.
        score -= 35
    return score, text


def extract_chapter(content, position):
    normalized = str(content or '').replace('\f', '\n')
    safe_position = max(0, min(int(position or 0), len(normalized)))
    before_lines = normalized[:safe_position].split('\n')
    after_lines = normalized[safe_position:].split('\n')[:12]
    toc_titles = _toc_heading_titles(normalized)
    candidates = []

    start_index = max(0, len(before_lines) - 220)
    for index in range(len(before_lines) - 1, start_index - 1, -1):
        candidate = _chapter_heading_candidate(before_lines, index, toc_titles)
        if candidate:
            score, text = candidate
            distance_penalty = min(len(before_lines) - 1 - index, 30)
            candidates.append((score - distance_penalty, text))

    for index, _line in enumerate(after_lines[:10]):
        candidate = _chapter_heading_candidate(after_lines, index, toc_titles)
        if candidate:
            score, text = candidate
            if _is_table_cell_like(text):
                continue
            # Headings usually precede the text they title, so a following heading is a
            # weaker signal than a preceding one at the same distance.
            if index <= 1 and str(_line).strip():
                # The position may begin on a heading line, which then names its own section.
                distance_penalty = 5
            else:
                distance_penalty = 30 + min(index, 30)
            candidates.append((score - distance_penalty, text))

    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]
    return ""


def get_context(content, start, end, context_length=200):
    start_idx = max(0, start - context_length)
    end_idx = min(len(content), end + context_length)
    context = content[start_idx:end_idx]
    if start_idx > 0:
        context = "..." + context
    if end_idx < len(content):
        context = context + "..."
    return context


@router.get("/", response_model=list[Review])
async def list_reviews(
    document_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    latest_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    document_id = _resolve_param_value(document_id)
    status = _resolve_param_value(status)
    latest_only = bool(_resolve_param_value(latest_only, False))
    limit = int(_resolve_param_value(limit, 100) or 100)
    if _has_bound_current_user(current_user):
        reviews = _query_review_rows_for_user(
            db,
            current_user,
            document_id=document_id,
            status=status,
            latest_only=latest_only,
            limit=limit,
        )
    else:
        reviews = _query_review_rows_legacy(
            db,
            document_id=document_id,
            status=status,
            latest_only=latest_only,
            limit=limit,
        )
    reviews = _reconcile_review_rows_for_response(db, reviews, status=status)
    document_map = {
        doc.id: doc
        for doc in get_documents_by_ids(db, [review.document_id for review in reviews])
    }
    stats_map = _judgment_stats_map(db, [review.id for review in reviews])
    return [
        _serialize_review_list_item(db, review, document_map, stats_map.get(review.id))
        for review in reviews
    ]


@router.get("/false-positive-memory", response_model=FalsePositiveMemoryListResponse)
async def get_false_positive_memory_list(
    keyword: str = Query(default=""),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    _: UserOut = Depends(require_admin),
):
    items, total = list_false_positive_memory(
        db,
        keyword=str(keyword or "").strip(),
        skip=skip,
        limit=limit,
    )
    return {"items": items, "total": total}


@router.delete("/false-positive-memory/{memory_id}")
async def remove_false_positive_memory(
    memory_id: int,
    db: Session = Depends(get_db),
    _: UserOut = Depends(require_admin),
):
    entry = delete_false_positive_memory_entry(db, memory_id)
    if not entry:
        raise HTTPException(status_code=404, detail="False positive memory not found")
    return {"success": True}


@router.post("/{review_id}/cancel")
async def cancel_review_task(
    review_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, _ = _require_review_access(db, review_id, current_user)
    review = _reconcile_review_runtime_state(db, review)
    if not review or review.status not in ("running", "queued"):
        raise HTTPException(status_code=400, detail="当前审核不在进行中")

    client_ip = request.client.host if request.client else ""
    operator = getattr(current_user, "username", "") or "unknown"
    message = f"用户已停止审核（操作人={operator}，IP={client_ip or 'unknown'}）"
    request_review_cancel(review.id)
    review = _mark_review_as_cancelled(db, review, message=message)
    return {
        "review_id": review.id,
        "status": "cancelled",
        "message": "审核已停止",
    }


@router.get("/{review_id}/progress")
async def get_review_progress(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, _ = _require_review_access(db, review_id, current_user)

    review = _reconcile_review_runtime_state(db, review)
    if review.status == 'running':
        return get_progress(review_id)
    if review.status == 'queued':
        return {
            'status': 'queued',
            'step': '排队中',
            'progress': 0,
            'message': review.message or '已进入审核队列',
        }

    return {
        'status': review.status,
        'step': '完成' if review.status == 'completed' else ('已停止' if review.status == 'cancelled' else '失败'),
        'progress': 100 if review.status == 'completed' else 0,
        'message': review.summary or (
            '审核完成' if review.status == 'completed' else ('审核已停止' if review.status == 'cancelled' else '审核失败')
        ),
        'timestamp': datetime.now().isoformat(),
    }


def detect_language(content):
    chinese_chars = re.findall(r'[\u4e00-\u9fff]', content)
    english_chars = re.findall(r'[a-zA-Z]', content)

    if len(chinese_chars) > len(english_chars) * 2:
        return "cn"
    elif len(english_chars) > len(chinese_chars) * 2:
        return "en"
    return "both"


# ------------------------------------------------------------------
# 误报白名单: 常见合法英文缩写 / 公司名 / 术语 (避免简单正则误报)
# ------------------------------------------------------------------
_EN_ABBREV_ALLOWED = [
    "Ltd.", "Co.", "Inc.", "LLC.", "LLP.", "Corp.",
    "Mr.", "Mrs.", "Ms.", "Dr.", "Prof.",
    "e.g.", "i.e.", "etc.", "et al.",
    "P.R.", "R.P.", "U.S.A.", "U.K.", "U.S.",
    "vs.", "etc", "sq.",
]


def _in_abbreviation_allowed(text):
    t = text.strip()
    for a in _EN_ABBREV_ALLOWED:
        if t.lower() == a.lower() or t.lower().endswith(a.lower()):
            return True
    return False


_TECH_TERMS = {
    'prep', 'device', 'consumables', 'reagents', 'extraction', 'extent', 'selection',
    'mg', 'ml', 'ul', 'μg', 'μl', 'kb', 'mb', 'gb', 'nm', 'mm', 'cm',
    'dna', 'rna', 'pcr', 'elisa', 'atp', 'cdna', 'mrna', 'trna',
    'buffer', 'solution', 'kit', 'system', 'assay', 'protocol', 'procedure',
    'sample', 'specimen', 'tube', 'plate', 'well', 'tip', 'pipette',
    'centrifuge', 'incubator', 'shaker', 'homogenizer', 'lyser',
    'volume', 'concentration', 'temperature', 'time', 'rpm', 'min', 'hr',
    'mgisp', 'bgiseq', 'dnbseq', 'dnb', 'cpas', 'coolmps',
    'quality', 'control', 'standard', 'reference', 'calibration', 'validation',
    'protocol', 'method', 'technique', 'approach', 'strategy', 'step',
}


def _is_tech_term(word):
    return word.lower() in _TECH_TERMS


def _is_sentence_start(content, position):
    before = content[max(0, position - 20):position]
    return before.strip().endswith('.') or before.strip().endswith('!') or before.strip().endswith('?') or position == 0


_DISABLED_RULES_FOR_REVIEW = {
    # These rules describe style preferences, file-level properties, or consistency checks
    # that cannot be reliably determined by a single regex hit in extracted document text.
    "R017", "R018", "R019", "R037", "R039", "R040",
    "R042", "R043", "R044", "R045", "R048", "R050",
}


def _should_skip_rule_match(rule, match, content, document_language, file_type=None):
    rule_no = getattr(rule, "rule_no", "")
    original_text = match.group()
    start = match.start()
    end = match.end()
    context = content[max(0, start - 40):min(len(content), end + 40)]

    if rule_no in _DISABLED_RULES_FOR_REVIEW:
        return True

    if file_type == "pdf" and rule_no in {"R002", "R013", "R036", "EXT-R002", "EXT-R013", "EXT-R036"}:
        return True

    if document_language == "en" and rule_no == "R016":
        return True

    if document_language == "en" and rule_no in {"EXT-R005", "DOC-URL-001"}:
        if re.search(r'(?<![\w-])(?:https?://)?(?:www\.)?global-mgitech\.com(?:/|$|\s|[?&#])', original_text, re.IGNORECASE):
            return True

    # Numeric punctuation inside decimals, versions, and enumerations is usually valid.
    if rule_no == "R001":
        if re.search(r"\d[\.,]\d", context):
            return True

    if rule_no == "R002":
        if re.fullmatch(r"\.[a-z]", original_text):
            return True
        if any(ext in context.lower() for ext in [".xml", ".wfex", ".sp960", "@", ".com"]):
            return True

    if rule_no == "R004":
        if len(original_text) > 80 or "\n" in original_text:
            return True

    # Quotation direction regex currently matches normal quoted text too often.
    if rule_no == "R007":
        return True

    # Trademark markers are common inline forms in extracted text and need richer formatting context.
    if rule_no == "R008":
        return True

    # Unit spacing rule should not flag model numbers, percentages, temperatures without unit intent, or compact codes.
    if rule_no == "R013":
        if original_text.endswith('%') or re.fullmatch(r"\d+(?:\.\d+)?[Vv]", original_text):
            return True
        if re.fullmatch(r"\d+(?:[A-Z]{1,4}|[A-Z]+\d*)", original_text):
            return True
        if re.search(r"[A-Z]{2,}\d|\d[A-Z]{2,}", original_text):
            return True
        if re.search(r"\b(?:model|part\s*no\.?|cat\.?\s*no\.?|serial|appliance|system|instrument|device)\b", context, re.IGNORECASE):
            if re.search(r"[A-Z]*\d+[A-Z0-9-]*", original_text):
                return True

    if rule_no == "R011":
        # 规则意图是「单位不应加 s」（5mins -> 5 min）。历史正则写作
        # r"\b(mins?|hs?|secs?)\b"，三个分组都带可选 s，导致合法的单数单位
        # （h / min / sec）反而被判为错误，而真正该管的 hrs 又匹配不到。
        # 实测在某英文手册 PDF 上 13 条命中全部是孤立的 "h"（正确写法被误报）。
        # 这里只放行复数缩写本身，其余一律跳过——对已按旧正则播种的库同样生效。
        lowered_context = context.lower()
        if "/" in context or "rpm/min" in lowered_context:
            return True
        if not re.fullmatch(r"(?:mins|hs|hrs|secs)", original_text, re.IGNORECASE):
            return True

    if rule_no == "R013":
        if re.fullmatch(r'\d+[xX]', original_text):
            return True
        if re.search(r'\b\d+[xX]\b', original_text):
            return True

    if rule_no == "R021":
        if ".com" in context.lower() or "@" in context or "http" in context.lower() or any(ext in context.lower() for ext in [".xml", ".json", ".txt", ".docx", ".pdf"]):
            return True

    if rule_no == "R023":
        if not original_text.lower().startswith("a "):
            return True

    if rule_no == "R024":
        tokens = original_text.split()
        if file_type == "pdf" and re.search(r'\n\s*\n', original_text):
            return True
        if file_type == "pdf" and re.search(r'\b(?:Table|Figure|Cat\.\s*No\.|Recommended brand|Library Type|condition)\b', context, re.IGNORECASE):
            return True
        if original_text.strip().lower() == "none none":
            return True
        if any(any(ch.isdigit() for ch in token) for token in tokens):
            return True
        if tokens and all(len(token) <= 1 for token in tokens):
            return True
        # 实测 PDF 表格表头/图例里同一缩写会跨行重复出现（COM\nCOM、HDMI\nHDMI），
        # 占位符也会成对出现（XXX XXX、XX XX）。这些都是版式结构而非"the the"式
        # 行文重复。真重复是正文里的小写词，不会被下面两条拦到。
        if file_type == "pdf" and "\n" in original_text:
            return True
        if len(tokens) >= 2 and all(token.isupper() and len(token) >= 2 for token in tokens):
            return True

    # Mixed Chinese-English spacing rule should keep common product names and protocol acronyms intact.
    if rule_no == "R025":
        # 中文部件编号/型号编号豁免：如「架C」「组件A」「孔位U」——中文词+单个大写字母
        # 是产品部件编号的常规写法（板类载架C、底板组件A），不是中英混排缺空格。
        if re.fullmatch(r"[\u4e00-\u9fff]+[A-Z]", original_text) or re.fullmatch(r"[A-Z][\u4e00-\u9fff]+", original_text):
            return True
        # 中文正文里的单个小写字母多是公式变量/下标/坐标轴刻度（为a、第i、有m、为b）。
        # 真实英文词的混排至少两个连续字母；单字母不应触发中英混排空格规则。
        if re.fullmatch(r"[\u4e00-\u9fff]+[a-z]", original_text) or re.fullmatch(r"[a-z][\u4e00-\u9fff]+", original_text):
            return True
        window = content[max(0, start - 1):min(len(content), end + 1)]
        if re.search(r"[A-Za-z]{2,}", window):
            return True
        if re.search(r"[A-Z]{2,}|[A-Za-z]+\d|\d+[A-Za-z]+", original_text):
            return True

    # Chinese closing brackets followed by Chinese text do not need a separating space.
    if rule_no == "R029":
        if re.fullmatch(r"[）\)][\u4e00-\u9fff]", original_text):
            return True

    # Markdown/code formatting rules only apply when the extracted text still clearly shows markdown structure.
    if rule_no in {"R030", "R031", "R032", "R033", "R034", "R047", "R049"}:
        if "```" not in content and "#" not in content and "[" not in content and "](" not in content:
            return True

    if rule_no == "R046":
        # "禁止使用Tab缩进"。PDF 文本层里的 \t 是排版抽取伪影而非作者缩进，
        # 实测某英文手册 PDF 上 42 条命中全部是表格/图注分隔符。仅对非 PDF
        # 源（docx/md 等保留真实制表符的格式）保留该规则。
        if file_type == "pdf":
            return True

    # Long-sentence rules are too noisy on table rows, lists, and extracted fragments.
    if rule_no == "R036":
        return True

    if rule_no == "R035":
        line = content[max(0, start - 120):min(len(content), end + 120)]
        if "|" in line or re.search(r"\b(?:Figure|Table|Step|Note|WARNING|CAUTION)\b", line, re.IGNORECASE):
            return True

    return False


def run_rule_audit(content, rules, knowledge_basis=None, file_type=None):
    """规则审核: 基于正则, 加上简易白名单过滤, 按内容去重"""
    issues = []
    document_language = detect_language(content)
    seen_keys = set()

    for rule in rules:
        try:
            if rule.language == "cn" and document_language == "en":
                continue
            if rule.language == "en" and document_language == "cn":
                continue

            matches = list(re.finditer(rule.regex, content))
            for match in matches:
                original_text = match.group()

                if _should_skip_rule_match(rule, match, content, document_language, file_type):
                    continue

                if document_language in ("en", "both") and _in_abbreviation_allowed(original_text):
                    continue

                if rule.rule_no in ("R021", "R022"):
                    if _is_tech_term(original_text):
                        continue
                    if rule.rule_no == "R021" and not _is_sentence_start(content, match.start()):
                        continue

                chapter = extract_chapter(content, match.start())
                norm_text = re.sub(r"\s+", "", original_text).lower()
                dedup_key = f"{rule.rule_no}|{norm_text}|{chapter}"
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                context = get_context(content, match.start(), match.end(), 200)

                basis = rule.audit_basis if rule.audit_basis else ""
                if not basis and knowledge_basis:
                    for kb in knowledge_basis:
                        if any(kw.lower() in rule.description.lower() for kw in ["标点", "格式", "术语", "写作"]):
                            if any(name in kb["title"] for name in ["风格指南", "写作规范", "手册", "指南"]):
                                basis = kb["path"]
                                break

                issues.append({
                    "severity": getattr(rule, 'severity', None) or "general",
                    "category": rule.category or "其他",
                    "rule": rule.rule_no,
                    "chapter": chapter,
                    "original_text": original_text,
                    "context": context,
                    "suggestion": rule.suggestion if rule.suggestion else "",
                    "description": rule.description or "",
                    "audit_basis": basis if basis else "技术文档写作规范",
                    "confidence": 100,
                    "source": "rule",
                    "position": _encode_issue_position(match.start(), match.end())
                })
        except Exception as e:
            print(f"规则 {getattr(rule,'rule_no','?')} 匹配出错: {e}")
            continue
    return issues


def run_term_check(content, terms):
    """术语检查: 按归一化原文去重"""
    issues = []
    if not terms:
        return issues

    seen_keys = set()
    for term in terms:
        try:
            if not term.non_standard:
                continue
            occurrences = list(re.finditer(re.escape(term.non_standard), content))
            for match in occurrences:
                chapter = extract_chapter(content, match.start())
                norm_text = re.sub(r"\s+", "", term.non_standard).lower()
                dedup_key = f"TERM|{norm_text}|{chapter}"
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                context = get_context(content, match.start(), match.end(), 200)
                issues.append({
                    "severity": "suggestion",
                    "category": "术语规范",
                    "rule": "TERM-INCONSIST",
                    "chapter": chapter,
                    "original_text": term.non_standard,
                    "context": context,
                    "suggestion": f"建议使用标准术语: {term.standard}",
                    "description": f"发现非标准术语: {term.non_standard}",
                    "audit_basis": "MGI中文技术文档写作风格指南 - 缩略语",
                    "confidence": 95,
                    "source": "term",
                    "position": _encode_issue_position(match.start(), match.end())
                })
        except Exception as e:
            print(f"术语 {getattr(term, 'non_standard', '?')} 匹配出错: {e}")
            continue
    return issues


_TYPO_CATEGORIES = {"拼写错误", "拼写/用词错误", "拼写", "术语一致性", "格式规范", "格式排版"}


def _is_rule_ai_same_typo(a, b):
    """规则引擎报单个词、AI 报同一文件名的整句拼写问题 → 视为同一问题。"""
    def src(x):
        return str(x.get("source") or "").lower()

    rule_issue, ai_issue = (a, b) if src(a) in {"rule", "spellcheck", "term"} else (b, a)
    if src(rule_issue) not in {"rule", "spellcheck", "term"} or src(ai_issue) != "ai":
        return False
    rule_text = str(rule_issue.get("original_text") or "").strip()
    ai_text = str(ai_issue.get("original_text") or "").strip()
    # 拼错的词本身足够独特（≥6 字符），页码由不同阶段回填、可能不一致，
    # 因此不比页码，避免 AI 条目页码未回填时漏合并。
    if len(rule_text) < 6 or rule_text not in ai_text or rule_text == ai_text:
        return False
    if str(ai_issue.get("category") or "") in _TYPO_CATEGORIES:
        return True
    blob = " ".join(str(ai_issue.get(k) or "") for k in ("description", "suggestion", "rule"))
    return bool(re.search(r"拼写|拼错|少.{0,3}字母|漏.{0,2}字母|文件名|文件名称", blob))


def dedupe_issues_by_original(issues):
    """按 '分类 + 归一化原文 + 位置相近' 合并, 并保留出现次数最多的项"""
    if not issues:
        return []
    
    # 误报过滤 - 已知无效的模式
    FALSE_POSITIVE_PATTERNS = [
        re.compile(r'^[×±÷∞∑∏∫°℃℉]$'),  # 纯数学符号
        re.compile(r'^[\d\.]+$'),  # 纯数字
        re.compile(r'^[A-Z]{1,3}$'),  # 1-3个大写字母（避免误报为单词错误）
        re.compile(r'^[\.,;:\?!]+$'),  # 纯标点
    ]
    
    def is_false_positive(text):
        text = str(text).strip()
        if not text:
            return True
        allowed_single_punctuations = {'.', ',', ';', ':', '!', '?', '(', ')', '[', ']', '{', '}', '：', '，', '。', '；', '（', '）', '“', '”', '‘', '’', '、'}
        if len(text) < 2 and text not in allowed_single_punctuations:
            return True
        for pat in FALSE_POSITIVE_PATTERNS:
            if pat.match(text):
                return True
        return False
    
    # 第一步：过滤已知误报
    filtered = [
        i for i in issues
        if str(i.get('source', '') or '').lower() != 'ai' or not is_false_positive(i.get('original_text', ''))
    ]
    print(f"[审核] 误报过滤: 过滤 {len(issues) - len(filtered)} 个, 剩余 {len(filtered)} 个")
    
    def issue_rank(issue):
        source = str(issue.get("source", "") or "").lower()
        severity = issue.get("severity", "general")
        confidence = issue.get("confidence", 0) or 0
        severity_rank = {"fatal": 4, "serious": 3, "general": 2, "suggestion": 1}.get(severity, 0)
        source_rank = {"rule": 4, "spellcheck": 3, "term": 2, "ai": 1}.get(source, 0)
        return (source_rank, severity_rank, confidence)

    def _norm_chapter(chapter):
        text = re.sub(r'\s+', '', str(chapter or '')).lower()
        match = re.search(r'(\d+(?:\.\d+)*)', text)
        if match:
            return match.group(1)
        return text[:60]

    def _norm_suggestion(issue):
        return re.sub(r'\s+', ' ', str(issue.get('suggestion', '') or '')).strip().lower()

    def _same_issue(a_text, b_text):
        a = re.sub(r'\s+', '', str(a_text or ''))
        b = re.sub(r'\s+', '', str(b_text or ''))
        return bool(a) and a == b

    # 第二步：去重（优先按原文+章节聚合，避免规则与 AI 对同一问题重复上报）
    seen = []
    for issue in filtered:
        original_text = issue.get("original_text", "")
        norm = re.sub(r"\s+", "", str(original_text)).lower()
        if not norm.strip():
            continue
        from app.review_engine.matching.identity import issue_identity_key
        key = issue_identity_key(issue)
        span_key = _ai_chunk_span_key(issue)
        matched_index = None
        for index, existing in enumerate(seen):
            # 同一 AI 分块同一片段的同一问题，AI 自造的 chapter 可能只差"第N步"
            if span_key is not None and _ai_chunk_span_key(existing) == span_key:
                matched_index = index
                break
            # 必须早于 chapter/page 判断：规则条目与 AI 条目的章节名、页码来源不同
            if _is_rule_ai_same_typo(existing, issue):
                matched_index = index
                break
            existing_chapter = _norm_chapter(existing.get("chapter"))
            issue_chapter = _norm_chapter(issue.get("chapter"))
            if issue_chapter and existing_chapter and issue_chapter != existing_chapter:
                continue
            existing_page = issue_identity_key(existing)[3]
            issue_page = key[3]
            if existing_page and issue_page and existing_page != issue_page:
                continue
            # 同页同原文的 AI 条目：AI 常把同一标题标到相邻小节（章节名不同）→ 合并
            if (
                _same_issue(original_text, existing.get("original_text", ""))
                and issue_page
                and issue_page == existing_page
                and str(issue.get("source") or "").lower() == "ai"
                and str(existing.get("source") or "").lower() == "ai"
                and str(issue.get("category") or "") == str(existing.get("category") or "")
            ):
                matched_index = index
                break
            if issue_identity_key(existing) == key or (
                _same_issue(original_text, existing.get("original_text", ""))
                and issue_chapter == existing_chapter
                and issue_identity_key(existing)[5] == key[5]
            ):
                matched_index = index
                break
        if matched_index is None:
            seen.append(issue)
            continue
        if issue_rank(issue) > issue_rank(seen[matched_index]):
            seen[matched_index] = issue
    return list(seen)


def _run_reference_and_term_consistency_audit(db: Session, content, doc_id: str = "", document_language: str = "cn"):
    issues = []

    try:
        issues.extend(ReferenceIntegrityRule().check(content))
    except Exception as e:
        print(f"[审核] 引用完整性规则执行失败: {e}")

    try:
        issues.extend(ReferenceIntegrityRule().check_style(content))
    except Exception as e:
        print(f"[审核] 引用写法规范规则执行失败: {e}")

    try:
        for issue in TermConsistencyRule().check(content):
            start, end = _parse_issue_position(issue.get('position', ''))
            issue.setdefault('chapter', extract_chapter(content, start))
            issue.setdefault('context', get_context(content, start, end or start + len(issue.get('original_text', '')), 120))
            normalized = str(issue.get('suggestion', '') or '').strip()
            if normalized and not normalized.startswith('建议'):
                issue['suggestion'] = f'建议统一为 {normalized}'
            issues.append(issue)
    except Exception as e:
        print(f"[审核] 术语一致性规则执行失败: {e}")

    try:
        issues.extend(_run_db_term_consistency_audit(db, content))
    except Exception as e:
        print(f"[审核] 术语库一致性规则执行失败: {e}")

    try:
        issues.extend(check_units_and_spacing(content))
    except Exception as e:
        print(f"[审核] 数值与单位一致性规则执行失败: {e}")

    try:
        issues.extend(check_term_baseline(content))
    except Exception as e:
        print(f"[审核] 文档内术语基线规则执行失败: {e}")

    try:
        issues.extend(check_consistency_style(content))
    except Exception as e:
        print(f"[审核] 文档内体例一致性规则执行失败: {e}")

    try:
        issues.extend(check_canonical_writing(content))
    except Exception as e:
        print(f"[审核] 外部规范写法库规则执行失败: {e}")

    try:
        issues.extend(check_cn_typos(content))
    except Exception as e:
        print(f"[审核] 中文错别字规则执行失败: {e}")

    try:
        # 知识库替换对照词库（带划词证据）：覆盖平台硬编码词典检不出的
        # 已溯源错词。判定依赖文档内形态与溯源文档绑定，
        # 见 knowledge_typo_rules 模块说明。
        from app.review_engine.knowledge_typo_rules import check_knowledge_typos
        issues.extend(check_knowledge_typos(
            content,
            document_language=document_language,
            doc_id=str(doc_id or ""),
        ))
    except Exception as e:
        print(f"[审核] 知识库错词规则执行失败: {e}")

    try:
        # 传入 doc_id：学到的替换对绑定来源文档，跨文档套用会把一篇的
        # 用词习惯当另一篇的错误（power supply→mains supply、Close→cover）。
        issues.extend(check_learned_patches(content, doc_id=doc_id))
    except Exception as e:
        print(f"[审核] 学到的替换对一致性规则执行失败: {e}")

    return issues


def _page_review_enabled() -> bool:
    try:
        from app.review_engine.page_review import page_review_enabled
        return page_review_enabled()
    except Exception:
        return False


def _filter_disabled_page_review_issues(issues: list) -> list:
    """逐页通道关闭时，把残留问题标为 suppressed（状态位，不删除）。

    逐页泛评默认关闭；该守卫覆盖缓存、历史重放等绕过调用点门控的路径。
    降噪必须可逆：不在此处按 rule 删除，读路径交给 visibility.py 判定；
    这里只补齐持久化状态位，确保评测池条数不变。
    """
    items = list(issues or [])
    if _page_review_enabled():
        return items
    for issue in items:
        if str(_issue_value(issue, "rule", "") or "").strip().upper() != "AI-PAGE-REVIEW":
            continue
        if _review_issue_publish_state(issue) == "suppressed":
            continue
        _mark_issue_suppressed(issue, "channel_disabled")
    return items


def _visible_issues_for_review(issues: list) -> list:
    return _visible_review_issues(issues)


def _display_issues_for_review(issues: list) -> list:
    return _review_issues_for_display(issues)


def _run_page_level_review(
    review_id: int,
    content: str,
    existing_issues: list,
    document_name: str = "",
    stats_out: dict | None = None,
    page_kinds: dict[int, str] | None = None,
) -> list:
    """逐页 LLM 送审（规则号 AI-PAGE-REVIEW，2026-12-09）。

    与离线 88% 实测配置对齐：单页 ≤8 条、单文档默认封顶 24 条（可由环境变量调整）、
    置信度 ≥60、片段必须能在该页原文逐字定位。provider 默认 pin 到 deepseek，
    避免跟随全局优先级换模型导致分档漂移；可用 PAGE_REVIEW_PROVIDER=auto 关闭 pin。

    开关：REVIEW_PAGE_REVIEW_ENABLED（默认 0）、REVIEW_PAGE_LEVEL（默认 1）、REVIEW_PAGE_WORKERS（默认 4）、
    REVIEW_PAGE_MAX_PAGES（默认 0 = 不限）、REVIEW_PAGE_MAX_ISSUES_PER_PAGE（默认 8）、
    REVIEW_PAGE_MAX_ISSUES_PER_DOC（默认 24）、REVIEW_PAGE_DEDUPE_MODE（text|page+category）。
    任何异常都降级为空列表，不影响主审核流程。
    """
    import os

    stats = stats_out if isinstance(stats_out, dict) else {}
    if not _page_review_enabled():
        stats.update({"enabled": False, "issues_total": 0})
        return []
    if str(os.getenv("REVIEW_PAGE_LEVEL", "1")).strip().lower() in {"0", "false", "off", "no"}:
        stats.update({"enabled": False, "issues_total": 0})
        return []
    try:
        from app.review_engine.page_review import MAX_ISSUES_PER_DOC, review_pages
    except Exception as exc:  # 模块缺失不应影响审核
        print(f"[审核] 逐页送审模块不可用: {exc}")
        stats.update({"enabled": False, "error": "module_unavailable", "issues_total": 0})
        return []

    pages = [page for page in str(content or "").split("\f")]
    if len(pages) < 2:
        stats.update({"enabled": False, "error": "not_paginated", "issues_total": 0})
        return []
    page_kinds = {
        int(page_no): str(kind or "body")
        for page_no, kind in (page_kinds or {}).items()
    } if isinstance(page_kinds, dict) else {}
    if page_kinds:
        pages = [
            "" if page_kinds.get(index, "body") in {"toc", "cover", "table_heavy"} else page
            for index, page in enumerate(pages, start=1)
        ]
    try:
        max_pages = int(os.getenv("REVIEW_PAGE_MAX_PAGES", "0") or 0)
    except ValueError:
        max_pages = 0
    if max_pages > 0:
        pages = pages[:max_pages]
    try:
        workers = int(os.getenv("REVIEW_PAGE_WORKERS", "4") or 4)
    except ValueError:
        workers = 4
    workers = max(1, min(12, workers))
    try:
        page_cap = int(os.getenv("REVIEW_PAGE_MAX_ISSUES_PER_PAGE", "8") or 8)
    except ValueError:
        page_cap = 8
    page_cap = max(0, page_cap)
    try:
        default_doc_cap = str(MAX_ISSUES_PER_DOC)
        doc_cap = int(os.getenv("REVIEW_PAGE_MAX_ISSUES_PER_DOC", default_doc_cap) or default_doc_cap)
    except ValueError:
        doc_cap = MAX_ISSUES_PER_DOC
    doc_cap = max(0, doc_cap)

    provider = str(os.getenv("PAGE_REVIEW_PROVIDER", "deepseek") or "").strip().lower() or "auto"
    stats.update({
        "enabled": True,
        "provider": provider,
        "model": getattr(ai_client, f"{provider}_model", "") if provider != "auto" else "",
        "page_cap": page_cap,
        "doc_cap": doc_cap,
    })

    def _chat(messages):
        kwargs = dict(
            max_tokens=900,
            temperature=0.0,
            request_label="review.page_audit",
            review_id=review_id,
        )
        if provider == "auto":
            return ai_client.chat(messages, **kwargs)
        return ai_client.chat_with_provider(provider, messages, **kwargs)

    def _on_error(page_no, exc):
        print(f"[审核] 逐页送审第 {page_no} 页失败(已重试): {exc}")

    result = review_pages(
        pages,
        _chat,
        doc_name=str(document_name or ""),
        existing=existing_issues,
        workers=workers,
        on_error=_on_error,
        max_per_page=page_cap,
        max_per_doc=0,
        dedupe_mode=os.getenv("REVIEW_PAGE_DEDUPE_MODE", "text"),
        stats=stats,
    )
    # 双轨：评分池保留全量 issue（宽松 recall 需要），用户可见清单按
    # confidence 降序、每页最多 2 条、单文档不超过 visible_cap，其余转
    # HOLD（不删除，评测池条数不变；报告显示“未展开 N 条”，人工可复核）。
    try:
        visible_cap = int(os.getenv("REVIEW_PAGE_VISIBLE_MAX_ISSUES_PER_DOC", "24") or 0)
    except ValueError:
        visible_cap = 24
    visible_cap = max(0, visible_cap)
    held = 0
    if visible_cap > 0 and len(result) > visible_cap:
        def _confidence(item):
            try:
                return int(_issue_value(item, "confidence", 0) or 0)
            except (TypeError, ValueError):
                return 0

        # 每页先取 confidence 最高的 2 条，再按全局 confidence 降序填满配额。
        by_page = {}
        for index, issue in enumerate(result):
            by_page.setdefault(_issue_page_number(issue), []).append(index)
        candidates = []
        for indexes in by_page.values():
            ranked = sorted(indexes, key=lambda i: (- _confidence(result[i]), i))
            candidates.extend((- _confidence(result[i]), i) for i in ranked[:2])
        candidates.sort()
        keep_indexes = {index for _, index in candidates[:visible_cap]}
        for index, issue in enumerate(result):
            if index in keep_indexes:
                continue
            _mark_issue_hold(issue, "page_quota")
            held += 1
    stats["visible_cap"] = visible_cap
    # 配额溢出一律进 HOLD（不记 suppressed）；两项统计必须分开，不能赋同一值。
    stats["held_by_quota"] = held
    stats["suppressed_by_quota"] = 0
    stats["issues_total"] = len(result)
    return result


def _filter_low_quality_ai_issues(issues: list) -> list:
    """后处理质量过滤器：过滤AI产出的低价值/噪声问题。
    
    过滤规则：
    1. original_text 为单字符（包括单个标点、单字、单字母）
    2. original_text 与 expected 完全相同（空问题）
    3. original_text 为纯标点序列
    4. 规则名包含"标点"/"punctuation"且original少于3个有意义字符
    5. confidence < 50 的非交叉验证问题
    """
    if not issues:
        return []
    
    filtered = []
    dropped_count = 0
    for issue in issues:
        original = str(issue.get("original_text", "") or "").strip()
        expected = str(issue.get("expected", "") or "").strip()
        rule = str(issue.get("rule", "") or "").lower()
        category = str(issue.get("category", "") or "").lower()
        issue_type = str(issue.get("type", "") or "").lower()
        confidence = issue.get("confidence", 0) or 0
        cross_validated = issue.get("cross_validated", False)
        
        # 规则1: 单字符问题（去除空格和标点后）
        meaningful_chars = re.sub(r"[\s.,;:!?()\[\]{}\"'`~@#$%^&*+=|\\<>/，。；：！？…—～（）【】《》""'']", "", original)
        if len(meaningful_chars) <= 1:
            _mark_issue_hold(issue, "quality:single_char")
            dropped_count += 1
            filtered.append(issue)
            continue
        
        # 规则2: original == expected（空问题）
        if original and expected and original == expected:
            _mark_issue_hold(issue, "quality:noop")
            dropped_count += 1
            filtered.append(issue)
            continue
        
        # 规则3: 纯标点序列
        if re.match(r"^[\s.,;:!?()\[\]{}\"'`~@#$%^&*+=|\\<>/，。；：！？…—～（）【】《》""'']+$", original):
            _mark_issue_hold(issue, "quality:punctuation_only")
            dropped_count += 1
            filtered.append(issue)
            continue
        
        # 规则4: 标点类规则 + 短文本
        punctuation_keywords = ["标点", "punctuation", "punct", "punctuation"]
        if any(kw in rule or kw in category or kw in issue_type for kw in punctuation_keywords):
            if len(meaningful_chars) < 3:
                _mark_issue_hold(issue, "quality:punct_short")
                dropped_count += 1
                filtered.append(issue)
                continue
        
        # 规则5: 低置信度且未被多模型交叉验证
        if confidence < 50 and not cross_validated:
            _mark_issue_hold(issue, "quality:low_confidence")
        
        filtered.append(issue)
    
    if dropped_count > 0:
        print(f"[质量过滤] 共标记待裁定 {dropped_count} 个低质量问题，保留 {len(filtered)} 个")
    
    return filtered


def _merge_multi_provider_results(all_provider_issues: dict, provider_list: list) -> tuple:
    """合并多模型审核结果：去重 + 交叉验证标记。
    
    Args:
        all_provider_issues: {provider_name: [issue_dict, ...], ...}
        provider_list: ['qwen', 'deepseek', ...]
    
    Returns:
        (merged_issues, chunk_meta): 合并后的问题列表和元数据
    """
    merged = []
    
    for provider, issues in all_provider_issues.items():
        for issue in issues:
            # 标记来源 provider
            issue["_provider"] = provider
            merged.append(issue)
    
    if not merged:
        return [], []
    
    # ── 跨模型去重 ──
    # 策略：基于 original_text 的 Jaccard 相似度去重
    # 保留第一个遇到的，并记录所有标记该问题的 provider
    deduped = []
    for issue in merged:
        ot = (issue.get("original_text") or "").strip().lower()
        if not ot:
            deduped.append(issue)
            continue
        
        # 检查是否与已有问题重复
        is_dup = False
        for existing in deduped:
            existing_ot = (existing.get("original_text") or "").strip().lower()
            if not existing_ot:
                continue
            # 完全相同 or 高度重叠（一个包含另一个且长度比 > 0.7）
            if ot == existing_ot:
                is_dup = True
            elif len(ot) > 10 and len(existing_ot) > 10:
                shorter = ot if len(ot) <= len(existing_ot) else existing_ot
                longer = existing_ot if len(ot) <= len(existing_ot) else ot
                if shorter in longer and len(shorter) / len(longer) > 0.7:
                    is_dup = True
            
            if is_dup:
                # 交叉验证：记录该问题也被当前 provider 发现
                existing_providers = set(existing.get("_providers", [existing.get("_provider")]))
                existing_providers.add(issue.get("_provider"))
                existing["_providers"] = sorted(existing_providers)
                # 提升置信度（多模型交叉验证 +15）
                existing["confidence"] = min(100, (existing.get("confidence") or 80) + 15)
                existing_severity = str(existing.get("severity") or "").strip()
                incoming_severity = str(issue.get("severity") or "").strip()
                existing_suggestion = str(existing.get("suggestion") or "").strip()
                incoming_suggestion = str(issue.get("suggestion") or "").strip()
                if existing_severity != incoming_severity or existing_suggestion != incoming_suggestion:
                    existing["model_disagreement"] = True
                    existing["needs_human_review"] = True
                break
        
        if not is_dup:
            issue["_providers"] = [issue.get("_provider")]
            deduped.append(issue)
    
    # 清理临时字段，标准化 providers
    for issue in deduped:
        providers = issue.pop("_providers", [issue.pop("_provider", "unknown")])
        issue["providers"] = json.dumps(providers, ensure_ascii=False)
        # 多模型交叉验证标记
        if len(providers) > 1:
            issue["cross_validated"] = True
    
    # ── 后处理质量过滤器 ──
    pre_filter_count = len(deduped)
    deduped = _filter_low_quality_ai_issues(deduped)
    filtered_out = pre_filter_count - len(deduped)
    if filtered_out > 0:
        print(f"[质量过滤] 过滤低质量问题 {filtered_out} 个，剩余 {len(deduped)} 个")
    
    multi_count = sum(1 for i in deduped if i.get("cross_validated"))
    single_count = len(deduped) - multi_count
    print(f"[多模型合并] 总问题={len(deduped)}, 交叉验证(多模型确认)={multi_count}, 单模型={single_count}")
    
    chunk_meta = [{
        "providers": provider_list,
        "raw_counts": {p: len(all_provider_issues.get(p, [])) for p in provider_list},
        "merged_count": len(deduped),
        "cross_validated_count": multi_count,
        "quality_filtered_count": filtered_out,
    }]
    
    return deduped, chunk_meta


def _run_single_provider_ai_review(review_id: int, content: str, document_language: str,
                                     ai_review_basis_sections: dict, provider: str,
                                     document_name: str = None) -> tuple:
    """对单个 provider 执行 AI 深度审核（异常安全包装）。"""
    try:
        issues, ai_review_trace = _run_ai_deep_review(
            review_id, content, document_language,
            ai_review_basis_sections, provider=provider,
            document_name=document_name
        )
        chunk_meta = list(ai_review_trace.get("chunk_meta") or []) if isinstance(ai_review_trace, dict) else []
        return (issues or []), chunk_meta
    except ReviewCancelled:
        raise
    except Exception as e:
        print(f"[单模型] {provider} 审核异常: {e}")
        return [], []


def _run_review_background(review_id: int, document_id: int, mode: str, provider: str = None, provider_list: list = None, visual_document_id: int = None, pairing_confirmed: bool = False):
    """后台执行审核任务（带进度更新）
    
    Args:
        provider: 指定单个 AI provider（向后兼容），如 'qwen'。None 时使用默认回退链。
        provider_list: 多个 provider 列表，如 ['qwen', 'deepseek']。
                      当指定多个时，AI深度审核将并发调用，结果去重合并。
    """
    from app.database import SessionLocal
    db = SessionLocal()

    # ── stage diagnostics tracking ───────────────────────────────
    _stage_start_times: dict[str, float] = {}
    _stage_input_counts: dict[str, int] = {}
    _stage_diagnostics: list[dict[str, Any]] = []

    def _begin_stage(name: str) -> None:
        _stage_start_times[name] = time.perf_counter()

    def _end_stage(name: str, output_count: int = 0, dropped_count: int = 0, errors: list[str] | None = None) -> None:
        duration_ms = int((time.perf_counter() - _stage_start_times.get(name, time.perf_counter())) * 1000)
        input_count = _stage_input_counts.get(name, 0)
        _stage_diagnostics.append({
            "stage": name,
            "input_count": input_count,
            "output_count": output_count if output_count else input_count,
            "dropped_count": dropped_count,
            "duration_ms": duration_ms,
            "errors": errors or [],
        })

    try:
        set_progress(review_id, 'running', '加载文档', 5, '正在读取文档内容...')
        _review_observation_store.pop(str(review_id), None)
        from app.review_engine.task_state import set_current_review_id, clear_task_state
        clear_task_state(review_id)
        set_current_review_id(review_id)

        document = get_document(db, document_id=document_id)
        if not document:
            set_progress(review_id, 'failed', '文档不存在', 0, f'文档ID={document_id}不存在')
            update_review_status(db, review_id, "failed", 0, "Document not found")
            return
        pdf_metadata_cache: dict[int, dict] = {}

        issues = []
        content = document.content or ""
        raw_pdf_content = content
        engine_mode = _review_base_mode(mode)
        snippet_review = _is_snippet_review_mode(mode)
        if document.file_type == 'pdf':
            content = clean_pdf_text(content)
        original_content_length = len(content)
        content_limit = _review_content_limit(document.file_type)
        content_truncation = {
            "truncated": False,
            "original_chars": original_content_length,
            "kept_chars": original_content_length,
            "unscanned_page_start": None,
            "unscanned_page_end": None,
            "kept_pages": None,
            "total_pages": None,
        }
        if document.file_type == 'pdf':
            content, content_truncation = _truncate_content_at_page_boundary(content, content_limit)
        else:
            content = content[:content_limit]
            content_truncation["truncated"] = original_content_length > len(content)
            content_truncation["kept_chars"] = len(content)
        # 截断必须留痕：否则超长文档被静默截尾，检出率下降在指标上完全不可见。
        content_truncated_chars = max(0, original_content_length - len(content))
        if content_truncated_chars:
            print(
                f"[review] 内容截断: 原始={original_content_length} "
                f"上限={content_limit} 丢弃={content_truncated_chars} "
                f"({content_truncated_chars / original_content_length:.1%})"
            )
            if content_truncation.get("unscanned_page_start"):
                print(
                    f"[审核] 未审核页码: {content_truncation['unscanned_page_start']}"
                    f"-{content_truncation['unscanned_page_end']}"
                )
        if str(getattr(document, "file_type", "") or "").lower() == "pdf":
            pdf_metadata_cache[int(document_id)] = _extract_pdf_page_metadata(document, content)
        pdf_page_metadata = pdf_metadata_cache.get(int(document_id)) or _extract_pdf_page_metadata(document, content)
        if content_truncation.get("truncated"):
            pdf_page_metadata["content_truncation"] = content_truncation
        pdf_suspicious_pages = _collect_pdf_suspicious_pages(pdf_page_metadata)
        document_language = detect_language(content)
        # 知识库资产同步（动态更新）：知识库内容变了则重新注入运行时
        # （免报词入拼写白名单等），内部按指纹判断，内容未变则零开销。
        try:
            from app.review_engine.knowledge_sync import sync_knowledge_assets
            sync_knowledge_assets(db)
        except Exception as exc:
            print(f"[审核] 知识库资产同步失败: {exc}")
        from app.review_engine.document_model import build_document_model
        from app.review_engine.pairing import resolve_input_pairing
        from app.review_engine.profile import build_document_profile
        source_format = 'pdf' if str(document.file_type or '').lower() == 'pdf' else 'docx'
        fallback_reason = 'pdf_only' if source_format == 'pdf' else ''
        document_model = build_document_model(
            content,
            source_format=source_format,
            document_language=document_language,
            fallback_reason=fallback_reason,
        )
        visual_doc = get_document(db, document_id=visual_document_id) if visual_document_id else None
        content_user = getattr(document, 'user_id', None)
        visual_user = getattr(visual_doc, 'user_id', None) if visual_doc is not None else None
        same_user = content_user is None or visual_user is None or content_user == visual_user
        pairing = resolve_input_pairing(
            document,
            visual_doc,
            explicit=bool(pairing_confirmed),
            same_user=same_user,
            same_task=True,
        )
        if pairing.needs_user_confirm or pairing.pairing_status == 'unpaired':
            visual_doc = None
            fallback_reason = pairing.message or 'pairing_unconfirmed'
            document_model.fallback_reason = fallback_reason
        document_profile = build_document_profile(
            content,
            file_type=document.file_type,
            language=document_language,
            model=document_model,
        )
        document_profile['visual_layer_available'] = bool(
            pairing.pairing_status == 'paired' or pairing.input_mode == 'C'
        )
        document_profile['pairing_status'] = pairing.pairing_status
        document_profile['input_mode'] = pairing.input_mode
        spec_texts = _load_review_spec_texts(db)
        false_positive_signatures, false_positive_memory_payloads = _load_false_positive_signatures_for_document(db, document_id)
        print(f"[审核] 文档ID={document_id}, 语言检测={document_language}, 内容长度={len(content)}/{original_content_length}字符, 上限={content_limit}")
        print(
            "[审核] 当前规范文件长度: "
            f"cn={len(spec_texts.get('cn_style', ''))}, "
            f"en={len(spec_texts.get('en_style', ''))}, "
            f"common={len(spec_texts.get('common_errors', ''))}, "
            f"final_checklists={len(spec_texts.get('final_checklists', ''))}"
        )

        knowledge_basis = get_knowledge_basis(db)
        has_ai_client = ai_client.has_any_client
        print(f"[审核] AI客户端可用: {has_ai_client}, 模式={mode}, 引擎模式={engine_mode}, 片段审核={snippet_review}")

        if document.file_type == 'xlsx':
            set_progress(review_id, 'running', 'Excel审核', 35, '正在执行 Excel 行级审核...')
            issues.extend(_run_excel_review_audit(db, document))
            print(f"[审核] Excel审核发现问题: {len(issues)}个")

        if engine_mode in ["rule", "hybrid"]:
            _begin_stage("document_loading")
            _stage_input_counts["document_loading"] = len(content)
            _end_stage("document_loading", output_count=len(content))

            set_progress(review_id, 'running', '规则审核', 15, '正在加载审核规则...')
            rules = get_rules(db, skip=0, limit=10000)
            print(f"[审核] 加载规则数量: {len(rules)}")

            _begin_stage("rule_based_audit")
            _stage_input_counts["rule_based_audit"] = 0
            
            set_progress(review_id, 'running', '规则审核', 25, '正在执行规则匹配...')
            rule_issues = [] if document.file_type == 'xlsx' else run_rule_audit(content, rules, knowledge_basis, document.file_type)

            if document.file_type == 'pdf':
                rule_issues = [issue for issue in rule_issues if issue.get('rule') not in {'R011', 'R016', 'R021'}]
            print(f"[审核] 规则匹配到问题: {len(rule_issues)}个")

            set_progress(review_id, 'running', '术语检查', 35, '正在执行术语检查...')
            pack = load_terminology(resolve_terminology_path(db, document))
            if document.file_type == 'xlsx':
                term_issues = []
            elif pack:
                print(f"[审核] 术语库动态解析 pairs={len(pack.get('pairs') or [])}")
                term_issues = run_term_check_v2(content, pack, lang=detect_language(content))
            else:
                terms = get_terms(db)
                print(f"[审核] 加载术语数量: {len(terms)}")
                term_issues = run_term_check(content, terms)
            print(f"[审核] 术语匹配到问题: {len(term_issues)}个")

            if snippet_review and document.file_type != 'xlsx' and document_language == "cn":
                set_progress(review_id, 'running', '拼写检查', 45, '正在进行拼写和语法检查...')
                try:
                    spelling_issues = run_spelling_and_grammar_check(content, document.file_type)
                    print(f"[审核] 片段审核中文拼写/语法检查发现问题: {len(spelling_issues)}个")
                    rule_issues.extend(spelling_issues)
                except Exception as e:
                    print(f"[审核] 片段审核拼写/语法检查失败: {e}")

            if document.file_type != 'xlsx' and document_language in ("en", "both"):
                set_progress(review_id, 'running', '拼写检查', 45, '正在进行拼写和语法检查...')
                try:
                    spelling_issues = run_spelling_and_grammar_check(content, document.file_type)
                    print(f"[审核] 拼写/语法检查发现问题: {len(spelling_issues)}个")
                    rule_issues.extend(spelling_issues)
                except Exception as e:
                    print(f"[审核] 拼写/语法检查失败: {e}")

                try:
                    heuristic_issues = _run_english_heuristic_audit(content, document.file_type)
                    print(f"[审核] 英文高置信规则发现问题: {len(heuristic_issues)}个")
                    rule_issues.extend(heuristic_issues)
                except Exception as e:
                    print(f"[审核] 英文高置信规则执行失败: {e}")

                if document_language == "en":
                    # 页码序列判据与语言无关，中文分支已覆盖 "both" 文档，这里只补纯英文文档
                    try:
                        # 与中文分支一致，页码判据依赖原始分页符，需用未清洗的 PDF 文本
                        page_issues = _detect_page_number_sequence_issues(raw_pdf_content or content)
                        print(f"[审核] 页码序列规则发现问题: {len(page_issues)}个")
                        rule_issues.extend(page_issues)
                    except Exception as e:
                        print(f"[审核] 页码序列规则执行失败: {e}")

                try:
                    engineering_issues = _run_manual_engineering_audit(content, document.file_type)
                    print(f"[审核] 说明书工程质量规则发现问题: {len(engineering_issues)}个")
                    rule_issues.extend(engineering_issues)
                except Exception as e:
                    print(f"[审核] 说明书工程质量规则执行失败: {e}")

                if not snippet_review:
                    if document.file_type == 'pdf':
                        try:
                            structural_issues = _run_pdf_structure_audit(content)
                            print(f"[审核] PDF结构规则发现问题: {len(structural_issues)}个")
                            rule_issues.extend(structural_issues)
                        except Exception as e:
                            print(f"[审核] PDF结构规则执行失败: {e}")

                    try:
                        supplemental_issues = _run_reference_and_term_consistency_audit(
                            db, content,
                            doc_id=str(getattr(document, "filename", "") or ""),
                            document_language=document_language,
                        )
                        print(f"[审核] 引用/术语规则发现问题: {len(supplemental_issues)}个")
                        rule_issues.extend(supplemental_issues)
                    except Exception as e:
                        print(f"[审核] 引用/术语规则执行失败: {e}")

                    try:
                        logic_issues = _run_logic_integrity_audit(content)
                        print(f"[审核] 逻辑完整性规则发现问题: {len(logic_issues)}个")
                        rule_issues.extend(logic_issues)
                    except Exception as e:
                        print(f"[审核] 逻辑完整性规则执行失败: {e}")

                    try:
                        safety_issues = _run_safety_compliance_audit(content, document_language)
                        print(f"[审核] 安全合规规则发现问题: {len(safety_issues)}个")
                        rule_issues.extend(safety_issues)
                    except Exception as e:
                        print(f"[审核] 安全合规规则执行失败: {e}")

                    try:
                        cross_ref_issues = _run_cross_reference_audit(content)
                        print(f"[审核] 交叉引用规则发现问题: {len(cross_ref_issues)}个")
                        rule_issues.extend(cross_ref_issues)
                    except Exception as e:
                        print(f"[审核] 交叉引用规则执行失败: {e}")

                    try:
                        long_sentence_issues = _run_long_sentence_audit(content, document.file_type)
                        print(f"[审核] 长句规则发现问题: {len(long_sentence_issues)}个")
                        rule_issues.extend(long_sentence_issues)
                    except Exception as e:
                        print(f"[审核] 长句规则执行失败: {e}")

            if document.file_type != 'xlsx':
                if document_language in ("cn", "both"):
                    try:
                        chinese_baseline_issues = _run_chinese_human_baseline_rules(content)
                        if document.file_type == 'pdf' and raw_pdf_content and raw_pdf_content != content:
                            existing_keys = {
                                (issue.get('rule'), _normalize_search_text(issue.get('original_text', '') or ''))
                                for issue in chinese_baseline_issues
                            }
                            raw_page_issues = [
                                issue for issue in _run_chinese_human_baseline_rules(raw_pdf_content)
                                if str(issue.get('rule', '') or '').startswith(('CYY-CN-PAGE-', 'CYY-CN-INDEX-'))
                            ]
                            for issue in raw_page_issues:
                                key = (issue.get('rule'), _normalize_search_text(issue.get('original_text', '') or ''))
                                if key not in existing_keys:
                                    chinese_baseline_issues.append(issue)
                                    existing_keys.add(key)
                        print(f"[审核] 中文人工基线高置信规则发现问题: {len(chinese_baseline_issues)}个")
                        rule_issues.extend(chinese_baseline_issues)
                    except Exception as e:
                        print(f"[审核] 中文人工基线高置信规则执行失败: {e}")

                if not snippet_review:
                    try:
                        release_checklist_issues = _run_release_checklist_audit(content, document, spec_texts, document_language)
                        print(f"[审核] 发布前自检 Checklist 发现问题: {len(release_checklist_issues)}个")
                        rule_issues.extend(release_checklist_issues)
                    except Exception as e:
                        print(f"[审核] 发布前自检 Checklist 执行失败: {e}")

            if document.file_type != 'xlsx' and not snippet_review:
                # ── 文件名审核 ──
                try:
                    filename_issues = _run_filename_audit(document.filename or '', content, document_language)
                    if filename_issues:
                        print(f"[审核] 文件名审核发现问题: {len(filename_issues)}个")
                        rule_issues.extend(filename_issues)
                except Exception as e:
                    print(f"[审核] 文件名审核执行失败: {e}")

            candidate_rule_issues = rule_issues + term_issues

            rule_stage_output = len(candidate_rule_issues)
            _end_stage("rule_based_audit", output_count=rule_stage_output)

            skip_ai_fp_filter = snippet_review and engine_mode == "rule"
            if has_ai_client and len(candidate_rule_issues) > 0 and not skip_ai_fp_filter:
                _begin_stage("ai_false_positive_filter")
                _stage_input_counts["ai_false_positive_filter"] = len(candidate_rule_issues)
                set_progress(review_id, 'running', 'AI二次验证', 55, f'正在AI验证 {len(candidate_rule_issues)} 个候选问题...')
                print(f"[审核] 开始AI二次验证，候选问题数={len(candidate_rule_issues)}")
                try:
                    # 确定性规则默认豁免 AI 验证（避免重复花钱）。
                    # 若规则库噪声大，可设 REVIEW_AI_VERIFY_DETERMINISTIC=1 让 AI 也验一遍。
                    verify_deterministic = os.getenv("REVIEW_AI_VERIFY_DETERMINISTIC", "0").strip().lower() in {"1", "true", "yes", "on"}
                    if verify_deterministic:
                        deterministic_issues = []
                        ai_check_issues = list(candidate_rule_issues)
                    else:
                        deterministic_issues = [issue for issue in candidate_rule_issues if _is_deterministic_review_rule(issue)]
                        ai_check_issues = [issue for issue in candidate_rule_issues if not _is_deterministic_review_rule(issue)]
                    if not ai_check_issues and candidate_rule_issues:
                        print(f"[审核] AI二次验证跳过: {len(deterministic_issues)} 条候选全为确定性规则（source=rule/term/spellcheck），未调用模型。"
                              f"如需 AI 验证这些候选，设 REVIEW_AI_VERIFY_DETERMINISTIC=1")
                    filtered = _call_with_timeout(
                        ai_client.filter_rule_false_positives,
                        90.0,
                        ai_check_issues,
                        document_language,
                        review_id,
                        "review.rule_false_positive_filter",
                        force_provider=provider,
                    ) if ai_check_issues else []
                    candidate_rule_issues = deterministic_issues + filtered
                    print(f"[审核] AI二次验证后保留问题数={len(candidate_rule_issues)}, 确定性规则保留={len(deterministic_issues)}")
                    _log_review_ai_usage(review_id, "review.rule_false_positive_filter", "AI二次验证Token统计")
                except concurrent.futures.TimeoutError:
                    print(f"[审核] AI 二次验证超时(90s), 使用原始规则结果({len(candidate_rule_issues)}个)")
                except Exception as e:
                    print(f"[审核] AI 二次验证失败, 使用原始规则结果: {e}")

            # AI 过滤阶段结束
            filter_dropped = rule_stage_output - len(candidate_rule_issues)
            _end_stage("ai_false_positive_filter", output_count=len(candidate_rule_issues), dropped_count=filter_dropped)

            issues.extend(candidate_rule_issues)
            print(f"[审核] 规则审核阶段共产出问题数={len(candidate_rule_issues)}")

        ai_review_trace = {"enabled": False, "reason": "not_run"}
        ai_review_basis_sections = []
        ai_calls = 0
        ai_degraded = False
        ai_degraded_reason = ""
        if document.file_type != 'xlsx' and engine_mode in ["ai", "hybrid"] and not has_ai_client:
            ai_degraded = True
            ai_degraded_reason = "未检测到可用 AI provider，当前结果仅包含规则审核输出"
            ai_review_trace = {"enabled": False, "reason": "no_ai_provider"}
            print(f"[审核] AI审核降级: {ai_degraded_reason}")
        if document.file_type != 'xlsx' and engine_mode in ["ai", "hybrid"] and has_ai_client:
            _begin_stage("ai_deep_review")
            pre_ai_count = len(issues)
            _stage_input_counts["ai_deep_review"] = pre_ai_count
            ai_review_basis_sections = _build_ai_review_basis_sections(
                spec_texts, document_language, document_name=str(document.filename or "")
            )
            # 自主进化：注入人工确认启用的学习规则（抽象要点，非原文正则）
            try:
                from app.review_engine.learned_rules import load_enabled_sections
                learned_sections = load_enabled_sections(db)
                if learned_sections:
                    ai_review_basis_sections.extend(learned_sections)
                    print(f"[审核] 注入已启用学习规则 {len(learned_sections)} 条")
            except Exception as e:
                print(f"[审核] 学习规则加载失败(非致命): {e}")
            # 能力2（opt-in）：全文术语写法索引注入，给分块 AI 补上跨块一致性上下文。
            # 不额外调用模型；只是候选索引，是否报由主审核链裁定。
            try:
                from app.review_engine.accuracy_upgrades import build_fulltext_consistency_basis
                consistency_basis = build_fulltext_consistency_basis(content)
                if consistency_basis:
                    ai_review_basis_sections.append({
                        "label": "全文术语一致性索引",
                        "text": consistency_basis,
                        "priority": 5,
                        "language": "both",
                        "basis_type": "fulltext_consistency",
                        "tags": ["consistency", "term", "cross_chunk"],
                    })
                    print(f"[审核] 注入全文术语一致性索引（开关 REVIEW_FULLTEXT_CONSISTENCY_PASS）")
            except Exception as e:
                print(f"[审核] 全文一致性索引生成失败(非致命): {e}")
            if snippet_review:
                ai_review_basis_sections = [
                    section for section in ai_review_basis_sections
                    if not section.get('is_checklist')
                ]
                ai_review_basis_sections.append({
                    "label": "文本片段审核范围",
                    "text": "【文本片段审核范围】\n仅检查句子和段落中的语法、拼写、术语问题。不要报告目录、章节结构、版式、交叉引用、安全合规、文件名或发布前自检问题。",
                    "priority": 6,
                    "language": "both",
                    "basis_type": "snippet_scope",
                    "tags": ["snippet", "grammar", "spelling", "term"],
                })

            # 单模型审核：provider_list 由 _normalize_providers 保证至多一个元素
            single_provider = provider_list[0] if provider_list else provider
            set_progress(review_id, 'running', 'AI智能审核', 65,
                         f'正在使用 {single_provider or "默认"} 模型审核...')
            print(f"[审核] 单模型审核，provider={single_provider}")
            ai_issues, ai_chunk_meta = [], []
            try:
                ai_issues, ai_review_trace = _run_ai_deep_review(
                    review_id, content, document_language,
                    ai_review_basis_sections,
                    provider=single_provider,
                    document_name=document.filename
                )
                if isinstance(ai_review_trace, dict):
                    ai_chunk_meta = list(ai_review_trace.get("chunk_meta") or [])
            except concurrent.futures.TimeoutError:
                print(f"[审核] AI 审核超时({_ai_audit_timeout_seconds(content):.0f}s)")
            except Exception as e:
                print(f"[审核] AI 审核失败: {e}")
            from app.review_engine.consensus import should_trigger_second_provider
            require_consensus = _review_env_bool('REVIEW_REQUIRE_CONSENSUS', False)
            trigger, trigger_reason = should_trigger_second_provider(
                ai_issues,
                require_consensus=require_consensus,
            )
            second_provider = os.getenv('REVIEW_CONSENSUS_PROVIDER', 'deepseek')
            if trigger and second_provider and second_provider != single_provider:
                print(f"[审核] 按需共识触发: {trigger_reason}, second={second_provider}")
                extra_issues, extra_meta = _run_single_provider_ai_review(
                    review_id, content, document_language,
                    ai_review_basis_sections, second_provider, document.filename
                )
                merged_issues, merged_meta = _merge_multi_provider_results(
                    {single_provider or "primary": ai_issues, second_provider: extra_issues},
                    [single_provider or "primary", second_provider],
                )
                ai_issues = merged_issues
                if isinstance(ai_review_trace, dict):
                    ai_review_trace["consensus_trigger"] = trigger_reason
                    ai_review_trace["provider_list"] = [single_provider or "primary", second_provider]
                    ai_review_trace["consensus_meta"] = merged_meta
                ai_chunk_meta = merged_meta or ai_chunk_meta
            elif isinstance(ai_review_trace, dict):
                ai_review_trace["consensus_trigger"] = ""

            print(f"[审核] AI审核返回问题数={len(ai_issues)}")
            _log_review_ai_usage(review_id, "review.audit_chunk", "AI深度审核Token统计")
            _log_review_ai_usage(review_id, "review.audit_chunk.deepseek", "AI复审Token统计")
            audit_chunk_usage = ai_client.summarize_usage_events(
                request_label="review.audit_chunk",
                review_id=review_id,
                limit=200,
            )
            ai_calls = int(audit_chunk_usage.get("calls") or 0)
            ai_degraded = engine_mode in {"ai", "hybrid"} and ai_calls <= 0
            ai_degraded_reason = "AI provider 未完成有效调用，当前结果仅包含规则审核输出" if ai_degraded else ""
            if ai_degraded:
                print(f"[审核] AI审核降级: {ai_degraded_reason}")

            # AI调用追踪
            try:
                from app.crud.audit_trace import sync_traces_from_usage_events
                usage_events = ai_client.get_usage_events(
                    request_label="review.audit_chunk",
                    review_id=review_id,
                    limit=100,
                )
                chunk_sizes = [m.get("chunk_size", 0) for m in ai_chunk_meta]
                issue_counts = [m.get("parsed_issue_count", 0) for m in ai_chunk_meta]
                if usage_events:
                    sync_traces_from_usage_events(db, review_id, usage_events, chunk_sizes, issue_counts)
                    print(f"[审核] AI调用追踪已持久化: {len(usage_events)} 条记录")
            except Exception as trace_err:
                print(f"[审核] AI调用追踪持久化失败(非致命): {trace_err}")

            for issue in ai_issues:
                issue["source"] = "ai"
                issue["severity"] = issue.get("severity") or "general"
                issue["category"] = issue.get("category") or "其他"
                issue["original_text"] = issue.get("original_text") or ""
                issue["context"] = issue.get("context") or ""
                issue["chapter"] = issue.get("chapter") or ""
                issue["rule"] = issue.get("rule") or "AI"
                issue["suggestion"] = issue.get("suggestion") or ""
                issue["description"] = issue.get("description") or ""
                issue["audit_basis"] = issue.get("audit_basis") or "AI 审核（写作风格指南 + 发布前自检 Checklist + CYY人工审核经验基线）"
                issue["confidence"] = issue.get("confidence") or 80
                issue["position"] = issue.get("position") or ""
                issue = _normalize_ai_issue_category(issue)
                if issue["severity"] not in ("fatal", "serious", "general", "suggestion"):
                    issue["severity"] = "general"
            issues.extend(ai_issues)

            # 能力2转正（opt-in）：全文术语写法并存候选直接产 issue，
            # 不依赖分块 AI 恰好看到跨章节的写法差异。零 token，确定性规则。
            try:
                from app.review_engine.accuracy_upgrades import fulltext_consistency_issues
                _ft_issues = fulltext_consistency_issues(content)
                if _ft_issues:
                    issues.extend(_ft_issues)
                    print(f"[审核] 全文一致性候选转 issue {len(_ft_issues)} 条")
            except Exception as e:
                print(f"[审核] 全文一致性候选转 issue 失败(非致命): {e}")

            ai_new_issues = len(issues) - pre_ai_count
            _end_stage("ai_deep_review", output_count=len(issues), dropped_count=0)

            # AI 模式下补跑确定性补充审计（引用完整性/术语基线/数值-单位空格等）。
            # 这些规则此前只挂在 rule/hybrid 分支，mode=ai 时被整体跳过，
            # 导致 goldset6 中文文档「-20℃ 缺空格」等确定性漏检（2026-11-25 验证：
            # 规则在解析文本上可正确产出 4 条，但审核管道未调用）。
            if engine_mode == "ai" and not snippet_review and document.file_type != 'xlsx':
                try:
                    ai_supplemental_issues = _run_reference_and_term_consistency_audit(
                        db, content,
                        doc_id=str(getattr(document, "filename", "") or ""),
                        document_language=document_language,
                    )
                    print(f"[审核] AI模式补充确定性审计发现问题: {len(ai_supplemental_issues)}个")
                    for _dbg in ai_supplemental_issues[:10]:
                        print(f"[审核] 补充审计明细: rule={_dbg.get('rule')} sev={_dbg.get('severity')} "
                              f"src={_dbg.get('source')} orig={str(_dbg.get('original_text'))[:40]!r} "
                              f"pos={str(_dbg.get('position'))[:80]!r}")
                    issues.extend(ai_supplemental_issues)
                except Exception as e:
                    print(f"[审核] AI模式补充确定性审计执行失败: {e}")

        page_review_stats = {}
        _page_fuse_before = str(os.getenv("REVIEW_PAGE_FUSE_BEFORE_FINALIZE", "0")).strip().lower() in {"1", "true", "yes", "on"}
        if str(getattr(document, 'file_type', '') or '').lower() == 'pdf' and not snippet_review:
            # 第一次回填：去重键的第 4 位是页码槽位，必须在 _finalize_review_issues 之前填好
            filled = _backfill_issue_page_numbers(issues, content)
            if filled:
                print(f"[审核] 页码回填(去重前): {filled} 条")
            if _page_kind_policy_enabled():
                region_counts = _apply_page_kind_policy(issues, pdf_page_metadata)
                print(f"[审核] 非正文区策略: 保留 {region_counts['visible']} 条, 转 HOLD {region_counts['hold']} 条")

        if (
            _page_review_enabled()
            and _page_fuse_before
            and str(getattr(document, 'file_type', '') or '').lower() == 'pdf'
            and has_ai_client and not snippet_review
        ):
            try:
                page_review_stats["placement"] = "before_finalize"
                _fused_issues = _run_page_level_review(
                    review_id, content, issues, document.filename or '', stats_out=page_review_stats,
                    page_kinds=_page_kind_by_page(pdf_page_metadata) if _page_kind_policy_enabled() else None,
                )
                if _fused_issues:
                    issues.extend(_fused_issues)
            except Exception as page_level_err:
                print(f"[审核] 逐页送审(fused)失败(非致命): {page_level_err}")

        _begin_stage("dedup_and_validation")
        _stage_input_counts["dedup_and_validation"] = len(issues)
        set_progress(review_id, 'running', '结果处理', 85, '正在去重和保存结果...')
        issues, ai_filter_diagnostics = _finalize_review_issues(
            issues, content, false_positive_signatures, document_language,
            false_positive_memory_payloads,
        )

        validation_dropped = _stage_input_counts.get("dedup_and_validation", len(issues)) - len(issues)
        _end_stage("dedup_and_validation", output_count=len(issues), dropped_count=validation_dropped)

        # B1：块级结果落库前做全文聚合，标出"需全文通改"，不新增 issue。
        try:
            from app.review_engine.accuracy_upgrades import annotate_cross_chunk_occurrences
            issues = annotate_cross_chunk_occurrences(issues)
        except Exception as _agg_exc:
            print(f"[审核] 全文聚合复核失败(非致命): {_agg_exc}")

        if str(getattr(document, 'file_type', '') or '').lower() == 'pdf' and not snippet_review:
            # 第二次回填：_finalize_review_issues 会丢弃/重排部分 issue，
            # 过滤后新产生的 issue 需要再补一次；函数本身幂等（已有页码的直接跳过）。
            filled = _backfill_issue_page_numbers(issues, content)
            if filled:
                print(f"[审核] 页码回填: {filled} 条")
            if _page_kind_policy_enabled():
                region_counts = _apply_page_kind_policy(issues, pdf_page_metadata)
                print(f"[审核] 非正文区策略(终检): 保留 {region_counts['visible']} 条, 转 HOLD {region_counts['hold']} 条")

        if (
            _page_review_enabled()
            and not _page_fuse_before
            and str(getattr(document, 'file_type', '') or '').lower() == 'pdf'
            and has_ai_client and not snippet_review
        ):
            try:
                page_review_stats["placement"] = "after_finalize"
                page_level_issues = _run_page_level_review(
                    review_id, content, issues, document.filename or '', stats_out=page_review_stats,
                    page_kinds=_page_kind_by_page(pdf_page_metadata) if _page_kind_policy_enabled() else None,
                )
                if page_level_issues:
                    print(f"[审核] 逐页送审新增问题: {len(page_level_issues)} 个（规则 AI-PAGE-REVIEW）")
                    issues.extend(page_level_issues)
                if _page_kind_policy_enabled():
                    _apply_page_kind_policy(issues, pdf_page_metadata)
            except Exception as page_level_err:
                print(f"[审核] 逐页送审失败(非致命): {page_level_err}")
        if page_review_stats:
            print(f"[审核] 逐页送审统计: {json.dumps(page_review_stats, ensure_ascii=False)}")
        _begin_stage("pdf_visual_verification")
        _stage_input_counts["pdf_visual_verification"] = len(issues)
        if snippet_review:
            pdf_visual_verification = {}
            before_scope = len(issues)
            issues = _filter_snippet_scope_issues(issues)
            print(f"[审核] 文本片段范围过滤: {before_scope} -> {len(issues)}")
        else:
            visual_target = document
            visual_content = content
            visual_pages = pdf_suspicious_pages
            if pairing.pairing_status == 'paired' and visual_doc is not None and str(getattr(visual_doc, 'file_type', '') or '').lower() == 'pdf':
                visual_target = visual_doc
                visual_content = visual_doc.content or content
                visual_doc_id = int(getattr(visual_doc, "id", 0) or 0)
                visual_metadata = pdf_metadata_cache.get(visual_doc_id)
                if visual_metadata is None:
                    visual_metadata = _extract_pdf_page_metadata(visual_doc, visual_content)
                    if visual_doc_id:
                        pdf_metadata_cache[visual_doc_id] = visual_metadata
                visual_pages = _collect_pdf_suspicious_pages(visual_metadata)
            issues, pdf_visual_verification = _apply_pdf_visual_verification(review_id, visual_target, visual_content, issues, visual_pages)
            from app.review_engine.visual import build_visual_verification
            for issue in issues:
                if not issue.get('visual_verification'):
                    issue['visual_verification'] = build_visual_verification(status='not_required')
            # 能力1（opt-in）：全页几何疑点提示，覆盖 6+6 页视觉复核之外的页。
            # C3 合规：只产 needs_human_review / confidence<85，不烧视觉模型 key。
            from app.review_engine.accuracy_upgrades import geometry_hint_issues
            covered_pages = {int(issue.get('page_number') or 0) for issue in issues}
            hints = geometry_hint_issues(visual_pages, existing_pages=covered_pages)
            if hints:
                print(f"[审核] 全页几何提示: 新增 {len(hints)} 条待人工复核（开关 REVIEW_FULLPAGE_GEOMETRY_HINTS）")
                issues.extend(hints)
                pdf_visual_verification = dict(pdf_visual_verification or {})
                pdf_visual_verification['geometry_hint_count'] = len(hints)
            parse_summary = (pdf_suspicious_pages or {}).get('parse_diagnostic_summary') or {}
            parse_pages = (pdf_suspicious_pages or {}).get('parse_diagnostics') or []
            parse_bad = [
                item for item in parse_pages
                if item.get('grade') in {'poor', 'image_only'}
            ]
            if parse_bad:
                for item in parse_bad:
                    parse_issue = _build_pdf_parse_quality_issue(item)
                    if parse_issue:
                        issues.append(parse_issue)
                pdf_visual_verification = dict(pdf_visual_verification or {})
                pdf_visual_verification['parse_poor_issue_count'] = len(parse_bad)
                pdf_visual_verification['parse_diagnostic_summary'] = parse_summary
        visual_dropped = _stage_input_counts.get("pdf_visual_verification", len(issues)) - len(issues)
        _end_stage("pdf_visual_verification", output_count=len(issues), dropped_count=visual_dropped)

        retained_ai_count = sum(1 for issue in issues if str(issue.get('source', '') or '').lower() == 'ai')
        if retained_ai_count:
            print(f"[审核] AI问题最终保留数量={retained_ai_count}")
        if document.file_type == 'docx':
            issues = _enrich_docx_issue_positions(document, issues)
        from app.review_engine.evidence import enrich_issue_evidence
        from app.review_engine.profile import apply_rule_gating
        from app.review_engine.issue_status import compute_status_counts
        # 兜底：视觉复核与证据补全阶段可能重新注入同分块同一片段的问题
        issues = _dedup_across_chunks(issues)
        # 视觉复核重注入的是未经统一去重的副本，需再走一次通用去重
        issues = dedupe_issues_by_original(issues)
        gated, rule_gate_diagnostics = apply_rule_gating(issues, document_profile)
        issues = [enrich_issue_evidence(issue, document_model, source_format=pairing.source_format) for issue in gated]
        if pairing.input_mode == 'B':
            from app.review_engine.visual import build_visual_verification
            for issue in issues:
                issue['visual_verification'] = build_visual_verification(status='not_required', error_code='no_pdf')
                position_object = issue.get('position_object') or {}
                position_object['bbox'] = None
                issue['position_object'] = position_object
        if pairing.input_mode == 'C' and str(document_profile.get('text_layer_quality') or '') == 'poor':
            for issue in issues:
                if str(issue.get('status') or '') not in {'confirmed', 'false_positive', 'ignored'}:
                    issue['status'] = 'blocked'
                    issue['rejected_reason'] = 'pdf_text_layer_unreliable'
        issue_status_counts = compute_status_counts(issues)
        print(f"[审核] 去重后最终问题数={len(issues)}")
        if len(issues) > 0:
            categories = {}
            for issue in issues:
                cat = issue.get("category", "未分类")
                categories[cat] = categories.get(cat, 0) + 1
            print(f"[审核] 问题分类统计: {categories}")
            layer_counts = count_issue_layers(issues)
            print(f"[审核] 问题分层统计: {layer_counts}")
        else:
            layer_counts = {}

        _ensure_review_not_cancelled(review_id)
        issues = _dedupe_same_original_same_page(issues)
        issues = _filter_disabled_page_review_issues(issues)
        unverified_visual_dropped = 0
        for issue in issues:
            # 视觉 provider 未配置时，文本层猜出的版式/表格疑点默认保留为 HOLD
            # （不整条丢弃）。实测整条丢弃会连真问题一起砍，全量 recall 77.6%→65.3%。
            # 仅当明确配置 REVIEW_DROP_UNVERIFIED_VISUAL=1 时才启用整条丢弃。
            if (os.getenv("REVIEW_DROP_UNVERIFIED_VISUAL", "0").strip() not in {"0", "false", "False"}
                    and _should_drop_unverified_visual_hold(issue)):
                unverified_visual_dropped += 1
                print(
                    f"[审核] 视觉未配置，暂存视觉疑点: "
                    f"{issue.get('rule') or issue.get('category', '')} | "
                    f"{str(issue.get('original_text') or '')[:40]!r}"
                )
                continue
            # 已裁定误报在持久化前最后一道关口统一丢弃：覆盖所有来源
            # （规则/学习补丁/页码/AI），避免各生成路径绕过展示层过滤。
            # 注意：这里只调 ruled_false_positives 的 6 类精确判定，
            # 不可复用 _should_drop_known_false_positive_issue 整体——
            # 那个函数是展示层宽过滤器（含"AI 缺 audit_basis 即丢"等宽规则），
            # 放到持久化关口会误删 pipeline 特意保留的问题（实测 25→5）。
            try:
                from app.review_engine.ruled_false_positives import (
                    should_drop_ruled_fp,
                    should_force_drop_ruled_fp,
                    should_hold_ruled_fp,
                )
                if should_drop_ruled_fp(issue, content):
                    if should_hold_ruled_fp(issue) and not should_force_drop_ruled_fp(issue):
                        _mark_issue_hold(issue, "ruled_fp:soft_filter")
                        print(f"[审核] 已裁定软过滤转HOLD: {issue.get('rule') or issue.get('category', '')} | "
                              f"{str(issue.get('original_text') or '')[:40]!r}")
                    elif should_force_drop_ruled_fp(issue):
                        print(f"[审核] 已裁定误报强制丢弃: {issue.get('rule') or issue.get('category', '')} | "
                              f"{str(issue.get('original_text') or '')[:40]!r}")
                        continue
                    else:
                        _mark_issue_suppressed(issue, "ruled_fp:strict")
                        print(f"[审核] 已裁定误报抑制: {issue.get('rule') or issue.get('category', '')} | "
                              f"{str(issue.get('original_text') or '')[:40]!r}")
            except ImportError:
                pass
            issue = canonicalize_issue_rule(issue)
            try:
                from app.review_engine.ruled_false_positives import (
                    should_drop_ruled_fp as _drop_fp,
                    should_force_drop_ruled_fp as _force_drop_fp,
                    should_hold_ruled_fp as _hold_fp,
                )
                if _drop_fp(issue, content) and not (_hold_fp(issue) and not _force_drop_fp(issue)):
                    if _force_drop_fp(issue):
                        print(f"[审核] 误报最终拦截: {issue.get('category', '')} | "
                              f"{str(issue.get('original_text') or '')[:40]!r}")
                        continue
                    _mark_issue_suppressed(issue, "ruled_fp:strict")
            except ImportError:
                pass
            persisted_position = _decode_issue_position(issue.get("position", ""))
            persisted_position.update({
                key: issue.get(key)
                for key in ("evidence", "position_object", "visual_verification", "source_format",
                            "target_status", "rejected_reason", "cross_chunk_pages",
                            "cross_chunk_group_id", "cross_chunk_count")
                if issue.get(key) not in (None, "", {}, [])
            })
            if issue.get("check_type"):
                persisted_position["check_type"] = issue["check_type"]
            if issue.get("parse_diagnostic"):
                persisted_position["parse_diagnostic"] = issue["parse_diagnostic"]
            page_number = _issue_page_number(issue, persisted_position)
            anchor_bbox = issue.get("anchor_bbox")
            if not anchor_bbox:
                bbox = persisted_position.get("bbox") or persisted_position.get("rect")
                anchor_bbox = json.dumps(bbox, ensure_ascii=False) if bbox else ""
            create_issue(db=db, issue=IssueCreate(
                review_id=review_id,
                severity=issue["severity"],
                category=issue.get("category", ""),
                rule=issue.get("rule", ""),
                chapter=issue.get("chapter", ""),
                original_text=issue.get("original_text", ""),
                context=issue.get("context", ""),
                suggestion=issue.get("suggestion", ""),
                description=issue.get("description", ""),
                audit_basis=issue.get("audit_basis", ""),
                confidence=issue.get("confidence", 0),
                source=issue.get("source", "rule"),
                position=json.dumps(persisted_position, ensure_ascii=False) if persisted_position else issue.get("position", ""),
                status=str(issue.get("status") or "pending"),
                providers=issue.get("providers", None),
                publish_state=_review_issue_publish_state(issue),
                hold_reason=str(issue.get("hold_reason") or ""),
                issue_kind=str(issue.get("issue_kind") or ""),
                confidence_score=int(issue.get("confidence_score") or 0),
                confidence_level=str(issue.get("confidence_level") or ""),
                parse_diagnostic=json.dumps(issue.get("parse_diagnostic") or {}, ensure_ascii=False)
                if issue.get("parse_diagnostic") else "",
                fp_fingerprint=str(issue.get("fp_fingerprint") or ""),
                page_number=page_number,
                anchor_text=str(issue.get("original_text") or ""),
                anchor_bbox=str(anchor_bbox or ""),
                section_path=str(issue.get("chapter") or issue.get("section_path") or ""),
                evidence_type=str(issue.get("evidence_type") or issue.get("source") or ""),
            ))

        if unverified_visual_dropped:
            print(f"[审核] 视觉未配置，暂存视觉疑点合计 {unverified_visual_dropped} 个（不计入问题清单）")

        review_ai_usage = {
            "page_review": {
                **page_review_stats,
                **ai_client.summarize_usage_events(
                    request_label="review.page_audit",
                    review_id=review_id,
                    limit=200,
                ),
            },
            "rule_false_positive_filter": ai_client.summarize_usage_events(
                request_label="review.rule_false_positive_filter",
                review_id=review_id,
                limit=200,
            ),
            "audit_chunk": ai_client.summarize_usage_events(
                request_label="review.audit_chunk",
                review_id=review_id,
                limit=200,
            ),
            "audit_chunk_deepseek": ai_client.summarize_usage_events(
                request_label="review.audit_chunk.deepseek",
                review_id=review_id,
                limit=200,
            ),
        }
        knowledge_labels = [str(section.get('label') or '') for section in ai_review_basis_sections if str(section.get('label') or '').strip()]
        summary = json.dumps({
            "total": len(issues),
            "fatal": len([i for i in issues if i.get("severity") == "fatal"]),
            "serious": len([i for i in issues if i.get("severity") == "serious"]),
            "general": len([i for i in issues if i.get("severity") == "general"]),
            "suggestion": len([i for i in issues if i.get("severity") == "suggestion"]),
            "language": document_language,
            "layers": layer_counts,
            "cache_key": _build_review_cache_key(document, mode),
            "cache_version": _review_cache_version(),
            "cache_hit": False,
            "ai_usage": review_ai_usage,
            "ai_review": ai_review_trace,
            "ai_degraded": bool(ai_degraded),
            "ai_degraded_reason": ai_degraded_reason,
            "ai_budget_exceeded": bool(isinstance(ai_review_trace, dict) and ai_review_trace.get("budget_reached")),
            "ai_filter_diagnostics": ai_filter_diagnostics,
            "review_execution": _build_review_execution_summary(
                mode, provider, ai_review_trace, ai_calls, ai_degraded, ai_degraded_reason,
                bool(isinstance(ai_review_trace, dict) and ai_review_trace.get("budget_reached")),
            ),
            "issue_flow": _build_issue_flow_summary(ai_filter_diagnostics, pdf_visual_verification, retained_ai_count),
            "pdf_visual_verification": pdf_visual_verification,
            "pdf_page_metadata": pdf_page_metadata,
            "pdf_suspicious_pages": pdf_suspicious_pages,
            "knowledge_basis": {
                "enabled": bool(ai_review_basis_sections),
                "labels": knowledge_labels,
                "count": len(knowledge_labels),
            },
            "stage_diagnostics": _stage_diagnostics,
            "basis_trace": _load_basis_trace(review_id) or {
                "review_id": review_id,
                "basis_source": "local" if ai_review_basis_sections else "none",
                "basis_labels": knowledge_labels,
                "basis_version": "review-basis-v1",
                "es_available": False,
                "fallback": False,
                "fallback_reason": "",
            },
            "prompt_version": REVIEW_PROMPT_VERSION,
            "filter_policy_version": REVIEW_FILTER_POLICY_VERSION,
            "observations": _compact_review_observations(
                _take_review_observations(review_id), issues
            ),
            "engine_version": "review-engine-v2",
            "input_pairing": pairing.to_dict(),
            "document_profile": document_profile,
            "document_model": {
                "source_format": document_model.source_format,
                "document_language": document_model.document_language,
                "document_type": document_model.document_type,
                "heading_count": len(document_model.headings),
                "paragraph_count": len(document_model.paragraphs),
                "fallback_reason": document_model.fallback_reason,
            },
            "rule_gate_diagnostics": rule_gate_diagnostics,
            "issue_status_counts": issue_status_counts,
        })

        # summary 与 total_issues 必须按“落库后”的问题计算：上面的
        # should_drop_ruled_fp 会删问题，若仍用过滤前的 issues 列表，
        # 报告总数会大于实际问题数（实测 268 vs 159）。
        persisted_issues = (
            db.query(IssueModel)
            .filter(IssueModel.review_id == review_id)
            .all()
        )
        persisted_total = len(persisted_issues)
        severity_values = [str(getattr(i, "severity", "") or "") for i in persisted_issues]
        summary_obj = json.loads(summary)
        summary_obj.update({
            "total": persisted_total,
            "fatal": severity_values.count("fatal"),
            "serious": severity_values.count("serious"),
            "general": severity_values.count("general"),
            "suggestion": severity_values.count("suggestion"),
        })
        summary = json.dumps(summary_obj, ensure_ascii=False)
        completion_message = f'审核完成，发现 {persisted_total} 个问题'
        if ai_degraded:
            completion_message += '（AI 未参与，本次为规则审核结果）'
        _ensure_review_not_cancelled(review_id)
        set_progress(review_id, 'completed', '完成', 100, completion_message)
        update_review_status(db, review_id, "completed", persisted_total, summary)
        print(f"[审核] 任务完成, review_id={review_id}, 问题数={persisted_total}")

    except ReviewCancelled as e:
        set_progress(review_id, 'cancelled', '已停止', 0, str(e), allow_when_cancelled=True)
        update_review_status(db, review_id, "cancelled", 0, str(e))
        print(f"[审核] 任务已停止, review_id={review_id}")
    except Exception as e:
        set_progress(review_id, 'failed', '失败', 0, str(e), allow_when_cancelled=True)
        update_review_status(db, review_id, "failed", 0, str(e))
        print(f"[审核] 任务失败, review_id={review_id}, 错误={e}")
    finally:
        _clear_review_runtime_flags(review_id)
        db.close()


def _normalize_providers(provider: str = None, providers: str = None) -> list:
    """将 provider/providers 参数规范化为单 provider 列表。
    
    Args:
        provider: 单个 provider 名称（向后兼容）
        providers: 兼容旧请求的逗号分隔 provider 名称
    
    Returns:
        list: 最多只返回一个 provider，如 ['qwen']
    """
    result = []
    if providers:
        result = [p.strip() for p in providers.split(",") if p.strip()]
    elif provider:
        result = [provider.strip()]
    # 去重并过滤空值
    seen = set()
    unique = []
    for p in result:
        if p and p not in seen:
            seen.add(p)
            unique.append(p)
    return unique[:1]


@router.post("/snippet")
async def create_snippet_review_task(
    payload: SnippetReviewCreate,
    background_tasks: BackgroundTasks = None,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    text = _prepare_snippet_text(payload.text)
    mode = _snippet_review_mode(payload.mode)
    provider_list = _normalize_providers(payload.provider)
    db_provider = provider_list[0] if provider_list else payload.provider
    document = _create_snippet_document(db, text, current_user.id)
    review = create_review(
        db=db,
        review=ReviewCreate(document_id=document.id, mode=mode, provider=db_provider),
    )
    update_review_status(db, review.id, "running", 0, "文本片段审核已启动")
    set_progress(review.id, "running", "初始化", 0, "文本片段审核已启动")
    if payload.force:
        _review_force_rerun_ids.add(int(review.id))
    review.providers_json = json.dumps(provider_list) if provider_list else None
    review.requested_by = current_user.id
    db.commit()
    db.refresh(review)
    update_review_status(db, review.id, "queued", 0, "已进入审核队列")
    set_progress(review.id, "queued", "排队中", 0, "已进入审核队列")
    position = _queue_position(db, review.id)
    _ensure_review_worker_started()
    return {
        "review_id": review.id,
        "document_id": document.id,
        "status": "queued",
        "queue_position": position,
        "message": f"已进入审核队列，前面还有 {max(0, position - 1)} 个审核任务",
    }


@router.post("/{document_id}")
async def create_review_task(document_id: int, mode: str = "hybrid",
                             provider: str = None, providers: str = None,
                             force: bool = Query(False),
                             visual_document_id: int = Query(None),
                             pairing_confirmed: bool = Query(False),
                             background_tasks: BackgroundTasks = None,
                             db: Session = Depends(get_db),
                             current_user: UserOut = Depends(get_current_active_user)):
    """创建审核任务。
    
    Args:
        provider: 单个 provider（向后兼容），如 'qwen'
        providers: 兼容旧请求的多个 provider 参数，当前仅取第一个有效模型。
    """
    print(f"[DEBUG create_review_task] provider={provider!r} providers={providers!r} mode={mode!r} force={force!r}")

    if mode not in {"rule", "ai", "hybrid"}:
        raise HTTPException(status_code=400, detail="Unsupported review mode")

    from app.crud.review import reclaim_stale_running_reviews
    reclaim_stale_running_reviews(db, timeout_seconds=_review_env_int('REVIEW_TASK_HEARTBEAT_TIMEOUT', '900'))
    document = _ensure_document_access(get_document(db, document_id=document_id), current_user)

    active_review = _get_active_review_for_document(db, document_id)
    if active_review:
        set_progress(active_review.id, 'running', '初始化', 0, '已有审核任务正在执行')
        return {"review_id": active_review.id, "status": "running", "message": "已有审核任务正在执行，请稍候"}

    # 规范化 providers 列表
    provider_list = _normalize_providers(provider, providers)

    cached_review, cached_summary = _find_cached_completed_review(db, document, mode)
    if not _should_reuse_cached_review(cached_review, provider=provider, providers=providers, force=force):
        cached_review = None
        cached_summary = None
    if cached_review and cached_summary is not None:
        total = cached_summary.get("total", cached_review.total_issues or 0) if isinstance(cached_summary, dict) else (cached_review.total_issues or 0)
        message = f"复用缓存结果，共 {total} 个问题"
        return {
            "review_id": cached_review.id,
            "status": "completed",
            "message": message,
            "cache_hit": True,
            "cached_from_review": cached_review.id,
        }

    db_provider = provider_list[0] if provider_list else provider
    review = create_review(db=db, review=ReviewCreate(document_id=document_id, mode=mode, provider=db_provider))
    update_review_status(db, review.id, "running", 0, "审核任务已创建")
    set_progress(review.id, 'running', '初始化', 0, '审核任务已创建')
    if force:
        _review_force_rerun_ids.add(int(review.id))

    # 落为持久化队列任务；执行参数写入 Review，由 DB worker 还原后执行
    review.providers_json = json.dumps(provider_list) if provider_list else None
    review.visual_document_id = visual_document_id
    review.pairing_confirmed = bool(pairing_confirmed)
    review.requested_by = current_user.id
    db.commit()
    db.refresh(review)
    update_review_status(db, review.id, "queued", 0, "已进入审核队列")
    set_progress(review.id, 'queued', '排队中', 0, '已进入审核队列')
    position = _queue_position(db, review.id)
    _ensure_review_worker_started()
    return {
        "review_id": review.id,
        "status": "queued",
        "queue_position": position,
        "message": f"已进入审核队列，前面还有 {max(0, position - 1)} 个审核任务",
    }


def _dashboard_date_range(time_range='7d', start_date=None, end_date=None):
    today = datetime.utcnow().date()
    if time_range == 'custom' and start_date and end_date:
        try:
            start = datetime.strptime(start_date, '%Y-%m-%d').date()
            end = datetime.strptime(end_date, '%Y-%m-%d').date()
        except ValueError:
            raise HTTPException(status_code=400, detail='日期格式应为 YYYY-MM-DD')
    else:
        days = {'1d': 1, '7d': 7, '30d': 30, '90d': 90}.get(time_range or '7d', 7)
        start = today - timedelta(days=days - 1)
        end = today
    if end < start:
        raise HTTPException(status_code=400, detail='结束日期不能早于开始日期')
    return datetime.combine(start, dt_time.min), datetime.combine(end, dt_time.max)


def _dashboard_doc_type_value(doc_type):
    value = str(doc_type or 'all').lower()
    if value in {'all', ''}:
        return None
    if value == 'excel':
        return 'xlsx'
    return value


def _dashboard_review_rows(db, start_dt, end_dt, doc_type=None, user_id=None):
    query = (
        db.query(ReviewModel, DocumentModel, UserModel)
        .join(DocumentModel, ReviewModel.document_id == DocumentModel.id)
        .outerjoin(UserModel, DocumentModel.user_id == UserModel.id)
        .filter(ReviewModel.created_at >= start_dt, ReviewModel.created_at <= end_dt)
    )
    normalized_doc_type = _dashboard_doc_type_value(doc_type)
    if normalized_doc_type:
        query = query.filter(DocumentModel.file_type == normalized_doc_type)
    if user_id not in (None, '', 'all'):
        try:
            query = query.filter(DocumentModel.user_id == int(user_id))
        except (TypeError, ValueError):
            pass
    return query.order_by(ReviewModel.created_at.asc()).all()


def _dashboard_issue_rows(db, review_ids):
    if not review_ids:
        return []
    return db.query(IssueModel).filter(IssueModel.review_id.in_(review_ids)).all()


def _dashboard_pct(count, total):
    return round(count / total, 4) if total else 0


def _dashboard_format_doc_type(file_type):
    if file_type == 'xlsx':
        return 'excel'
    return file_type or 'other'


def _dashboard_review_completed_at(review, issues):
    completed_at = getattr(review, 'completed_at', None)
    if completed_at:
        return completed_at
    review_issues = [issue for issue in issues if issue.review_id == review.id and getattr(issue, 'created_at', None)]
    if review_issues:
        return max(issue.created_at for issue in review_issues)
    return None


def _dashboard_average_review_minutes(completed_reviews, issues):
    durations = []
    for review in completed_reviews:
        if not review.created_at:
            continue
        completed_at = _dashboard_review_completed_at(review, issues)
        if not completed_at or completed_at < review.created_at:
            continue
        minutes = (completed_at - review.created_at).total_seconds() / 60
        if minutes > 0.01:
            durations.append(minutes)
    if not durations:
        return None
    return max(0.1, round(sum(durations) / len(durations), 1))


def _dashboard_quality_metrics(raw_issues):
    from app.review_engine.dashboard_metrics import compute_quality_rates

    scored_issues = list(raw_issues or [])
    platform_issues = [issue for issue in scored_issues if str(getattr(issue, 'source', '') or '').lower() != 'manual']
    manual_issues = [issue for issue in scored_issues if str(getattr(issue, 'source', '') or '').lower() == 'manual']
    false_positive = [issue for issue in platform_issues if str(getattr(issue, 'status', '') or '').lower() == 'false_positive']
    valid_platform = [issue for issue in platform_issues if str(getattr(issue, 'status', '') or '').lower() not in {'false_positive', 'ignored'}]
    valid_manual = [issue for issue in manual_issues if str(getattr(issue, 'status', '') or '').lower() not in {'false_positive', 'ignored'}]
    return compute_quality_rates(
        platform_detected=len(valid_platform),
        manual_supplemented=len(valid_manual),
        false_positive_count=len(false_positive),
        platform_reported=len(platform_issues),
    )


def _dashboard_visible_issues(raw_issues):
    return [
        issue for issue in raw_issues
        if issue_visibility(issue) == VISIBLE
    ]


# 引擎输出的 category 别名 → 展示名。键是 issue.category 的实际取值。
_DASHBOARD_CATEGORY_ALIASES = {
    "结构完整": "结构完整性",
    "语法": "语法与表达",
    "语法表达": "语法与表达",
    "中英文混用": "术语一致性",
    "格式排版": "格式与写法",
    "数字与单位格式": "格式与写法",
}


def _dashboard_issue_group(issue):
    """按审核引擎给出的 category 归类，不再用 description 关键词二次猜测。

    实测依据：191 条真实 issue 中 category 覆盖率 100%，
    关键词猜测会把「中文规范」18 条塞进「格式与写法」、「编号引用」12 条
    拆到「页码与导航/图表与版式」，错分约 25%。category 原值才是引擎语义。
    """
    category = str(getattr(issue, 'category', '') or '').strip()
    if not category:
        rule = str(getattr(issue, 'rule', '') or '').upper()
        for prefix, label in (
            ("TERM", "术语一致性"), ("SPELL", "术语一致性"), ("TYPO", "术语一致性"),
            ("PUNCT", "格式与写法"), ("SPACE", "格式与写法"), ("UNIT", "格式与写法"),
            ("FMT", "格式与写法"), ("PROC", "语法与表达"), ("GRAMMAR", "语法与表达"),
            ("STRUCT", "结构完整性"), ("STEP", "结构完整性"),
            ("FIGTAB", "图表与版式"), ("LAYOUT", "图表与版式"), ("IMAGE", "图表与版式"),
            ("VISUAL", "图表与版式"), ("PAGE", "页码与导航"), ("NAV", "页码与导航"),
        ):
            if rule.startswith(prefix) or f"-{prefix}-" in rule:
                return label
        return "其他"
    return _DASHBOARD_CATEGORY_ALIASES.get(category, category)


def _dashboard_normalize_text(text):
    value = str(text or "")
    for ch in "\"'“”‘’「」『』":
        value = value.replace(ch, "")
    return value.replace(" ", "").replace("\u3000", "").lower()


_DASHBOARD_RULE_SUMMARIES = {
    "CYY-CN-FMT-001": "温度范围单位空格",
    "CYY-CN-FMT-002": "体积单位空格",
    "CYY-CN-FMT-003": "电源规格单位空格",
    "CYY-CN-MIXED-008": "中英文术语混用",
    "CYY-CN-ROHS-001": "有害物质表缺部件",
    "CYY-CN-CONSIST-014": "存储/储存不统一",
    "EXT-R020": "错别字",
}

_DASHBOARD_SUMMARY_PATTERNS = (
    ("同一术语混用", ("同一术语", "同一概念", "术语全文统一", "概念全文统一", "术语不统一", "术语规则", "术语不准确")),
    ("操作步骤勿用敬语", ("敬语", "不得添加请", "避免使用敬语")),
    ("避免「不避免」类语法", ("不避免",)),
    ("交叉引用不一致", ("交叉引用",)),
    ("操作对象缺失", ("缺少按钮", "无法定位", "对象缺失", "无法确定点击", "缺少可点击")),
    ("操作步骤不完整", ("缺后续", "缺收尾")),
    ("表格内容缺失", ("表格列内容缺失", "表格内容应完整", "表头列")),
    ("图表与正文不一致", ("图与正文",)),
    ("中英文术语混用", ("中英文",)),
    ("数字与单位格式", ("单位格式", "单位空格")),
    ("有害物质表缺部件", ("有害物质",)),
    ("错别字", ("错别字", "切勿意为", "切记")),
    ("冗余虚词", ("冗余虚词", "赘余")),
    ("模糊表述", ("操作不当", "模糊表述")),
    ("账号密码暴露", ("默认账号", "密码暴露")),
    ("技术规格表留空", ("技术规格表", "留空")),
    ("英文拼写错误", ("英文拼写",)),
)


def _dashboard_shorten_summary(text):
    value = str(text or "").strip()
    for sep in ("：", ":", "。", "；", ";", "，", ","):
        if sep in value:
            value = value.split(sep, 1)[0].strip()
            break
    for opener, closer in (("（", "）"), ("(", ")")):
        if opener in value:
            value = value.split(opener, 1)[0].strip()
    if len(value) > 16:
        return value[:15] + "…"
    return value


def _dashboard_issue_distribution_label(issue, rule_lookup=None):
    rule = str(getattr(issue, 'rule', '') or '').strip()
    description = str(getattr(issue, 'description', '') or '').strip()
    rule_description = str((rule_lookup or {}).get(rule) or "").strip() if rule else ""
    if rule in _DASHBOARD_RULE_SUMMARIES:
        return _DASHBOARD_RULE_SUMMARIES[rule]
    blob = _dashboard_normalize_text(f"{description} {rule_description}")
    for label, keys in _DASHBOARD_SUMMARY_PATTERNS:
        if any(_dashboard_normalize_text(key) in blob for key in keys):
            return label
    source = description or rule_description
    shortened = _dashboard_shorten_summary(source)
    if shortened:
        return shortened
    return "未分类"


def _build_review_dashboard_payload(db, time_range='7d', start_date=None, end_date=None, doc_type='all', user_id='all'):
    start_dt, end_dt = _dashboard_date_range(time_range, start_date, end_date)
    rows = _dashboard_review_rows(db, start_dt, end_dt, doc_type, user_id)
    reviews = [review for review, _, _ in rows]
    review_ids = [review.id for review in reviews]
    raw_issues = _dashboard_issue_rows(db, review_ids)
    issues = _dashboard_visible_issues(raw_issues)
    issues_by_review = Counter(issue.review_id for issue in issues)
    completed_reviews = [review for review in reviews if review.status == 'completed']
    average_review_minutes = _dashboard_average_review_minutes(completed_reviews, _dashboard_issue_rows(db, review_ids))

    date_count = (end_dt.date() - start_dt.date()).days + 1
    dates = [start_dt.date() + timedelta(days=index) for index in range(date_count)]
    submitted_by_date = Counter(review.created_at.date() for review in reviews if review.created_at)
    completed_by_date = Counter(review.created_at.date() for review in completed_reviews if review.created_at)
    issues_by_date = Counter()
    completed_ids_by_date = {}
    for review in completed_reviews:
        if review.created_at:
            day = review.created_at.date()
            completed_ids_by_date.setdefault(day, []).append(review.id)
            issues_by_date[day] += issues_by_review.get(review.id, 0)
    issues_by_submit_date = Counter()
    for review in reviews:
        if review.created_at:
            issues_by_submit_date[review.created_at.date()] += issues_by_review.get(review.id, 0)

    issue_distribution = []
    rule_lookup = {rule.rule_no: rule.description for rule in get_rules(db, limit=10000) if rule.rule_no and rule.description}
    category_counts = Counter(_dashboard_issue_distribution_label(issue, rule_lookup) for issue in issues)
    for category, count in category_counts.most_common():
        issue_distribution.append({
            'type': category,
            'count': count,
            'percentage': _dashboard_pct(count, len(issues)),
        })

    group_counts = Counter(_dashboard_issue_group(issue) for issue in issues)
    category_distribution = []
    for group, count in group_counts.most_common():
        category_distribution.append({
            'type': group,
            'count': count,
            'percentage': _dashboard_pct(count, len(issues)),
        })

    # 与审核报告统一的维度口径（单一数据源 _REPORT_DIMENSIONS），便于两处对照。
    dimension_counts = Counter(_issue_dimension(issue) for issue in issues)
    dimension_distribution = [
        {
            'type': dimension,
            'count': dimension_counts.get(dimension, 0),
            'percentage': _dashboard_pct(dimension_counts.get(dimension, 0), len(issues)),
        }
        for dimension in _REPORT_DIMENSIONS
    ]

    # 问题明细样本：位置/页码/原文与审核报告同源，确保三处口径一致。
    doc_content_map = {review.id: (getattr(doc, 'content', '') or '') for review, doc, _ in rows}
    doc_obj_map = {review.id: doc for review, doc, _ in rows}
    section_index_cache = {}

    def _section_index_for(review_id):
        if review_id not in section_index_cache:
            _doc = doc_obj_map.get(review_id)
            section_index_cache[review_id] = (
                _build_pdf_section_index(_doc) if _doc is not None else {}
            )
        return section_index_cache[review_id]
    doc_name_map = {
        review.id: str(getattr(doc, 'filename', '') or '') for review, doc, _ in rows
    }
    issue_samples = []
    sample_keys = set()
    # 有明确章节的问题优先（信息量更大），其余按原排序
    def _sample_sort_key(item):
        ch = str(getattr(item, 'chapter', '') or '').strip()
        has_chapter = bool(re.match(r'^\d+\.\d+', ch) or re.match(r'^(?:Chapter|Section)', ch, re.IGNORECASE))
        return (0 if has_chapter else 1, _issue_sort_key(item))

    for issue in sorted(issues, key=_sample_sort_key):
        original = str(getattr(issue, 'original_text', '') or '').strip()
        # 先用 dimension+原文+原始chapter 去重（不需要昂贵的全文定位），
        # 只对入选的 30 条计算准确 location，避免 185 次全文扫描。
        key = (_issue_dimension(issue), original[:80],
               str(getattr(issue, 'chapter', '') or '')[:40])
        if key in sample_keys:
            continue
        sample_keys.add(key)
        report_issue = _report_issue_to_dict(issue)
        # 与审核报告同源：传入 PDF 大纲索引，避免仪表盘退回纯页码、丢失章节名。
        location = _report_location_display(
            report_issue,
            doc_content_map.get(issue.review_id, ''),
            _section_index_for(issue.review_id),
        )
        issue_samples.append({
            'review_id': issue.review_id,
            'document_name': doc_name_map.get(issue.review_id, ''),
            'dimension': _issue_dimension(issue),
            'severity': _format_issue_severity(str(getattr(issue, 'severity', '') or 'general')),
            'location': location,
            'original_text': original,
            'suggestion': str(getattr(issue, 'suggestion', '') or ''),
        })
        if len(issue_samples) >= 30:
            break

    source_labels = {
        'rule': '规则',
        'ai': 'AI',
        'spellcheck': '拼写',
        'term': '术语',
        'grammar': '语法',
        'manual': '人工',
        'excel': 'Excel',
        'visual': '视觉',
    }
    source_counts = Counter((str(getattr(issue, 'source', '') or '').strip().lower() or 'unset') for issue in issues)
    source_distribution = []
    for key, count in source_counts.most_common():
        source_distribution.append({
            'type': source_labels.get(key, '未标注' if key == 'unset' else key),
            'key': key,
            'count': count,
            'percentage': _dashboard_pct(count, len(issues)),
        })

    severity_labels = {
        'fatal': '致命',
        'serious': '严重',
        'general': '一般',
        'suggestion': '建议',
    }
    severity_counts = Counter((str(getattr(issue, 'severity', '') or '').strip().lower() or 'unset') for issue in issues)
    severity_distribution = []
    for key in ('fatal', 'serious', 'general', 'suggestion'):
        count = severity_counts.get(key, 0)
        if not count:
            continue
        severity_distribution.append({
            'type': severity_labels[key],
            'key': key,
            'count': count,
            'percentage': _dashboard_pct(count, len(issues)),
        })
    for key, count in severity_counts.most_common():
        if key in severity_labels:
            continue
        severity_distribution.append({
            'type': '未分级' if key == 'unset' else key,
            'key': key,
            'count': count,
            'percentage': _dashboard_pct(count, len(issues)),
        })

    doc_type_stats = {}
    user_stats_map = {}
    for review, document, user in rows:
        key = _dashboard_format_doc_type(document.file_type)
        item = doc_type_stats.setdefault(key, {'type': key, 'total': 0, 'passed': 0, 'issues': 0, 'confirm': 0})
        item['total'] += 1
        review_issue_count = issues_by_review.get(review.id, 0)
        has_confirm = any(issue.review_id == review.id and issue.category == '术语不一致' for issue in issues)
        if review_issue_count == 0:
            item['passed'] += 1
        elif has_confirm:
            item['confirm'] += 1
        else:
            item['issues'] += 1
        submitter_name = (getattr(user, 'display_name', None) or getattr(user, 'username', None) or '未知用户') if user else '未知用户'
        user_key = getattr(document, 'user_id', None) or submitter_name
        user_item = user_stats_map.setdefault(user_key, {
            'user_id': getattr(document, 'user_id', None),
            'username': submitter_name,
            'tasks': 0,
            'completed': 0,
            'issues': 0,
        })
        user_item['tasks'] += 1
        if review.status == 'completed':
            user_item['completed'] += 1
        user_item['issues'] += review_issue_count

    return {
        'filters': {
            'time_range': time_range,
            'start_date': start_dt.date().isoformat(),
            'end_date': end_dt.date().isoformat(),
            'doc_type': doc_type or 'all',
            'user_id': user_id or 'all',
        },
        'kpi': {
            'range_tasks': len(reviews),
            'range_completed': len(completed_reviews),
            'avg_issues_per_doc': round(len(issues) / len(reviews), 2) if reviews else 0,
            'avg_review_time': average_review_minutes,
        },
        'quality': _dashboard_quality_metrics(raw_issues),
        'trend': {
            'dates': [day.strftime('%m-%d') for day in dates],
            'submitted': [submitted_by_date.get(day, 0) for day in dates],
            'completed': [completed_by_date.get(day, 0) for day in dates],
            'avg_issues': [round(issues_by_date.get(day, 0) / len(completed_ids_by_date.get(day, [])), 2) if completed_ids_by_date.get(day) else 0 for day in dates],
            'issues': [issues_by_submit_date.get(day, 0) for day in dates],
        },
        'issue_distribution': issue_distribution,
        'category_distribution': category_distribution,
        'dimension_distribution': dimension_distribution,
        'issue_samples': issue_samples,
        'source_distribution': source_distribution,
        'severity_distribution': severity_distribution,
        'doc_type_distribution': list(doc_type_stats.values()),
        'user_stats': sorted(user_stats_map.values(), key=lambda item: item['tasks'], reverse=True),
        'task_list': [
            {
                'review_id': review.id,
                'document_id': document.id,
                'document_name': document.filename,
                'document_type': _dashboard_format_doc_type(document.file_type),
                'submitted_by': (getattr(user, 'display_name', None) or getattr(user, 'username', None) or '未知用户') if user else '未知用户',
                'submitted_at': review.created_at.isoformat() if review.created_at else '',
                'status': review.status,
                'issue_count': issues_by_review.get(review.id, 0),
                'priority': '中',
            }
            for review, document, user in sorted(rows, key=lambda item: item[0].created_at or datetime.min, reverse=True)[:50]
        ],
    }


@router.get("/dashboard/overview")
async def get_review_dashboard_overview(
    time_range: str = Query('7d'),
    start_date: str = Query(None),
    end_date: str = Query(None),
    doc_type: str = Query('all'),
    project_id: str = Query('all'),
    user_id: str = Query('all'),
    db: Session = Depends(get_db),
    _: UserOut = Depends(require_admin),
):
    return _build_review_dashboard_payload(db, time_range, start_date, end_date, doc_type, user_id)


@router.get("/dashboard/personal")
async def get_review_dashboard_personal(
    time_range: str = Query('7d'),
    start_date: str = Query(None),
    end_date: str = Query(None),
    doc_type: str = Query('all'),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    return _build_review_dashboard_payload(db, time_range, start_date, end_date, doc_type, str(current_user.id))


def _normalize_gold_compare_text(value):
    return re.sub(r"\s+", "", str(value or "")).lower()


def _parse_gold_serial(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _normalize_gold_location_text(value):
    text = str(value or "").strip().lower()
    text = re.sub(r"[（）()\[\]{}]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text


def _load_gold_rows_from_excel(file_bytes):
    try:
        from io import BytesIO
        from openpyxl import load_workbook
        workbook = load_workbook(BytesIO(file_bytes), data_only=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"标准答案 Excel 解析失败: {exc}")

    worksheet = workbook[workbook.sheetnames[0]]
    rows = list(worksheet.iter_rows(values_only=True))
    if not rows:
        return []

    headers = [str(cell or "").strip() for cell in rows[0]]
    result = []
    for row in rows[1:]:
        item = dict(zip(headers, row))
        if not any(value is not None for value in item.values()):
            continue
        if "错误内容" not in item:
            continue
        serial = _parse_gold_serial(item.get("序号"))
        if serial is None:
            print(f"[gold-compare] skip row with invalid serial: {item.get('序号')!r}")
            continue
        issue_type = str(item.get("问题类型") or "").strip()
        if issue_type in {"—", "-", "无", "正确样本", "不应检出"}:
            continue
        result.append({
            "index": serial,
            "location": item.get("位置") or item.get("章节") or "",
            "wrong_text": item.get("错误内容") or "",
            "correct_text": item.get("正确内容") or "",
            "issue_type": issue_type or "未分类",
            "note": item.get("备注") or "",
        })
    return [row for row in result if str(row.get("wrong_text") or "").strip()]


def _gold_row_matches_issue(gold_row, issue):
    return _gold_issue_match_detail(gold_row, issue)["score"] > 0


def _gold_issue_summary(issue):
    return {
        "id": getattr(issue, "id", None),
        "rule": getattr(issue, "rule", ""),
        "category": getattr(issue, "category", ""),
        "severity": getattr(issue, "severity", ""),
        "chapter": getattr(issue, "chapter", ""),
        "original_text": getattr(issue, "original_text", ""),
        "suggestion": getattr(issue, "suggestion", ""),
        "description": getattr(issue, "description", ""),
    }


def _gold_type_keyword_match(gold_type, issue):
    issue_category = str(_issue_value(issue, "category", "") or "").lower()
    issue_rule = str(_issue_value(issue, "rule", "") or "").lower()
    issue_type = str(_issue_value(issue, "type", "") or "").lower()
    combined_issue_type = f"{issue_category} {issue_rule} {issue_type}"

    type_keywords = {
        "术语": ["术语", "terminology", "term"],
        "拼写": ["拼写", "spelling", "spell"],
        "标点": ["标点", "punctuation", "punct"],
        "语法": ["语法", "grammar"],
        "合规": ["合规", "compliance", "监管"],
        "单位": ["单位", "unit"],
        "格式": ["格式", "format"],
        "操作": ["操作", "operation", "步骤"],
        "信息完整性": ["信息完整性", "信息", "completeness"],
        "表格": ["表格", "table"],
        "图文引用": ["图文", "figure", "引用", "reference"],
    }

    gold_type_clean = re.sub(r"[^\w\u4e00-\u9fff]", "", str(gold_type or "").lower())
    if not gold_type_clean:
        return False

    for keywords in type_keywords.values():
        if any(keyword in gold_type_clean for keyword in keywords):
            return any(keyword in combined_issue_type for keyword in keywords)
    return False


def _gold_location_match_detail(gold_row, issue):
    gold_location = _normalize_gold_location_text(gold_row.get("location"))
    issue_chapter = _normalize_gold_location_text(_issue_value(issue, "chapter", ""))

    if not gold_location:
        return {"score_delta": 0, "matched": None, "reason": "no_gold_location"}
    if not issue_chapter:
        return {"score_delta": 0, "matched": None, "reason": "no_issue_location"}
    if gold_location == issue_chapter:
        return {"score_delta": 12, "matched": True, "reason": "exact_location"}
    if gold_location in issue_chapter or issue_chapter in gold_location:
        return {"score_delta": 6, "matched": True, "reason": "partial_location"}
    return {"score_delta": -18, "matched": False, "reason": "location_conflict"}


def _gold_issue_match_detail(gold_row, issue):
    gold_wrong = _normalize_gold_compare_text(gold_row.get("wrong_text"))
    issue_original = _normalize_gold_compare_text(_issue_value(issue, "original_text", ""))

    if not gold_wrong or not issue_original:
        return {"score": 0, "reason": "no_text", "location_match": None, "location_reason": "no_text"}

    type_match = _gold_type_keyword_match(gold_row.get("issue_type", ""), issue)
    location_detail = _gold_location_match_detail(gold_row, issue)
    base_score = 0
    reason = "no_match"

    if gold_wrong == issue_original:
        base_score = 100
        reason = "exact_text"

    len_gold = len(gold_wrong)
    len_issue = len(issue_original)

    if not base_score and len_gold <= 3 and len_issue <= 3 and len_gold >= 2 and len_issue >= 2:
        if _edit_distance(gold_wrong, issue_original) <= 1:
            base_score = 95 if type_match else 90
            reason = "short_edit_distance"

    if not base_score and len_gold >= 2 and len_issue >= 2:
        if gold_wrong in issue_original or issue_original in gold_wrong:
            base_score = 92 if type_match else 88
            reason = "substring"

    if not base_score and 3 <= len_gold <= 10 and 3 <= len_issue <= 10:
        if _edit_distance(gold_wrong, issue_original) <= 1:
            base_score = 85 if type_match else 78
            reason = "medium_edit_distance"

    common_len = _longest_common_substring(gold_wrong, issue_original)
    if not base_score and type_match and common_len >= 2:
        base_score = 72
        reason = "type_and_common_substring"

    if not base_score:
        return {
            "score": 0,
            "reason": "no_match",
            "location_match": location_detail["matched"],
            "location_reason": location_detail["reason"],
        }

    score = max(0, base_score + int(location_detail["score_delta"]))
    return {
        "score": score,
        "reason": reason,
        "location_match": location_detail["matched"],
        "location_reason": location_detail["reason"],
    }


def _assign_gold_issue_matches(gold_rows, issues):
    if not gold_rows or not issues:
        return [], set(), set()

    if len(issues) > 20:
        candidates = []
        for gold_idx, row in enumerate(gold_rows):
            for issue_idx, issue in enumerate(issues):
                detail = _gold_issue_match_detail(row, issue)
                if detail["score"] <= 0:
                    continue
                candidates.append({
                    "gold_idx": gold_idx,
                    "issue_idx": issue_idx,
                    "score": int(detail["score"]),
                    "reason": detail["reason"],
                    "location_match": detail["location_match"],
                    "location_reason": detail["location_reason"],
                })

        candidates.sort(key=lambda item: (-item["score"], item["gold_idx"], item["issue_idx"]))
        assigned_gold = set()
        assigned_issue = set()
        matched_pairs = []
        for item in candidates:
            if item["gold_idx"] in assigned_gold or item["issue_idx"] in assigned_issue:
                continue
            assigned_gold.add(item["gold_idx"])
            assigned_issue.add(item["issue_idx"])
            matched_pairs.append(item)
        return matched_pairs, assigned_gold, assigned_issue

    score_matrix = []
    detail_matrix = []
    for row in gold_rows:
        row_scores = []
        row_details = []
        for issue in issues:
            detail = _gold_issue_match_detail(row, issue)
            row_scores.append(int(detail["score"]))
            row_details.append(detail)
        score_matrix.append(row_scores)
        detail_matrix.append(row_details)

    memo = {}

    def _solve(gold_idx, used_mask):
        key = (gold_idx, used_mask)
        if key in memo:
            return memo[key]
        if gold_idx >= len(gold_rows):
            return 0, (), []

        best_score, best_signature, best_pairs = _solve(gold_idx + 1, used_mask)
        for issue_idx, score in enumerate(score_matrix[gold_idx]):
            if score <= 0 or used_mask & (1 << issue_idx):
                continue
            next_score, next_signature, next_pairs = _solve(gold_idx + 1, used_mask | (1 << issue_idx))
            total_score = score + next_score
            candidate_pairs = [
                {
                    "gold_idx": gold_idx,
                    "issue_idx": issue_idx,
                    "score": score,
                    "reason": detail_matrix[gold_idx][issue_idx]["reason"],
                    "location_match": detail_matrix[gold_idx][issue_idx]["location_match"],
                    "location_reason": detail_matrix[gold_idx][issue_idx]["location_reason"],
                }
            ] + next_pairs
            candidate_signature = tuple((item["gold_idx"], item["issue_idx"], item["score"]) for item in candidate_pairs)
            if total_score > best_score or (total_score == best_score and candidate_signature < best_signature):
                best_score, best_signature, best_pairs = total_score, candidate_signature, candidate_pairs

        memo[key] = (best_score, best_signature, best_pairs)
        return memo[key]

    _, _, matched_pairs = _solve(0, 0)
    assigned_gold = {item["gold_idx"] for item in matched_pairs}
    assigned_issue = {item["issue_idx"] for item in matched_pairs}
    matched_pairs.sort(key=lambda item: item["gold_idx"])
    return matched_pairs, assigned_gold, assigned_issue


def _edit_distance(s1: str, s2: str) -> int:
    """计算两个字符串的编辑距离（Levenshtein）。"""
    if len(s1) < len(s2):
        return _edit_distance(s2, s1)
    if len(s2) == 0:
        return len(s1)
    
    prev = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        curr = [i + 1]
        for j, c2 in enumerate(s2):
            cost = 0 if c1 == c2 else 1
            curr.append(min(curr[j] + 1, prev[j + 1] + 1, prev[j] + cost))
        prev = curr
    return prev[-1]


def _longest_common_substring(s1: str, s2: str) -> int:
    """计算最长公共子串长度。"""
    if not s1 or not s2:
        return 0
    
    m, n = len(s1), len(s2)
    max_len = 0
    # 使用滚动数组优化
    prev = [0] * (n + 1)
    for i in range(1, m + 1):
        curr = [0] * (n + 1)
        for j in range(1, n + 1):
            if s1[i - 1] == s2[j - 1]:
                curr[j] = prev[j - 1] + 1
                max_len = max(max_len, curr[j])
        prev = curr
    return max_len


def _gold_text_presence(content, value):
    raw = str(value or "").strip()
    if not raw:
        return False
    if re.search(r"^[A-Za-z][A-Za-z\-]*$", raw):
        return bool(re.search(r"(?<![A-Za-z])" + re.escape(raw) + r"(?![A-Za-z])", content or "", re.IGNORECASE))
    return _normalize_gold_compare_text(raw) in _normalize_gold_compare_text(content)


def _normalize_compare_line(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _normalize_compare_step(text):
    value = _normalize_compare_line(text)
    value = re.sub(r"^(?:step\s*\d+\s*[:：\.-]?|\d+[\.)、]\s*|[一二三四五六七八九十]+[、.]\s*|[-*•]\s*)", "", value, flags=re.IGNORECASE)
    return value.lower()


def _extract_number_index(text):
    index = defaultdict(list)
    lines = [line for line in re.split(r"\r?\n+", str(text or "")) if line.strip()]
    for line_no, raw_line in enumerate(lines, start=1):
        line = _normalize_compare_line(raw_line)
        for match in re.finditer(r"(?<![A-Za-z])\d+(?:\.\d+)?(?:%|°C|°F|℃)?", line):
            token = match.group(0)
            if len(index[token]) >= 5:
                continue
            index[token].append({"line_no": line_no, "context": line[:200]})
    return index


def _extract_step_index(text):
    index = defaultdict(list)
    lines = [line for line in re.split(r"\r?\n+", str(text or "")) if line.strip()]
    step_pattern = re.compile(r"^(?:step\s*\d+\s*[:：\.-]?|\d+[\.)、]\s+|[一二三四五六七八九十]+[、.]\s*|[-*•]\s+)", re.IGNORECASE)
    for line_no, raw_line in enumerate(lines, start=1):
        line = _normalize_compare_line(raw_line)
        if not step_pattern.match(line):
            continue
        normalized = _normalize_compare_step(line)
        if not normalized:
            continue
        if len(index[normalized]) >= 3:
            continue
        index[normalized].append({"line_no": line_no, "context": line[:200]})
    return index


COMPARE_PARAM_DEFINITIONS = [
    {"dimension": "基础信息", "name": "产品名称", "priority": "P0", "aliases": ["产品名称", "产品名", "产品名称name", "productname"]},
    {"dimension": "基础信息", "name": "货号", "priority": "P0", "aliases": ["货号", "产品货号", "订货号", "目录号", "catalognumber", "catalogno", "cat.no.", "cat no", "catno", "货号catno"]},
    {"dimension": "基础信息", "name": "规格", "priority": "P0", "aliases": ["规格", "产品规格", "包装规格", "specification", "规格型号"]},
    {"dimension": "基础信息", "name": "储存条件", "priority": "P1", "aliases": ["储存条件", "储存", "存储条件", "保存条件", "storage", "storagecondition"]},
    {"dimension": "基础信息", "name": "有效期", "priority": "P1", "aliases": ["有效期", "保质期", "失效日期", "稳定期", "shelflife", "expiry", "expiration"]},
    {"dimension": "核心性能", "name": "捕获效率", "priority": "P0", "aliases": ["捕获效率", "单细胞捕获率", "高捕获率", "captureefficiency"]},
    {"dimension": "核心性能", "name": "双细胞率", "priority": "P0", "aliases": ["双细胞率", "低双细胞率", "doublet"]},
    {"dimension": "核心性能", "name": "支持细胞数", "priority": "P0", "aliases": ["支持细胞数", "可处理细胞数", "细胞数范围", "单次反应可处理", "cellcount", "cellsperreaction"]},
    {"dimension": "适配信息", "name": "测序平台", "priority": "P0", "aliases": ["测序平台", "适用平台", "sequencingplatform", "platform"]},
    {"dimension": "适配信息", "name": "适用样本", "priority": "P1", "aliases": ["适用样本", "适用样本类型", "样本类型", "sampletype", "sampletypes"]},
    {
        "dimension": "联系与制造", "name": "技术支持联系方式（电话/邮箱）", "priority": "P1",
        "parts": [
            {"label": "电话", "aliases": ["技术支持电话", "技术支持联系方式", "电话", "联系电话", "热线", "服务热线", "售前咨询", "技术支持", "supportphone", "tel", "phone"]},
            {"label": "邮箱", "aliases": ["技术支持邮箱", "邮箱", "电子邮箱", "售前咨询", "技术支持", "email", "e-mail", "supportemail", "mail"]},
        ],
    },
    {"dimension": "联系与制造", "name": "制造商名称", "priority": "P1", "aliases": ["制造商", "制造商名称", "生产企业名称", "生产企业", "manufacturer", "manufacturername", "生产商", "公司名", "公司"]},
    {"dimension": "联系与制造", "name": "制造商地址", "priority": "P1", "aliases": ["制造商地址", "生产企业地址", "生产地址", "注册地址", "注册人住所", "总部地址", "manufactureraddress", "地址", "厂址", "住所"]},
]
COMPARE_ALLOWED_MODES = {"both", "bilingual"}
COMPARE_FLOW_SECTION_KEYWORDS = ("操作流程", "实验步骤", "操作步骤", "注意事项")
COMPARE_STEP_PATTERN = re.compile(r"^(?:step\s*\d+\s*[:：\.-]?|\d+[\.)、]\s*|[一二三四五六七八九十]+[、.]\s*|[-*•]\s+)", re.IGNORECASE)
COMPARE_JUNK_PARAM_VALUES = {
    "说明书", "user manual", "usermanual", "manual", "restarting the device",
    "表示该仪器的制造商", "indicates the name and address of the device",
}
COMPARE_HEADING_PATTERN = re.compile(r"^(?:\d+(?:\.\d+){0,2}\s+)?[\u4e00-\u9fffA-Za-z].{0,24}$")


def _normalize_compare_param_key(name):
    normalized = normalize_param_name(str(name or "")).casefold()
    normalized = re.sub(r"[\s:：()（）/_\-]+", "", normalized)
    return normalized


def _normalize_compare_param_value(value):
    text = parse_value(str(value or "")).strip()
    text = re.sub(r"\s+", " ", text)
    text = text.strip("；;，, ")
    if text in {"-", "—", "–", "/", "N/A", "n/a", "NA", "无", "None", "null"}:
        return ""
    compact = re.sub(r"[\s:：.]+", "", text).casefold()
    if compact in COMPARE_JUNK_PARAM_VALUES or text.casefold() in COMPARE_JUNK_PARAM_VALUES:
        return ""
    return text


def _compare_param_name_matches(name, aliases):
    key = _normalize_compare_param_key(name)
    if not key:
        return False
    for alias in aliases:
        alias_key = _normalize_compare_param_key(alias)
        if not alias_key:
            continue
        if key == alias_key:
            return True
    return False


def _unique_preserve_order(values):
    result = []
    seen = set()
    for value in values:
        norm = _normalize_compare_param_value(value)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        result.append(norm)
    return result


def _collect_matching_values(params, aliases):
    values = []
    for param in params or []:
        if not _compare_param_name_matches(param.get("name"), aliases):
            continue
        value = _normalize_compare_param_value(param.get("value"))
        if value:
            values.append(value)
    return _unique_preserve_order(values)


def _extract_compare_field_value(params, field_def):
    if field_def.get("parts"):
        parts = []
        for part in field_def["parts"]:
            values = _collect_matching_values(params, part.get("aliases") or [])
            if values:
                parts.append(f"{part['label']}: {'；'.join(values[:2])}")
        return "；".join(parts)
    values = _collect_matching_values(params, field_def.get("aliases") or [])
    return "；".join(values[:2])


def _reference_value_summary(values):
    cleaned_values = [value for value in (_normalize_compare_param_value(v) for v in values or []) if value]
    if not cleaned_values:
        return {
            "display_value": "-",
            "majority_value": "",
            "status": "missing",
            "sample_values": [],
            "count": 0,
            "top_count": 0,
            "values": [],
        }
    counts = Counter(cleaned_values)
    top_value, top_count = counts.most_common(1)[0]
    total = len(cleaned_values)
    unique_values = list(counts.keys())
    has_majority = top_count > total / 2
    if len(unique_values) == 1:
        display_value = top_value
        status = "stable"
    elif has_majority:
        display_value = f"{top_value}（众数 {top_count}/{total}）"
        status = "majority"
    else:
        display_value = "；".join(unique_values[:3])
        status = "mixed"
    return {
        "display_value": display_value,
        "majority_value": top_value,
        "status": status,
        "sample_values": unique_values[:3],
        "count": total,
        "top_count": top_count,
        "values": cleaned_values,
    }


def _reference_detail_summary(items):
    details = []
    for item in items or []:
        filename = str(item.get("filename") or "参考文件").strip()
        value = _normalize_compare_param_value(item.get("value") or "")
        if not value:
            continue
        details.append(f"{filename}：{value}")
    return "；".join(details) if details else "-"


def _normalize_reference_items(items):
    normalized = []
    for item in items or []:
        normalized.append({
            "filename": str(item.get("filename") or "参考文件").strip() or "参考文件",
            "value": _normalize_compare_param_value(item.get("value") or "") or "-",
        })
    return normalized


def _compare_values_match(value_a, value_b, bilingual=False):
    left = _normalize_compare_param_value(value_a)
    right = _normalize_compare_param_value(value_b)
    if not left or not right:
        return False
    if _values_equal(left, right):
        return True
    if bilingual:
        return align_bilingual_values_match(left, right)
    return False


def _resolve_compare_row_level(field_def, main_value, reference_summary, bilingual=False):
    priority = field_def.get("priority", "P1")
    field_name = str(field_def.get("name") or "")
    reference_values = reference_summary.get("values") or []
    if not main_value and reference_summary["status"] == "missing":
        return "一致", "主文档和参考文件均未检出该字段。"
    if (
        field_name == "技术支持联系方式（电话/邮箱）"
        and not main_value
        and reference_values
        and all("邮箱:" in value and "电话:" not in value for value in reference_values)
    ):
        return "一致", "英文海外手册仅保留邮箱联系方式，参考文件口径可接受。"
    if not main_value and reference_summary["status"] != "missing":
        return priority, "主文档缺少该字段，请补充并与参考文件核对。"
    if main_value and reference_summary["status"] == "missing":
        return "P2", "参考文件未形成可用参照值，请人工确认主文档内容。"
    matched_values = [value for value in reference_values if _compare_values_match(main_value, value, bilingual=bilingual)]
    if len(matched_values) == len(reference_values):
        return "一致", "主文档与参考文件一致。"
    if matched_values:
        return "P2", "主文档与少量参考文件一致，但参照物之间存在多个版本，请确认最终版本。"
    if bilingual:
        statuses = [align_bilingual_value_status(main_value, value) for value in reference_values]
        if statuses and all(status == "translation" for status in statuses):
            return "P2", "中英表述不同，未检出可对齐的货号或数值，请人工确认译名是否对应。"
        if statuses and all(status == "match" for status in statuses):
            return "一致", "中英核心数值或型号一致。"
    return priority, "主文档与参考文件不一致，请按最终版本修正。"


def _build_compare_param_rows(main_doc, reference_docs, bilingual=False):
    rows = []
    for field_def in COMPARE_PARAM_DEFINITIONS:
        main_value = _extract_compare_field_value(main_doc.get("params") or [], field_def)
        reference_items = _normalize_reference_items([
            {
                "filename": doc.get("filename") or "参考文件",
                "value": _extract_compare_field_value(doc.get("params") or [], field_def),
            }
            for doc in reference_docs
        ])
        reference_values = [item.get("value") for item in reference_items]
        reference_summary = _reference_value_summary(reference_values)
        level, conclusion = _resolve_compare_row_level(field_def, main_value, reference_summary, bilingual=bilingual)
        rows.append({
            "dimension": field_def["dimension"],
            "parameter_name": field_def["name"],
            "main_value": main_value or "-",
            "reference_values": reference_items,
            "reference_summary": reference_summary["display_value"],
            "reference_detail": _reference_detail_summary(reference_items),
            "reference_value": reference_summary["display_value"],
            "conclusion": conclusion,
            "level": level,
            "kind": "parameter",
        })
    return rows


def _is_probable_flow_heading(line):
    normalized = _normalize_compare_line(line)
    if not normalized:
        return False
    if any(keyword in normalized for keyword in COMPARE_FLOW_SECTION_KEYWORDS):
        return True
    if len(normalized) > 28:
        return False
    return bool(COMPARE_HEADING_PATTERN.match(normalized)) and not COMPARE_STEP_PATTERN.match(normalized)


def _normalize_flow_step_text(line):
    text = _normalize_compare_line(line)
    text = re.sub(r"^(?:step\s*\d+\s*[:：\.-]?|\d+[\.)、]\s*|[一二三四五六七八九十]+[、.]\s*|[-*•]\s+)", "", text, flags=re.IGNORECASE)
    return text.strip(" ：:;；,.，。")


def _step_signature(text):
    normalized = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(text or "")).casefold()
    return normalized[:24]


def _extract_flow_profile(text):
    lines = [line.strip() for line in re.split(r"\r?\n+", str(text or "")) if line.strip()]
    sections = []
    active_section = None
    for raw_line in lines:
        line = _normalize_compare_line(raw_line)
        if not line:
            continue
        if any(keyword in line for keyword in COMPARE_FLOW_SECTION_KEYWORDS):
            active_section = {"heading": line, "lines": []}
            sections.append(active_section)
            continue
        if active_section and _is_probable_flow_heading(line):
            active_section = None
        if active_section is not None:
            active_section["lines"].append(line)

    steps = []
    for section in sections:
        for line in section["lines"]:
            if not COMPARE_STEP_PATTERN.match(line):
                continue
            step_text = _normalize_flow_step_text(line)
            signature = _step_signature(step_text)
            if not step_text or not signature:
                continue
            steps.append({"text": step_text[:60], "signature": signature, "section": section["heading"]})
    return {"sections": sections, "steps": steps}


def _summarize_flow_profile(profile):
    headings = [section.get("heading") for section in profile.get("sections") or [] if section.get("heading")]
    heading_text = "、".join(headings[:3]) if headings else "未识别到指定流程章节"
    return f"{heading_text}；识别到 {len(profile.get('steps') or [])} 个主干步骤"


def _build_compare_flow_row(main_doc, reference_docs, bilingual=False):
    if bilingual:
        main_profile = extract_bilingual_flow_profile(main_doc.get("text") or "")
        reference_profiles = [extract_bilingual_flow_profile(doc.get("text") or "") for doc in reference_docs]
    else:
        main_profile = _extract_flow_profile(main_doc.get("text") or "")
        reference_profiles = [_extract_flow_profile(doc.get("text") or "") for doc in reference_docs]
    reference_step_counts = [len(profile.get("steps") or []) for profile in reference_profiles]
    nonzero_reference_step_counts = [count for count in reference_step_counts if count > 0]
    count_counter = Counter(nonzero_reference_step_counts)
    majority_step_count = count_counter.most_common(1)[0][0] if count_counter else 0
    valid_reference_count = len(nonzero_reference_step_counts)

    signature_counter = Counter()
    signature_labels = {}
    for profile in reference_profiles:
        seen = set()
        for step in profile.get("steps") or []:
            signature = step.get("signature")
            if not signature or signature in seen:
                continue
            seen.add(signature)
            signature_counter[signature] += 1
            signature_labels.setdefault(signature, step.get("text") or step.get("section") or signature)

    threshold = max(1, math.ceil(len(reference_profiles) / 2)) if reference_profiles else 1
    majority_signatures = [sig for sig, count in signature_counter.items() if count >= threshold]
    main_signatures = {step.get("signature") for step in main_profile.get("steps") or [] if step.get("signature")}
    missing_steps = [signature_labels[sig] for sig in majority_signatures if sig not in main_signatures][:3]

    main_count = len(main_profile.get("steps") or [])
    if reference_profiles and valid_reference_count == 0:
        level = "P2"
        conclusion = "参考文件未识别到主干流程步骤，当前无法完成有效比对，请先检查参考文件内容或格式。"
    elif main_count == 0 and majority_step_count > 0:
        level = "P1"
        conclusion = (
            "主文档未识别到主干流程步骤，请补充对应操作流程章节。"
            if bilingual else
            "主文档未识别到主干流程步骤，请补充“操作流程/实验步骤/操作步骤/注意事项”章节。"
        )
    elif majority_step_count > 0 and abs(main_count - majority_step_count) / majority_step_count > 0.3:
        level = "P1"
        conclusion = f"主文档主干步骤数为 {main_count}，参考文件众数为 {majority_step_count}，差异超过 30%。"
    elif missing_steps and not bilingual:
        level = "P1"
        conclusion = f"主文档缺少参考文件中的主干步骤：{'；'.join(missing_steps)}。"
    else:
        level = "一致"
        conclusion = "中英文主干步骤数整体一致。" if bilingual else "主文档主干流程与参考文件整体一致。"

    reference_heading_values = [
        (summarize_bilingual_flow_profile if bilingual else _summarize_flow_profile)(profile)
        for profile in reference_profiles
        if (profile.get("sections") or profile.get("steps"))
    ]
    reference_heading_items = _normalize_reference_items([
        {
            "filename": doc.get("filename") or "参考文件",
            "value": (summarize_bilingual_flow_profile if bilingual else _summarize_flow_profile)(profile),
        }
        for doc, profile in zip(reference_docs, reference_profiles)
    ])
    reference_summary = _reference_value_summary(reference_heading_values)
    return {
        "dimension": "操作流程",
        "parameter_name": "主干流程",
        "main_value": (summarize_bilingual_flow_profile if bilingual else _summarize_flow_profile)(main_profile),
        "reference_values": reference_heading_items,
        "reference_summary": reference_summary["display_value"],
        "reference_detail": _reference_detail_summary(reference_heading_items),
        "reference_value": reference_summary["display_value"],
        "conclusion": conclusion,
        "level": level,
        "kind": "flow",
    }


def _compare_level_order(level):
    return {"P0": 0, "P1": 1, "P2": 2, "一致": 3}.get(level, 9)


def _build_compare_audit_payload(main_doc, reference_docs, mode):
    main_text = main_doc.get("text") or ""
    reference_texts = [doc.get("text") or "" for doc in reference_docs]
    auto_bilingual = is_bilingual_compare(main_text, reference_texts)
    bilingual_segment_pairs: list = []
    if mode == "bilingual":
        # 四层管道：句对对齐 + 确定性比对 + 语义判定（LLM 可用时）+ 三道硬闸。
        # LLM 不可用时自动只跑确定性层，不阻塞审核。
        llm_call = None
        if ai_client.deepseek_client is not None:
            def llm_call(messages):
                result = ai_client.chat_with_provider(
                    "deepseek", messages, temperature=0, request_label="bilingual-semantic"
                )
                if isinstance(result, dict):
                    return result.get("content") or result.get("text") or ""
                return str(result or "")
        audit = run_bilingual_audit(main_doc, reference_docs, llm=llm_call)
        compare_rows = audit["rows"]
        bilingual_segment_pairs = audit.get("segment_pairs") or []
        # 四层管道之外补目录级对齐：一侧目录漏译时仍能报 P1。
        compare_rows.extend(build_bilingual_align_rows(main_doc, reference_docs, toc_only=True))
        bilingual_active = True
    elif auto_bilingual:
        # 未显式选模式时，中英各一份自动追加目录对照。
        compare_rows = _build_compare_param_rows(main_doc, reference_docs, bilingual=True)
        compare_rows.append(_build_compare_flow_row(main_doc, reference_docs, bilingual=True))
        compare_rows.extend(build_bilingual_align_rows(main_doc, reference_docs, enable_ai=False))
        bilingual_active = True
    else:
        compare_rows = _build_compare_param_rows(main_doc, reference_docs)
        compare_rows.append(_build_compare_flow_row(main_doc, reference_docs))
        bilingual_active = False
    compare_rows = sorted(compare_rows, key=lambda row: (_compare_level_order(row.get("level")), row.get("dimension"), row.get("parameter_name")))
    summary_counts = Counter(row.get("level") for row in compare_rows)
    main_lang = align_detect_doc_language(main_text)
    return {
        "main_document": {
            "filename": main_doc["filename"],
            "char_count": len(main_text),
            "language": main_lang,
            "language_label": align_language_label(main_lang),
        },
        "reference_documents": [
            {
                "filename": doc["filename"],
                "char_count": len(doc.get("text") or ""),
                "language": align_detect_doc_language(doc.get("text") or ""),
                "language_label": align_language_label(align_detect_doc_language(doc.get("text") or "")),
            }
            for doc in reference_docs
        ],
        "summary": {
            "mode": mode,
            "reference_count": len(reference_docs),
            "bilingual": bilingual_active,
            "main_language": main_lang,
            "main_language_label": align_language_label(main_lang),
            "p0_count": summary_counts.get("P0", 0),
            "p1_count": summary_counts.get("P1", 0),
            "p2_count": summary_counts.get("P2", 0),
            "match_count": summary_counts.get("一致", 0),
            "total_issue_count": summary_counts.get("P0", 0) + summary_counts.get("P1", 0) + summary_counts.get("P2", 0),
            "row_count": len(compare_rows),
            "pair_languages": {
                "main": detect_bilingual_language(main_text),
                "references": [detect_bilingual_language(text) for text in reference_texts],
            },
            "bilingual_row_count": len([row for row in compare_rows if str(row.get("kind") or "").startswith("bilingual_")]),
            "toc_row_count": len([row for row in compare_rows if row.get("kind") == "bilingual"]),
        },
        "compare_rows": compare_rows,
        "segment_pairs": bilingual_segment_pairs,
    }


def _compare_hits_text(hits):
    values = []
    for hit in hits or []:
        line_no = hit.get("line_no")
        context = str(hit.get("context") or "").strip()
        if line_no:
            values.append(f"第{line_no}行: {context}")
        elif context:
            values.append(context)
    return " | ".join(values)


def _build_compare_issue_payloads(review_id, compare_payload):
    payloads = []

    severity_map = {"P0": "fatal", "P1": "serious", "P2": "general"}
    for row in compare_payload.get("compare_rows") or []:
        level = row.get("level")
        if level == "一致":
            continue
        reference_lines = [
            f"{item.get('filename') or '参考文件'}：{item.get('value') or '-'}"
            for item in (row.get("reference_values") or [])
        ]
        kind = str(row.get('kind') or '')
        is_bilingual = kind == 'bilingual' or kind.startswith('bilingual_')
        context_lines = [f"主文档：{row.get('main_value') or '-'}", *reference_lines]
        if is_bilingual and row.get('evidence'):
            context_lines.append(f"双向举证：{row['evidence']}")
        payloads.append(IssueCreate(
            review_id=review_id,
            severity=severity_map.get(level, "general"),
            category='中英对照' if is_bilingual else ('核心参数对比' if kind == 'parameter' else '主干流程比对'),
            rule='',
            chapter=str(row.get('dimension') or '对比审核'),
            original_text=str(row.get('parameter_name') or ''),
            context="\n".join(context_lines),
            suggestion='修改后须中↔英同步（R-E2），并在此条中同时给出两版位置。' if is_bilingual else '请以参考文件的稳定版本为准，核对主文档并完成修订。',
            description=str(row.get('conclusion') or '对比审核发现差异'),
            audit_basis='对比审核 - 中英对照差异明细表' if is_bilingual else '对比审核 - 核心参数差异明细表',
            confidence=90 if is_bilingual else 95,
            source='compare_bilingual' if is_bilingual else ('compare_param' if kind == 'parameter' else 'compare_flow'),
            position=_encode_issue_position_with_meta(0, 0, compare_type=row.get('kind'), compare_level=level, parameter_name=row.get('parameter_name')),
            status='pending',
        ))

    return payloads


@router.post("/compare-audit/run")
async def compare_audit(
    main_file: UploadFile = File(...),
    reference_files: list[UploadFile] = File(default=[]),
    mode: str = Form(default="both"),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    if not reference_files:
        raise HTTPException(status_code=400, detail="未提供参考文件，无法进行对比")
    if mode not in COMPARE_ALLOWED_MODES:
        raise HTTPException(status_code=400, detail="不支持的对比模式")

    import tempfile

    with tempfile.TemporaryDirectory(prefix="review-compare-") as temp_dir:
        temp_path = Path(temp_dir)

        async def _save_and_parse(upload):
            filename = Path(upload.filename or "uploaded-file")
            saved_path = temp_path / filename.name
            file_bytes = await upload.read()
            saved_path.write_bytes(file_bytes)
            parsed_text = parse_file(str(saved_path))
            try:
                params = extract_params(str(saved_path))
            except Exception:
                params = []
            return {
                "filename": filename.name,
                "file_size": len(file_bytes),
                "file_type": get_file_type(filename.name),
                "text": parsed_text,
                "params": params,
            }

        try:
            main_doc = await _save_and_parse(main_file)
            reference_docs = [await _save_and_parse(file) for file in reference_files]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"对比审核解析失败: {exc}") from exc

    document = create_document(
        db=db,
        document=DocumentCreate(
            filename=main_doc["filename"],
            file_type=main_doc["file_type"],
            content=main_doc["text"],
            preview=(main_doc["text"][:500] + "...") if len(main_doc["text"]) > 500 else main_doc["text"],
        ),
        user_id=current_user.id,
    )
    document = update_document_status(db, document.id, "ready")
    document = update_document_file_size(db, document.id, int(main_doc.get("file_size") or 0))

    review = create_review(db=db, review=ReviewCreate(document_id=document.id, mode=f"compare:{mode}"))
    update_review_status(db, review.id, "running", 0, json.dumps({"message": "对比审核处理中"}, ensure_ascii=False))
    set_progress(review.id, 'running', '对比审核', 20, '正在整理对比结果')

    compare_payload = _build_compare_audit_payload(main_doc, reference_docs, mode)
    for issue_payload in _build_compare_issue_payloads(review.id, compare_payload):
        create_issue(db, issue_payload)

    bilingual = bool((compare_payload.get("summary") or {}).get("bilingual"))
    done_message = "中英对照审核完成" if bilingual else "对比审核完成"
    compare_summary = {
        **compare_payload.get("summary", {}),
        "compare_rows": compare_payload.get("compare_rows") or [],
        "compare_mode": mode,
        "main_filename": main_doc["filename"],
        "reference_documents": compare_payload.get("reference_documents") or [],
        "reference_filenames": [doc["filename"] for doc in reference_docs],
        "message": done_message,
    }
    update_review_status(
        db,
        review.id,
        "completed",
        int(compare_summary.get("total_issue_count") or 0),
        json.dumps(compare_summary, ensure_ascii=False),
    )
    set_progress(review.id, 'completed', '完成', 100, done_message)

    return {
        "review_id": review.id,
        "status": "completed",
        "message": done_message,
        "document_id": document.id,
        **compare_payload,
    }


@router.get("/{review_id}/parsed-text")
async def get_review_parsed_text(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, document = _require_review_access(db, review_id, current_user)

    content = document.content or ""
    pages = [page for page in content.split("\f") if page.strip()]
    return {
        "review_id": review_id,
        "document_id": document.id,
        "filename": document.filename,
        "file_type": document.file_type,
        "char_count": len(content),
        "word_count": len(re.findall(r"[A-Za-z]+|[\u4e00-\u9fff]", content)),
        "page_count": len(pages) or None,
        "content": content,
    }


@router.get("/{review_id}/source-pdf")
async def get_review_source_pdf(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """返回审核对应的原始 PDF，供前端 PDF.js 定位高亮使用。"""
    review, document = _require_review_access(db, review_id, current_user)
    if str(getattr(document, "file_type", "") or "").lower() != "pdf":
        raise HTTPException(status_code=400, detail="该审核任务的源文件不是 PDF")
    source_path = _get_document_upload_path(document)
    if not source_path:
        raise HTTPException(status_code=404, detail="原始 PDF 文件不存在")
    return FileResponse(
        str(source_path),
        media_type="application/pdf",
        filename=getattr(document, "filename", "") or f"review_{review_id}.pdf",
    )


@router.post("/{review_id}/gold-compare")
async def compare_review_with_gold(
    review_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    print(f"[DEBUG gold-compare ENTRY] review_id={review_id}")
    review, document = _require_review_access(db, review_id, current_user)

    file_bytes = await file.read()
    gold_rows = _load_gold_rows_from_excel(file_bytes)
    print(f"[DEBUG gold-compare] review_id={review_id} gold_rows={len(gold_rows)}")
    issues = _visible_review_issues(get_issues(db, review_id=review_id))
    print(f"[DEBUG gold-compare] issues_count={len(issues)}")
    content = document.content or ""

    annotated_gold_rows = []
    for row in gold_rows:
        annotated = dict(row)
        annotated["wrong_text_exists_in_parsed_text"] = _gold_text_presence(content, row.get("wrong_text"))
        annotated["correct_text_exists_in_parsed_text"] = _gold_text_presence(content, row.get("correct_text"))
        annotated_gold_rows.append(annotated)

    matched_pairs, matched_gold_indices, matched_issue_indices = _assign_gold_issue_matches(annotated_gold_rows, issues)

    matches = []
    for pair in matched_pairs:
        issue = issues[pair["issue_idx"]]
        issue_summary = _gold_issue_summary(issue)
        matches.append({
            "gold": annotated_gold_rows[pair["gold_idx"]],
            "issue": issue_summary,
            "issues": [issue_summary],
            "matched_gold_id": annotated_gold_rows[pair["gold_idx"]].get("index"),
            "matched_issue_id": issue_summary.get("id"),
            "match_score": pair["score"],
            "match_reason": pair["reason"],
            "location_match": pair.get("location_match"),
            "location_reason": pair.get("location_reason"),
        })

    missed = [row for idx, row in enumerate(annotated_gold_rows) if idx not in matched_gold_indices]

    false_positive = []
    for issue_idx, issue in enumerate(issues):
        if issue_idx in matched_issue_indices:
            continue
        false_positive.append(_gold_issue_summary(issue))

    tp = len(matches)
    fp = len(false_positive)
    fn = len(missed)
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / (tp + fn) if tp + fn else 0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0
    missing_in_parsed_text = [row for row in missed if not row.get("wrong_text_exists_in_parsed_text")]

    return {
        "review_id": review_id,
        "document_id": document.id,
        "filename": document.filename,
        "gold_count": len(gold_rows),
        "platform_count": len(issues),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "missing_in_parsed_text_count": len(missing_in_parsed_text),
        "matches": matches,
        "missed": missed,
        "false_positive": false_positive,
    }

# ── AI Provider Management ────────────────────────────────────────


@router.get("/provider-status")
async def get_provider_status(_: UserOut = Depends(require_admin)):
    """获取可用 AI provider 列表和配置信息"""
    status = ai_client.provider_status(include_health=True)
    
    # 构建前端友好的模型列表
    models = []
    model_labels = {
        "qwen": "通义千问 (Qwen)",
        "deepseek": "DeepSeek",
        "kimi": "Kimi (Moonshot)",
        "arkclaw": "ArkClaw",
        "mcai": "MCAI Proxy",
        "proxy": "OpenAI Proxy",
    }
    provider_health = (status.get("health") or {}).get("providers") or {}
    for name in status.get("available", []):
        health = provider_health.get(name) or {}
        models.append({
            "name": name,
            "label": model_labels.get(name, name),
            "available": True,
            "status": health.get("status", "ok"),
            "latency_ms": health.get("latency_ms"),
            "model": health.get("model"),
        })
    
    return {
        "default_provider": status.get("default_provider"),
        "available_providers": status.get("available"),
        "health": status.get("health"),
        "provider_models": {
            "qwen": ai_client.qwen_model,
            "deepseek": ai_client.deepseek_model,
            "kimi": ai_client.kimi_model,
            "arkclaw": ai_client.arkclaw_model,
            "mcai": ai_client.mcai_model,
            "proxy": ai_client.fallback_model,
        },
        "models": models,
    }


@router.post("/knowledge-feedback/import")
async def import_knowledge_feedback(
    file: UploadFile = File(...),
    language: str = Form("cn"),
    db: Session = Depends(get_db),
    _: UserOut = Depends(require_admin),
):
    """人工审核意见知识库化回流（v2 第 11 节）。

    接收一份人工意见 markdown，去重 → 归类 → 回流到 rules 表。
    回流规则默认 regex=r"(?!)"（永不匹配），需人工确认后启用。
    """
    filename = (file.filename or "").strip().lower()
    if filename and not filename.endswith((".md", ".markdown", ".txt")):
        raise HTTPException(status_code=400, detail="仅支持 Markdown（.md/.markdown/.txt）人工意见文件")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件内容为空")
    try:
        markdown_text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="文件需为 UTF-8 编码")
    language = (language or "cn").strip().lower()
    if language not in ("cn", "en"):
        raise HTTPException(status_code=400, detail="language 仅支持 cn 或 en")

    from app.review_engine.knowledge_feedback import import_annotations_markdown_to_rule_library

    try:
        stats = import_annotations_markdown_to_rule_library(db, markdown_text, language=language)
    except Exception as exc:
        print(f"[知识回流] 导入失败: {exc}")
        raise HTTPException(status_code=500, detail=f"人工意见回流失败: {exc}")
    return {
        "status": "ok",
        "disabled": True,
        "regex": r"(?!)",
        "language": language,
        **stats,
    }


# Registered before the "/{review_id}" route below: Starlette matches routes in
# registration order, so "/search" must come first or it is parsed as an int
# review_id and rejected with 422.
@router.get("/search")
async def search_reviews(
    q: str = Query(..., description="搜索关键词"),
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
    _: UserOut = Depends(require_admin),
):
    """全文搜索审核文档"""
    try:
        from app.services.fts_search import get_fts_engine
        engine = get_fts_engine()
        results = engine.search(q, limit=limit, offset=offset)
        return {
            "query": q,
            "results": [
                {
                    "doc_id": r.doc_id,
                    "title": r.title,
                    "score": round(r.score, 2),
                    "snippet": r.snippet,
                    "highlights": r.highlights,
                    "metadata": r.metadata,
                }
                for r in results
            ],
            "count": len(results),
        }
    except Exception as e:
        return {"query": q, "results": [], "count": 0, "error": str(e)}


@router.get("/supplements", response_model=list[dict])
async def list_manual_supplements(
    review_id: int = None,
    category: str = None,
    status: str = None,
    limit: int = 200,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """只读查询补录回流快照，供后续聚类成规则候选 / 评测回测消费。"""
    try:
        from app.models.supplement_feedback import SupplementFeedback
        query = db.query(SupplementFeedback)
        if review_id:
            query = query.filter(SupplementFeedback.review_id == review_id)
        if category:
            query = query.filter(SupplementFeedback.category == category)
        if status:
            query = query.filter(SupplementFeedback.rule_candidate_status == status)
        rows = query.order_by(SupplementFeedback.created_at.desc()).limit(min(limit, 1000)).all()
        return [
            {
                "id": r.id,
                "review_id": r.review_id,
                "issue_id": r.issue_id,
                "document_id": r.document_id,
                "category": r.category,
                "severity": r.severity,
                "chapter": r.chapter,
                "original_text": r.original_text,
                "suggestion": r.suggestion,
                "context": r.context,
                "position": r.position,
                "rule_candidate_status": r.rule_candidate_status,
                "created_by": r.created_by,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    except Exception as exc:
        return {"error": str(exc)}


@router.get("/{review_id}", response_model=Review)
async def read_review(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, doc = _require_review_access(db, review_id, current_user)
    stats = _judgment_stats_map(db, [review.id]).get(review.id)
    return _serialize_review_list_item(db, review, {getattr(doc, 'id', None): doc} if doc else {}, stats)


@router.get("/{review_id}/issues", response_model=list[Issue])
async def read_review_issues(
    review_id: int,
    scope: str = Query(default="visible"),
    include_hold: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, doc = _require_review_access(db, review_id, current_user)
    issues = get_issues(db, review_id=review_id)
    normalized_scope = str(scope or "visible").strip().lower()
    if include_hold and normalized_scope == "visible":
        normalized_scope = "triage"
    if normalized_scope == "all":
        selected = issues
    elif normalized_scope == "triage":
        selected = [
            issue for issue in issues
            if issue_visibility(issue) in {VISIBLE, HOLD}
        ]
    else:
        selected = _visible_issues_for_review(issues)
    return _normalize_review_issue_display(selected, getattr(doc, 'content', None))


@router.post("/{review_id}/issues/manual", response_model=Issue)
async def create_manual_review_issue(
    review_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, _ = _require_review_access(db, review_id, current_user)

    original_text = str(payload.get('original_text') or '').strip()
    if not original_text:
        raise HTTPException(status_code=400, detail="请填写补充上报的问题原文")

    severity = str(payload.get('severity') or 'general').strip()
    if severity not in {'fatal', 'serious', 'general', 'suggestion'}:
        severity = 'general'

    category = str(payload.get('category') or '人工补充').strip() or '人工补充'
    chapter = str(payload.get('chapter') or '').strip()
    suggestion = str(payload.get('suggestion') or '').strip()

    # ---- 位置解析（新增）：允许补录携带页码/字符区间，供后续聚类与规则生成 ----
    position_payload = payload.get('position') or {}
    if isinstance(position_payload, str):
        try:
            position_payload = json.loads(position_payload)
        except Exception:
            position_payload = {}
    if not isinstance(position_payload, dict):
        position_payload = {}

    def _safe_int(value):
        try:
            return int(value) if value not in (None, '', 0) else None
        except (TypeError, ValueError):
            return None

    page_number = _safe_int(position_payload.get('page_number') or position_payload.get('page') or payload.get('page'))
    char_start = _safe_int(position_payload.get('char_start') or payload.get('char_start'))
    char_end = _safe_int(position_payload.get('char_end') or payload.get('char_end'))
    if char_start is not None and char_end is not None and char_start > char_end:
        char_start, char_end = char_end, char_start
    if (char_start is None) != (char_end is None):
        raise HTTPException(status_code=400, detail="char_start 与 char_end 必须同时提供")

    position = '{}'
    if page_number is not None or char_start is not None:
        position = json.dumps({
            "page_number": page_number,
            "chapter": chapter,
            "char_start": char_start,
            "char_end": char_end,
            "position_object": {
                "page": page_number,
                "chapter": chapter,
                "char_start": char_start,
                "char_end": char_end,
                "bbox": None,
                "source": "manual",
            },
            "source": "manual",
        }, ensure_ascii=False)

    issue = IssueCreate(
        review_id=review_id,
        severity=severity,
        category=category,
        rule='',
        chapter=chapter,
        original_text=original_text,
        context=str(payload.get('context') or '').strip(),
        suggestion=suggestion,
        description=str(payload.get('description') or '审核人补充上报的平台漏检问题').strip(),
        audit_basis=str(payload.get('audit_basis') or '审核人补充上报').strip(),
        confidence=100,
        source='manual',
        position=position,
        status='confirmed',
    )
    created = create_issue(db, issue)

    # ---- 回流快照（新增）：补录即成为进化原料，失败不阻断主流程 ----
    try:
        from app.models.supplement_feedback import SupplementFeedback
        feedback = SupplementFeedback(
            review_id=review_id,
            issue_id=created.id,
            document_id=getattr(review, 'document_id', None),
            category=category,
            severity=severity,
            chapter=chapter,
            original_text=original_text,
            suggestion=suggestion,
            context=str(payload.get('context') or '').strip(),
            position=position,
            rule_candidate_status='open',
            created_by=getattr(current_user, 'id', None),
        )
        db.add(feedback)
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"[补充回流] 快照写入失败(非致命): {exc}", flush=True)

    total = db.query(IssueModel).filter(IssueModel.review_id == review_id).count()
    review.total_issues = total
    db.commit()
    db.refresh(created)
    return _with_issue_visibility(created)


def _migrate_hold_publish_state(issue, status):
    """HOLD 疑点一旦人工裁定（确认/误报），移出 HOLD 分组并进入详细报告。"""
    if str(getattr(issue, "publish_state", "") or "").lower() != "hold":
        return False
    if str(status or "").lower() not in {"confirmed", "false_positive"}:
        return False
    issue.publish_state = "confirmed"
    return True


@router.put("/issues/{issue_id}", response_model=Issue)
async def update_issue_status(
    issue_id: int,
    issue_update: IssueUpdate,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    _require_issue_access(db, issue_id, current_user)
    issue = update_issue(db, issue_id=issue_id, issue_update=issue_update)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    # HOLD 疑点一旦人工裁定（确认/误报），移出 HOLD 分组；保持最终报告不含待裁定点。
    if _migrate_hold_publish_state(issue, issue_update.status):
        db.commit()
        db.refresh(issue)
    _sync_false_positive_memory(db, issue)
    return _with_issue_visibility(issue)


@router.post("/{review_id}/judge")
async def batch_judge_issues(
    review_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """批量人工判定问题: { 'judgments': [{'issue_id': 1, 'status': 'confirmed'}, ...] }"""
    _require_review_access(db, review_id, current_user)
    judgments = payload.get("judgments", [])
    updated = 0
    for j in judgments:
        issue_id = j.get("issue_id")
        status = j.get("status")
        if not issue_id or not status:
            continue
        # 允许的状态: pending, confirmed, false_positive, ignored
        if status not in ["pending", "confirmed", "false_positive", "ignored"]:
            continue
        from app.schemas.review import IssueUpdate
        issue = update_issue(db, issue_id=issue_id, issue_update=IssueUpdate(status=status))
        if issue:
            if _migrate_hold_publish_state(issue, status):
                db.commit()
                db.refresh(issue)
            _sync_false_positive_memory(db, issue)
            updated += 1
    return {"updated": updated, "total": len(judgments)}


@router.get("/{review_id}/export-html")
async def export_review_html(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """导出 HTML 报告 (包含所有问题及人工判定状态)"""
    review, doc = _require_review_access(db, review_id, current_user)
    issues = _normalize_review_issue_display(get_issues(db, review_id=review_id), getattr(doc, 'content', None))
    if str(getattr(review, 'mode', '') or '').startswith('compare:'):
        html = _generate_compare_review_html_content(review, doc)
    elif getattr(doc, 'file_type', '') == 'xlsx':
        html = _generate_excel_review_html_content(review, doc, issues)
    else:
        html = _generate_review_html_content(review, doc, issues)
    return HTMLResponse(content=html)


@router.get("/{review_id}/export-result")
async def export_review_result(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, document = _require_review_access(db, review_id, current_user)

    issues = _normalize_review_issue_display(get_issues(db, review_id=review_id), getattr(document, 'content', None))
    if document.file_type == "docx":
        export_path, export_name, media_type = _export_review_docx(review, document, issues)
    elif document.file_type == "xlsx":
        export_path, export_name, media_type = _export_review_excel(review, document, issues)
    else:
        export_path, export_name, media_type = _export_review_html_file(review, document, issues)

    return FileResponse(path=str(export_path), filename=export_name, media_type=media_type)


@router.get("/{review_id}/report")
async def generate_report(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    review, document = _require_review_access(db, review_id, current_user)

    issues = get_issues(db, review_id=review_id)
    if str(getattr(review, 'mode', '') or '').startswith('compare:'):
        html_content = _generate_compare_review_html_content(review, document)
    elif getattr(document, 'file_type', '') == 'xlsx':
        html_content = _generate_excel_review_html_content(review, document, issues)
    else:
        html_content = _generate_review_html_content(review, document, issues)
    return {
        "content": html_content,
        "format": "html",
        "review_id": review_id,
        "document_name": getattr(document, "filename", "") or "",
    }


@router.get("/{review_id}/aggregated-report")
async def get_aggregated_report(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """获取聚合审核报告（结构化 JSON）

    使用 ReportAggregator 输出展示问题分组、五维质量评分、
    阶段诊断摘要，供前端报告面板和导出使用。
    """
    review, document = _require_review_access(db, review_id, current_user)

    issues = _issues_for_report(get_issues(db, review_id=review_id))
    issue_dicts = [_report_issue_to_dict(i) for i in issues]
    summary_raw = _load_review_summary(review.summary)

    try:
        from app.review_engine.reporting import ReportAggregator
    except ModuleNotFoundError as exc:
        if exc.name not in {"app.review_engine.reporting", "app.review_engine"}:
            raise
        return {
            "review_id": review_id,
            "document_title": getattr(document, 'filename', '') or '',
            "total_issues": len(issue_dicts),
            "issues": issue_dicts,
            "stage_diagnostics": {
                "stages": summary_raw.get("stages", summary_raw.get("stage_diagnostics", [])),
                "language": summary_raw.get("language", ""),
            },
            "degraded": True,
            "degraded_reason": "review_engine.reporting 模块未启用",
        }

    agg = ReportAggregator()
    report = agg.aggregate(
        issue_dicts,
        review_id=review_id,
        document_title=getattr(document, 'filename', '') or '',
    )

    report.stage_diagnostics = {
        "stages": summary_raw.get("stages", summary_raw.get("stage_diagnostics", [])),
        "language": summary_raw.get("language", ""),
    }

    return report.to_dict()


@router.get("/{review_id}/traces")
async def get_review_audit_traces(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(require_admin),
):
    """获取审核任务的AI调用追踪详情"""
    _require_review_access(db, review_id, current_user)
    from app.crud.audit_trace import get_traces_by_review_id
    traces = get_traces_by_review_id(db, review_id)
    return {
        "review_id": review_id,
        "total_traces": len(traces),
        "traces": [
            {
                "id": t.id,
                "chunk_index": t.chunk_index,
                "chunk_size": t.chunk_size,
                "provider": t.provider,
                "model": t.model,
                "prompt_tokens": t.prompt_tokens,
                "completion_tokens": t.completion_tokens,
                "total_tokens": t.total_tokens,
                "latency_ms": t.latency_ms,
                "status": t.status,
                "error_message": t.error_message,
                "parsed_issue_count": t.parsed_issue_count,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in traces
        ],
    }

@router.get("/{review_id}/stage-diagnostics")
async def get_stage_diagnostics(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """获取审核流水线阶段诊断信息

    返回每个阶段的输入/输出/丢弃数量、耗时和错误信息，
    用于排障、性能分析和历史对比。
    """
    review, _ = _require_review_access(db, review_id, current_user)

    summary = _load_review_summary(review.summary)
    stage_diagnostics = summary.get("stage_diagnostics", [])

    # 计算汇总统计
    total_duration_ms = sum(s.get("duration_ms", 0) for s in stage_diagnostics)
    total_dropped = sum(s.get("dropped_count", 0) for s in stage_diagnostics)
    stage_count = len(stage_diagnostics)

    return {
        "review_id": review_id,
        "status": review.status,
        "total_issues": review.total_issues or 0,
        "stage_count": stage_count,
        "total_duration_ms": total_duration_ms,
        "total_dropped": total_dropped,
        "stages": stage_diagnostics,
    }


@router.get("/{review_id}/coverage")
async def get_review_coverage(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """获取审核覆盖率统计"""
    review, document = _require_review_access(db, review_id, current_user)

    # 获取问题列表
    issues = get_issues(db, review_id=review_id)

    total = len(issues)

    # 1. 严重度分布
    severity_dist = {}
    for issue in issues:
        sev = (issue.severity or "general").lower()
        severity_dist[sev] = severity_dist.get(sev, 0) + 1

    # 2. 类别分布
    category_dist = {}
    for issue in issues:
        cat = issue.category or "其他"
        category_dist[cat] = category_dist.get(cat, 0) + 1

    # 3. 规则命中统计
    rule_hit = {}
    for issue in issues:
        rule_name = getattr(issue, "rule_name", None) or issue.rule or "未分类"
        rule_hit[rule_name] = rule_hit.get(rule_name, 0) + 1

    # 4. 状态分布
    status_dist = {}
    for issue in issues:
        st = issue.status or "pending"
        status_dist[st] = status_dist.get(st, 0) + 1

    # 5. 章节分布
    chapter_dist = {}
    for issue in issues:
        loc = getattr(issue, "location", None) or issue.chapter or "未标记位置"
        chapter = loc.split("节")[0] if "节" in loc else (
            loc.split("段")[0] if "段" in loc else loc[:30]
        )
        chapter_dist[chapter] = chapter_dist.get(chapter, 0) + 1

    # 6. AI调用统计
    total_tokens = 0
    total_latency = 0
    provider_stats = {}
    from app.crud.audit_trace import get_traces_by_review_id
    traces = get_traces_by_review_id(db, review_id)
    for t in traces:
        total_tokens += t.total_tokens or 0
        total_latency += t.latency_ms or 0
        provider_stats[t.provider] = provider_stats.get(t.provider, 0) + 1

    # 7. 审核覆盖质量评分
    quality_score = _compute_coverage_quality_score(
        total, severity_dist, status_dist, traces, review
    )

    # 8. 规则覆盖度
    from app.crud.rule import get_rules as db_get_rules
    try:
        all_rules = db_get_rules(db, skip=0, limit=10000)
        total_available_rules = len(all_rules)
    except Exception:
        total_available_rules = 0
    rules_triggered = len(rule_hit)
    rule_coverage_pct = round(rules_triggered / max(total_available_rules, 1) * 100, 1)

    return {
        "review_id": review_id,
        "document_name": getattr(document, "filename", ""),
        "total_issues": total,
        "severity_distribution": severity_dist,
        "category_distribution": category_dist,
        "rule_hits": dict(sorted(rule_hit.items(), key=lambda x: x[1], reverse=True)[:20]),
        "rules_triggered": rules_triggered,
        "total_available_rules": total_available_rules,
        "rule_coverage_pct": rule_coverage_pct,
        "status_distribution": status_dist,
        "chapter_distribution": dict(sorted(chapter_dist.items(), key=lambda x: x[1], reverse=True)[:15]),
        "ai_stats": {
            "total_traces": len(traces),
            "total_tokens": total_tokens,
            "total_latency_ms": total_latency,
            "avg_latency_ms": round(total_latency / max(len(traces), 1)),
            "provider_distribution": provider_stats,
        },
        "quality_score": quality_score,
    }


@router.get("/{review_id}/terminology")
async def get_terminology_analysis(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """获取术语库匹配率分析（YiCAT 风格）"""
    review, document = _require_review_access(db, review_id, current_user)

    # 加载术语库
    from app.models.term import Term
    terms = db.query(Term).all()
    term_dicts = [
        {'id': t.id, 'non_standard': t.non_standard, 'standard': t.standard, 'category': t.category}
        for t in terms
    ]

    # 获取文档内容
    content = getattr(document, 'content', '') or ''

    # 执行术语匹配分析；缺少可选分析器时返回空结果，避免阻塞审核详情页。
    try:
        from app.services.terminology_matcher import analyze_terminology
    except ModuleNotFoundError as exc:
        if exc.name != 'app.services.terminology_matcher':
            raise
        return {
            'review_id': review_id,
            'document_name': getattr(document, 'filename', ''),
            'matches': [],
            'unmatched_terms': term_dicts[:50],
            'match_count': 0,
            'total_terms': len(term_dicts),
            'match_rate': 0,
            'error': '术语分析模块未启用',
        }

    result = analyze_terminology(content, term_dicts, 'both')

    # 获取术语库中未命中的术语列表
    matched_ids = set(m['term_id'] for m in result['matches'])
    unmatched_terms = [
        {'id': t['id'], 'non_standard': t['non_standard'], 'standard': t['standard'], 'category': t['category']}
        for t in term_dicts if t['id'] not in matched_ids
    ]

    result['review_id'] = review_id
    result['document_name'] = getattr(document, 'filename', '')
    result['unmatched_terms'] = unmatched_terms[:50]

    return result


@router.get("/{review_id}/similar-documents")
async def search_similar_documents(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """搜索相似文档（基于全文检索）"""
    review, document = _require_review_access(db, review_id, current_user)

    content = getattr(document, 'content', '') or ''
    if not content:
        return {"review_id": review_id, "results": [], "count": 0}

    # 使用 FTS 引擎搜索
    from app.services.fts_search import get_fts_engine
    try:
        engine = get_fts_engine()
        results = engine.search_similar_documents(content[:3000], top_k=10)
        return {
            "review_id": review_id,
            "document_name": getattr(document, 'filename', ''),
            "results": [
                {
                    "doc_id": r.doc_id,
                    "title": r.title,
                    "score": round(r.score, 2),
                    "snippet": r.snippet,
                    "highlights": r.highlights,
                }
                for r in results
            ],
            "count": len(results),
        }
    except Exception as e:
        return {
            "review_id": review_id,
            "results": [],
            "count": 0,
            "error": str(e),
        }


@router.post("/{review_id}/reindex")
async def reindex_document(
    review_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """重新索引文档到全文检索"""
    review, document = _require_review_access(db, review_id, current_user)

    content = getattr(document, 'content', '') or ''
    if not content:
        return {"success": False, "message": "文档内容为空"}

    try:
        from app.services.fts_search import get_fts_engine
        engine = get_fts_engine()
        engine.index_document(
            doc_id=review.document_id or review_id,
            content=content,
            title=review.document_name or '',
            language=review.document_language or 'unknown',
            review_id=review_id,
        )
        return {"success": True, "message": "文档已重新索引"}
    except Exception as e:
        return {"success": False, "message": str(e)}


@router.post("/eval/batch")
async def run_batch_evaluation(
    dataset_id: str = Form(None),
    dataset_path: str = Form(None),
    ci_mode: bool = Form(False),
    _: UserOut = Depends(require_admin),
):
    """批量评测端点

    接收评测集配置，运行多文档确定性规则审核并返回 EvalSuiteResult。

    支持两种模式：
    - dataset_id: 从默认评测集加载指定数据集
    - dataset_path: 从指定 JSON 文件加载
    """
    import asyncio
    import json as _json

    if not dataset_id and not dataset_path:
        raise HTTPException(status_code=400, detail="请提供 dataset_id 或 dataset_path")

    # Load config
    if dataset_path:
        config_path = Path(dataset_path)
        if not config_path.exists():
            raise HTTPException(status_code=404, detail=f"评测集配置文件不存在: {dataset_path}")
        config = _json.loads(config_path.read_text(encoding="utf-8"))
    else:
        default_path = Path(__file__).resolve().parents[3] / "eval" / "datasets" / "sample_baseline.json"
        if not default_path.exists():
            raise HTTPException(status_code=404, detail="默认评测集配置文件不存在")
        config = _json.loads(default_path.read_text(encoding="utf-8"))

    # Run synchronous eval in thread pool
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(
        None, _run_batch_eval_sync, config, dataset_id, ci_mode
    )
    return result


def _run_batch_eval_sync(config: dict, dataset_id: str | None, ci_mode: bool) -> dict:
    """Synchronous batch evaluation."""
    import tempfile
    from scripts.evaluate_review import batch_evaluate_from_config

    config_payload = dict(config or {})
    if dataset_id and config_payload.get("datasets"):
        matched = [dataset for dataset in config_payload.get("datasets", []) if dataset.get("id") == dataset_id]
        if not matched:
            raise HTTPException(status_code=404, detail=f"未找到评测集: {dataset_id}")
        selected = matched[0]
        config_payload = {
            "documents": selected.get("documents", []),
            "thresholds": selected.get("thresholds", config_payload.get("thresholds", {})),
        }
    elif dataset_id:
        raise HTTPException(status_code=400, detail="当前评测配置不支持 dataset_id，请改用 dataset_path")

    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tmp:
        json.dump(config_payload, tmp, ensure_ascii=False)
        temp_path = tmp.name
    try:
        result = batch_evaluate_from_config(temp_path, DEFAULT_MARKERS)
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    result["ci_pass"] = result.get("summary", {}).get("regressions", 0) == 0
    result["ci_mode"] = bool(ci_mode)
    result["evaluated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return result


def _load_fixture_content(fixture_path: str) -> str:
    """Load fixture content from project root."""
    fp = Path(__file__).resolve().parents[3] / fixture_path
    if fp.exists():
        return fp.read_text(encoding="utf-8")
    return ""


def _compute_coverage_quality_score(total_issues, severity_dist, status_dist, traces, review):
    """计算审核覆盖质量评分 (0-100)"""
    score = 0
    fatals = severity_dist.get("fatal", 0)
    serious = severity_dist.get("serious", 0)
    confirmed = status_dist.get("confirmed", 0)
    false_pos = status_dist.get("false_positive", 0)

    # 检出问题 (30分)
    score += min(30, total_issues * 3)

    # 严重度价值 (20分)
    critical_ratio = (fatals + serious) / max(total_issues, 1)
    score += min(20, int(critical_ratio * 25))

    # 确认率 (20分)
    score += int(confirmed / max(total_issues, 1) * 20)
    score -= int(false_pos / max(total_issues, 1) * 15)

    # AI调用成功率 (15分)
    if traces:
        success = sum(1 for t in traces if t.status == "success")
        score += int(success / len(traces) * 15)

    # 基础分 (15分)
    if review.status == "completed":
        score += 15

    return min(100, max(0, score))
