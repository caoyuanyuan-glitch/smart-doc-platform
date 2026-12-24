from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, Form, Query
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import os
import io
import shutil
from pathlib import Path
import csv
import json
import logging
import zipfile
import tempfile
import sys
import threading
from copy import copy, deepcopy
import xml.etree.ElementTree as ET
import lxml.etree as ET_LXML
import re
import unicodedata
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import zip_longest
from urllib.parse import quote

from app.api.auth import get_current_active_user, require_admin
from app.database import get_db, SessionLocal
from app.schemas.translation import (
    TranslationRequest,
    TranslationResponse,
    BilingualExportRequest,
    MemoryMatchDetail,
    MemoryEntry,
    MemoryEntryOut,
    MemoryFileEntryRequest,
    TranslationDocOut,
    TranslationSelfCheckResult,
)
from app.crud.document import get_document, get_documents
from app.crud.review import get_reviews
from app.crud.memory import (
    create_memory_entry, get_memory_entries, get_memory_entry,
    delete_memory_entry, get_memory_banks
)
from app.models.knowledge import KnowledgeFile
from app.models.memory import MemoryBank
from app.models.translation_doc import TranslationDoc
from app.utils.document_parser import parse_file, parse_xlsx_textual_content
from app.utils.office_convert import (
    LEGACY_OFFICE_TO_OOXML,
    OOXML_TO_LEGACY_OFFICE,
    convert_with_soffice,
    ooxml_bytes_to_legacy,
)
from app.utils.ai_client import ai_client
from app.utils.file_utils import read_file_safe
from app.utils.runtime_paths import runtime_memory_seed_dir, repo_seed_dir
from app.schemas.user import UserOut
from app.utils.knowledge_usage import MODULE_TRANSLATION, record_knowledge_file_call
from app.services.translation_self_check import repair_translations, run_self_check
from app.services.translation_numbering import localize_chinese_enumeration
from app.utils.dita_package import (
    apply_package_metadata,
    collect_title_values,
    is_dita_package,
    repair_master_conrefs,
    validate_package_entries,
)

router = APIRouter(dependencies=[Depends(get_current_active_user)])

UPLOAD_DIR = "./static/uploads/translation"
TRANSLATION_OUTPUT_DIR = "./static/translations"
# DITA topics/maps and DITA packages are handled by _translate_dita_xml; nothing
# is blocked here. Keeping the (empty) set lets new formats fall through to the
# explicit dispatch below instead of being rejected at upload time.
UNSUPPORTED_TRANSLATION_EXTENSIONS: set[str] = set()
DITA_TRANSLATION_EXTENSIONS = {".dita", ".ditamap", ".xml"}
XLIFF_TRANSLATION_EXTENSIONS = {".xlf", ".xliff"}
IMAGE_TRANSLATION_EXTENSIONS = {".png", ".jpg", ".jpeg"}
WRITABLE_MEMORY_FILE_TYPES = {"xlsx", "xlsm", "xltx", "xltm", "csv", "tsv"}


_translate_tasks = {}
_translate_tasks_lock = threading.Lock()
_thread_locals = threading.local()
_memory_file_cache = {}
_memory_file_cache_lock = threading.Lock()
_translation_stats_cache = {}
_translation_stats_cache_lock = threading.Lock()
CANCELED_TRANSLATION_PREFIX = "CANCELED:"
BILINGUAL_PAIRS_TEXT_LIMIT = 2_000_000
MAX_STORED_MEMORY_MATCHES = 100
AUTO_REPAIR_MAX_ROUNDS = 2
AUTO_REPAIR_MAX_PAIRS = 40
logger = logging.getLogger(__name__)


def _translation_task_timeout_seconds() -> int:
    """Hard deadline for one document job.

    The original code had no task deadline at all; the only effective timeouts were
    per-AI-call network timeouts (~60 s read, 1 attempt per provider, up to 5 providers
    plus a Kimi retry), so a single AI batch could already burn ~7 minutes. A whole
    document was unbounded. 5 minutes is enough for a healthy batch and surfaces
    failures far earlier than the 30 minutes users were observing.
    """
    try:
        configured = float(os.getenv("TRANSLATION_TASK_TIMEOUT_MINUTES", "5") or 5)
    except (TypeError, ValueError):
        configured = 5.0
    return int(max(1, configured) * 60)


def _translation_task_stall_timeout_seconds() -> int:
    """Fail a job whose progress has not moved for this long (default: 2 minutes)."""
    try:
        configured = float(os.getenv("TRANSLATION_TASK_STALL_TIMEOUT_SECONDS", "120") or 120)
    except (TypeError, ValueError):
        configured = 120.0
    return int(max(30, configured))


def _task_started_at(task):
    raw = (task or {}).get("started_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def _task_updated_at(task):
    raw = (task or {}).get("updated_at")
    if not raw:
        return _task_started_at(task)
    try:
        return datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def _is_completed_translation_filename(translated_filename: str) -> bool:
    filename = str(translated_filename or "").strip()
    if not filename:
        return False
    if filename.startswith("ERROR:") or filename.startswith(CANCELED_TRANSLATION_PREFIX):
        return False
    return True


def _fill_translation_doc_file_size(doc: TranslationDoc) -> bool:
    if int(getattr(doc, "file_size", 0) or 0) > 0:
        return False
    source_path = os.path.join(UPLOAD_DIR, doc.filename or "")
    if doc.filename and os.path.exists(source_path):
        doc.file_size = os.path.getsize(source_path)
        return True
    output_filename = str(doc.translated_filename or "")
    output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
    if _is_completed_translation_filename(output_filename) and os.path.exists(output_path):
        doc.file_size = os.path.getsize(output_path)
        return True
    return False


SUPPORTED_AI_MODELS = {"qwen", "kimi", "deepseek", "arkclaw", "mcai", "proxy"}
WORD_CONNECTORS = {"-", "_", ".", "/", ":", "+", "'", "’", "%", "#", "&"}
LATIN_LANGUAGE_HINTS = {
    "en": {"the", "and", "for", "with", "from", "this", "that", "step", "open", "close", "page"},
    "fr": {"le", "la", "les", "des", "une", "pour", "avec", "dans", "sur", "est"},
    "de": {"der", "die", "das", "und", "mit", "von", "für", "auf", "ist", "nicht"},
    "es": {"el", "la", "los", "las", "para", "con", "del", "una", "por", "que"},
}
LATIN_LANGUAGE_CHAR_HINTS = {
    "fr": "àâæçéèêëîïôœùûüÿ",
    "de": "äöüß",
    "es": "áéíñóúü¿¡",
}
TRANSLATION_STATS_CACHE_TTL_SECONDS = 10


class TranslationCancelled(Exception):
    pass


def _apply_translation_doc_scope(query, current_user: UserOut):
    if current_user.role == "admin":
        return query
    return query.filter(TranslationDoc.user_id == current_user.id)


def _require_translation_doc_access(db: Session, doc_id: int, current_user: UserOut):
    query = db.query(TranslationDoc).filter(TranslationDoc.id == doc_id)
    doc = _apply_translation_doc_scope(query, current_user).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Translation doc not found")
    return doc


def _read_translation_file_preview(doc: TranslationDoc, variant: str = "monolingual") -> str:
    if (
        variant == "bilingual"
        and _translation_doc_file_type(doc) == "docx"
        and _translation_source_path(doc)
    ):
        pairs = _load_bilingual_pairs(doc)
        if pairs:
            try:
                content, _ = _render_bilingual_export(doc, pairs, "source")
                return _docx_bytes_text(content)
            except Exception:
                pass
    if variant == "bilingual":
        output_filename = str(getattr(doc, "bilingual_filename", "") or "").strip()
    else:
        output_filename = str(doc.translated_filename or "").strip()
    if not output_filename or output_filename.startswith("ERROR:") or output_filename.startswith(CANCELED_TRANSLATION_PREFIX):
        return ""

    output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
    if not os.path.exists(output_path):
        return ""

    ext = os.path.splitext(output_path)[1].lower()
    preview_path = output_path
    preview_cleanup = ""
    if ext in LEGACY_OFFICE_TO_OOXML:
        try:
            preview_cleanup = tempfile.mkdtemp(prefix="legacy_preview_")
            preview_path = _convert_office_format(
                output_path, LEGACY_OFFICE_TO_OOXML[ext], preview_cleanup
            )
        except Exception:
            if preview_cleanup:
                shutil.rmtree(preview_cleanup, ignore_errors=True)
            return str(doc.translated_preview or "")
    try:
        return parse_file(preview_path)
    except Exception:
        try:
            return read_file_safe(preview_path)
        except Exception:
            return str(doc.translated_preview or "")
    finally:
        if preview_cleanup:
            shutil.rmtree(preview_cleanup, ignore_errors=True)


def _docx_bytes_text(content: bytes) -> str:
    """Extract paragraph and table text from in-memory DOCX bytes."""
    from docx import Document

    document = Document(io.BytesIO(content))
    lines = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells)
            if row_text.strip():
                lines.append(row_text)
    return "\n".join(lines).strip()


def _dump_bilingual_pairs(pairs) -> str:
    """Store paragraph-level source/target pairs for bilingual export."""
    cleaned = []
    for source, target in pairs or []:
        source_text = str(source or "").strip()
        target_text = str(target or "").strip()
        if not source_text and not target_text:
            continue
        cleaned.append({"source": source_text, "target": target_text})
    if not cleaned:
        return ""
    payload = json.dumps(cleaned, ensure_ascii=False)
    if len(payload) <= BILINGUAL_PAIRS_TEXT_LIMIT:
        return payload

    # Oversized documents keep as many aligned paragraphs as the storage budget allows.
    trimmed = []
    budget = BILINGUAL_PAIRS_TEXT_LIMIT
    for item in cleaned:
        cost = len(json.dumps(item, ensure_ascii=False)) + 2
        if cost > budget:
            break
        trimmed.append(item)
        budget -= cost
    return json.dumps(trimmed, ensure_ascii=False)


def _load_bilingual_pairs(doc: TranslationDoc) -> list[dict]:
    raw = str(getattr(doc, "bilingual_pairs", "") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            data = None
        if isinstance(data, list):
            pairs = []
            for item in data:
                if not isinstance(item, dict):
                    continue
                source_text = str(item.get("source") or "").strip()
                target_text = str(item.get("target") or "").strip()
                if source_text or target_text:
                    pairs.append({"source": source_text, "target": target_text})
            if pairs:
                return pairs

    # Legacy rows only keep 8000-character previews; split them paragraph by paragraph.
    original = str(getattr(doc, "original_content", "") or "").strip()
    translated = str(getattr(doc, "translated_content", "") or "").strip()
    if not original and not translated:
        return []
    original_parts = [part.strip() for part in original.split("\n\n") if part.strip()]
    translated_parts = [part.strip() for part in translated.split("\n\n") if part.strip()]
    if len(original_parts) == len(translated_parts) and original_parts:
        return [{"source": s, "target": t} for s, t in zip(original_parts, translated_parts)]
    return [{"source": original, "target": translated}]


def _translation_source_entries(doc: TranslationDoc) -> list[dict]:
    """Collect every translatable source paragraph for coverage checks."""
    path = _translation_source_path(doc)
    file_type = _translation_doc_file_type(doc)
    if not path:
        return []
    legacy_ooxml = LEGACY_OFFICE_TO_OOXML.get(f".{file_type}")
    legacy_workdir = ""
    if legacy_ooxml:
        # Legacy binary Office formats must be converted before their text can
        # be read by python-docx/openpyxl, keeping self-check coverage accurate.
        try:
            legacy_workdir = tempfile.mkdtemp(prefix="legacy_selfcheck_")
            path = _convert_office_format(path, legacy_ooxml, legacy_workdir)
            file_type = legacy_ooxml
        except Exception as exc:
            logger.warning("旧格式自检转换失败: %s", exc)
            shutil.rmtree(legacy_workdir, ignore_errors=True)
            return []
    try:
        if file_type == "docx":
            from docx import Document

            document = Document(path)
            entries = []
            seen = set()
            for _, _, text in _docx_bilingual_text_entries(document):
                key = _docx_bilingual_lookup_key(text)
                if not key or key in seen:
                    continue
                seen.add(key)
                entries.append({"text": text, "location": "正文/页眉页脚"})
            for table_index, table in enumerate(document.tables, start=1):
                for row in table.rows:
                    for cell in row.cells:
                        for para in cell.paragraphs:
                            text = para.text
                            key = _docx_bilingual_lookup_key(text)
                            if not key or key in seen:
                                continue
                            seen.add(key)
                            entries.append({"text": text, "location": f"表格 {table_index}"})
            return entries
        if file_type in {"xlsx", "xlsm", "xltx", "xltm"}:
            from openpyxl import load_workbook

            workbook = load_workbook(path, data_only=True, read_only=True)
            entries = []
            seen = set()
            for sheet in workbook.worksheets:
                for row in sheet.iter_rows():
                    for cell in row:
                        value = cell.value
                        if not isinstance(value, str) or not value.strip():
                            continue
                        key = _docx_bilingual_lookup_key(value)
                        if not key or key in seen:
                            continue
                        seen.add(key)
                        entries.append(
                            {"text": value, "location": f"{sheet.title}!{cell.coordinate}"}
                        )
            workbook.close()
            return entries
    except Exception as exc:
        logger.warning("自检收集原文段落失败: %s", exc)
        return []
    finally:
        if legacy_workdir:
            shutil.rmtree(legacy_workdir, ignore_errors=True)
    return []


def _save_self_check_result(doc: TranslationDoc, result, auto_fix: dict | None = None) -> None:
    payload = result.as_dict()
    auto_fix_payload = auto_fix or {}
    if auto_fix_payload.get("changed"):
        fixed_count = int(auto_fix_payload.get("changed_pairs") or 0) or (
            int(auto_fix_payload.get("retranslated_pairs") or 0)
            + int(auto_fix_payload.get("format_fixed_pairs") or 0)
            + int(auto_fix_payload.get("added_pairs") or 0)
        )
        prefix = f"已自动修正 {fixed_count} 段；"
        payload["summary"] = f"{prefix}{payload['summary']}"
    doc.self_check_status = payload["status"]
    doc.self_check_summary = payload["summary"]
    doc.self_check_issues = json.dumps(payload["issues"], ensure_ascii=False)
    doc.self_check_auto_fix = json.dumps(auto_fix_payload, ensure_ascii=False)
    doc.self_checked_at = datetime.utcnow()


def _self_check_payload(doc: TranslationDoc) -> dict:
    """Normalize the persisted self-check report for API responses."""
    issues = []
    raw_issues = str(getattr(doc, "self_check_issues", "") or "").strip()
    if raw_issues:
        try:
            parsed = json.loads(raw_issues)
        except (TypeError, ValueError):
            parsed = []
        if isinstance(parsed, list):
            issues = [item for item in parsed if isinstance(item, dict)]
    severity_counts = {"high": 0, "medium": 0, "low": 0}
    kind_counts: dict[str, int] = {}
    for issue in issues:
        severity = str(issue.get("severity") or "low")
        severity_counts[severity] = severity_counts.get(severity, 0) + 1
        kind = str(issue.get("kind") or "unknown")
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
    auto_fix = {}
    raw_auto_fix = str(getattr(doc, "self_check_auto_fix", "") or "").strip()
    if raw_auto_fix:
        try:
            parsed_auto_fix = json.loads(raw_auto_fix)
        except (TypeError, ValueError):
            parsed_auto_fix = {}
        if isinstance(parsed_auto_fix, dict):
            auto_fix = parsed_auto_fix
    return {
        "status": str(getattr(doc, "self_check_status", "") or ""),
        "summary": str(getattr(doc, "self_check_summary", "") or ""),
        "checked_at": getattr(doc, "self_checked_at", None),
        "issue_count": len(issues),
        "severity_counts": severity_counts,
        "kind_counts": kind_counts,
        "issues": issues,
        "auto_fix": auto_fix,
    }


def _run_translation_self_check(doc: TranslationDoc, db: Session | None = None) -> str:
    """Auto-repair the translation, then persist the final self-check report."""
    pairs = _load_bilingual_pairs(doc)
    source_entries = _translation_source_entries(doc)
    file_type = _translation_doc_file_type(doc)
    if file_type not in {"docx", "xlsx", "xlsm", "xltx", "xltm", "txt", "md", "text"}:
        result = run_self_check(
            pairs,
            source_entries=source_entries,
            source_lang=str(doc.source_lang or ""),
            target_lang=str(doc.target_lang or ""),
        )
        _save_self_check_result(
            doc,
            result,
            {"enabled": False, "reason": "该文件格式暂不支持自动回写译文文件"},
        )
        return result.status
    repair = repair_translations(
        pairs,
        source_entries=source_entries,
        source_lang=str(doc.source_lang or ""),
        target_lang=str(doc.target_lang or ""),
        retranslate=lambda source, current, messages: _repair_translation_pair(
            doc, source, current, messages, db
        ),
        max_rounds=AUTO_REPAIR_MAX_ROUNDS,
        max_retranslate=AUTO_REPAIR_MAX_PAIRS,
    )
    if repair.changed:
        _apply_repaired_pairs(doc, repair.pairs)
    _save_self_check_result(doc, repair.result, repair.meta())
    return repair.result.status


def _repair_translation_pair(
    doc: TranslationDoc,
    source: str,
    current: str,
    messages: list[str],
    db: Session | None = None,
) -> str:
    _check_translation_abort()
    source_lang = str(doc.source_lang or "")
    target_lang = str(doc.target_lang or "")
    engine = str(doc.engine or "ai").strip().lower() or "ai"
    instructions = (
        "这是一次译文返修。上一版译文存在以下自检问题："
        + "；".join(str(message) for message in messages[:6])
        + "。请重新翻译原文并逐项修正；数字、编号、型号、占位符和列表编号必须与原文一致，"
        "不得遗漏或新增内容。只输出修正后的译文。"
    )
    if current.strip():
        instructions += f" 上一版译文：{current[:1200]}"

    if engine in {"ai", "hybrid"}:
        try:
            repaired = translate_with_ai(
                source,
                str(doc.model or ""),
                source_lang,
                target_lang,
                extra_instructions=instructions,
            )
            if repaired and repaired.strip() and repaired.strip() != current.strip():
                _record_translation_usage("ai", source)
            return repaired
        except Exception as exc:
            logger.warning("自检自动返修 AI 调用失败，保留原译文: %s", exc)
            return current

    repair_db = db or SessionLocal()
    owns_db = db is None
    try:
        return _do_translate(
            source,
            engine,
            str(doc.model or ""),
            source_lang,
            target_lang,
            repair_db,
        )
    except Exception as exc:
        logger.warning("自检自动返修失败，保留原译文: %s", exc)
        return current
    finally:
        if owns_db:
            repair_db.close()


def _translation_lookup_map(pairs: list[dict]) -> tuple[dict, dict]:
    exact = {}
    compact = {}
    for item in pairs or []:
        source_text = str(item.get("source") or "").strip()
        target_text = str(item.get("target") or "").strip()
        if not source_text or not target_text:
            continue
        exact.setdefault(source_text, target_text)
        compact.setdefault(_docx_bilingual_lookup_key(source_text), target_text)
    return exact, compact


def _lookup_pair_translation(text: str, exact: dict, compact: dict) -> str:
    stripped = str(text or "").strip()
    return exact.get(stripped) or compact.get(_docx_bilingual_lookup_key(stripped), "")


def _build_docx_translation_map(
    source_document, pairs: list[dict] | None, translated_path: str = ""
) -> dict:
    """Build source-text to translated-text map from pairs and the translated DOCX."""
    from docx import Document

    translation_map = {}
    covered_keys = set()

    def add_translation(source_text: str, target_text: str) -> None:
        source_text = str(source_text or "")
        target_text = str(target_text or "")
        if not source_text.strip() or not target_text.strip():
            return
        key = _docx_bilingual_lookup_key(source_text)
        if key in covered_keys:
            return
        covered_keys.add(key)
        translation_map[source_text.strip()] = target_text

    for item in pairs or []:
        add_translation(item.get("source"), item.get("target"))
    if translated_path and os.path.exists(translated_path):
        source_entries = _docx_bilingual_text_entries(source_document)
        translated_entries = _docx_bilingual_text_entries(Document(translated_path))
        for (_, _, source_text), (_, _, target_text) in zip(source_entries, translated_entries):
            add_translation(source_text, target_text)
    return translation_map


def _build_monolingual_docx_from_source(
    source_path: str,
    pairs: list[dict],
    translated_path: str = "",
    target_lang: str = "",
) -> bytes:
    from docx import Document

    document = Document(source_path)
    translation_map = _build_docx_translation_map(document, pairs, translated_path)
    compact = {
        _docx_bilingual_lookup_key(source_text): target_text
        for source_text, target_text in translation_map.items()
    }
    for _, text_nodes, text in _docx_bilingual_text_entries(document):
        translated = translation_map.get(text.strip()) or compact.get(
            _docx_bilingual_lookup_key(text), ""
        )
        if translated and translated != text:
            _apply_text_to_docx_text_nodes(text_nodes, translated)
    _localize_docx_numbering(document, target_lang)
    out_buf = io.BytesIO()
    document.save(out_buf)
    out_buf.seek(0)
    return out_buf.read()


def _refresh_xlsx_output(source_path: str, output_path: str, pairs: list[dict]) -> bytes | None:
    if not output_path or not os.path.exists(output_path):
        return None
    source_wb = _load_xlsx_workbook_compat(source_path)
    target_wb = _load_xlsx_workbook_compat(output_path)
    exact, compact = _translation_lookup_map(pairs)
    for source_ws, target_ws in zip(source_wb.worksheets, target_wb.worksheets):
        for source_row in source_ws.iter_rows():
            for source_cell in source_row:
                value = source_cell.value
                if not isinstance(value, str) or not value.strip():
                    continue
                translated = _lookup_pair_translation(value, exact, compact)
                if not translated:
                    continue
                target_ws.cell(row=source_cell.row, column=source_cell.column).value = translated
        for header_footer_name in ["oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"]:
            source_header_footer = getattr(source_ws, header_footer_name, None)
            target_header_footer = getattr(target_ws, header_footer_name, None)
            if not source_header_footer or not target_header_footer:
                continue
            for part_name in ["left", "center", "right"]:
                source_part = getattr(source_header_footer, part_name, None)
                target_part = getattr(target_header_footer, part_name, None)
                source_text = str(getattr(source_part, "text", "") or "").strip()
                if not source_text:
                    continue
                translated = _lookup_pair_translation(source_text, exact, compact)
                if translated:
                    target_part.text = translated
    out_buf = io.BytesIO()
    target_wb.save(out_buf)
    out_buf.seek(0)
    return out_buf.read()


def _write_bytes_atomic(path: str, content: bytes) -> None:
    temp_path = f"{path}.autofix.tmp"
    with open(temp_path, "wb") as file_obj:
        file_obj.write(content)
    os.replace(temp_path, path)


def _rebuild_repaired_outputs(doc: TranslationDoc, pairs: list[dict]) -> None:
    file_type = _translation_doc_file_type(doc)
    source_path = _translation_source_path(doc)
    output_path = _translation_output_path(doc)
    if not output_path:
        return
    if file_type == "docx" and source_path:
        monolingual = _build_monolingual_docx_from_source(
            source_path, pairs, output_path, doc.target_lang
        )
        source_first, _ = _build_bilingual_docx_from_source(
            doc, source_path, "", pairs, "source"
        )
        target_first, _ = _build_bilingual_docx_from_source(
            doc, source_path, "", pairs, "target"
        )
        source_filename = _bilingual_output_filename(doc, "source")
        target_filename = _bilingual_output_filename(doc, "target")
        _write_bytes_atomic(output_path, monolingual)
        _write_bytes_atomic(
            os.path.join(TRANSLATION_OUTPUT_DIR, source_filename), source_first
        )
        _write_bytes_atomic(
            os.path.join(TRANSLATION_OUTPUT_DIR, target_filename), target_first
        )
        doc.bilingual_filename = source_filename
        return
    if file_type in {"xlsx", "xlsm", "xltx", "xltm"} and source_path:
        monolingual = _refresh_xlsx_output(source_path, output_path, pairs)
        translation_map = _translation_lookup_map(pairs)[0]
        source_first = _build_bilingual_xlsx(source_path, translation_map, "source")
        target_first = _build_bilingual_xlsx(source_path, translation_map, "target")
        source_filename = _bilingual_output_filename(doc, "source")
        target_filename = _bilingual_output_filename(doc, "target")
        if monolingual:
            _write_bytes_atomic(output_path, monolingual)
        _write_bytes_atomic(
            os.path.join(TRANSLATION_OUTPUT_DIR, source_filename), source_first
        )
        _write_bytes_atomic(
            os.path.join(TRANSLATION_OUTPUT_DIR, target_filename), target_first
        )
        doc.bilingual_filename = source_filename
        return
    if file_type in {"txt", "md"}:
        translated_text = "\n\n".join(
            str(item.get("target") or "") for item in pairs or [] if str(item.get("target") or "").strip()
        )
        if translated_text:
            _write_bytes_atomic(output_path, translated_text.encode("utf-8"))


def _apply_repaired_pairs(doc: TranslationDoc, pairs: list[dict]) -> None:
    doc.bilingual_pairs = _dump_bilingual_pairs(
        (item.get("source"), item.get("target")) for item in pairs or [] if isinstance(item, dict)
    )
    targets = [
        str(item.get("target") or "").strip()
        for item in pairs or []
        if str(item.get("target") or "").strip()
    ]
    if targets:
        translated_content = "\n\n".join(targets)
        doc.translated_content = translated_content[:8000]
        doc.translated_preview = (
            translated_content[:500] + "..." if len(translated_content) > 500 else translated_content
        )
    try:
        _rebuild_repaired_outputs(doc, pairs)
    except Exception as exc:
        logger.warning("自检自动修正后重建译文文件失败，保留已修正的段落数据: %s", exc)
    _fill_translation_doc_file_size(doc)


_LANGUAGE_DISPLAY_NAMES = {
    "zh": "中文",
    "en": "英文",
    "ja": "日文",
    "ko": "韩文",
    "fr": "法文",
    "de": "德文",
    "es": "西班牙文",
    "ru": "俄文",
}


def _language_display_name(code: str) -> str:
    normalized = str(code or "").strip().lower()
    if normalized in {"", "auto"}:
        return "原文"
    return _LANGUAGE_DISPLAY_NAMES.get(normalized, normalized.upper() or "原文")


def _normalize_bilingual_order(order: str) -> str:
    """Return ``"source"`` or ``"target"`` for the first line of each pair."""
    normalized = str(order or "").strip().lower()
    if normalized in {"target", "target-first", "target_first", "target-source", "target_source"}:
        return "target"
    return "source"


def _ordered_bilingual_pair(item: dict, order: str) -> tuple[str, str]:
    source_text = str(item.get("source") or "")
    target_text = str(item.get("target") or "")
    if _normalize_bilingual_order(order) == "target":
        return target_text, source_text
    return source_text, target_text


def _build_bilingual_text_docx(
    doc: TranslationDoc, pairs: list[dict], order: str = "source"
) -> tuple[bytes, str]:
    """Render each source/target pair as two consecutive lines."""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    document = Document()
    normal_style = document.styles["Normal"]
    normal_style.font.name = "微软雅黑"
    normal_style.font.size = Pt(10)
    normal_style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "微软雅黑")

    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = section.right_margin = Cm(1.8)

    title = document.add_heading("双语对照", level=1)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    meta = document.add_paragraph()
    meta.add_run("原文件：").bold = True
    meta.add_run(str(doc.filename or "-"))
    meta.add_run("    翻译方向：").bold = True
    meta.add_run(f"{_language_display_name(doc.source_lang)} → {_language_display_name(doc.target_lang)}")

    for item in pairs or [{"source": "", "target": ""}]:
        for line_text in _ordered_bilingual_pair(item, order):
            paragraph = document.add_paragraph()
            run = paragraph.add_run(line_text)
            run.font.size = Pt(10)

    out_buf = io.BytesIO()
    document.save(out_buf)
    out_buf.seek(0)
    return out_buf.read(), _bilingual_output_filename(doc, order)


def _translated_output_stem(doc: TranslationDoc) -> str:
    for candidate in (doc.translated_filename, doc.filename):
        raw_name = os.path.basename(str(candidate or "")).strip()
        if not raw_name or raw_name.startswith(("ERROR:", CANCELED_TRANSLATION_PREFIX)):
            continue
        base_name = os.path.splitext(raw_name)[0].strip()
        changed = True
        while changed:
            changed = False
            for suffix in _TRANSLATED_FILENAME_SUFFIXES:
                if base_name.endswith(suffix):
                    base_name = base_name[: -len(suffix)].rstrip()
                    changed = True
                    break
        if base_name:
            return base_name
    return "translated"


def _bilingual_output_filename(doc: TranslationDoc, order: str = "source") -> str:
    extension = (
        os.path.splitext(str(doc.filename or ""))[1]
        or os.path.splitext(str(doc.translated_filename or ""))[1]
        or ".docx"
    ).lower()
    suffix = "_译文-原文" if _normalize_bilingual_order(order) == "target" else "_原文-译文"
    return f"{_translated_output_stem(doc)}{suffix}{extension}"


def _translation_source_path(doc: TranslationDoc) -> str:
    """Return the uploaded source file path when it is still on disk."""
    filename = str(doc.filename or "").strip()
    if not filename:
        return ""
    source_path = os.path.join(UPLOAD_DIR, filename)
    return source_path if os.path.exists(source_path) else ""


_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DOCX_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _apply_text_to_docx_element_preserving_format(paragraph, translated: str):
    """Replace paragraph text while keeping the original run formatting."""
    # The source column keeps its original tab stops; the translated column only
    # needs readable text. Leaving the cloned <w:tab> elements in place would
    # insert stale tabs in the middle of re-flowed sentences.
    _remove_docx_tab_stops(paragraph)
    _apply_text_to_docx_text_nodes(_docx_paragraph_text_nodes(paragraph), translated)


def _apply_text_to_docx_text_nodes(text_nodes: list, translated: str):
    """Distribute ``translated`` across ``text_nodes``, keeping run formats."""
    if not text_nodes:
        return
    text = _normalize_docx_text(str(translated or ""))
    if not text:
        for node in text_nodes:
            node.text = ""
        return

    weights = [len(node.text or "") for node in text_nodes]
    total_weight = sum(weights)
    if total_weight <= 0:
        weights = [1] * len(text_nodes)
        total_weight = len(text_nodes)

    cuts = _docx_text_cut_points(text, weights, total_weight)
    start = 0
    for index, node in enumerate(text_nodes):
        end = cuts[index] if index < len(cuts) else len(text)
        node.text = text[start:end]
        node.set(_DOCX_XML_SPACE, "preserve")
        start = end


def _docx_paragraph_text_nodes(paragraph) -> list:
    """Return a paragraph's own text nodes, excluding nested text boxes.

    A body paragraph that anchors a drawing can also contain a text box. Its
    ``iter(w:t)`` therefore returns both the outer text and every text-box run.
    Text-box paragraphs are visited separately, so counting them here would
    concatenate the same sentence several times and misalign bilingual pairs.
    """
    nodes = []
    for node in paragraph.iter(f"{_WORD_NS}t"):
        ancestor = node.getparent()
        nested_text_box = False
        while ancestor is not None and ancestor is not paragraph:
            if ancestor.tag == f"{_WORD_NS}txbxContent":
                nested_text_box = True
                break
            ancestor = ancestor.getparent()
        if not nested_text_box:
            nodes.append(node)
    return nodes


def _is_docx_word_char(char: str) -> bool:
    """Words that must stay whole when text is distributed across runs."""
    return char.isascii() and (char.isalnum() or char in "'’")


def _docx_text_cut_points(text: str, weights: list[int], total_weight: int) -> list[int]:
    """Split translated text proportionally, snapping cuts to word boundaries.

    Source runs often end mid-sentence (e.g. ``1. `` + ``检验目的`` + ``3``); cutting
    the translation purely by character count would split words like ``Purpose``.
    """
    if not text or total_weight <= 0 or len(weights) < 2:
        return []

    boundaries = [
        index
        for index in range(1, len(text))
        if not (_is_docx_word_char(text[index - 1]) and _is_docx_word_char(text[index]))
    ]
    if not boundaries:
        # Very short translations (single character) cannot be split any further.
        return [len(text)] * (len(weights) - 1)

    cuts = []
    cumulative = 0
    previous = 0
    for weight in weights[:-1]:
        cumulative += weight
        desired = int(round(len(text) * cumulative / total_weight))
        desired = min(max(desired, previous), len(text))
        cut = min(boundaries, key=lambda item: (abs(item - desired), item))
        cut = max(cut, previous)
        cuts.append(cut)
        previous = cut
    return cuts


_DOCX_CONTROL_CHARS = str.maketrans({char: " " for char in "\t\n\r\v\f\x0b"})


def _normalize_docx_text(text: str) -> str:
    """Collapse control characters into spaces so re-flowed text stays readable."""
    return " ".join(text.translate(_DOCX_CONTROL_CHARS).split())


def _remove_docx_tab_stops(paragraph):
    """Drop source tab stops from the cloned paragraph before writing translations."""
    for node in list(paragraph.iter(f"{_WORD_NS}tab")):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)


def _strip_docx_numbering(paragraph):
    """Keep list numbering on the original paragraph only.

    A cloned paragraph that keeps ``w:numPr`` consumes the next list number, so a
    bilingual pair would show two numbers (4, 5) instead of one.
    """
    pPr = paragraph.find(f"{_WORD_NS}pPr")
    if pPr is None:
        return
    numPr = pPr.find(f"{_WORD_NS}numPr")
    if numPr is not None:
        pPr.remove(numPr)


_CHINESE_NUMBERING_FORMATS = {
    "chineseCounting",
    "chineseCountingThousand",
    "chineseLegalSimplified",
    "ideographDigital",
    "ideographTraditional",
    "japaneseCounting",
    "taiwaneseCounting",
    "taiwaneseCountingThousand",
}

_NUMBERING_PUNCTUATION_MAP = str.maketrans(
    {
        "、": ".",
        "。": ".",
        "．": ".",
        "，": ",",
        "：": ":",
        "；": ";",
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "《": '"',
        "》": '"',
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
    }
)


def _localize_docx_numbering(document, target_lang: str):
    """Convert Word automatic Chinese numbering to uppercase Roman numerals."""
    if str(target_lang or "").lower().startswith("zh"):
        return
    for _, element in _docx_parts_matching(
        document, re.compile(r"/word/numbering\.xml$")
    ):
        for number_format in element.iter(f"{_WORD_NS}numFmt"):
            value = number_format.get(f"{_WORD_NS}val")
            if value in _CHINESE_NUMBERING_FORMATS:
                number_format.set(f"{_WORD_NS}val", "upperRoman")
        for level_text in element.iter(f"{_WORD_NS}lvlText"):
            value = level_text.get(f"{_WORD_NS}val")
            if not value:
                continue
            localized = value.translate(_NUMBERING_PUNCTUATION_MAP)
            localized = re.sub(r"[ \t]+", " ", localized).strip()
            if localized != value:
                level_text.set(f"{_WORD_NS}val", localized)


def _strip_docx_fields(paragraph):
    """Remove PAGE/NUMPAGES field instructions from a cloned paragraph.

    Keeping a cloned field would make Word evaluate the same page counter twice
    on the translation line. The visible field result stays as static text.
    """
    for tag in (f"{_WORD_NS}fldChar", f"{_WORD_NS}instrText"):
        for node in list(paragraph.iter(tag)):
            run = node.getparent()
            if run is None:
                continue
            owner = run.getparent()
            if owner is not None:
                owner.remove(run)


def _build_bilingual_docx_from_source(
    doc: TranslationDoc,
    source_path: str,
    translated_path: str = "",
    pairs: list[dict] | None = None,
    order: str = "source",
) -> tuple[bytes, str]:
    """Stack each original paragraph above its translation, headers/footers included."""
    from docx import Document

    source_document = Document(source_path)
    # Stored pairs are keyed by exact source text, so they stay correct even when
    # the translated file gains extra paragraphs (e.g. text boxes). Fill them
    # first and only fall back to positional pairing for anything still missing.
    translation_map = _build_docx_translation_map(
        source_document, pairs, translated_path
    )

    if not translation_map:
        raise ValueError("原始文档没有可导出的内容")
    _insert_bilingual_paragraphs(source_document, translation_map, order)
    _localize_docx_numbering(source_document, doc.target_lang)
    out_buf = io.BytesIO()
    source_document.save(out_buf)
    out_buf.seek(0)
    return out_buf.read(), _bilingual_output_filename(doc, order)


def _render_bilingual_export(
    doc: TranslationDoc, pairs: list[dict], order: str = "source"
) -> tuple[bytes, str]:
    """Export bilingual output in the source format, keeping its layout intact."""
    file_type = _translation_doc_file_type(doc)
    source_path = _translation_source_path(doc)
    working_type = LEGACY_OFFICE_TO_OOXML.get(f".{file_type}", file_type)
    working_source = source_path
    legacy_workdir = ""
    if working_type != file_type and source_path:
        try:
            legacy_workdir = tempfile.mkdtemp(prefix="legacy_bilingual_")
            working_source = _convert_office_format(source_path, working_type, legacy_workdir)
        except Exception as exc:
            logger.warning("旧格式转 OOXML 失败，回退为纯文本对照: %s", exc)
            shutil.rmtree(legacy_workdir, ignore_errors=True)
            return _build_bilingual_text_docx(doc, pairs, order)
    try:
        content, filename = _render_bilingual_export_inner(
            doc, pairs, order, working_type, working_source
        )
    finally:
        if legacy_workdir:
            shutil.rmtree(legacy_workdir, ignore_errors=True)
    if working_type != file_type and content:
        content = _office_bytes_to_legacy(content, working_type, f".{file_type}")
    return content, filename


def _render_bilingual_export_inner(
    doc: TranslationDoc,
    pairs: list[dict],
    order: str,
    file_type: str,
    source_path: str,
) -> tuple[bytes, str]:
    if file_type == "docx":
        translated_path = _translation_output_path(doc)
        if source_path:
            try:
                return _build_bilingual_docx_from_source(
                    doc, source_path, translated_path, pairs, order
                )
            except Exception as exc:
                logger.warning("双语对照按原格式导出失败，回退为纯文本对照: %s", exc)
    if file_type in {"xlsx", "xlsm", "xltx", "xltm"}:
        if source_path:
            try:
                translation_map = {}
                for item in pairs or []:
                    source_text = str(item.get("source") or "")
                    target_text = str(item.get("target") or "")
                    if source_text and target_text:
                        translation_map.setdefault(source_text.strip(), target_text)
                if translation_map:
                    content = _build_bilingual_xlsx(source_path, translation_map, order)
                    return content, _bilingual_output_filename(doc, order)
            except Exception as exc:
                logger.warning("Excel 双语对照导出失败，回退为纯文本对照: %s", exc)
    if file_type == "pptx":
        if source_path:
            try:
                translation_map = {}
                for item in pairs or []:
                    source_text = str(item.get("source") or "")
                    target_text = str(item.get("target") or "")
                    if source_text and target_text:
                        translation_map.setdefault(source_text.strip(), target_text)
                if translation_map:
                    content = _build_bilingual_pptx(source_path, translation_map, order)
                    return content, _bilingual_output_filename(doc, order)
            except Exception as exc:
                logger.warning("PPT 双语对照导出失败，回退为纯文本对照: %s", exc)
    return _build_bilingual_text_docx(doc, pairs, order)


def _translation_doc_file_type(doc: TranslationDoc) -> str:
    file_type = str(doc.file_type or "").replace(".", "").strip().lower()
    if file_type:
        return file_type
    name = str(doc.translated_filename or doc.filename or "")
    return os.path.splitext(name)[1].replace(".", "").strip().lower()


def _translation_output_path(doc: TranslationDoc) -> str:
    output_filename = str(doc.translated_filename or "").strip()
    if not _is_completed_translation_filename(output_filename):
        return ""
    return os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)


def _build_translation_preview_payload(doc: TranslationDoc, variant: str = "monolingual") -> dict:
    file_type = _translation_doc_file_type(doc)
    output_path = _translation_output_path(doc)
    fallback = str(doc.translated_preview or doc.translated_content or "")
    if variant == "bilingual":
        output_filename = str(getattr(doc, "bilingual_filename", "") or "")
        if output_filename:
            output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
    else:
        output_filename = doc.translated_filename or ""
    payload = {
        "doc_id": doc.id,
        "filename": doc.filename or "",
        "translated_filename": output_filename or (doc.translated_filename or ""),
        "file_type": file_type,
        "file_name": output_filename or doc.filename or "",
        "content": "",
        "type": "text",
        "file_path": "",
        "bilingual_available": bool(doc.bilingual_available),
    }
    if file_type in {"png", "jpg", "jpeg", "gif", "bmp", "webp", "svg"} and output_path and os.path.exists(output_path):
        payload["type"] = "image"
        payload["file_path"] = f"/api/translation/docs/{doc.id}/raw"
        return payload
    if file_type == "pdf" and output_path and os.path.exists(output_path):
        payload["type"] = "pdf"
        payload["file_path"] = f"/api/translation/docs/{doc.id}/raw"
        payload["content"] = _read_translation_file_preview(doc, variant) or fallback
        return payload
    content = _read_translation_file_preview(doc, variant) or fallback
    if content.strip():
        payload["content"] = content
        payload["type"] = "text"
        return payload
    payload["type"] = "unsupported"
    payload["content"] = "该文件类型暂不支持在线预览，请下载后查看"
    return payload


def _get_translate_task_status(doc_id: int) -> str:
    with _translate_tasks_lock:
        task = _translate_tasks.get(doc_id) or {}
        return str(task.get("status") or "")


def _raise_if_translation_cancelled(doc_id: int | None):
    if doc_id and _get_translate_task_status(doc_id) == "canceled":
        raise TranslationCancelled("翻译已停止")


def _set_current_translation_doc(doc_id: int | None, deadline: float | None = None):
    """Bind the background thread to a document so long-running loops can check cancel/deadline."""
    _thread_locals.translation_doc_id = doc_id
    _thread_locals.translation_deadline = deadline


def _check_translation_abort():
    """Abort promptly when the user cancels or the job exceeds its hard deadline."""
    _raise_if_translation_cancelled(getattr(_thread_locals, "translation_doc_id", None))
    deadline = getattr(_thread_locals, "translation_deadline", None)
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError(
            f"翻译任务超时（超过 {_translation_task_timeout_seconds() // 60} 分钟），请拆分文档后重试"
        )


def _set_translation_progress(stage: str, percent: float | None = None):
    doc_id = getattr(_thread_locals, "translation_doc_id", None)
    if not doc_id:
        return
    with _translate_tasks_lock:
        task = _translate_tasks.get(doc_id)
        if not task or task.get("status") != "processing":
            return
        task["stage"] = stage
        if percent is not None:
            task["progress"] = round(max(0.0, min(100.0, float(percent))), 1)
        task["updated_at"] = datetime.utcnow().isoformat()


def _touch_translation_progress():
    """Refresh the task heartbeat while a long translation block is still running."""
    doc_id = getattr(_thread_locals, "translation_doc_id", None)
    if not doc_id:
        return
    with _translate_tasks_lock:
        task = _translate_tasks.get(doc_id)
        if task and task.get("status") == "processing":
            task["updated_at"] = datetime.utcnow().isoformat()


def _mark_translation_canceled(doc_id: int, db: Session | None = None, message: str = "翻译已停止"):
    with _translate_tasks_lock:
        _translate_tasks[doc_id] = {"status": "canceled", "error": message}

    if db is None:
        return

    doc = db.query(TranslationDoc).filter(TranslationDoc.id == doc_id).first()
    if doc and not str(doc.translated_filename or "").startswith(CANCELED_TRANSLATION_PREFIX):
        doc.translated_filename = f"{CANCELED_TRANSLATION_PREFIX}{message[:200]}"
        db.commit()
        _clear_translation_stats_cache(doc.batch_id)


def _read_text_file_with_fallback(file_path: str) -> str:
    return read_file_safe(file_path)


def _normalize_ai_model(model: str) -> str:
    normalized = (model or "").strip().lower()
    if normalized in SUPPORTED_AI_MODELS:
        return normalized
    resolved = ai_client.resolve_translation_model(normalized)
    return resolved or "kimi"


def _reset_translation_usage_stats():
    _thread_locals.translation_usage_stats = {
        "ai_char_count": 0,
        "memory_char_count": 0,
        "ai_word_count": 0,
        "memory_word_count": 0,
    }
    _thread_locals.memory_candidate_cache = {}
    _thread_locals.memory_match_trace = []
    _thread_locals.last_memory_hit_stats_qualified = False
    _thread_locals.memory_used_for_translation = False
    _thread_locals.memory_lookup_cache = {}
    _thread_locals.translation_doc_id = None
    _thread_locals.translation_deadline = None


def _get_translation_usage_stats():
    stats = getattr(_thread_locals, "translation_usage_stats", None)
    if stats is None:
        stats = {
            "ai_char_count": 0,
            "memory_char_count": 0,
            "ai_word_count": 0,
            "memory_word_count": 0,
        }
        _thread_locals.translation_usage_stats = stats
    return stats


def _append_memory_match_trace(source_text: str, candidate_text: str, reason: str,
                               score: float | None = None, priority=None, translated_text: str | None = None):
    trace = getattr(_thread_locals, "memory_match_trace", None)
    if trace is None:
        trace = []
        _thread_locals.memory_match_trace = trace
    trace.append({
        "source_text": str(source_text or ""),
        "candidate_text": str(candidate_text or ""),
        "translated_text": str(translated_text or ""),
        "reason": reason,
        "score": round(float(score), 4) if score is not None else None,
        "priority": list(priority) if priority is not None else None,
    })


def _get_memory_match_trace():
    return list(getattr(_thread_locals, "memory_match_trace", []) or [])


def _reset_memory_match_trace():
    _thread_locals.memory_match_trace = []


def _build_diff_spans(left: str, right: str):
    left_spans = []
    right_spans = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, left or "", right or "").get_opcodes():
        if i1 != i2:
            left_tag = "equal" if tag == "equal" else ("delete" if tag == "delete" else "replace")
            left_spans.append({"text": left[i1:i2], "tag": left_tag})
        if j1 != j2:
            right_tag = "equal" if tag == "equal" else ("insert" if tag == "insert" else "replace")
            right_spans.append({"text": right[j1:j2], "tag": right_tag})
    return left_spans, right_spans


def _collect_leftover_fragments(source_text: str, candidate_text: str, translated_text: str):
    leftovers = []
    translated = translated_text or ""
    for tag, i1, i2, _, _ in SequenceMatcher(None, source_text or "", candidate_text or "").get_opcodes():
        if tag not in {"replace", "delete"}:
            continue
        fragment = (source_text or "")[i1:i2].strip()
        if fragment and fragment in translated:
            leftovers.append(fragment)
    return leftovers


def _collect_fuzzy_memory_matches():
    matches = []
    seen = set()
    for item in _get_memory_match_trace():
        source_text = item.get("source_text") or ""
        candidate_text = item.get("candidate_text") or ""
        translated_text = item.get("translated_text") or ""
        reason = item.get("reason") or ""
        display_rate = _memory_display_match_rate(source_text, candidate_text)
        if display_rate >= 99.9:
            continue
        key = (source_text, candidate_text, translated_text, reason)
        if key in seen:
            continue
        seen.add(key)
        source_spans, candidate_spans = _build_diff_spans(source_text, candidate_text)
        matches.append(MemoryMatchDetail(
            source_text=source_text,
            candidate_text=candidate_text,
            translated_text=translated_text,
            match_rate=display_rate,
            reason=reason,
            source_spans=source_spans,
            candidate_spans=candidate_spans,
            leftover_fragments=_collect_leftover_fragments(source_text, candidate_text, translated_text),
        ))
    return matches


def _serialize_memory_matches(matches) -> str:
    payload = []
    for item in (matches or [])[:MAX_STORED_MEMORY_MATCHES]:
        if hasattr(item, "model_dump"):
            payload.append(item.model_dump())
        elif isinstance(item, dict):
            payload.append(item)
    return json.dumps(payload, ensure_ascii=False) if payload else ""


def _load_doc_memory_matches(doc) -> list[dict]:
    raw = str(getattr(doc, "memory_matches", "") or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


MEMORY_MATCH_METADATA_TOKEN_RE = re.compile(
    r"\b(?:english|chinese|bilingual|ruo|ivd|ivdr|nmpa|wh|sz|rk|ars|rs)\b",
    re.IGNORECASE,
)
MEMORY_MATCH_VERSION_TOKEN_RE = re.compile(
    r"\b(?:v|ver|version)\s*\d+(?:\.\d+)+\b|\b\d+(?:\.\d+){2,}\b",
    re.IGNORECASE,
)
NON_TRANSLATABLE_COUNT_TOKEN_RE = re.compile(
    r"\b(?:dnbseq|mgiseq|mgidl|mgi|mammoth|dolphin|gplan|cabinet|dm|mm)\b",
    re.IGNORECASE,
)
NON_TRANSLATABLE_CODE_TOKEN_RE = re.compile(r"\b[a-z]*\d[a-z0-9.+_-]*\b", re.IGNORECASE)


def _is_cjk_char(char: str) -> bool:
    return bool(re.match(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", char))


def _is_word_core_char(char: str) -> bool:
    if not char or char.isspace() or _is_cjk_char(char):
        return False
    category = unicodedata.category(char)
    return category.startswith("L") or category.startswith("N")


def _consume_word_token(text: str, start: int) -> int:
    index = start
    while index < len(text):
        current = text[index]
        if _is_word_core_char(current):
            index += 1
            continue
        if current in WORD_CONNECTORS:
            prev_char = text[index - 1] if index - 1 >= start else ""
            next_char = text[index + 1] if index + 1 < len(text) else ""
            if _is_word_core_char(prev_char) and _is_word_core_char(next_char):
                index += 1
                continue
        break
    return index


def _count_text_units(text: str) -> int:
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    if not normalized.strip():
        return 0

    count = 0
    index = 0
    while index < len(normalized):
        char = normalized[index]
        if char.isspace():
            index += 1
            continue
        if _is_cjk_char(char):
            count += 1
            index += 1
            continue
        if _is_word_core_char(char):
            index = _consume_word_token(normalized, index)
            count += 1
            continue
        index += 1
    return count


def _strip_memory_match_metadata(value: str) -> str:
    text = _normalize_match_text(value)
    if not text:
        return ""
    text = re.sub(r"[_/+]+", " ", text)
    text = MEMORY_MATCH_VERSION_TOKEN_RE.sub(" ", text)
    text = MEMORY_MATCH_METADATA_TOKEN_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _normalize_metadata_free_compact_text(value: str) -> str:
    normalized = _strip_memory_match_metadata(value)
    return "".join(
        ch for ch in normalized
        if unicodedata.category(ch).startswith(("L", "N"))
    )


def _normalize_metadata_free_token_sequence(value: str):
    normalized = _strip_memory_match_metadata(value)
    return tuple(
        re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿА-Яа-я\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+", normalized)
    )


def _strip_non_translatable_count_text(value: str) -> str:
    text = _strip_memory_match_metadata(value)
    if not text:
        return ""
    text = NON_TRANSLATABLE_COUNT_TOKEN_RE.sub(" ", text)
    text = NON_TRANSLATABLE_CODE_TOKEN_RE.sub(" ", text)
    text = re.sub(r"\b\d+(?:\.\d+)*\b", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _count_translatable_text_units(text: str) -> int:
    return _count_text_units(_strip_non_translatable_count_text(text))


def _record_translation_usage(source: str, text: str):
    if source not in {"ai", "memory"}:
        return
    if text is None:
        return
    stats = _get_translation_usage_stats()
    stats[f"{source}_char_count"] += len(str(text))
    stats[f"{source}_word_count"] += _count_translatable_text_units(text)


def _record_passthrough_usage(text: str):
    return


def _snapshot_translation_usage_stats():
    stats = _get_translation_usage_stats()
    return {
        "ai_char_count": int(stats.get("ai_char_count") or 0),
        "memory_char_count": int(stats.get("memory_char_count") or 0),
        "ai_word_count": int(stats.get("ai_word_count") or 0),
        "memory_word_count": int(stats.get("memory_word_count") or 0),
    }


def _memory_match_qualifies_for_stats(source_text: str) -> bool:
    traces = [
        item for item in _get_memory_match_trace()
        if str(item.get("source_text") or "") == str(source_text or "")
    ]
    if not traces:
        return True
    return any(float(item.get("score") or 0) >= 0.8 for item in traces)


def _record_qualified_memory_usage(text: str):
    if getattr(_thread_locals, "last_memory_hit_stats_qualified", False):
        _record_translation_usage("memory", text)


def _record_traced_memory_usage(text: str):
    if _memory_match_qualifies_for_stats(text):
        _record_translation_usage("memory", text)


# Bundles are expensive to build. Keep a small, TTL-bounded process-wide cache so
# consecutive documents using the same memory library do not reparse everything.
_memory_bundle_global_cache = {}
_memory_bundle_global_lock = threading.Lock()
_MEMORY_BUNDLE_GLOBAL_TTL_SECONDS = 300
_MEMORY_BUNDLE_GLOBAL_MAX_ENTRIES = 8


def _get_memory_candidate_cache():
    cache = getattr(_thread_locals, "memory_candidate_cache", None)
    if cache is None:
        cache = {}
        _thread_locals.memory_candidate_cache = cache
    return cache


def _clear_memory_candidate_cache(memory_file_id: int | None = None):
    with _memory_bundle_global_lock:
        if memory_file_id is None:
            _memory_bundle_global_cache.clear()
        else:
            for cache_key in list(_memory_bundle_global_cache):
                if memory_file_id in cache_key:
                    _memory_bundle_global_cache.pop(cache_key, None)

    cache = getattr(_thread_locals, "memory_candidate_cache", None)
    if cache is None:
        return
    if memory_file_id is None:
        cache.clear()
        return

    stale_keys = []
    for key in list(cache.keys()):
        if not isinstance(key, tuple):
            stale_keys.append(key)
            continue
        if memory_file_id in key:
            stale_keys.append(key)
    for key in stale_keys:
        cache.pop(key, None)


def _normalize_memory_file_ids(memory_file_ids=None, memory_file_id: int | None = None) -> list[int]:
    normalized_ids = []
    seen = set()

    def append_id(value):
        try:
            normalized_value = int(value)
        except (TypeError, ValueError):
            return
        if normalized_value <= 0 or normalized_value in seen:
            return
        seen.add(normalized_value)
        normalized_ids.append(normalized_value)

    if isinstance(memory_file_ids, (list, tuple, set)):
        for item in memory_file_ids:
            append_id(item)
    elif memory_file_ids is not None:
        append_id(memory_file_ids)

    append_id(memory_file_id)
    return normalized_ids


def _ensure_memory_bank_entry(
    db: Session,
    source_text: str,
    translated_text: str,
    source_lang: str,
    target_lang: str,
    tags: str = "",
):
    normalized_source = (source_text or "").strip()
    normalized_translated = (translated_text or "").strip()
    normalized_source_lang = (source_lang or "").strip() or "zh"
    normalized_target_lang = (target_lang or "").strip() or "en"
    normalized_tags = (tags or "").strip()

    existing = db.query(MemoryBank).filter(
        MemoryBank.source_text == normalized_source,
        MemoryBank.translated_text == normalized_translated,
        MemoryBank.source_lang == normalized_source_lang,
        MemoryBank.target_lang == normalized_target_lang,
    ).first()
    if existing:
        return existing, False

    entry = MemoryBank(
        source_text=normalized_source,
        translated_text=normalized_translated,
        source_lang=normalized_source_lang,
        target_lang=normalized_target_lang,
        tags=normalized_tags,
    )
    db.add(entry)
    return entry, True


def _build_memory_seed_file_path(memory_file: KnowledgeFile, seed_root: Path | None = None) -> Path:
    seed_root = Path(seed_root or runtime_memory_seed_dir())
    folder_names = []
    folder = getattr(memory_file, "folder", None)
    while folder:
        folder_name = (getattr(folder, "name", "") or "").strip()
        if folder_name:
            folder_names.append(folder_name)
        folder = getattr(folder, "parent", None)
    folder_path = seed_root.joinpath(*reversed(folder_names)) if folder_names else seed_root
    return folder_path / (memory_file.name or Path(memory_file.file_path).name)


def _sync_memory_file_to_seed(memory_file: KnowledgeFile, seed_root: Path | None = None) -> Path:
    if seed_root is not None:
        return _copy_memory_file_to_seed_root(memory_file, Path(seed_root))
    runtime_seed_path = _copy_memory_file_to_seed_root(memory_file, runtime_memory_seed_dir())
    _copy_memory_file_to_seed_root(memory_file, repo_seed_dir())
    return runtime_seed_path


MEMORY_LIBRARY_RESOURCE_NAMES = {"资源库", "资源", "resource library", "resource", "resources"}
MEMORY_LIBRARY_FOLDER_NAMES = {"记忆库", "memory library", "memory", "translation memory"}
MEMORY_SEED_FILE_TYPES = {"csv", "tsv", "xls", "xlsx", "xlsm", "xltx", "xltm"}


def _copy_memory_file_to_seed_root(memory_file: KnowledgeFile, seed_root: Path) -> Path:
    seed_file_path = _build_memory_seed_file_path(memory_file, seed_root=seed_root)
    seed_file_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(memory_file.file_path, seed_file_path)
    return seed_file_path


def _is_memory_library_folder(folder) -> bool:
    names = []
    current = folder
    seen_ids = set()
    while current is not None:
        current_id = id(current)
        if current_id in seen_ids:
            break
        seen_ids.add(current_id)
        folder_name = (getattr(current, "name", "") or "").strip()
        if folder_name:
            names.append(folder_name)
        current = getattr(current, "parent", None)
    names.reverse()
    seen_resource = False
    for folder_name in names:
        normalized = folder_name.strip().lower()
        if normalized in MEMORY_LIBRARY_RESOURCE_NAMES:
            seen_resource = True
        if seen_resource and normalized in MEMORY_LIBRARY_FOLDER_NAMES:
            return True
    return False


def _is_memory_seed_file_type(file_type: str = "", filename: str = "") -> bool:
    ext = str(file_type or "").strip().lower().lstrip(".")
    if not ext:
        ext = Path(filename or "").suffix.lower().lstrip(".")
    return ext in MEMORY_SEED_FILE_TYPES


def _should_persist_memory_library_seed(memory_file) -> bool:
    if memory_file is None:
        return False
    if not _is_memory_seed_file_type(
        getattr(memory_file, "file_type", ""),
        getattr(memory_file, "name", "") or getattr(memory_file, "filename", "") or "",
    ):
        return False
    return _is_memory_library_folder(getattr(memory_file, "folder", None))


def persist_memory_library_seed_if_needed(memory_file, seed_root: Path | None = None):
    if not _should_persist_memory_library_seed(memory_file):
        return None
    return _sync_memory_file_to_seed(memory_file, seed_root=seed_root)


def _normalize_usage_counts(source_count: int, ai_count: int, memory_count: int):
    source_count = max(0, int(source_count or 0))
    ai_count = max(0, int(ai_count or 0))
    memory_count = max(0, int(memory_count or 0))
    ai_count = min(ai_count, source_count)
    memory_count = min(max(0, source_count - ai_count), memory_count)
    return {
        "source_count": source_count,
        "ai_count": ai_count,
        "memory_count": memory_count,
    }


def _normalize_doc_char_counts(doc):
    normalized = _normalize_usage_counts(
        getattr(doc, "source_char_count", 0),
        getattr(doc, "ai_char_count", 0),
        getattr(doc, "memory_char_count", 0),
    )
    return {
        "source_char_count": normalized["source_count"],
        "ai_char_count": normalized["ai_count"],
        "memory_char_count": normalized["memory_count"],
    }


def _load_doc_source_text(doc) -> str:
    if getattr(doc, "file_type", "") == "text":
        return getattr(doc, "original_content", "") or ""
    filename = (getattr(doc, "filename", "") or "").strip()
    if not filename:
        return getattr(doc, "original_content", "") or ""
    file_path = os.path.join(UPLOAD_DIR, filename)
    if not os.path.exists(file_path):
        return getattr(doc, "original_content", "") or ""
    ext = os.path.splitext(filename)[1].lower()
    try:
        if ext in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
            return parse_xlsx_textual_content(file_path)
        if ext == ".txt":
            return _read_text_file_with_fallback(file_path)
        return parse_file(file_path)
    except Exception:
        return getattr(doc, "original_content", "") or ""


def _normalize_doc_word_counts(doc):
    stored_source = max(0, int(getattr(doc, "source_word_count", 0) or 0))
    stored_ai = max(0, int(getattr(doc, "ai_word_count", 0) or 0))
    stored_memory = max(0, int(getattr(doc, "memory_word_count", 0) or 0))
    if stored_source or stored_ai or stored_memory:
        normalized = _normalize_usage_counts(stored_source, stored_ai, stored_memory)
        return {
            "source_word_count": normalized["source_count"],
            "ai_word_count": normalized["ai_count"],
            "memory_word_count": normalized["memory_count"],
            "dirty": stored_source != normalized["source_count"] or stored_ai != normalized["ai_count"] or stored_memory != normalized["memory_count"],
        }

    source_text = _load_doc_source_text(doc)
    source_word_count = _count_translatable_text_units(source_text)
    legacy = _normalize_doc_char_counts(doc)
    ai_word_count = 0
    memory_word_count = 0
    if source_word_count > 0 and legacy["source_char_count"] > 0:
        ai_word_count = min(source_word_count, round(source_word_count * legacy["ai_char_count"] / legacy["source_char_count"]))
        memory_word_count = min(
            max(0, source_word_count - ai_word_count),
            round(source_word_count * legacy["memory_char_count"] / legacy["source_char_count"]),
        )
    normalized = _normalize_usage_counts(source_word_count, ai_word_count, memory_word_count)
    return {
        "source_word_count": normalized["source_count"],
        "ai_word_count": normalized["ai_count"],
        "memory_word_count": normalized["memory_count"],
        "dirty": any([normalized["source_count"], normalized["ai_count"], normalized["memory_count"]]),
    }


def _normalize_doc_usage_counts(doc):
    source_char_count = max(0, int(getattr(doc, "source_char_count", 0) or 0))
    ai_char_count = max(0, int(getattr(doc, "ai_char_count", 0) or 0))
    memory_char_count = max(0, int(getattr(doc, "memory_char_count", 0) or 0))

    ai_char_count = min(ai_char_count, source_char_count)
    memory_char_count = min(max(0, source_char_count - ai_char_count), memory_char_count)

    return {
        "source_char_count": source_char_count,
        "ai_char_count": ai_char_count,
        "memory_char_count": memory_char_count,
    }


def _summarize_docs(docs):
    normalized_usage = [_normalize_doc_word_counts(doc) for doc in docs]
    return {
        "doc_count": len(docs),
        "doc_word_count": sum(item["source_word_count"] for item in normalized_usage),
        "ai_word_count": sum(item["ai_word_count"] for item in normalized_usage),
        "memory_word_count": sum(item["memory_word_count"] for item in normalized_usage),
    }


def _build_batch_separator(texts) -> str:
    combined = "\n".join(str(text or "") for text in texts)
    token = "[[MC_DOCSEG]]"
    counter = 1
    while token in combined:
        token = f"[[MC_DOCSEG_{counter}]]"
        counter += 1
    return f"\n{token}\n"


def _split_batched_translation_output(translated_combined: str, separator: str,
                                      expected_parts: int, error_code: str):
    token = (separator or "").strip()
    if not token:
        raise ValueError(error_code)
    translated_parts = [
        part.strip()
        for part in re.split(rf"\s*{re.escape(token)}\s*", (translated_combined or "").strip())
    ]
    if len(translated_parts) != expected_parts:
        raise ValueError(error_code)
    return translated_parts


def _clone_zipinfo(zinfo: zipfile.ZipInfo) -> zipfile.ZipInfo:
    cloned = zipfile.ZipInfo(filename=zinfo.filename, date_time=zinfo.date_time)
    cloned.compress_type = zinfo.compress_type
    cloned.comment = zinfo.comment
    cloned.extra = zinfo.extra
    cloned.create_system = zinfo.create_system
    cloned.create_version = zinfo.create_version
    cloned.extract_version = zinfo.extract_version
    cloned.flag_bits = zinfo.flag_bits
    cloned.volume = zinfo.volume
    cloned.internal_attr = zinfo.internal_attr
    cloned.external_attr = zinfo.external_attr
    return cloned


def _normalize_match_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text)
    return text.strip().lower()


def _normalize_compact_text(value: str) -> str:
    normalized = _normalize_match_text(value)
    return "".join(
        ch for ch in normalized
        if unicodedata.category(ch).startswith(("L", "N"))
    )


def _normalize_token_sequence(value: str):
    normalized = _normalize_match_text(value)
    return tuple(
        re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿА-Яа-я\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+", normalized)
    )


@lru_cache(maxsize=50000)
def _token_subsequence_index(source_tokens, candidate_tokens):
    if not source_tokens or not candidate_tokens or len(candidate_tokens) > len(source_tokens):
        return -1
    window = len(candidate_tokens)
    for index in range(len(source_tokens) - window + 1):
        if source_tokens[index:index + window] == candidate_tokens:
            return index
    return -1


def _contains_candidate_tokens(source_text: str, candidate_text: str) -> bool:
    source_tokens = _normalize_token_sequence(source_text)
    candidate_tokens = _normalize_token_sequence(candidate_text)
    if not source_tokens or not candidate_tokens:
        return False
    return _token_subsequence_index(source_tokens, candidate_tokens) >= 0


def _token_sequence_contains(container_tokens, candidate_tokens) -> bool:
    if not container_tokens or not candidate_tokens:
        return False
    return _token_subsequence_index(container_tokens, candidate_tokens) >= 0


@lru_cache(maxsize=20000)
def _memory_candidate_priority(source_text: str, candidate_text: str):
    source_tokens = _normalize_token_sequence(source_text)
    candidate_tokens = _normalize_token_sequence(candidate_text)
    compact_candidate = _normalize_memory_lookup_key(candidate_text)
    metadata_source_tokens = _normalize_metadata_free_token_sequence(source_text)
    metadata_candidate_tokens = _normalize_metadata_free_token_sequence(candidate_text)
    metadata_compact_candidate = _normalize_metadata_free_compact_text(candidate_text)
    token_coverage = len(candidate_tokens) if _token_sequence_contains(source_tokens, candidate_tokens) else 0
    metadata_token_coverage = len(metadata_candidate_tokens) if _token_sequence_contains(metadata_source_tokens, metadata_candidate_tokens) else 0
    char_coverage = _memory_char_match_score(source_text, candidate_text)
    similarity = _memory_similarity(source_text, candidate_text)
    return (
        metadata_token_coverage,
        token_coverage,
        char_coverage,
        similarity,
        len(metadata_compact_candidate),
        len(compact_candidate),
        len(candidate_text or ""),
    )


def _text_matches_source_language(text: str, source_lang: str) -> bool:
    normalized = (text or "").strip()
    if not normalized:
        return False

    lang = (source_lang or "").lower()
    if lang == "zh":
        return bool(re.search(r"[\u4e00-\u9fff]", normalized))
    if lang == "ja":
        return bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", normalized))
    if lang == "ko":
        return bool(re.search(r"[\uac00-\ud7af]", normalized))
    if lang in {"en", "fr", "de", "es", "ru"}:
        return bool(re.search(r"[A-Za-zÀ-ÖØ-öø-ÿА-Яа-я]", normalized))
    return bool(re.search(r"\w", normalized, re.UNICODE))


def _default_source_language_for_target(target_lang: str) -> str:
    return "en" if (target_lang or "").lower() != "en" else "zh"


def _build_language_detection_sample(text: str, max_chars: int = 4000) -> str:
    lines = []
    total = 0
    for raw_line in str(text or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if len(line) < 2:
            continue
        if not re.search(r"[A-Za-zÀ-ÖØ-öø-ÿА-Яа-я\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", line):
            continue
        lines.append(line)
        total += len(line)
        if total >= max_chars:
            break
    return "\n".join(lines)[:max_chars]


def _detect_latin_language(sample: str, target_lang: str) -> str:
    words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", sample.lower())
    if not words:
        return _default_source_language_for_target(target_lang)

    scores = {lang: 0 for lang in LATIN_LANGUAGE_HINTS}
    for word in words:
        for lang, hints in LATIN_LANGUAGE_HINTS.items():
            if word in hints:
                scores[lang] += 3

    lowered = sample.lower()
    for lang, chars in LATIN_LANGUAGE_CHAR_HINTS.items():
        scores[lang] += sum(lowered.count(ch) for ch in chars) * 2

    best_lang = max(scores, key=scores.get)
    if scores[best_lang] > 0:
        return best_lang
    return "en"


def _detect_language_from_text(text: str, target_lang: str = "") -> str:
    sample = _build_language_detection_sample(text)
    if not sample:
        return _default_source_language_for_target(target_lang)

    kana_count = len(re.findall(r"[\u3040-\u30ff]", sample))
    hangul_count = len(re.findall(r"[\uac00-\ud7af]", sample))
    cjk_count = len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", sample))
    cyrillic_count = len(re.findall(r"[А-Яа-яЁё]", sample))
    latin_count = len(re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]", sample))

    if hangul_count >= 2:
        return "ko"
    if kana_count >= 2:
        return "ja"
    if cyrillic_count >= 2:
        return "ru"
    if cjk_count >= 2:
        return "zh"
    if latin_count >= 2:
        return _detect_latin_language(sample, target_lang)
    return _default_source_language_for_target(target_lang)


def _extract_text_for_language_detection(file_path: str, ext: str) -> str:
    ext = (ext or "").lower()
    if ext in (".xlsx", ".xls"):
        return parse_xlsx_textual_content(file_path)
    if ext == ".txt":
        return _read_text_file_with_fallback(file_path)
    if ext in IMAGE_TRANSLATION_EXTENSIONS:
        _, blocks = _extract_image_ocr_blocks(file_path)
        return "\n".join(block["text"] for block in blocks)
    return parse_file(file_path)


def _resolve_source_language(source_lang: str, target_lang: str, text: str = "", file_path: str = "", ext: str = "") -> str:
    normalized = (source_lang or "").strip().lower()
    if normalized and normalized != "auto":
        return normalized

    detected = ""
    if text:
        detected = _detect_language_from_text(text, target_lang)
    elif file_path:
        try:
            detected = _detect_language_from_text(_extract_text_for_language_detection(file_path, ext), target_lang)
        except Exception:
            detected = ""
    return detected or _default_source_language_for_target(target_lang)


def _ensure_translation_direction(source_lang: str, target_lang: str):
    if (source_lang or "").lower() == (target_lang or "").lower():
        raise HTTPException(status_code=400, detail="检测到源语言与目标语言一致，请重新选择目标语言")


def _normalize_memory_lookup_key(value: str) -> str:
    text = _normalize_compact_text(value)
    text = re.sub(r"^[\(（\[]?[0-9一二三四五六七八九十]+[\)）\]]?[、.．:：-]*", "", text)
    return text


def _memory_unit_kind(value: str) -> str:
    text = (value or "").strip()
    compact = _normalize_memory_lookup_key(text)
    if not compact:
        return "empty"
    if re.search(r"[\n。！？!?；;]", text):
        return "sentence"
    if re.search(r"[，,：:]", text) and len(compact) >= 8:
        return "sentence"
    if len(compact) >= 12:
        return "sentence"
    return "term"


def _memory_candidate_eligible(source_text: str, candidate_text: str) -> bool:
    source_compact = _normalize_memory_lookup_key(source_text)
    candidate_compact = _normalize_memory_lookup_key(candidate_text)
    if not source_compact or not candidate_compact:
        return False
    if source_compact == candidate_compact:
        return True

    source_kind = _memory_unit_kind(source_text)
    candidate_kind = _memory_unit_kind(candidate_text)
    source_len = len(source_compact)
    candidate_len = len(candidate_compact)
    shorter = min(source_len, candidate_len)
    longer = max(source_len, candidate_len)
    length_ratio = shorter / longer if longer else 0

    if source_kind != candidate_kind:
        # Punctuation can classify one side as sentence and the other as term.
        if shorter < 8 or length_ratio < 0.65:
            return False
    if source_kind == "term":
        return length_ratio >= 0.75 and longer <= max(shorter + 4, shorter * 2)
    return length_ratio >= 0.65


def _bigram_set(text: str) -> set:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _lcs_ratio(a: str, b: str) -> float:
    """Longest common subsequence length divided by the longer string."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) > 160 or len(b) > 160:
        return SequenceMatcher(None, a, b).ratio()

    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        a_ch = a[i - 1]
        for j in range(1, len(b) + 1):
            if a_ch == b[j - 1]:
                cur[j] = prev[j - 1] + 1
            else:
                cur[j] = max(prev[j], cur[j - 1])
        prev = cur
    return prev[-1] / max(len(a), len(b))


def _fuzzy_surface_similarity(source_text: str, candidate_text: str) -> float:
    """Polish-style bigram + LCS scoring so near-duplicate sentences can reach 80%."""
    if not source_text or not candidate_text:
        return 0.0
    if source_text == candidate_text:
        return 1.0

    bigrams_a = _bigram_set(source_text)
    bigrams_b = _bigram_set(candidate_text)
    union = len(bigrams_a | bigrams_b)
    bigram_score = (len(bigrams_a & bigrams_b) / union) if union else 0.0
    lcs_score = _lcs_ratio(source_text, candidate_text)
    score = 0.5 * bigram_score + 0.5 * lcs_score

    if score < 0.85:
        match = SequenceMatcher(None, source_text, candidate_text).find_longest_match(
            0, len(source_text), 0, len(candidate_text)
        )
        shorter = min(len(source_text), len(candidate_text))
        substr_ratio = match.size / shorter if shorter else 0.0
        if substr_ratio >= 0.75:
            score = max(score, 0.80 + (substr_ratio - 0.75) * 0.8)
    return min(score, 1.0)


@lru_cache(maxsize=20000)
def _memory_similarity(source_text: str, candidate_text: str) -> float:
    normalized_source = _normalize_match_text(source_text)
    normalized_candidate = _normalize_match_text(candidate_text)
    compact_source = _normalize_memory_lookup_key(source_text)
    compact_candidate = _normalize_memory_lookup_key(candidate_text)
    metadata_source = _strip_memory_match_metadata(source_text)
    metadata_candidate = _strip_memory_match_metadata(candidate_text)
    if not normalized_source or not normalized_candidate:
        return 0.0
    if normalized_source == normalized_candidate or compact_source == compact_candidate:
        return 1.0
    if metadata_source and metadata_candidate and metadata_source == metadata_candidate:
        return 1.0

    ratio = SequenceMatcher(None, normalized_source, normalized_candidate).ratio()
    compact_ratio = SequenceMatcher(None, compact_source, compact_candidate).ratio() if compact_source and compact_candidate else 0.0
    if compact_source and compact_candidate and (compact_source in compact_candidate or compact_candidate in compact_source):
        contain_ratio = min(len(compact_source), len(compact_candidate)) / max(len(compact_source), len(compact_candidate))
        compact_ratio = max(compact_ratio, contain_ratio)
    metadata_ratio = SequenceMatcher(None, metadata_source, metadata_candidate).ratio() if metadata_source and metadata_candidate else 0.0
    metadata_compact_source = _normalize_metadata_free_compact_text(source_text)
    metadata_compact_candidate = _normalize_metadata_free_compact_text(candidate_text)
    metadata_compact_ratio = SequenceMatcher(None, metadata_compact_source, metadata_compact_candidate).ratio() if metadata_compact_source and metadata_compact_candidate else 0.0
    fuzzy_ratio = _fuzzy_surface_similarity(normalized_source, normalized_candidate)
    fuzzy_compact_ratio = _fuzzy_surface_similarity(compact_source, compact_candidate) if compact_source and compact_candidate else 0.0
    return max(ratio, compact_ratio, metadata_ratio, metadata_compact_ratio, fuzzy_ratio, fuzzy_compact_ratio)


@lru_cache(maxsize=20000)
def _memory_char_match_score(source_text: str, candidate_text: str) -> float:
    compact_source = _normalize_memory_lookup_key(source_text)
    compact_candidate = _normalize_memory_lookup_key(candidate_text)
    best_score = 0.0
    if compact_source and compact_candidate:
        matched_chars = sum(block.size for block in SequenceMatcher(None, compact_source, compact_candidate).get_matching_blocks())
        best_score = matched_chars / len(compact_source)

    metadata_compact_source = _normalize_metadata_free_compact_text(source_text)
    metadata_compact_candidate = _normalize_metadata_free_compact_text(candidate_text)
    if metadata_compact_source and metadata_compact_candidate:
        metadata_chars = sum(
            block.size for block in SequenceMatcher(None, metadata_compact_source, metadata_compact_candidate).get_matching_blocks()
        )
        best_score = max(best_score, metadata_chars / len(metadata_compact_source))
    return best_score


def _memory_display_match_rate(source_text: str, candidate_text: str) -> float:
    compact_source = _normalize_memory_lookup_key(source_text)
    compact_candidate = _normalize_memory_lookup_key(candidate_text)
    if not compact_source or not compact_candidate:
        return 0.0
    if compact_source == compact_candidate:
        return 100.0
    matched_chars = sum(
        block.size for block in SequenceMatcher(None, compact_source, compact_candidate).get_matching_blocks()
    )
    return round(min(max(2 * matched_chars / (len(compact_source) + len(compact_candidate)), 0.0), 1.0) * 100, 1)


def _trigram_overlap_ratio(set_a, set_b) -> float:
    if not set_a or not set_b:
        return 0.0
    union = len(set_a | set_b)
    if union <= 0:
        return 0.0
    return len(set_a & set_b) / union


def _resolve_memory_bundle(bundle_or_candidates):
    if isinstance(bundle_or_candidates, dict) and "entries" in bundle_or_candidates:
        return bundle_or_candidates
    return _build_memory_candidate_bundle(bundle_or_candidates or [])


def _apply_memory_translation_preserving_unmatched(source_text: str, candidate_source: str, translated_text: str) -> str:
    source = (source_text or "").strip()
    candidate = (candidate_source or "").strip()
    if not source or not candidate:
        return translated_text

    if source == candidate or _normalize_memory_lookup_key(source) == _normalize_memory_lookup_key(candidate):
        return translated_text
    if candidate in source:
        return source.replace(candidate, translated_text, 1)
    if source in candidate:
        return translated_text

    pieces = []
    inserted_translation = False
    for tag, source_start, source_end, _, _ in SequenceMatcher(None, source, candidate).get_opcodes():
        if tag == "equal":
            if not inserted_translation:
                pieces.append(translated_text)
                inserted_translation = True
            continue
        if tag in {"insert", "replace"}:
            pieces.append(source[source_start:source_end])

    if not inserted_translation:
        pieces.insert(0, translated_text)
    return "".join(pieces) or translated_text


def _apply_memory_translation_by_tokens(source_text: str, candidate_source: str, translated_text: str) -> str:
    candidate_tokens = _normalize_token_sequence(candidate_source)
    if len(candidate_tokens) < 2:
        return _apply_memory_translation_preserving_unmatched(source_text, candidate_source, translated_text)

    separator_pattern = r"(?:[\W_]+)"
    token_pattern = separator_pattern.join(re.escape(token) for token in candidate_tokens)
    replaced, count = re.subn(token_pattern, translated_text, source_text or "", count=1, flags=re.IGNORECASE)
    if count > 0:
        return replaced
    return _apply_memory_translation_preserving_unmatched(source_text, candidate_source, translated_text)


def _match_memory_candidates(source_text: str, bundle_or_candidates, threshold: float = 0.8, preserve_sentence_unmatched: bool = True):
    bundle = _resolve_memory_bundle(bundle_or_candidates)
    normalized_source = _normalize_match_text(source_text)
    compact_source = _normalize_memory_lookup_key(source_text)
    source_tokens = _normalize_token_sequence(source_text)
    metadata_source = _strip_memory_match_metadata(source_text)
    metadata_compact_source = _normalize_metadata_free_compact_text(source_text)
    metadata_tokens = _normalize_metadata_free_token_sequence(source_text)
    if not normalized_source:
        return None

    indexed_entries = bundle.get("indexed_entries", [])

    # Phase 1: exact / normalized hits via hash maps instead of a full scan.
    exact_positions = []
    for key, mapping in (
        (normalized_source, bundle.get("exact_entry_map", {})),
        (compact_source, bundle.get("compact_entry_map", {})),
        (source_tokens, bundle.get("token_entry_map", {})),
        (metadata_source, bundle.get("metadata_map", {})),
        (metadata_compact_source, bundle.get("metadata_compact_map", {})),
        (metadata_tokens, bundle.get("metadata_token_map", {})),
    ):
        if key:
            position = mapping.get(key)
            if position is not None:
                exact_positions.append(position)
    if exact_positions:
        indexed_entry = indexed_entries[min(exact_positions)]
        entry = indexed_entry["entry"]
        candidate_source = entry["source_text"]
        applied = None
        reason = None
        if indexed_entry["normalized_source"] == normalized_source:
            applied, reason = entry["translated_text"], "normalized_exact"
        elif compact_source and indexed_entry["compact_source"] == compact_source:
            applied = _apply_memory_translation_preserving_unmatched(source_text, candidate_source, entry["translated_text"])
            reason = "compact_exact"
        elif source_tokens and indexed_entry.get("normalized_tokens") == source_tokens:
            applied = _apply_memory_translation_preserving_unmatched(source_text, candidate_source, entry["translated_text"])
            reason = "token_exact"
        elif metadata_source and indexed_entry.get("metadata_source") == metadata_source:
            applied, reason = entry["translated_text"], "metadata_exact"
        elif metadata_compact_source and indexed_entry.get("metadata_compact_source") == metadata_compact_source:
            applied, reason = entry["translated_text"], "metadata_compact_exact"
        elif metadata_tokens and indexed_entry.get("metadata_tokens") == metadata_tokens:
            applied, reason = entry["translated_text"], "metadata_token_exact"
        if applied is not None:
            _append_memory_match_trace(source_text, candidate_source, reason, score=1.0, translated_text=applied)
            return applied

    # Phase 2: token subsequence, restricted to candidates sharing at least one token.
    token_positions = set()
    for token in set(source_tokens):
        token_positions.update(bundle.get("token_index", {}).get(token, ()))
    token_candidate_entries = _indexed_entry_positions(bundle, sorted(token_positions))

    token_subsequence_match = None
    token_subsequence_size = 0
    for indexed_entry in token_candidate_entries:
        candidate_tokens = indexed_entry.get("normalized_tokens") or ()
        if len(candidate_tokens) < 2:
            continue
        if _token_subsequence_index(source_tokens, candidate_tokens) < 0:
            continue
        candidate_compact = indexed_entry["compact_source"]
        if len(candidate_compact) < 6:
            continue
        if len(candidate_tokens) > token_subsequence_size:
            token_subsequence_match = indexed_entry
            token_subsequence_size = len(candidate_tokens)

    if token_subsequence_match is not None:
        entry = token_subsequence_match["entry"]
        priority = _memory_candidate_priority(source_text, entry["source_text"])
        applied = _apply_memory_translation_by_tokens(
            source_text,
            entry["source_text"],
            entry["translated_text"],
        )
        _append_memory_match_trace(
            source_text,
            entry["source_text"],
            "token_subsequence",
            score=max(
                _memory_similarity(source_text, entry["source_text"]),
                _memory_char_match_score(source_text, entry["source_text"]),
            ),
            priority=priority,
            translated_text=applied,
        )
        return applied

    lines = [line.strip() for line in re.split(r"\n+", source_text or "") if line.strip()]
    if len(lines) > 1:
        translated_lines = []
        for line in lines:
            line_match = _match_memory_candidates(line, bundle, threshold=0.95)
            if not line_match:
                translated_lines = []
                break
            translated_lines.append(line_match)
        if translated_lines and len(translated_lines) == len(lines):
            return "\n".join(translated_lines)

    candidate_pool = indexed_entries
    if compact_source:
        source_trigrams = set(compact_source[i:i + 3] for i in range(len(compact_source) - 2)) if len(compact_source) >= 3 else set()
        source_len = len(compact_source)
        # Phase 3: trigram inverted index narrows the fuzzy pool to entries that
        # share at least one trigram (plus short entries, which the old filter kept).
        candidate_positions = (
            set(range(len(indexed_entries)))
            if not source_trigrams
            else set(bundle.get("short_entry_indexes", ()))
        )
        for trigram in source_trigrams:
            candidate_positions.update(bundle.get("trigram_index", {}).get(trigram, ()))
        filtered_pool = []
        for indexed_entry in _indexed_entry_positions(bundle, sorted(candidate_positions)):
            candidate_compact = indexed_entry["compact_source"]
            candidate_len = indexed_entry["compact_len"]
            if not candidate_compact or not candidate_len:
                continue
            if source_trigrams and indexed_entry["trigram_set"] and _trigram_overlap_ratio(source_trigrams, indexed_entry["trigram_set"]) < 0.3:
                continue
            length_ratio = candidate_len / max(source_len, 1)
            if length_ratio < 0.4 or length_ratio > 2.5:
                continue
            filtered_pool.append(indexed_entry)
        # A candidate that shares no trigram cannot pass the 0.3 overlap filter
        # above, so an empty pool is a legitimate "no fuzzy match" result. The
        # old fallback to the full entry list made every miss O(N) again.
        candidate_pool = filtered_pool

    best_match = None
    best_candidate_source = None
    best_reason = None
    best_score = -1.0
    best_priority = (-1, -1, -1.0, -1.0, -1, -1, -1)
    source_kind = _memory_unit_kind(source_text)
    for indexed_entry in candidate_pool:
        entry = indexed_entry["entry"]
        if not _memory_candidate_eligible(source_text, entry["source_text"]):
            continue
        exact_match = (
            indexed_entry["normalized_source"] == normalized_source
            or (compact_source and indexed_entry["compact_source"] == compact_source)
        )
        score = max(
            _memory_similarity(source_text, entry["source_text"]),
            _memory_char_match_score(source_text, entry["source_text"]),
        )
        if not exact_match and score < threshold:
            continue
        priority = _memory_candidate_priority(source_text, entry["source_text"])
        if score > best_score or (score == best_score and priority > best_priority):
            best_score = score
            best_priority = priority
            best_candidate_source = entry["source_text"]
            best_reason = "similarity_ranked"
            if exact_match or (preserve_sentence_unmatched and source_kind != "sentence"):
                best_match = _apply_memory_translation_preserving_unmatched(
                    source_text,
                    entry["source_text"],
                    entry["translated_text"],
                )
            else:
                best_match = entry["translated_text"]

    if best_match is not None and best_candidate_source is not None:
        _append_memory_match_trace(
            source_text,
            best_candidate_source,
            best_reason,
            score=best_score,
            priority=best_priority,
            translated_text=best_match,
        )

    return best_match


def _split_text_for_memory_segments(text: str):
    segments = []
    pattern = re.compile(r"([^\n。！？!?；;.:：，,]+[。！？!?；;.:：，,]?|\n+)")
    for piece in pattern.findall(text or ""):
        if piece:
            segments.append(piece)
    return segments or [text]


def _split_text_for_memory_clauses(text: str):
    parts = []
    current = []
    delimiters = set("\n。！？!?；;.:：，,、")
    for char in text or "":
        current.append(char)
        if char in delimiters:
            parts.append("".join(current))
            current = []
    if current:
        parts.append("".join(current))
    return parts or [text]


def _translate_by_memory_segments(source_text: str, candidates, threshold: float = 0.8):
    bundle = _resolve_memory_bundle(candidates)
    segments = _split_text_for_memory_segments(source_text)
    translated_segments = []
    matched_count = 0

    for segment in segments:
        _check_translation_abort()
        if not segment or not segment.strip():
            translated_segments.append(segment)
            continue

        stripped_segment = segment.strip()
        trailing = segment[len(segment.rstrip()):]
        leading_len = len(segment) - len(segment.lstrip())
        leading = segment[:leading_len]

        matched = _match_memory_candidates(stripped_segment, bundle, threshold=threshold)
        if not matched:
            return None, 0

        translated_segments.append(f"{leading}{matched}{trailing}")
        matched_count += 1

    if matched_count == 0:
        return None, 0
    return "".join(translated_segments), matched_count


def _translate_by_memory_clauses(source_text: str, candidates, threshold: float = 0.8):
    bundle = _resolve_memory_bundle(candidates)
    clauses = _split_text_for_memory_clauses(source_text)
    translated_clauses = []
    matched_count = 0

    for clause in clauses:
        _check_translation_abort()
        if not clause or not clause.strip():
            translated_clauses.append(clause)
            continue

        body = clause.strip()
        prefix_match = re.match(r"^[\(（\[]?[0-9一二三四五六七八九十]+[\)）\]]?[、.．:：-]*", body)
        prefix = prefix_match.group(0) if prefix_match else ""
        content = body[len(prefix):].strip() if prefix else body
        suffix = ""
        if content and content[-1] in "。！？!?；;.:：，,、":
            suffix = content[-1]
            content = content[:-1].strip()

        matched = _match_memory_candidates(content, bundle, threshold=threshold) if content else None
        if matched:
            translated_clauses.append(f"{prefix}{matched}{suffix}")
            matched_count += 1
        else:
            translated_clauses.append(clause)

    if matched_count == 0:
        return None, 0
    return "".join(translated_clauses), matched_count


def _split_text_for_hybrid_segments(text: str):
    segments = []
    pattern = re.compile(r"([^\n。！？!?；;]+[。！？!?；;]?|\n+)")
    for piece in pattern.findall(text or ""):
        if piece:
            segments.append(piece)
    return segments or [text]


def _translate_hybrid_with_memory_fill(source_text: str, model: str, source_lang: str, target_lang: str,
                                       db: Session, bank: str = None, memory_file_ids=None, memory_file_id: int = None):
    segments = _split_text_for_hybrid_segments(source_text)
    non_empty_segments = [segment for segment in segments if segment and segment.strip()]
    if len(non_empty_segments) <= 1:
        return None, False, False

    bundle = _get_memory_candidate_bundle(
        db,
        source_lang,
        target_lang,
        bank=bank,
        memory_file_ids=memory_file_ids,
        memory_file_id=memory_file_id,
    )
    translated_segments = [None] * len(segments)
    memory_used = False
    ai_used = False
    matched_segments = 0
    unmatched_segments = []
    unmatched_meta = []

    def _build_unmatched_groups(texts):
        max_batch_items = 24
        max_batch_chars = 3200
        groups = []
        current_group = []
        current_chars = 0
        separator_chars = len(_build_batch_separator([""]))

        for idx, text in enumerate(texts):
            text_len = len(text or "")
            estimated_chars = text_len if not current_group else text_len + separator_chars
            if current_group and (len(current_group) >= max_batch_items or current_chars + estimated_chars > max_batch_chars):
                groups.append(current_group)
                current_group = []
                current_chars = 0
            current_group.append(idx)
            current_chars += text_len if len(current_group) == 1 else estimated_chars

        if current_group:
            groups.append(current_group)
        return groups

    for index, segment in enumerate(segments):
        _check_translation_abort()
        if not segment or not segment.strip():
            translated_segments[index] = segment
            continue

        stripped_segment = segment.strip()
        trailing = segment[len(segment.rstrip()):]
        leading_len = len(segment) - len(segment.lstrip())
        leading = segment[:leading_len]

        matched = _lookup_memory_exact_match(stripped_segment, bundle)
        if not matched:
            matched = _match_memory_candidates(stripped_segment, bundle, threshold=0.8, preserve_sentence_unmatched=True)

        if matched:
            translated_segments[index] = f"{leading}{matched}{trailing}"
            _record_traced_memory_usage(segment)
            memory_used = True
            matched_segments += 1
            continue

        unmatched_segments.append(stripped_segment)
        unmatched_meta.append((index, leading, trailing, segment))

    if matched_segments == 0:
        return None, False, False

    if unmatched_segments:
        groups = _build_unmatched_groups(unmatched_segments)

        def _translate_group(group):
            """Runs only translate_with_ai in a worker (no DB/session access)."""
            group_texts = [unmatched_segments[idx] for idx in group]
            if len(group_texts) == 1:
                return [translate_with_ai(group_texts[0], model, source_lang, target_lang)]
            separator = _build_batch_separator(group_texts)
            try:
                return list(_split_batched_translation_output(
                    translate_with_ai(
                        separator.join(group_texts),
                        model,
                        source_lang,
                        target_lang,
                        batch_separator=separator,
                    ),
                    separator,
                    len(group_texts),
                    "hybrid_batched_translation_split_mismatch",
                ))
            except Exception:
                return None

        # AI补全是hybrid模式的主要串行瓶颈；这些批次互不依赖且不访问DB，可安全并发。
        if len(groups) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(groups))) as executor:
                group_futures = [executor.submit(_translate_group, group) for group in groups]
            group_translations = [future.result() for future in group_futures]
        else:
            group_translations = [_translate_group(group) for group in groups]

        for group, batch_results in zip(groups, group_translations):
            _check_translation_abort()
            for position, unmatched_index in enumerate(group):
                segment_index, leading, trailing, original_segment = unmatched_meta[unmatched_index]
                try:
                    translated = (
                        batch_results[position]
                        if batch_results is not None
                        else translate_with_ai(unmatched_segments[unmatched_index], model, source_lang, target_lang)
                    )
                    _record_translation_usage("ai", original_segment)
                    ai_used = True
                except HTTPException:
                    translated, fallback_hit = translate_with_memory(
                        unmatched_segments[unmatched_index],
                        source_lang,
                        target_lang,
                        db,
                        bank=bank,
                        memory_file_ids=memory_file_ids,
                        memory_file_id=memory_file_id,
                        allow_partial=True,
                    )
                    if fallback_hit:
                        _record_qualified_memory_usage(original_segment)
                        memory_used = True
                    else:
                        return None, memory_used, ai_used
                translated_segments[segment_index] = f"{leading}{translated}{trailing}"

    return "".join(segment if segment is not None else "" for segment in translated_segments), memory_used, ai_used


def _prefer_memory_first(engine: str) -> bool:
    return engine == "memory" or (engine == "hybrid" and bool(_get_memory_bank() or _get_memory_file_ids()))


def _translate_text_items(texts, engine: str, model: str, source_lang: str, target_lang: str, db: Session):
    if not texts:
        return []

    translated_texts = [None] * len(texts)
    pending_indexes = list(range(len(texts)))

    total_items = max(1, len(texts))
    processed_items = 0
    if _prefer_memory_first(engine):
        allow_partial = engine == "memory"
        next_pending = []
        for index in pending_indexes:
            _check_translation_abort()
            result, hit = translate_with_memory(
                texts[index],
                source_lang,
                target_lang,
                db,
                bank=_get_memory_bank(),
                memory_file_ids=_get_memory_file_ids(),
                allow_partial=allow_partial,
            )
            if hit:
                translated_texts[index] = result
                _record_qualified_memory_usage(texts[index])
            else:
                next_pending.append(index)
            processed_items += 1
            _set_translation_progress("translating", 5 + 35 * processed_items / total_items)
        pending_indexes = next_pending

    if engine == "memory":
        for index in pending_indexes:
            translated_texts[index] = texts[index]
            _record_passthrough_usage(texts[index])
        for index, source_text in enumerate(texts):
            translated_texts[index] = localize_chinese_enumeration(
                source_text, translated_texts[index], target_lang
            )
        return translated_texts

    if pending_indexes:
        duplicate_indexes = {}
        unique_pending_indexes = []
        for index in pending_indexes:
            text = texts[index]
            if text in duplicate_indexes:
                duplicate_indexes[text].append(index)
                continue
            duplicate_indexes[text] = [index]
            unique_pending_indexes.append(index)

        max_batch_items = 80
        max_batch_chars = 8000
        batch_groups = []
        current_group = []
        current_chars = 0
        separator_chars = len(_build_batch_separator([""]))

        for index in unique_pending_indexes:
            text_len = len(texts[index] or "")
            estimated_chars = text_len if not current_group else text_len + separator_chars
            if current_group and (len(current_group) >= max_batch_items or current_chars + estimated_chars > max_batch_chars):
                batch_groups.append(current_group)
                current_group = []
                current_chars = 0
            current_group.append(index)
            current_chars += text_len if len(current_group) == 1 else estimated_chars

        if current_group:
            batch_groups.append(current_group)

        def _translate_ai_batch(batch_indexes):
            if len(batch_indexes) == 1:
                index = batch_indexes[0]
                return {index: translate_with_ai(texts[index], model, source_lang, target_lang)}

            batch_texts = [texts[i] for i in batch_indexes]
            separator = _build_batch_separator(batch_texts)
            combined = separator.join(batch_texts)
            translated_combined = translate_with_ai(
                combined,
                model,
                source_lang,
                target_lang,
                batch_separator=separator,
            )
            translated_parts = _split_batched_translation_output(
                translated_combined,
                separator,
                len(batch_texts),
                "batched_translation_split_mismatch",
            )
            return {idx: translated_parts[position] for position, idx in enumerate(batch_indexes)}

        completed_batches = 0
        if engine == "ai" and len(batch_groups) > 1:
            max_workers = min(3, len(batch_groups))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_map = {executor.submit(_translate_ai_batch, batch_indexes): batch_indexes for batch_indexes in batch_groups}
                for future in as_completed(future_map):
                    batch_indexes = future_map[future]
                    completed_batches += 1
                    _set_translation_progress("translating", 40 + 50 * completed_batches / len(batch_groups))
                    try:
                        batch_results = future.result()
                        for idx, translated in batch_results.items():
                            translated_texts[idx] = translated
                            if translated == texts[idx]:
                                _record_passthrough_usage(texts[idx])
                            else:
                                _record_translation_usage("ai", texts[idx])
                    except Exception:
                        for idx in batch_indexes:
                            translated_texts[idx] = _do_translate(texts[idx], engine, model, source_lang, target_lang, db)
        else:
            for batch_indexes in batch_groups:
                _check_translation_abort()
                completed_batches += 1
                _set_translation_progress("translating", 40 + 50 * completed_batches / len(batch_groups))
                if len(batch_indexes) == 1:
                    translated_texts[batch_indexes[0]] = _do_translate(texts[batch_indexes[0]], engine, model, source_lang, target_lang, db)
                else:
                    try:
                        batch_texts = [texts[i] for i in batch_indexes]
                        separator = _build_batch_separator(batch_texts)
                        combined = separator.join(batch_texts)
                        translated_combined = _do_translate(combined, engine, model, source_lang, target_lang, db)
                        translated_parts = _split_batched_translation_output(
                            translated_combined,
                            separator,
                            len(batch_texts),
                            "batched_translation_split_mismatch",
                        )
                        for bi, idx in enumerate(batch_indexes):
                            translated_texts[idx] = translated_parts[bi]
                    except Exception:
                        for idx in batch_indexes:
                            translated_texts[idx] = _do_translate(texts[idx], engine, model, source_lang, target_lang, db)

        for index in unique_pending_indexes:
            translated_text = translated_texts[index]
            if translated_text is None:
                continue
            for duplicate_index in duplicate_indexes.get(texts[index], [])[1:]:
                translated_texts[duplicate_index] = translated_text

    for index, source_text in enumerate(texts):
        translated_text = translated_texts[index]
        if translated_text is not None:
            translated_texts[index] = localize_chinese_enumeration(
                source_text, translated_text, target_lang
            )

    return translated_texts


def _cell_looks_non_translatable(text: str, source_lang: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return True
    if re.fullmatch(r"[\d\s.\-_/+()]+", stripped):
        return True
    if source_lang == "zh" and not re.search(r"[\u4e00-\u9fff]", stripped):
        return True
    return False


def _sanitize_excel_sheet_title(title: str) -> str:
    sanitized = re.sub(r"[:\\/?*\[\]]", "_", str(title or "").strip())
    sanitized = re.sub(r"\s+", " ", sanitized).strip().strip("'")
    return (sanitized or "Sheet")[:31]


def _dedupe_excel_sheet_title(title: str, used_titles) -> str:
    if title not in used_titles:
        return title

    base_title = title[:31].rstrip()
    counter = 2
    while True:
        suffix = f" ({counter})"
        candidate = f"{base_title[:31 - len(suffix)].rstrip()}{suffix}"
        if candidate not in used_titles:
            return candidate
        counter += 1


def _translate_excel_header_footer_text(text: str, engine: str, model: str,
                                        source_lang: str, target_lang: str, db: Session) -> str:
    stripped = (text or "").strip()
    if not stripped or _cell_looks_non_translatable(stripped, source_lang):
        _record_passthrough_usage(stripped or text)
        return text

    markers = []

    def protect(match):
        markers.append(match.group(0))
        return f"__XLSHF{len(markers) - 1}__"

    protected = re.sub(r"&&|&\[[^\]]+\]|&[A-Za-z]", protect, stripped)
    translated = _do_translate(protected, engine, model, source_lang, target_lang, db)
    for index, marker in enumerate(markers):
        translated = translated.replace(f"__XLSHF{index}__", marker)
    return translated


def _filename_looks_non_translatable(filename: str, source_lang: str) -> bool:
    stripped = (filename or "").strip()
    if not stripped:
        return True
    if re.search(r"[\u4e00-\u9fff]", stripped):
        return False
    if source_lang == "zh":
        return True
    if source_lang in ("en", "fr", "de", "es"):
        return False
    return True


def _get_memory_bank():
    return getattr(_thread_locals, 'memory_bank', None)


def _set_memory_bank(bank: str):
    _thread_locals.memory_bank = bank if bank else None


def _get_memory_file_id():
    memory_file_ids = _get_memory_file_ids()
    return memory_file_ids[0] if memory_file_ids else None


def _get_memory_file_ids():
    raw_ids = getattr(_thread_locals, 'memory_file_ids', None)
    if raw_ids is None:
        legacy_id = getattr(_thread_locals, 'memory_file_id', None)
        return _normalize_memory_file_ids(memory_file_id=legacy_id)
    return _normalize_memory_file_ids(memory_file_ids=raw_ids)


def _set_memory_file_id(file_id):
    _set_memory_file_ids(memory_file_id=file_id)


def _set_memory_file_ids(memory_file_ids=None, memory_file_id: int | None = None):
    normalized_ids = _normalize_memory_file_ids(memory_file_ids=memory_file_ids, memory_file_id=memory_file_id)
    _thread_locals.memory_file_ids = normalized_ids
    _thread_locals.memory_file_id = normalized_ids[0] if normalized_ids else None


def _normalize_header_key(value: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(value or "").strip().lower())


def _header_implied_language(header: str) -> str | None:
    normalized = _normalize_header_key(header)
    if normalized in {"zhcn", "zh", "cn", "中文", "chinese"}:
        return "zh"
    if normalized in {"enus", "en", "英文", "english"}:
        return "en"
    if normalized in {"jajp", "ja", "日文", "japanese"}:
        return "ja"
    if normalized in {"kokr", "ko", "韩文", "korean"}:
        return "ko"
    return None


def _resolve_memory_file_columns(headers, fallback_second_column: int = 2):
    source_keywords = ["source", "source_text", "sourcetext", "src", "原文", "源文", "text"]
    translated_keywords = ["target", "translated_text", "translatedtext", "translation", "译文", "targettext", "result"]
    source_lang_keywords = ["sourcelang", "srclang", "源语言"]
    target_lang_keywords = ["targetlang", "tgtlang", "目标语言"]
    normalized_headers = {
        _normalize_header_key(header): index
        for index, header in enumerate(headers, start=1)
        if _normalize_header_key(header)
    }

    def resolve_column(keys, fallback_index: int | None):
        for key in keys:
            normalized_key = _normalize_header_key(key)
            if normalized_key in normalized_headers:
                return normalized_headers[normalized_key]
        return fallback_index

    source_column = resolve_column(source_keywords, 1)
    translated_column = resolve_column(
        translated_keywords,
        fallback_second_column if source_column != fallback_second_column else max(len(headers) + 1, fallback_second_column),
    )
    source_lang_column = resolve_column(source_lang_keywords, None)
    target_lang_column = resolve_column(target_lang_keywords, None)
    return {
        "source_column": source_column,
        "translated_column": translated_column,
        "source_lang_column": source_lang_column,
        "target_lang_column": target_lang_column,
        "source_header_lang": _header_implied_language(headers[source_column - 1]) if source_column and source_column - 1 < len(headers) else None,
        "translated_header_lang": _header_implied_language(headers[translated_column - 1]) if translated_column and translated_column - 1 < len(headers) else None,
    }


def _memory_entry_values_by_column(source_text: str, translated_text: str, source_lang: str, target_lang: str,
                                   source_header_lang: str | None, translated_header_lang: str | None):
    source_value = source_text
    translated_value = translated_text
    if source_header_lang and translated_header_lang:
        value_by_lang = {
            (source_lang or "").strip(): source_text,
            (target_lang or "").strip(): translated_text,
        }
        if source_header_lang in value_by_lang:
            source_value = value_by_lang[source_header_lang]
        if translated_header_lang in value_by_lang:
            translated_value = value_by_lang[translated_header_lang]
    return source_value, translated_value


def _detect_text_encoding(file_path: str) -> str:
    raw = Path(file_path).read_bytes()
    for encoding in ["utf-8", "utf-8-sig", "gbk", "gb2312", "gb18030", "latin-1"]:
        try:
            raw.decode(encoding)
            return encoding
        except (UnicodeDecodeError, UnicodeError):
            continue
    return "utf-8"


def _parse_memory_text_entries(raw_text: str):
    entries = []
    delimiters = ["\t", "=>", "->", "→", "|", "｜"]
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for delimiter in delimiters:
            if delimiter in line:
                source_text, translated_text = [part.strip() for part in line.split(delimiter, 1)]
                if source_text and translated_text:
                    entries.append({
                        "source_text": source_text,
                        "translated_text": translated_text
                    })
                break
    return entries


def _normalize_memory_entry(row: dict):
    if not isinstance(row, dict):
        return None

    normalized_row = {_normalize_header_key(key): value for key, value in row.items()}
    source_keys = ["source", "sourcetext", "src", "原文", "源文", "text", "zh", "zh-cn", "zhcn", "cn", "中文", "chinese"]
    target_keys = ["target", "translatedtext", "translation", "译文", "targettext", "result", "en", "en-us", "enus", "英文", "english"]
    source_lang_keys = ["sourcelang", "srclang", "源语言"]
    target_lang_keys = ["targetlang", "tgtlang", "目标语言"]

    def pick_value(keys):
        for key in keys:
            normalized_key = _normalize_header_key(key)
            if normalized_key in normalized_row:
                value = normalized_row[normalized_key]
                if value is not None and str(value).strip() != "":
                    return str(value).strip()
        return None

    source_text = pick_value(source_keys)
    translated_text = pick_value(target_keys)
    bilingual_values = {}
    for key, value in normalized_row.items():
        implied_lang = _header_implied_language(key)
        if implied_lang and value is not None and str(value).strip() != "":
            bilingual_values[implied_lang] = str(value).strip()

    if (not source_text or not translated_text) and len(bilingual_values) >= 2:
        if bilingual_values.get("zh") and bilingual_values.get("en"):
            source_text = bilingual_values["zh"]
            translated_text = bilingual_values["en"]
            source_lang = "zh"
            target_lang = "en"
        else:
            ordered_langs = list(bilingual_values.keys())
            source_lang = ordered_langs[0]
            target_lang = ordered_langs[1]
            source_text = bilingual_values[source_lang]
            translated_text = bilingual_values[target_lang]

    if not source_text or not translated_text:
        return None

    source_lang_value = pick_value(source_lang_keys)
    target_lang_value = pick_value(target_lang_keys)
    if not source_lang_value and 'source_lang' in locals():
        source_lang_value = source_lang
    if not target_lang_value and 'target_lang' in locals():
        target_lang_value = target_lang

    return {
        "source_text": source_text,
        "translated_text": translated_text,
        "source_lang": source_lang_value,
        "target_lang": target_lang_value,
        "bilingual_values": bilingual_values,
    }


def _load_memory_entries_from_json(file_path: str):
    data = json.loads(_read_text_file_with_fallback(file_path))

    if isinstance(data, dict):
        for key in ["entries", "items", "data", "records"]:
            if isinstance(data.get(key), list):
                data = data[key]
                break

    if not isinstance(data, list):
        return []

    entries = []
    for item in data:
        normalized = _normalize_memory_entry(item)
        if normalized:
            entries.append(normalized)
    return entries


def _load_memory_entries_from_delimited_file(file_path: str, delimiter: str = None):
    content = _read_text_file_with_fallback(file_path)
    sample = content[:2048]
    if delimiter is None:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            delimiter = dialect.delimiter
        except Exception:
            delimiter = ","
    reader = csv.DictReader(io.StringIO(content), delimiter=delimiter)
    entries = []
    for row in reader:
        normalized = _normalize_memory_entry(row)
        if normalized:
            entries.append(normalized)
    return entries


def _load_memory_entries_from_excel(file_path: str):
    from openpyxl import load_workbook

    workbook = load_workbook(file_path, read_only=True, data_only=True)
    worksheet = workbook.active
    rows = list(worksheet.iter_rows(values_only=True))
    if not rows:
        return []

    headers = [str(cell).strip() if cell is not None else "" for cell in rows[0]]
    entries = []
    for row_values in rows[1:]:
        row = {headers[index]: row_values[index] for index in range(min(len(headers), len(row_values)))}
        normalized = _normalize_memory_entry(row)
        if normalized:
            entries.append(normalized)
    return entries


def _load_memory_file_entries(file_path: str, file_type: str):
    ext = file_type.lower()
    if ext == "json":
        return _load_memory_entries_from_json(file_path)
    if ext in ["csv", "tsv"]:
        return _load_memory_entries_from_delimited_file(file_path, "\t" if ext == "tsv" else None)
    if ext in ["xlsx", "xlsm", "xltx", "xltm"]:
        return _load_memory_entries_from_excel(file_path)

    try:
        raw_text = parse_file(file_path)
    except Exception:
        raw_text = ""
    return _parse_memory_text_entries(raw_text or "")


def _get_cached_memory_file_entries(memory_file: KnowledgeFile):
    started = time.perf_counter()
    cache_key = (
        memory_file.id,
        memory_file.updated_at.isoformat() if memory_file.updated_at else "",
        memory_file.file_path,
    )
    with _memory_file_cache_lock:
        if cache_key in _memory_file_cache:
            entries = _memory_file_cache[cache_key]
        else:
            entries = None

    if entries is None:
        entries = _load_memory_file_entries(memory_file.file_path, memory_file.file_type or "")
        with _memory_file_cache_lock:
            _memory_file_cache[cache_key] = entries
    record_knowledge_file_call(memory_file.id, MODULE_TRANSLATION, int((time.perf_counter() - started) * 1000))
    return entries


def _get_memory_file_candidates(db: Session, memory_file_id: int, source_lang: str, target_lang: str):
    if not memory_file_id:
        return []

    cache_key = ("memory_file_candidates", memory_file_id, source_lang, target_lang)
    cache = _get_memory_candidate_cache()
    if cache_key in cache:
        return cache[cache_key]

    memory_file = db.query(KnowledgeFile).filter(KnowledgeFile.id == memory_file_id).first()
    if not memory_file or not os.path.exists(memory_file.file_path):
        cache[cache_key] = []
        return cache[cache_key]

    candidates = []
    for entry in _get_cached_memory_file_entries(memory_file):
        bilingual_values = entry.get("bilingual_values") or {}
        if bilingual_values.get(source_lang) and bilingual_values.get(target_lang):
            candidates.append({
                "source_text": bilingual_values[source_lang],
                "translated_text": bilingual_values[target_lang],
            })
            continue
        entry_source_lang = (entry.get("source_lang") or source_lang).strip()
        entry_target_lang = (entry.get("target_lang") or target_lang).strip()
        if entry_source_lang != source_lang or entry_target_lang != target_lang:
            continue
        source_text_value = (entry.get("source_text") or "").strip()
        translated_text_value = (entry.get("translated_text") or "").strip()
        if not source_text_value or not translated_text_value:
            continue
        candidates.append({
            "source_text": source_text_value,
            "translated_text": translated_text_value,
        })

    cache[cache_key] = candidates
    return candidates


def _build_memory_candidate_bundle(candidates):
    """Build a searchable memory bundle with O(1) exact maps and inverted indexes.

    The previous implementation only cached three exact maps and still scanned every
    candidate for compact/metadata exact hits, token subsequences and trigram filtering.
    With a large memory library that made every translated segment O(N) (and the
    fuzzy phases O(N * similarity_cost)).  All lookups below are index-driven.
    """
    exact_map = {}
    compact_map = {}
    token_map = {}
    exact_entry_map = {}
    compact_entry_map = {}
    token_entry_map = {}
    metadata_map = {}
    metadata_compact_map = {}
    metadata_token_map = {}
    token_index = {}
    trigram_index = {}
    short_entry_indexes = []
    indexed_entries = []

    for position, entry in enumerate(candidates):
        normalized_source = _normalize_match_text(entry["source_text"])
        compact_source = _normalize_memory_lookup_key(entry["source_text"])
        normalized_tokens = _normalize_token_sequence(entry["source_text"])
        metadata_source = _strip_memory_match_metadata(entry["source_text"])
        metadata_compact_source = _normalize_metadata_free_compact_text(entry["source_text"])
        metadata_tokens = _normalize_metadata_free_token_sequence(entry["source_text"])
        trigram_set = set(compact_source[i:i + 3] for i in range(len(compact_source) - 2)) if len(compact_source) >= 3 else set()

        if normalized_source and normalized_source not in exact_map:
            exact_map[normalized_source] = entry["translated_text"]
            exact_entry_map[normalized_source] = position
        if compact_source:
            compact_map.setdefault(compact_source, entry["translated_text"])
            compact_entry_map.setdefault(compact_source, position)
        if normalized_tokens:
            token_map.setdefault(normalized_tokens, entry["translated_text"])
            token_entry_map.setdefault(normalized_tokens, position)
            for token in set(normalized_tokens):
                token_index.setdefault(token, []).append(position)
        if metadata_source:
            metadata_map.setdefault(metadata_source, position)
        if metadata_compact_source:
            metadata_compact_map.setdefault(metadata_compact_source, position)
        if metadata_tokens:
            metadata_token_map.setdefault(metadata_tokens, position)

        if trigram_set:
            for trigram in trigram_set:
                trigram_index.setdefault(trigram, []).append(position)
        else:
            # Short candidates have no trigrams; the old filter never rejected them.
            short_entry_indexes.append(position)

        indexed_entries.append({
            "entry": entry,
            "normalized_source": normalized_source,
            "compact_source": compact_source,
            "normalized_tokens": normalized_tokens,
            "metadata_source": metadata_source,
            "metadata_compact_source": metadata_compact_source,
            "metadata_tokens": metadata_tokens,
            "compact_len": len(compact_source),
            "trigram_set": trigram_set,
        })

    return {
        "entries": candidates,
        "exact_map": exact_map,
        "compact_map": compact_map,
        "token_map": token_map,
        "exact_entry_map": exact_entry_map,
        "compact_entry_map": compact_entry_map,
        "token_entry_map": token_entry_map,
        "metadata_map": metadata_map,
        "metadata_compact_map": metadata_compact_map,
        "metadata_token_map": metadata_token_map,
        "token_index": token_index,
        "trigram_index": trigram_index,
        "short_entry_indexes": short_entry_indexes,
        "indexed_entries": indexed_entries,
    }


def _indexed_entry_positions(bundle, positions):
    entries = bundle.get("indexed_entries", [])
    return [entries[position] for position in positions if 0 <= position < len(entries)]


def _memory_library_signature(db: Session, source_lang: str, target_lang: str,
                              bank: str | None, file_ids: tuple):
    """Cheap DB fingerprint used to validate the process-wide bundle cache."""
    file_parts = []
    if file_ids:
        rows = db.query(KnowledgeFile).filter(KnowledgeFile.id.in_(file_ids)).all()
        by_id = {row.id: row for row in rows}
        for file_id in file_ids:
            row = by_id.get(file_id)
            file_parts.append((
                file_id,
                str(getattr(row, "updated_at", "") or ""),
                str(getattr(row, "file_path", "") or ""),
            ))
    query = db.query(func.count(MemoryBank.id), func.max(MemoryBank.id)).filter(
        MemoryBank.source_lang == source_lang,
        MemoryBank.target_lang == target_lang,
    )
    if bank:
        query = query.filter(MemoryBank.tags == bank)
    bank_count, bank_max_id = query.one()
    return (tuple(file_parts), int(bank_count or 0), bank_max_id)


def _get_memory_candidate_bundle(db: Session, source_lang: str, target_lang: str,
                                 bank: str = None, memory_file_ids=None, memory_file_id: int = None):
    normalized_file_ids = tuple(_normalize_memory_file_ids(memory_file_ids=memory_file_ids, memory_file_id=memory_file_id))
    cache_key = ("memory_bundle", source_lang, target_lang, bank or "", normalized_file_ids)
    cache = _get_memory_candidate_cache()
    if cache_key in cache:
        return cache[cache_key]

    try:
        signature = _memory_library_signature(db, source_lang, target_lang, bank, normalized_file_ids)
    except Exception:
        # Tests and lightweight callers may pass a stub DB; skip global caching there.
        signature = ("uncacheable", time.monotonic_ns())
    global_key = ("bundle", source_lang, target_lang, bank or "", normalized_file_ids, signature)
    bundle = None
    with _memory_bundle_global_lock:
        entry = _memory_bundle_global_cache.get(global_key)
        if entry and time.monotonic() - entry["created"] < _MEMORY_BUNDLE_GLOBAL_TTL_SECONDS:
            entry["created"] = time.monotonic()
            bundle = entry["bundle"]
    if bundle is None:
        bundle = _build_memory_candidate_bundle(
            _collect_memory_candidates(db, source_lang, target_lang, bank=bank, memory_file_ids=normalized_file_ids)
        )
        with _memory_bundle_global_lock:
            now = time.monotonic()
            stale = [key for key, value in _memory_bundle_global_cache.items()
                     if now - value["created"] >= _MEMORY_BUNDLE_GLOBAL_TTL_SECONDS]
            for key in stale:
                _memory_bundle_global_cache.pop(key, None)
            while len(_memory_bundle_global_cache) >= _MEMORY_BUNDLE_GLOBAL_MAX_ENTRIES:
                _memory_bundle_global_cache.pop(next(iter(_memory_bundle_global_cache)))
            _memory_bundle_global_cache[global_key] = {"bundle": bundle, "created": now}

    cache[cache_key] = bundle
    return bundle


def _lookup_memory_exact_match(source_text: str, bundle) -> str | None:
    normalized_source = _normalize_match_text(source_text)
    metadata_source = _strip_memory_match_metadata(source_text)
    if not normalized_source:
        return None

    translated = bundle["exact_map"].get(normalized_source)
    if translated:
        return translated

    compact_source = _normalize_memory_lookup_key(source_text)
    if compact_source:
        position = bundle.get("compact_entry_map", {}).get(compact_source)
        if position is not None:
            indexed_entry = bundle["indexed_entries"][position]
            entry = indexed_entry["entry"]
            applied = _apply_memory_translation_preserving_unmatched(
                source_text,
                entry["source_text"],
                entry["translated_text"],
            )
            _append_memory_match_trace(
                source_text,
                entry["source_text"],
                "compact_exact",
                score=1.0,
                translated_text=applied,
            )
            return applied

    token_source = _normalize_token_sequence(source_text)
    if token_source:
        translated = bundle.get("token_map", {}).get(token_source)
        if translated:
            return translated

    metadata_compact_source = _normalize_metadata_free_compact_text(source_text)
    metadata_token_source = _normalize_metadata_free_token_sequence(source_text)
    metadata_positions = []
    if metadata_source:
        position = bundle.get("metadata_map", {}).get(metadata_source)
        if position is not None:
            metadata_positions.append(position)
    if metadata_compact_source:
        position = bundle.get("metadata_compact_map", {}).get(metadata_compact_source)
        if position is not None:
            metadata_positions.append(position)
    if metadata_token_source:
        position = bundle.get("metadata_token_map", {}).get(metadata_token_source)
        if position is not None:
            metadata_positions.append(position)
    if metadata_positions:
        # The legacy loop returned the first matching entry in insertion order.
        return bundle["indexed_entries"][min(metadata_positions)]["entry"]["translated_text"]

    stripped_source = (source_text or "").strip()
    if compact_source and stripped_source:
        prefix_match = re.match(r"^[\(（\[]?[0-9一二三四五六七八九十]+[\)）\]]?[、.．:：-]*\s*", stripped_source)
        if prefix_match and prefix_match.group(0):
            without_prefix = stripped_source[len(prefix_match.group(0)):].strip()
            if without_prefix:
                translated = bundle["exact_map"].get(_normalize_match_text(without_prefix))
                if translated:
                    return translated
                stripped_compact = _normalize_memory_lookup_key(without_prefix)
                if stripped_compact:
                    translated = bundle["compact_map"].get(stripped_compact)
                    if translated:
                        return f"{prefix_match.group(0)}{translated}" if prefix_match.group(0).strip() else translated

    lines = [line.strip() for line in re.split(r"\n+", source_text or "") if line.strip()]
    if len(lines) > 1:
        translated_lines = []
        for line in lines:
            line_translated = bundle["exact_map"].get(_normalize_match_text(line))
            if not line_translated:
                compact_line = _normalize_memory_lookup_key(line)
                line_translated = bundle["compact_map"].get(compact_line) if compact_line else None
            if not line_translated:
                return None
            translated_lines.append(line_translated)
        return "\n".join(translated_lines)

    return None


def _invalidate_memory_file_cache(memory_file_id: int):
    with _memory_file_cache_lock:
        stale_keys = [key for key in _memory_file_cache if key[0] == memory_file_id]
        for key in stale_keys:
            _memory_file_cache.pop(key, None)
    _clear_memory_candidate_cache(memory_file_id)


def _append_memory_entry_to_excel(memory_file: KnowledgeFile, source_text: str, translated_text: str,
                                  source_lang: str, target_lang: str):
    from openpyxl import load_workbook

    workbook = load_workbook(memory_file.file_path)
    worksheet = workbook.active

    headers = []
    if worksheet.max_row >= 1 and worksheet.max_column >= 1:
        headers = [worksheet.cell(row=1, column=index).value for index in range(1, worksheet.max_column + 1)]
        headers = [str(header).strip() if header is not None else "" for header in headers]

    if not any(headers):
        headers = ["source_text", "translated_text"]
        for index, header in enumerate(headers, start=1):
            worksheet.cell(row=1, column=index).value = header

    columns = _resolve_memory_file_columns(headers, fallback_second_column=2)
    source_column = columns["source_column"]
    translated_column = columns["translated_column"]
    source_lang_column = columns["source_lang_column"]
    target_lang_column = columns["target_lang_column"]
    source_value, translated_value = _memory_entry_values_by_column(
        source_text,
        translated_text,
        source_lang,
        target_lang,
        columns["source_header_lang"],
        columns["translated_header_lang"],
    )

    next_row = worksheet.max_row + 1 if worksheet.max_row else 2
    worksheet.cell(row=next_row, column=source_column).value = source_value
    worksheet.cell(row=next_row, column=translated_column).value = translated_value
    if source_lang_column:
        worksheet.cell(row=next_row, column=source_lang_column).value = source_lang
    if target_lang_column:
        worksheet.cell(row=next_row, column=target_lang_column).value = target_lang

    workbook.save(memory_file.file_path)
    workbook.close()


def _append_memory_entry_to_delimited_file(memory_file: KnowledgeFile, source_text: str, translated_text: str,
                                          source_lang: str, target_lang: str):
    encoding = _detect_text_encoding(memory_file.file_path)
    with open(memory_file.file_path, "r", encoding=encoding, newline="") as existing_file:
        content = existing_file.read()

    sample = content[:2048]
    delimiter = "\t" if str(memory_file.file_type or "").lower() == "tsv" else None
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(sample or "zh-CN,en-US\n", delimiters=",\t;|").delimiter
        except Exception:
            delimiter = ","

    rows = list(csv.reader(io.StringIO(content), delimiter=delimiter)) if content else []
    headers = rows[0] if rows else []
    if not headers:
        headers = ["source_text", "translated_text"]
        rows = [headers]

    columns = _resolve_memory_file_columns(headers, fallback_second_column=2)
    source_value, translated_value = _memory_entry_values_by_column(
        source_text,
        translated_text,
        source_lang,
        target_lang,
        columns["source_header_lang"],
        columns["translated_header_lang"],
    )

    max_columns = max(
        len(headers),
        columns["source_column"] or 0,
        columns["translated_column"] or 0,
        columns["source_lang_column"] or 0,
        columns["target_lang_column"] or 0,
    )
    while len(headers) < max_columns:
        headers.append("")
    rows[0] = headers

    new_row = [""] * max_columns
    new_row[(columns["source_column"] or 1) - 1] = source_value
    new_row[(columns["translated_column"] or 2) - 1] = translated_value
    if columns["source_lang_column"]:
        new_row[columns["source_lang_column"] - 1] = source_lang
    if columns["target_lang_column"]:
        new_row[columns["target_lang_column"] - 1] = target_lang
    rows.append(new_row)

    output = io.StringIO()
    writer = csv.writer(output, delimiter=delimiter, lineterminator="\n")
    writer.writerows(rows)
    with open(memory_file.file_path, "w", encoding=encoding, newline="") as existing_file:
        existing_file.write(output.getvalue())


def _search_memory_file(db: Session, memory_file_id: int, source_text: str, source_lang: str, target_lang: str,
                        threshold: float = 0.8, preserve_sentence_unmatched: bool = True):
    if not memory_file_id:
        return None
    candidates = _get_memory_file_candidates(db, memory_file_id, source_lang, target_lang)
    return _match_memory_candidates(source_text, candidates, threshold=threshold, preserve_sentence_unmatched=preserve_sentence_unmatched)


def _collect_memory_candidates(db: Session, source_lang: str, target_lang: str,
                               bank: str = None, memory_file_ids=None, memory_file_id: int = None):
    normalized_file_ids = tuple(_normalize_memory_file_ids(memory_file_ids=memory_file_ids, memory_file_id=memory_file_id))
    cache_key = ("memory_candidates", source_lang, target_lang, bank or "", normalized_file_ids)
    cache = _get_memory_candidate_cache()
    if cache_key in cache:
        return cache[cache_key]

    candidates = []
    seen = set()

    for selected_memory_file_id in normalized_file_ids:
        for entry in _get_memory_file_candidates(db, selected_memory_file_id, source_lang, target_lang):
            source_text_value = (entry.get("source_text") or "").strip()
            translated_text_value = (entry.get("translated_text") or "").strip()
            dedupe_key = (source_text_value, translated_text_value)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            candidates.append({
                "source_text": source_text_value,
                "translated_text": translated_text_value,
            })

    query = db.query(MemoryBank).filter(
        MemoryBank.source_lang == source_lang,
        MemoryBank.target_lang == target_lang,
    )
    if bank:
        query = query.filter(MemoryBank.tags == bank)

    for entry in query.all():
        source_text_value = (entry.source_text or "").strip()
        translated_text_value = (entry.translated_text or "").strip()
        if not source_text_value or not translated_text_value:
            continue
        dedupe_key = (source_text_value, translated_text_value)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        candidates.append({
            "source_text": source_text_value,
            "translated_text": translated_text_value,
        })

    cache[cache_key] = candidates
    return candidates


def _find_memory_glossary(source_text: str, candidates, max_entries: int = 20):
    glossary = []
    selected_token_sequences = []
    normalized_source = (source_text or "").strip()
    if not normalized_source:
        return glossary

    compact_source = _normalize_memory_lookup_key(source_text)
    normalized_source = (source_text or "").strip()
    # Only terms that actually occur in the source can contribute. Sorting every
    # memory entry here used to cost O(N log N) expensive similarity computations.
    relevant_candidates = []
    for item in candidates:
        source_term = item.get("source_text") or ""
        if not source_term:
            continue
        normalized_term = _normalize_match_text(source_term)
        compact_term = _normalize_memory_lookup_key(source_term)
        if (
            normalized_term in normalized_source
            or (compact_term and compact_term in compact_source)
            or (len(source_term) >= 2 and (
                source_term in source_text
                or _contains_candidate_tokens(source_text, source_term)
            ))
        ):
            relevant_candidates.append(item)
    ranked_candidates = sorted(
        relevant_candidates,
        key=lambda item: _memory_candidate_priority(source_text, item["source_text"]),
        reverse=True,
    )
    for entry in ranked_candidates:
        source_term = entry["source_text"]
        translated_term = entry["translated_text"]
        normalized_term = _normalize_match_text(source_term)
        compact_term = _normalize_memory_lookup_key(source_term)
        term_tokens = _normalize_token_sequence(source_term)
        if normalized_term == normalized_source or (compact_term and compact_term == compact_source):
            return [{"source_text": source_term, "translated_text": translated_term, "full_match": True}]
        if len(source_term) >= 2 and (
            source_term in source_text
            or normalized_term in normalized_source
            or (compact_term and compact_term in compact_source)
            or _contains_candidate_tokens(source_text, source_term)
        ):
            if term_tokens and any(_token_sequence_contains(selected_tokens, term_tokens) for selected_tokens in selected_token_sequences):
                continue
            glossary.append({"source_text": source_term, "translated_text": translated_term, "full_match": False})
            if term_tokens:
                selected_token_sequences.append(term_tokens)
        if len(glossary) >= max_entries:
            break
    return glossary


def _apply_memory_glossary(source_text: str, glossary):
    translated = source_text
    replaced = False
    for entry in sorted(
        glossary,
        key=lambda item: (len(_normalize_token_sequence(item["source_text"])), len(_normalize_memory_lookup_key(item["source_text"]))),
        reverse=True,
    ):
        source_term = entry["source_text"]
        translated_term = entry["translated_text"]
        if source_term and source_term in translated:
            translated = translated.replace(source_term, translated_term)
            replaced = True
            continue
        replaced_text = _apply_memory_translation_by_tokens(translated, source_term, translated_term)
        if replaced_text != translated:
            translated = replaced_text
            replaced = True
    return translated, replaced


def _do_translate_raw(text: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> str:
    result = None
    if engine == "hybrid":
        hybrid_result, _, _ = _translate_hybrid_with_memory_fill(
            text,
            model,
            source_lang,
            target_lang,
            db,
            bank=_get_memory_bank(),
            memory_file_ids=_get_memory_file_ids(),
        )
        if hybrid_result is not None:
            return hybrid_result

    if engine in ["memory", "hybrid"]:
        r, hit = translate_with_memory(
            text,
            source_lang,
            target_lang,
            db,
            bank=_get_memory_bank(),
            memory_file_ids=_get_memory_file_ids(),
            allow_partial=engine == "memory",
        )
        if hit:
            result = r
            _record_qualified_memory_usage(text)
    if engine in ["ai", "hybrid"] and not result:
        ai_error = None
        used_ai = False
        try:
            result = translate_with_ai(text, model, source_lang, target_lang)
            used_ai = True
        except HTTPException as exc:
            ai_error = exc
            if engine == "hybrid":
                fallback_result, fallback_hit = translate_with_memory(
                    text,
                    source_lang,
                    target_lang,
                    db,
                    bank=_get_memory_bank(),
                    memory_file_ids=_get_memory_file_ids(),
                    allow_partial=True,
                )
                if fallback_hit:
                    result = fallback_result
                    _record_qualified_memory_usage(text)
            if not result:
                raise ai_error
        if result == text:
            _record_passthrough_usage(text)
        elif result and used_ai:
            _record_translation_usage("ai", text)
    if not result:
        if engine == "memory":
            _record_passthrough_usage(text)
            return text
        raise HTTPException(status_code=500, detail="翻译失败")
    return result


def _do_translate(text: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> str:
    translated = _do_translate_raw(text, engine, model, source_lang, target_lang, db)
    return localize_chinese_enumeration(text, translated, target_lang)


# A block/inline-aware translation engine.
#
# A generic XML DOM only exposes "element + text node". Translating every text
# node in isolation splits one sentence into fragments around inline tags, which
# is what produced scrambled DITA/XLF output. Instead, a whole block is flattened
# into one translatable string where inline markup becomes positional tokens
# ([[T0]]text[[/T0]] / [[S0]]), the full segment is translated once, and the markup
# is rebuilt from the tokens. This mirrors how CAT tools use XLIFF inline tags.
_SEGMENT_TOKEN_RE = re.compile(r"\[\[\s*(/?)\s*([TS])\s*(\d+)\s*\]\]")

# DITA inline elements that stay inside the sentence; their text is translated
# while the markup is preserved by positional tokens.
DITA_INLINE_ELEMENTS = {
    "b", "i", "u", "em", "strong", "sup", "sub", "tt", "ph", "term",
    "cite", "q", "keyword", "wintitle", "uicontrol", "menucascade", "shortcut",
    "xref", "link", "image", "state", "fn", "abbreviated-form", "boolean",
    "text", "synph", "delim", "sep", "oper",
}

# Elements preserved verbatim: code, technical tokens and metadata.
DITA_OPAQUE_ELEMENTS = {
    "codeblock", "pre", "screen", "msgblock", "lines", "codeph", "literal",
    "cmdname", "msgnum", "msgph", "filepath", "userinput", "systemoutput",
    "varname", "option", "parmname", "apiname", "kwd", "draft-comment",
    "required-cleanup", "metadata", "indexterm", "indextermref", "object",
    "foreign", "data", "data-about", "sort-as", "author", "source", "publisher",
    "copyyear", "permissions", "critdates", "category", "prodinfo", "brand",
    "keywords",
}


def _strip_segment_tokens(text: str) -> str:
    return _SEGMENT_TOKEN_RE.sub("", text or "").strip()


def _segment_has_text(text: str) -> bool:
    return bool(_strip_segment_tokens(text))


def _shallow_clone_element(node):
    try:
        return node.makeelement(node.tag, dict(node.attrib), nsmap=node.nsmap)
    except TypeError:
        return node.makeelement(node.tag, dict(node.attrib))


def _clone_without_tail(node):
    """Copy a node verbatim but drop its tail.

    The tail text is emitted separately while flattening, so keeping it on the
    clone too would duplicate it in the rebuilt segment.
    """
    clone = deepcopy(node)
    clone.tail = None
    return clone


def _flatten_inline_node(node, parts, tokens, counter, inline_tags, opaque_tags, all_other_inline):
    """Append translated text and open/close tokens for the inline subtree of ``node``."""
    if node.text:
        parts.append(node.text)
    for child in node:
        name = _xml_local_name(child.tag)
        index = counter[0]
        counter[0] += 1
        tokens[index] = child
        is_inline = all_other_inline or name in inline_tags
        if name in opaque_tags or not is_inline or not "".join(child.itertext()).strip():
            parts.append(f"[[S{index}]]")
        else:
            parts.append(f"[[T{index}]]")
            _flatten_inline_node(child, parts, tokens, counter, inline_tags, opaque_tags, all_other_inline)
            parts.append(f"[[/T{index}]]")
        if child.tail:
            parts.append(child.tail)


def _apply_translated_segment(element, translated, tokens):
    """Rebuild ``element`` content from a translated template and its token map."""
    container = element.makeelement("__segment__", {})
    stack = [container]
    used = set()

    def _current():
        return stack[-1]

    def _append_text(raw):
        if not raw:
            return
        current = _current()
        if len(current):
            last = current[-1]
            last.tail = (last.tail or "") + raw
        else:
            current.text = (current.text or "") + raw

    cursor = 0
    for match in _SEGMENT_TOKEN_RE.finditer(translated):
        _append_text(translated[cursor:match.start()])
        cursor = match.end()
        closing, kind, raw_index = match.group(1), match.group(2), int(match.group(3))
        node = tokens.get(raw_index)
        if node is None:
            continue
        if kind == "S":
            if raw_index in used:
                continue
            used.add(raw_index)
            _current().append(_clone_without_tail(node))
            continue
        if closing:
            if len(stack) > 1:
                stack.pop()
            continue
        if raw_index in used:
            continue
        used.add(raw_index)
        rebuilt = _shallow_clone_element(node)
        _current().append(rebuilt)
        stack.append(rebuilt)
    _append_text(translated[cursor:])

    # Never drop inline markup just because the model omitted a token.
    for index, node in tokens.items():
        if index not in used:
            _current().append(_clone_without_tail(node))

    element.text = container.text
    for child in list(element):
        element.remove(child)
    for child in list(container):
        element.append(child)


def _segment_tokens_balanced(translated: str, tokens) -> bool:
    """True when every inline token survives exactly once and opens/closes pair up."""
    if not tokens:
        return True
    opened = set()
    depth = 0
    for match in _SEGMENT_TOKEN_RE.finditer(translated or ""):
        closing, kind, raw_index = match.group(1), match.group(2), int(match.group(3))
        if raw_index not in tokens:
            return False
        if kind == "S":
            if raw_index in opened:
                return False
            opened.add(raw_index)
            continue
        if closing:
            if depth == 0:
                return False
            depth -= 1
        else:
            if raw_index in opened:
                return False
            depth += 1
            opened.add(raw_index)
    return depth == 0 and opened == set(tokens)


def _translate_in_place(node, translate, inline_tags, opaque_tags, all_other_inline, original_parts, translated_parts):
    """Fallback: translate each text/tail node where it sits, never moving markup."""

    def _translate_text(raw: str) -> str:
        stripped = raw.strip()
        if not stripped:
            return raw
        translated = translate(stripped)
        if not translated or not translated.strip():
            return raw
        original_parts.append(stripped)
        translated_parts.append(translated)
        return raw.replace(stripped, translated, 1)

    name = _xml_local_name(node.tag)
    if name in opaque_tags:
        # Opaque content is kept verbatim; its tail is still ordinary prose.
        if node.tail:
            node.tail = _translate_text(node.tail)
        return
    if node.text:
        node.text = _translate_text(node.text)
    for child in node:
        _translate_in_place(
            child, translate, inline_tags, opaque_tags, all_other_inline, original_parts, translated_parts
        )
    if node.tail:
        node.tail = _translate_text(node.tail)


def _translate_structured_content(
    element,
    translate,
    inline_tags,
    opaque_tags,
    all_other_inline,
    original_parts,
    translated_parts,
):
    """Translate block by block, keeping one sentence inside one translation call."""
    for child in list(element):
        name = _xml_local_name(child.tag)
        if name in opaque_tags:
            continue
        if all_other_inline or name in inline_tags:
            continue
        _translate_structured_content(
            child, translate, inline_tags, opaque_tags, all_other_inline, original_parts, translated_parts
        )

    parts = []
    tokens = {}
    counter = [0]
    if element.text:
        parts.append(element.text)
    for child in list(element):
        name = _xml_local_name(child.tag)
        index = counter[0]
        counter[0] += 1
        tokens[index] = child
        is_inline = all_other_inline or name in inline_tags
        if name in opaque_tags or not is_inline or not "".join(child.itertext()).strip():
            parts.append(f"[[S{index}]]")
        else:
            parts.append(f"[[T{index}]]")
            _flatten_inline_node(
                child, parts, tokens, counter, inline_tags, opaque_tags, all_other_inline
            )
            parts.append(f"[[/T{index}]]")
        if child.tail:
            parts.append(child.tail)

    template = "".join(parts)
    if not _segment_has_text(template):
        return
    translated = translate(template)
    if not translated or not translated.strip():
        return
    if not _segment_tokens_balanced(translated, tokens):
        # The model dropped or mangled a positional token. Translating node by node
        # keeps every tag where it was, which beats a structurally wrong sentence.
        _translate_in_place(
            element, translate, inline_tags, opaque_tags, all_other_inline, original_parts, translated_parts
        )
        return
    original_parts.append(_strip_segment_tokens(template))
    translated_parts.append(_strip_segment_tokens(translated))
    _apply_translated_segment(element, translated, tokens)


_DITA_ROOT_ELEMENTS = {
    "topic",
    "concept",
    "task",
    "reference",
    "map",
    "bookmap",
    "glossary",
    "troubleshooting",
    "subjectScheme",
    "learningAssessment",
    "learningOverview",
    "learningContent",
    "learningSummary",
}


ZIP_NAME_DECODE_CANDIDATES = ("utf-8", "gbk", "gb18030", "big5", "shift_jis")


def _convert_office_format(source_path: str, target_ext: str, target_dir: str) -> str:
    return convert_with_soffice(source_path, target_ext, target_dir)


def _office_bytes_to_legacy(content: bytes, ooxml_ext: str, legacy_ext: str) -> bytes:
    return ooxml_bytes_to_legacy(content, ooxml_ext, legacy_ext)


def _write_translation_output(
    path: str, content: bytes, working_ext: str, delivery_ext: str
) -> None:
    """Write a translated office file, converting back to the uploaded format.

    Legacy uploads are translated as OOXML so the formatting-preserving handlers
    apply, then converted back so the delivered file matches the input format.
    """
    if delivery_ext in LEGACY_OFFICE_TO_OOXML:
        content = _office_bytes_to_legacy(content, working_ext, delivery_ext)
    with open(path, "wb") as handle:
        handle.write(content)


def _zip_member_name(zinfo: zipfile.ZipInfo) -> str:
    """Recover the real member name from archives written with legacy encodings.

    ``zipfile`` decodes names without the UTF-8 flag (0x800) as cp437, which
    turns GBK/UTF-8 filenames into mojibake. Re-encoding to cp437 recovers the
    original bytes so they can be decoded with the actual charset.
    """
    name = zinfo.filename or ""
    if zinfo.flag_bits & 0x800:
        return name
    if name.isascii():
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for encoding in ZIP_NAME_DECODE_CANDIDATES:
        try:
            decoded = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if decoded and not decoded.startswith("\ufffd"):
            return decoded
    return name


def _zip_member_kind(zip_name: str, raw: bytes) -> str:
    """Classify an archive member as dita/xliff by extension and root element.

    DITA packages often ship generic ``.xml`` metadata next to real topics, so
    ``.xml`` is only treated as translatable when its root is a DITA element
    (or an XLIFF document). Unrelated XML keeps its original bytes.
    """
    ext = os.path.splitext(zip_name)[1].lower()
    if ext not in XLIFF_TRANSLATION_EXTENSIONS | {".dita", ".ditamap", ".xml"}:
        return ""
    if os.path.basename(zip_name).startswith("._") or zip_name.startswith("__MACOSX/"):
        # AppleDouble resource forks masquerade as real files but hold binary junk.
        return ""
    try:
        root = ET.fromstring(raw)
    except Exception:
        # AppleDouble already filtered above; a broken topic must be reported,
        # otherwise the package would silently ship untranslated content.
        return "dita" if ext in {".dita", ".ditamap"} else ""
    root_name = _xml_local_name(root.tag)
    if root_name == "xliff":
        return "xliff"
    if ext in {".dita", ".ditamap"} or (ext == ".xml" and root_name in _DITA_ROOT_ELEMENTS):
        return "dita"
    return ""


def _translate_zip_member(
    zip_name: str,
    raw: bytes,
    tmpdir: str,
    index: int,
    engine: str,
    model: str,
    source_lang: str,
    target_lang: str,
    db: Session,
):
    """Translate one archive member; returns (content, kind) or (raw, "")."""
    kind = _zip_member_kind(zip_name, raw)
    ext = os.path.splitext(zip_name)[1].lower()
    if not kind:
        return raw, "", [], []

    safe_fpath = os.path.join(tmpdir, f"_member_{index}{ext}")
    try:
        with open(safe_fpath, "wb") as sf:
            sf.write(raw)
        if kind == "dita":
            content, orig, trans = _translate_dita_xml(
                safe_fpath, engine, model, source_lang, target_lang, db
            )
        else:
            content, orig, trans = _translate_xlf_xml(
                safe_fpath, engine, model, source_lang, target_lang, db
            )
    finally:
        if os.path.exists(safe_fpath):
            os.remove(safe_fpath)
    return content, kind, orig, trans


def _translate_zip_archive(
    fpath: str,
    engine: str,
    model: str,
    source_lang: str,
    target_lang: str,
    db: Session,
) -> tuple:
    """Translate a DITA/XLIFF package, preserving folder layout and metadata.

    Folder hierarchy, entry names, timestamps, permissions and image bytes are
    kept verbatim so ``href``/``xref`` targets still resolve after download.
    """
    original_parts = []
    translated_parts = []
    failures = []
    entries = []
    original_members = []

    with zipfile.ZipFile(fpath, "r") as zf, tempfile.TemporaryDirectory() as tmpdir:
        zip_entries = zf.infolist()
        total_entries = max(1, len(zip_entries))
        for index, zinfo in enumerate(zip_entries):
            _check_translation_abort()
            _set_translation_progress("translating", 5 + 90 * index / total_entries)
            member_name = _zip_member_name(zinfo)
            if zinfo.is_dir():
                entries.append((zinfo, member_name, None))
                _set_translation_progress("translating", 5 + 90 * (index + 1) / total_entries)
                continue
            raw = zf.read(zinfo)
            original_members.append((member_name, raw))
            try:
                content, kind, orig, trans = _translate_zip_member(
                    member_name, raw, tmpdir, index,
                    engine, model, source_lang, target_lang, db,
                )
            except Exception as exc:
                # DITA/XLIFF members must not silently ship untranslated.
                failures.append(f"{member_name} ({exc})")
                content = raw
            else:
                if kind:
                    original_parts.extend(orig)
                    translated_parts.extend(trans)
            entries.append((zinfo, member_name, content))
            _set_translation_progress("translating", 5 + 90 * (index + 1) / total_entries)

    if failures:
        raise ValueError("ZIP包中以下 DITA/XLF 文件翻译失败: " + "; ".join(failures))
    if not translated_parts:
        raise ValueError("ZIP包中未找到可翻译的 DITA/XLF 文件")

    if is_dita_package(original_members):
        lookup = dict(zip(original_parts, translated_parts))
        title_values = collect_title_values(original_members)
        title_translations = {}
        pending_titles = []
        for title in title_values:
            translated = lookup.get(title)
            if translated is not None:
                title_translations[title] = translated
            else:
                pending_titles.append(title)
        if pending_titles:
            translated_titles = _translate_text_items(
                pending_titles, engine, model, source_lang, target_lang, db
            )
            for source_title, translated_title in zip(pending_titles, translated_titles):
                title_translations[source_title] = translated_title
                original_parts.append(source_title)
                translated_parts.append(translated_title)

        current_entries = [
            (
                member_name,
                content
                if isinstance(content, bytes)
                else (content.encode("utf-8") if content else b""),
            )
            for _zinfo, member_name, content in entries
        ]
        current_entries, package_originals, package_translations = apply_package_metadata(
            current_entries,
            title_translations,
            source_lang,
            target_lang,
        )
        original_parts.extend(package_originals)
        translated_parts.extend(package_translations)
        current_entries = repair_master_conrefs(current_entries)
        validate_package_entries(current_entries, original_members)
        # Keep already-translated XLF members from the ordinary member pass,
        # while DITA and metadata members use the package-level raw pass.
        translated_by_name = dict(current_entries)
        for zinfo, member_name, content in entries:
            if member_name.lower().endswith((".xlf", ".xliff")):
                translated_by_name[member_name] = (
                    content if isinstance(content, bytes)
                    else (content.encode("utf-8") if content else b"")
                )
        current_entries = list(translated_by_name.items())
        entries = [
            (zinfo, member_name, translated_by_name.get(member_name, content))
            for zinfo, member_name, content in entries
        ]

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as out_zf:
        for zinfo, member_name, content in entries:
            rewritten = _clone_zipinfo(zinfo)
            rewritten.filename = member_name
            # UTF-8 flag keeps the recovered name readable on every platform.
            rewritten.flag_bits |= 0x800
            if content is None:
                out_zf.writestr(rewritten, b"")
            elif isinstance(content, bytes):
                out_zf.writestr(rewritten, content)
            else:
                out_zf.writestr(rewritten, content.encode("utf-8"))
    return out_buf.getvalue(), original_parts, translated_parts


def _translate_dita_xml(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Returns (translated_content, all_original_parts, all_translated_parts)"""
    all_original_parts = []
    all_translated_parts = []

    with open(fpath, "rb") as f:
        raw_str = f.read().decode("utf-8")
    for prefix, uri in re.findall(r'xmlns:(\w+)="([^"]*)"', raw_str):
        if prefix:
            ET_LXML.register_namespace(prefix, uri)

    parser = ET_LXML.XMLParser(remove_blank_text=False, strip_cdata=False)
    tree = ET_LXML.parse(fpath, parser)

    def translate(text: str) -> str:
        _check_translation_abort()
        _touch_translation_progress()
        return _do_translate(text, engine, model, source_lang, target_lang, db)

    _translate_structured_content(
        tree.getroot(),
        translate,
        DITA_INLINE_ELEMENTS,
        DITA_OPAQUE_ELEMENTS,
        False,
        all_original_parts,
        all_translated_parts,
    )

    doctype = tree.docinfo.doctype
    result_bytes = ET_LXML.tostring(
        tree,
        xml_declaration=True,
        encoding="UTF-8",
        doctype=doctype,
        pretty_print=False,
    )
    return result_bytes.decode("utf-8"), all_original_parts, all_translated_parts


XLIFF_NAMESPACE_12 = "urn:oasis:names:tc:xliff:document:1.2"
XLIFF_NAMESPACE_20 = "urn:oasis:names:tc:xliff:document:2.0"
XLIFF_NAMESPACES = (XLIFF_NAMESPACE_12, XLIFF_NAMESPACE_20)
# Placeholder/code inline tags carry no translatable prose; their tails do.
XLIFF_PLACEHOLDER_TAGS = {"ph", "bpt", "ept", "it", "x", "sc", "ec", "sm", "em", "pc"}
# Inline markup whose enclosed text is still prose and must be translated.
XLIFF_INLINE_ELEMENTS = {"g", "mrk", "sub", "sup", "bpt", "ept", "it"}


def _xml_local_name(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _detect_xliff_namespace(root) -> str | None:
    tag = getattr(root, "tag", "")
    if isinstance(tag, str) and tag.startswith("{"):
        namespace = tag[1:].split("}", 1)[0]
        if namespace in XLIFF_NAMESPACES:
            return namespace
        return None
    if isinstance(tag, str) and _xml_local_name(tag) == "xliff":
        # Some tools export XLIFF without xmlns (e.g. PTC megalink). Those
        # elements genuinely live in no namespace, so return "" to match them.
        return ""
    version = str(root.get("version") or "").strip()
    if version.startswith("2"):
        return XLIFF_NAMESPACE_20
    if version.startswith("1"):
        return XLIFF_NAMESPACE_12
    return None


def _xliff_is_20(root, namespace: str) -> bool:
    """XLIFF 2.0 uses <segment>; unqualified roots lose the namespace hint."""
    version = str(root.get("version") or "").strip()
    if version.startswith("2"):
        return True
    if version.startswith("1"):
        return False
    return any(_xml_local_name(el.tag) == "segment" for el in root.iter())


def _translate_xlf_xml(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Translate one XLIFF segment per call so inline tags keep their position."""
    all_original_parts = []
    all_translated_parts = []

    parser = ET_LXML.XMLParser(remove_blank_text=False, strip_cdata=False)
    tree = ET_LXML.parse(fpath, parser)
    root_xliff = tree.getroot()
    xliff_ns = _detect_xliff_namespace(root_xliff)
    if xliff_ns is None:
        raise ValueError("无法识别 XLIFF 命名空间，请确认文件为 XLIFF 1.2 或 2.0 格式")

    def tag(name: str) -> str:
        return f"{{{xliff_ns}}}{name}" if xliff_ns else name

    def translate_text(text: str) -> str:
        _check_translation_abort()
        _touch_translation_progress()
        return _do_translate(text, engine, model, source_lang, target_lang, db)

    if _xliff_is_20(root_xliff, xliff_ns):
        segment_source_pairs = []
        for segment in root_xliff.iter(tag("segment")):
            source_el = segment.find(tag("source"))
            if source_el is not None:
                segment_source_pairs.append((segment, source_el))
    else:
        segment_source_pairs = []
        for trans_unit in root_xliff.iter(tag("trans-unit")):
            source_el = trans_unit.find(tag("source"))
            if source_el is not None:
                segment_source_pairs.append((trans_unit, source_el))

    if not segment_source_pairs:
        raise ValueError("未在文件中找到可翻译的 XLIFF trans-unit/segment，请确认文件为 XLIFF 1.2 或 2.0 格式")

    for container, source_el in segment_source_pairs:
        source_text = "".join(source_el.itertext()).strip()
        if not source_text:
            continue
        existing_target = container.find(tag("target"))
        if existing_target is not None:
            existing_translation = "".join(existing_target.itertext()).strip()
            if existing_translation:
                # A segment that already carries a translation is left untouched,
                # so re-running XLF translation never overwrites human output.
                all_original_parts.append(source_text)
                all_translated_parts.append(existing_translation)
                continue
        target_holder = source_el.makeelement(tag("target"), {"state": "translated"})
        target_holder.text = source_el.text
        for child in source_el:
            target_holder.append(deepcopy(child))
        _translate_structured_content(
            target_holder,
            translate_text,
            XLIFF_INLINE_ELEMENTS,
            XLIFF_PLACEHOLDER_TAGS,
            True,
            all_original_parts,
            all_translated_parts,
        )
        if existing_target is not None:
            container.replace(existing_target, target_holder)
        else:
            source_el.addnext(target_holder)

    if not all_translated_parts:
        raise ValueError("XLF 文件中没有可翻译文本")

    doctype = tree.docinfo.doctype
    tostring_kwargs = {
        "xml_declaration": True,
        "encoding": "UTF-8",
        "pretty_print": False,
    }
    if doctype:
        tostring_kwargs["doctype"] = doctype
    result_bytes = ET_LXML.tostring(tree, **tostring_kwargs)
    return result_bytes.decode("utf-8"), all_original_parts, all_translated_parts


def _translate_idml(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Translate IDML (InDesign Markup Language) preserving formatting."""
    IDML_NS = "http://ns.adobe.com/AdobeInDesign/idml/1.0/packaging"
    ET_LXML.register_namespace("idPkg", IDML_NS)

    archive_entries = []

    all_original = []
    all_translated = []
    texts_to_translate = []
    content_targets = []
    modified_entries = {}

    def _is_meaningful_text(text: str) -> bool:
        stripped = text.strip()
        if not stripped:
            return False
        cleaned = re.sub(r'[\d\s.,;:!?\-+*/=()\[\]{}<>@#$%^&|\\/\'"]+', '', stripped)
        if len(cleaned) < 2:
            return False
        return True

    with zipfile.ZipFile(fpath, 'r') as z_in:
        for zinfo in z_in.infolist():
            name = zinfo.filename
            raw = z_in.read(zinfo)
            archive_entries.append((_clone_zipinfo(zinfo), raw, name))
            if not name.endswith(".xml"):
                continue
            try:
                root = ET_LXML.fromstring(raw)
            except Exception:
                continue

            try:
                content_elems = root.xpath("//*[local-name()='Content']")
            except Exception:
                continue

            has_text = False
            for elem in content_elems:
                if isinstance(elem, ET_LXML._Element) and elem.text and _is_meaningful_text(elem.text):
                    texts_to_translate.append(elem.text.strip())
                    content_targets.append(elem)
                    has_text = True
            if has_text:
                modified_entries[name] = root

    if not texts_to_translate:
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, 'w', zipfile.ZIP_DEFLATED) as z_out:
            for output_info, raw, name in archive_entries:
                if name == "mimetype":
                    output_info.compress_type = zipfile.ZIP_STORED
                z_out.writestr(output_info, raw)
        out_buf.seek(0)
        return out_buf.read(), [], []

    translated_parts = _translate_text_items(texts_to_translate, engine, model, source_lang, target_lang, db)
    while len(translated_parts) < len(texts_to_translate):
        translated_parts.append(texts_to_translate[len(translated_parts)])
    for text_idx, translated in enumerate(translated_parts):
        all_original.append(texts_to_translate[text_idx])
        all_translated.append(translated)
        content_targets[text_idx].text = translated

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, 'w', zipfile.ZIP_DEFLATED) as z_out:
        for output_info, raw, name in archive_entries:
            if name in modified_entries:
                raw = ET_LXML.tostring(modified_entries[name], xml_declaration=True, encoding="UTF-8", pretty_print=False)
            if name == "mimetype":
                output_info.compress_type = zipfile.ZIP_STORED
            z_out.writestr(output_info, raw)
    out_buf.seek(0)

    return out_buf.read(), all_original, all_translated


def _translate_pptx_xml(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Returns (translated_bytes, all_original_parts, all_translated_parts)"""
    PPTX_NS = {
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
        "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    }
    DRAWING_NS = PPTX_NS["a"]
    CHART_NS = PPTX_NS["c"]

    for prefix, uri in PPTX_NS.items():
        ET_LXML.register_namespace(prefix, uri)

    in_buf = io.BytesIO()
    with open(fpath, "rb") as f:
        in_buf.write(f.read())
    in_buf.seek(0)

    pptx_original = []
    pptx_translated = []
    texts_to_translate = []
    xml_roots = {}
    text_targets = []

    def is_translatable_pptx_xml(name: str) -> bool:
        return (
            name.startswith("ppt/slides/slide")
            or name.startswith("ppt/notesSlides/notesSlide")
            or name.startswith("ppt/slideMasters/slideMaster")
            or name.startswith("ppt/slideLayouts/slideLayout")
            or name.startswith("ppt/notesMasters/notesMaster")
            or name.startswith("ppt/handoutMasters/handoutMaster")
            or name.startswith("ppt/diagrams/data")
            or name.startswith("ppt/diagrams/drawing")
            or name.startswith("ppt/charts/chart")
        )

    def collect_text_target(elem):
        if elem.text and elem.text.strip():
            stripped = elem.text.strip()
            if _text_matches_source_language(stripped, source_lang):
                texts_to_translate.append(stripped)
                text_targets.append((elem, stripped))

    def preserve_short_fragment(text: str) -> str | None:
        if (source_lang or "").lower() != "zh":
            return None
        compact = _normalize_memory_lookup_key(text)
        chinese_chars = re.findall(r"[\u4e00-\u9fff]", text or "")
        if len(chinese_chars) != 1 or compact != chinese_chars[0]:
            return None

        result, hit = translate_with_memory(
            text,
            source_lang,
            target_lang,
            db,
            bank=_get_memory_bank(),
            memory_file_ids=_get_memory_file_ids(),
            allow_partial=False,
        )
        if hit:
            _record_qualified_memory_usage(text)
        return result if hit else text

    with zipfile.ZipFile(in_buf, 'r') as z_in:
        for zinfo in z_in.infolist():
            name = zinfo.filename
            if not name.endswith(".xml") or "/_rels/" in name:
                continue
            if not is_translatable_pptx_xml(name):
                continue

            raw = z_in.read(zinfo)
            root = ET_LXML.fromstring(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
            xml_roots[name] = root
            for t_elem in root.iter(f"{{{DRAWING_NS}}}t"):
                collect_text_target(t_elem)
            if name.startswith("ppt/charts/chart"):
                for v_elem in root.iter(f"{{{CHART_NS}}}v"):
                    collect_text_target(v_elem)

    if texts_to_translate:
        translated_parts = [None] * len(texts_to_translate)
        pending_texts = []
        pending_indexes = []
        for index, text in enumerate(texts_to_translate):
            preserved = preserve_short_fragment(text)
            if preserved is None:
                pending_texts.append(text)
                pending_indexes.append(index)
            else:
                translated_parts[index] = preserved

        if pending_texts:
            pending_translations = _translate_text_items(pending_texts, engine, model, source_lang, target_lang, db)
            for pending_index, translated in zip(pending_indexes, pending_translations):
                translated_parts[pending_index] = translated

        for i, (t_elem, original_text) in enumerate(text_targets):
            if i < len(translated_parts):
                translated = translated_parts[i] or original_text
                pptx_original.append(texts_to_translate[i])
                pptx_translated.append(translated)
                t_elem.text = (t_elem.text or original_text).replace(original_text, translated, 1)
                run = t_elem.getparent()
                if run is not None:
                    run_properties = run.find(f"{{{DRAWING_NS}}}rPr")
                    if run_properties is not None and run_properties.get("sz"):
                        try:
                            run_properties.set("sz", str(max(100, int(run_properties.get("sz")) - 100)))
                        except ValueError:
                            pass

    out_buf = io.BytesIO()
    in_buf.seek(0)
    with zipfile.ZipFile(in_buf, 'r') as z_in:
        with zipfile.ZipFile(out_buf, 'w', zipfile.ZIP_DEFLATED) as z_out:
            for zinfo in z_in.infolist():
                raw = z_in.read(zinfo)
                name = zinfo.filename
                if name in xml_roots:
                    raw = ET_LXML.tostring(xml_roots[name], xml_declaration=True, encoding="UTF-8", pretty_print=False)
                z_out.writestr(zinfo, raw)
    out_buf.seek(0)

    return out_buf.read(), pptx_original, pptx_translated


def _apply_translated_text_to_docx_paragraph(para, translated: str):
    runs = para.runs
    if not runs:
        return
    from docx.shared import Pt

    original_sizes = [run.font.size or para.style.font.size or Pt(11) for run in runs]

    def apply_size(run, index):
        size = original_sizes[min(index, len(original_sizes) - 1)]
        run.font.size = Pt(max(1, size.pt - 1))

    if len(runs) == 1:
        runs[0].text = translated
        apply_size(runs[0], 0)
        return

    total_orig = sum(len(r.text or "") for r in runs)
    if total_orig == 0:
        runs[0].text = translated
        apply_size(runs[0], 0)
        for r in runs[1:]:
            r.text = ""
            apply_size(r, 0)
        return

    pos = 0
    for r in runs:
        orig_len = len(r.text or "")
        chunk_len = max(1, int(len(translated) * orig_len / total_orig))
        chunk = translated[pos:pos + chunk_len]
        r.text = chunk
        apply_size(r, runs.index(r))
        pos += chunk_len
    if pos < len(translated):
        runs[-1].text += translated[pos:]
    apply_size(runs[-1], len(runs) - 1)


def _collect_docx_container_paragraphs(container, paragraphs_to_translate):
    for para in getattr(container, "paragraphs", []):
        full_text = para.text
        if full_text.strip():
            paragraphs_to_translate.append(para)

    for table in getattr(container, "tables", []):
        for row in table.rows:
            for cell in row.cells:
                _collect_docx_container_paragraphs(cell, paragraphs_to_translate)


_DOCX_HEADER_FOOTER_PART_RE = re.compile(r"/word/(header|footer)\d*\.xml$")
_DOCX_BODY_PART_RE = re.compile(r"/word/document\.xml$")
_DOCX_PAGE_NUMBER_ONLY_RE = re.compile(r"^[0-9IVXLCDMivxlcdm\s\-./]+$")


def _docx_xml_paragraph_entries(part_name, paragraphs):
    """Filter paragraphs worth translating into (part_name, para, text_nodes, text)."""
    for para in paragraphs:
        text_nodes = list(para.iter(f"{_WORD_NS}t"))
        if not text_nodes:
            continue
        text = "".join(node.text or "" for node in text_nodes)
        if not text.strip():
            continue
        # PAGE/NUMPAGES fields and page numbers are not translatable content.
        if any(True for _ in para.iter(f"{_WORD_NS}instrText")) or any(True for _ in para.iter(f"{_WORD_NS}fldChar")):
            continue
        if _DOCX_PAGE_NUMBER_ONLY_RE.fullmatch(text.strip()):
            continue
        yield part_name, para, text_nodes, text


def _docx_parts_matching(doc, part_re):
    for part in doc.part.package.parts:
        part_name = str(getattr(part, "partname", "") or "")
        if not part_re.search(part_name):
            continue
        element = getattr(part, "element", None)
        if element is not None:
            yield part_name, element


def _docx_header_footer_xml_paragraphs(doc):
    """Yield header/footer paragraphs, including text boxes missed by python-docx."""
    for part_name, element in _docx_parts_matching(doc, _DOCX_HEADER_FOOTER_PART_RE):
        yield from _docx_xml_paragraph_entries(part_name, element.iter(f"{_WORD_NS}p"))


def _docx_body_textbox_xml_paragraphs(doc):
    """Yield body text-box paragraphs (including those inside table cells).

    ``python-docx`` does not expose text-box paragraphs through its ``paragraphs``
    or ``tables`` API. Both legacy VML (``w:pict``) and DrawingML (``w:drawing``)
    text boxes keep their content in ``w:txbxContent``, so one scan covers both.
    Ordinary body paragraphs are skipped: they are collected from the document
    model and are already translated separately.
    """
    seen = set()
    for part_name, element in _docx_parts_matching(doc, _DOCX_BODY_PART_RE):
        for textbox in element.iter(f"{_WORD_NS}txbxContent"):
            for entry in _docx_xml_paragraph_entries(part_name, textbox.iter(f"{_WORD_NS}p")):
                key = id(entry[1])
                if key in seen:
                    continue
                seen.add(key)
                yield entry


def _apply_translated_text_to_docx_xml_paragraph(text_nodes, translated: str):
    if not text_nodes:
        return
    text_nodes[0].text = translated
    for node in text_nodes[1:]:
        node.text = ""


def _translate_docx(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Translate DOCX preserving formatting (paragraphs, runs, tables, headers, footers)."""
    from docx import Document

    doc = Document(fpath)
    all_original = []
    all_translated = []

    paragraphs_to_translate = []
    seen_story_parts = set()

    def add_container(container):
        part_name = str(getattr(getattr(container, "part", None), "partname", ""))
        if part_name and part_name in seen_story_parts:
            return
        if part_name:
            seen_story_parts.add(part_name)
        _collect_docx_container_paragraphs(container, paragraphs_to_translate)

    add_container(doc)
    for section in doc.sections:
        for container in [
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        ]:
            add_container(container)

    known_translations = {}
    texts = [p.text for p in paragraphs_to_translate]
    if texts:
        translated_texts = _translate_text_items(texts, engine, model, source_lang, target_lang, db)
        for i, para in enumerate(paragraphs_to_translate):
            if i < len(translated_texts):
                translated = translated_texts[i]
                all_original.append(texts[i])
                all_translated.append(translated)
                known_translations[texts[i]] = translated
                _apply_translated_text_to_docx_paragraph(para, translated)

    # Text boxes are not exposed by python-docx's paragraph API. Translate them
    # from the raw XML so no visible text in the body, tables, headers or footers
    # is missed. Header/footer paragraphs already went through the document model
    # above, so skip them here: applying a translation twice would produce
    # "EN:EN:..." values.
    translated_paragraph_ids = {id(paragraph._p) for paragraph in paragraphs_to_translate}
    xml_entries = [
        entry
        for entry in _docx_header_footer_xml_paragraphs(doc)
        if id(entry[1]) not in translated_paragraph_ids
    ]
    xml_entries.extend(_docx_body_textbox_xml_paragraphs(doc))
    missing_texts = []
    seen_missing = set()
    for _, _, _, text in xml_entries:
        if text not in known_translations and text not in seen_missing:
            seen_missing.add(text)
            missing_texts.append(text)
    missing_translations = {}
    if missing_texts:
        translated_missing = _translate_text_items(missing_texts, engine, model, source_lang, target_lang, db)
        missing_translations = dict(zip(missing_texts, translated_missing))
        known_translations.update(missing_translations)

    for part_name, _, text_nodes, text in xml_entries:
        translated = known_translations.get(text, text)
        _apply_translated_text_to_docx_xml_paragraph(text_nodes, translated)
        all_original.append(text)
        all_translated.append(translated)

    _localize_docx_numbering(doc, target_lang)
    out_buf = io.BytesIO()
    doc.save(out_buf)
    out_buf.seek(0)
    return out_buf.read(), all_original, all_translated


def _docx_bilingual_text_entries(doc):
    """Yield (paragraph, text_nodes, text) for every paragraph that should be bilingual.

    Covers body paragraphs, table-cell paragraphs, text boxes and header/footer
    paragraphs. Text-box entries are de-duplicated so nested shapes are not
    translated twice.
    """
    from docx.oxml.ns import qn

    entries = []
    seen = set()

    for part_name, element in _docx_parts_matching(doc, re.compile(r"/word/(document|header\d*|footer\d*)\.xml$")):
        for para in element.iter(f"{_WORD_NS}p"):
            key = id(para)
            if key in seen:
                continue
            text_nodes = _docx_paragraph_text_nodes(para)
            if not text_nodes:
                continue
            text = "".join(node.text or "" for node in text_nodes)
            if not text.strip():
                continue
            if _DOCX_PAGE_NUMBER_ONLY_RE.fullmatch(text.strip()):
                continue
            seen.add(key)
            entries.append((para, text_nodes, text))
    return entries


def _docx_bilingual_lookup_key(text: str) -> str:
    """Key used to match a paragraph against stored bilingual pairs."""
    return re.sub(r"\s+", "", str(text or ""))


def _insert_bilingual_paragraphs(doc, translation_map: dict, order: str = "source"):
    """Insert a translated clone next to every translated paragraph.

    Works on body paragraphs, table cells, text boxes and header/footer parts so
    Word headers and footers are bilingual as well.
    """
    from copy import deepcopy

    # Paragraph text drops <w:tab>/<w:br> elements, while stored pairs keep them as
    # whitespace. Match on a whitespace-free key so tab-separated text still pairs.
    compact_map = {}
    for original, translated in translation_map.items():
        if not str(original).strip():
            continue
        compact_map.setdefault(_docx_bilingual_lookup_key(original), translated)

    def lookup(text: str) -> str:
        translated = translation_map.get(text)
        if translated:
            return translated
        return compact_map.get(_docx_bilingual_lookup_key(text), "")

    first_is_source = _normalize_bilingual_order(order) == "source"
    for para, _, text in _docx_bilingual_text_entries(doc):
        translated = lookup(text).strip()
        if not translated or translated == text:
            continue
        clone = deepcopy(para)
        # A field-based paragraph (e.g. "Page X of Y") keeps its fields on the
        # original line; the clone must not duplicate PAGE/NUMPAGES results.
        _strip_docx_fields(clone)
        # Drop embedded drawings/pictures so images are not duplicated in the
        # translation line (the original paragraph keeps them).
        for tag in (f"{_WORD_NS}drawing", f"{_WORD_NS}pict", f"{_WORD_NS}object"):
            for el in list(clone.iter(tag)):
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
        _apply_text_to_docx_element_preserving_format(clone, translated)
        if first_is_source:
            # Numbering belongs to the original line, so the pair keeps one number.
            _strip_docx_numbering(clone)
            para.addnext(clone)
        else:
            # Translation comes first: move the number onto it so it still renders
            # once and stays aligned with the first line of the pair.
            _strip_docx_numbering(para)
            para.addprevious(clone)


def _build_bilingual_docx(
    source_path: str,
    translation_map: dict,
    order: str = "source",
    target_lang: str = "",
) -> bytes:
    """Build a DOCX where each original paragraph is followed by its translation.

    Covers body paragraphs, table cells, text boxes and header/footer paragraphs.
    Reuses translations produced by ``_translate_docx`` (no extra AI calls).
    Images and drawings are not duplicated in the inserted translation line.
    """
    from docx import Document

    doc = Document(source_path)
    _insert_bilingual_paragraphs(doc, translation_map, order)
    _localize_docx_numbering(doc, target_lang)
    out_buf = io.BytesIO()
    doc.save(out_buf)
    out_buf.seek(0)
    return out_buf.read()


_XLSX_INLINE_RPR_RE = re.compile(
    r"(<(?:[A-Za-z_][\w.-]*:)?rPr\b[^>]*>)(.*?)(</(?:[A-Za-z_][\w.-]*:)?rPr>)",
    re.DOTALL,
)


def _sanitize_xlsx_inline_font_xml(raw: bytes):
    """Convert WPS-style <name val=.../> inside rich-text rPr to OOXML <rFont>.

    openpyxl's InlineFont does not accept a `name` attribute, so files produced by
    WPS that put font names inside sharedStrings/worksheet inline text fail to load.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False, raw
    if "<rPr" not in text or "<name" not in text:
        return False, raw

    def replace_block(match):
        block = match.group(2)
        block = re.sub(r"<(name)(?=[\s/>])", "<rFont", block)
        block = re.sub(r"</name\s*>", "</rFont>", block)
        return match.group(1) + block + match.group(3)

    cleaned = _XLSX_INLINE_RPR_RE.sub(replace_block, text)
    if cleaned == text:
        return False, raw
    return True, cleaned.encode("utf-8")


def _load_xlsx_workbook_compat(fpath: str):
    """Load a workbook, transparently repairing WPS inline-font markup."""
    from openpyxl import load_workbook

    try:
        return load_workbook(fpath)
    except TypeError as exc:
        message = str(exc)
        if "InlineFont" not in message or "name" not in message:
            raise

    repaired = io.BytesIO()
    changed = False
    with zipfile.ZipFile(fpath, "r") as z_in, zipfile.ZipFile(repaired, "w", zipfile.ZIP_DEFLATED) as z_out:
        for info in z_in.infolist():
            raw = z_in.read(info.filename)
            if info.filename.endswith(".xml"):
                did_change, raw = _sanitize_xlsx_inline_font_xml(raw)
                changed = changed or did_change
            z_out.writestr(info, raw)
    if not changed:
        raise
    repaired.seek(0)
    return load_workbook(repaired)


def _translate_xlsx(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Translate XLSX preserving all formatting, formulas, and structure."""
    wb = _load_xlsx_workbook_compat(fpath)
    all_original = []
    all_translated = []
    text_indexes = {}
    unique_texts = []
    cell_entries = []
    used_sheet_titles = set()

    for ws in wb.worksheets:
        translated_title = ws.title
        if not _filename_looks_non_translatable(ws.title, source_lang):
            translated_title = _do_translate(ws.title.strip(), engine, model, source_lang, target_lang, db)
        translated_title = _sanitize_excel_sheet_title(translated_title)
        translated_title = _dedupe_excel_sheet_title(translated_title, used_sheet_titles)
        ws.title = translated_title
        used_sheet_titles.add(translated_title)

        for header_footer_name in ["oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"]:
            header_footer = getattr(ws, header_footer_name, None)
            if not header_footer:
                continue
            for part_name in ["left", "center", "right"]:
                part = getattr(header_footer, part_name, None)
                original_text = getattr(part, "text", None)
                if not original_text or not str(original_text).strip():
                    continue
                translated_text = _translate_excel_header_footer_text(
                    str(original_text),
                    engine,
                    model,
                    source_lang,
                    target_lang,
                    db,
                )
                if translated_text != original_text:
                    part.text = translated_text
                all_original.append(str(original_text))
                all_translated.append(str(part.text or translated_text))

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.value and isinstance(cell.value, str) and cell.value.strip():
                    text = cell.value.strip()
                    if _cell_looks_non_translatable(text, source_lang):
                        cell_entries.append((cell, text, None))
                        continue
                    if text not in text_indexes:
                        text_indexes[text] = len(unique_texts)
                        unique_texts.append(text)
                    cell_entries.append((cell, text, text_indexes[text]))

    translated_texts = []
    if unique_texts:
        translated_texts = _translate_text_items(unique_texts, engine, model, source_lang, target_lang, db)

    for cell, original_text, translated_index in cell_entries:
        translated_text = original_text if translated_index is None else translated_texts[translated_index]
        if translated_index is None:
            _record_passthrough_usage(original_text)
        all_original.append(original_text)
        all_translated.append(translated_text)
        cell.value = translated_text
        if translated_index is not None:
            font = copy(cell.font)
            font.sz = max(1, (font.sz or 11) - 1)
            cell.font = font

    out_buf = io.BytesIO()
    wb.save(out_buf)
    out_buf.seek(0)
    return out_buf.read(), all_original, all_translated


_PPTX_BILINGUAL_NAMESPACE = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _pptx_bilingual_translatable_part(name: str) -> bool:
    """Return True for slide/shape XML parts that carry visible slide text."""
    return (
        name.startswith("ppt/slides/slide")
        or name.startswith("ppt/notesSlides/notesSlide")
        or name.startswith("ppt/slideMasters/slideMaster")
        or name.startswith("ppt/slideLayouts/slideLayout")
        or name.startswith("ppt/notesMasters/notesMaster")
        or name.startswith("ppt/handoutMasters/handoutMaster")
    )


def _build_bilingual_pptx(
    source_path: str, translation_map: dict, order: str = "source"
) -> bytes:
    """Build a PPTX where each text paragraph is followed by its translation.

    Every text paragraph is duplicated in place, so the translated copy inherits
    the original run formatting, position and list level. ``order="source"``
    keeps the source paragraph first; ``"target"`` puts the translation first.
    """
    first_is_source = _normalize_bilingual_order(order) == "source"
    drawing_ns = f"{{{_PPTX_BILINGUAL_NAMESPACE}}}"
    t_tag = f"{drawing_ns}t"
    p_tag = f"{drawing_ns}p"

    lookup = {}
    for original, translated in (translation_map or {}).items():
        text = str(original or "").strip()
        target = str(translated or "").strip()
        if text and target:
            lookup[_docx_bilingual_lookup_key(text)] = target

    if not lookup:
        with open(source_path, "rb") as handle:
            return handle.read()

    with zipfile.ZipFile(source_path, "r") as z_in:
        entries = [(zinfo, z_in.read(zinfo)) for zinfo in z_in.infolist()]

    rewritten = {}
    for zinfo, raw in entries:
        name = zinfo.filename
        if not name.endswith(".xml") or "/_rels/" in name:
            continue
        if not _pptx_bilingual_translatable_part(name):
            continue
        try:
            root = ET_LXML.fromstring(raw)
        except Exception:
            continue

        changed = False
        for paragraph in list(root.iter(p_tag)):
            text_nodes = [node for node in paragraph.iter(t_tag)]
            if not text_nodes:
                continue
            source_text = "".join(node.text or "" for node in text_nodes)
            key = _docx_bilingual_lookup_key(source_text)
            translated = lookup.get(key)
            if not translated:
                # Paragraph may split a sentence across runs; try run-level lookup.
                matches = [
                    lookup.get(_docx_bilingual_lookup_key(node.text or ""))
                    for node in text_nodes
                ]
                if not any(matches):
                    continue
                translated = "".join(
                    match or (node.text or "") for node, match in zip(text_nodes, matches)
                )

            clone = deepcopy(paragraph)
            clone_nodes = [node for node in clone.iter(t_tag)]
            if clone_nodes:
                clone_nodes[0].text = translated
                for node in clone_nodes[1:]:
                    node.text = ""
            parent = paragraph.getparent()
            if parent is None:
                continue
            position = parent.index(paragraph)
            parent.insert(position if not first_is_source else position + 1, clone)
            changed = True

        if changed:
            rewritten[name] = ET_LXML.tostring(
                root, xml_declaration=True, encoding="UTF-8", pretty_print=False
            )

    if not rewritten:
        with open(source_path, "rb") as handle:
            return handle.read()

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as z_out:
        for zinfo, raw in entries:
            if zinfo.filename in rewritten:
                raw = rewritten[zinfo.filename]
            z_out.writestr(_clone_zipinfo(zinfo), raw)
    out_buf.seek(0)
    return out_buf.read()


def _build_bilingual_xlsx(
    source_path: str, translation_map: dict, order: str = "source"
) -> bytes:
    """Build an XLSX where every translated cell stacks original and translation.

    Cell values become ``original\\ntranslation`` (or the reverse when the caller
    asks for translation first) and wrap text so both lines stay visible in place.
    Sheet names and header/footer text keep their original values.
    """
    wb = _load_xlsx_workbook_compat(source_path)
    first_is_source = _normalize_bilingual_order(order) == "source"
    lookup_map = {}
    for original, translated in translation_map.items():
        if str(original).strip():
            lookup_map.setdefault(_docx_bilingual_lookup_key(original), translated)

    def lookup(text: str) -> str:
        translated = translation_map.get(text)
        if translated:
            return str(translated)
        return str(lookup_map.get(_docx_bilingual_lookup_key(text)) or "")

    for ws in wb.worksheets:
        for header_footer_name in ["oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"]:
            header_footer = getattr(ws, header_footer_name, None)
            if not header_footer:
                continue
            for part_name in ["left", "center", "right"]:
                part = getattr(header_footer, part_name, None)
                text = str(getattr(part, "text", "") or "").strip()
                if not text:
                    continue
                translated = lookup(text).strip()
                if not translated or translated == text:
                    continue
                first, second = (text, translated) if first_is_source else (translated, text)
                part.text = f"{first}\n{second}"

        for row in ws.iter_rows():
            for cell in row:
                value = cell.value
                if not isinstance(value, str) or not value.strip():
                    continue
                text = value.strip()
                translated = lookup(text).strip()
                if not translated or translated == text:
                    continue
                first, second = (text, translated) if first_is_source else (translated, text)
                cell.value = f"{first}\n{second}"
                alignment = copy(cell.alignment)
                alignment.wrap_text = True
                cell.alignment = alignment

    out_buf = io.BytesIO()
    wb.save(out_buf)
    out_buf.seek(0)
    return out_buf.read()


def _translate_pdf(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Translate PDF and rebuild an approximate layout-preserved PDF."""
    import fitz

    all_original = []
    all_translated = []
    doc = fitz.open(fpath)
    block_separator = "\n---PDFBLOCK---\n"

    try:
        for page in doc:
            blocks = []
            for block in page.get_text("blocks", sort=True):
                if len(block) < 5:
                    continue
                x0, y0, x1, y1, text = block[:5]
                block_type = block[6] if len(block) > 6 else 0
                cleaned_text = (text or "").strip()
                if block_type != 0 or not cleaned_text:
                    continue
                rect = fitz.Rect(x0, y0, x1, y1)
                if rect.is_empty or rect.width < 4 or rect.height < 4:
                    continue
                blocks.append({
                    "rect": rect,
                    "text": cleaned_text,
                    "line_count": max(1, len([line for line in cleaned_text.splitlines() if line.strip()])),
                    "font_size": None,
                })

                spans = []
                for page_block in page.get_text("dict", sort=True).get("blocks", []):
                    for line in page_block.get("lines", []):
                        for span in line.get("spans", []):
                            span_rect = fitz.Rect(span.get("bbox", (0, 0, 0, 0)))
                            if span_rect.intersects(rect) and span.get("size"):
                                spans.append(float(span["size"]))
                if spans:
                    blocks[-1]["font_size"] = sum(spans) / len(spans)

            if not blocks:
                all_original.append("")
                all_translated.append("")
                continue

            original_blocks = [item["text"] for item in blocks]
            translated_blocks = _translate_text_items(original_blocks, engine, model, source_lang, target_lang, db)

            page_original = []
            page_translated = []

            for block_info, translated_text in zip(blocks, translated_blocks):
                rect = block_info["rect"]
                final_text = (translated_text or "").strip()
                page_original.append(block_info["text"])
                page_translated.append(final_text)
                page.add_redact_annot(rect, fill=(1, 1, 1))

            page.apply_redactions()

            for block_info, translated_text in zip(blocks, translated_blocks):
                rect = block_info["rect"]
                final_text = (translated_text or "").strip()

                line_count = max(block_info["line_count"], len([line for line in final_text.splitlines() if line.strip()]))
                estimated_size = rect.height / max(line_count * 1.35, 1)
                font_size = max(5, (block_info["font_size"] - 1) if block_info["font_size"] else estimated_size)
                rc = -1
                while font_size >= 5:
                    rc = page.insert_textbox(
                        rect,
                        final_text,
                        fontname="china-s",
                        fontsize=font_size,
                        color=(0, 0, 0),
                        align=fitz.TEXT_ALIGN_LEFT,
                        lineheight=1.1,
                        overlay=True,
                    )
                    if rc >= 0:
                        break
                    font_size -= 0.5

                if rc < 0 and final_text:
                    clipped_text = final_text[: max(1, int(len(final_text) * 0.85))] + "..."
                    page.insert_textbox(
                        rect,
                        clipped_text,
                        fontname="china-s",
                        fontsize=5,
                        color=(0, 0, 0),
                        align=fitz.TEXT_ALIGN_LEFT,
                        lineheight=1.05,
                        overlay=True,
                    )

            all_original.append("\n".join(page_original))
            all_translated.append("\n".join(page_translated))

        out_buf = io.BytesIO()
        doc.save(out_buf, garbage=3, deflate=True)
        out_buf.seek(0)
        return out_buf.read(), all_original, all_translated
    finally:
        doc.close()


def _group_image_ocr_data(data: dict) -> list[dict]:
    """Merge word-level OCR data into drawable text lines."""
    lines = {}
    texts = data.get("text") or []
    for index, raw_text in enumerate(texts):
        text = str(raw_text or "").strip()
        if not text:
            continue
        try:
            confidence = float((data.get("conf") or [])[index])
        except (IndexError, TypeError, ValueError):
            confidence = 0
        if confidence < 35:
            continue
        key = tuple((data.get(name) or [0])[index] for name in ("block_num", "par_num", "line_num"))
        try:
            left = int((data.get("left") or [])[index])
            top = int((data.get("top") or [])[index])
            width = int((data.get("width") or [])[index])
            height = int((data.get("height") or [])[index])
        except (IndexError, TypeError, ValueError):
            continue
        line = lines.setdefault(key, {"words": [], "left": left, "top": top, "right": left + width, "bottom": top + height})
        line["words"].append((left, text, confidence))
        line["left"] = min(line["left"], left)
        line["top"] = min(line["top"], top)
        line["right"] = max(line["right"], left + width)
        line["bottom"] = max(line["bottom"], top + height)

    blocks = []
    for line in lines.values():
        words = [word for _, word, _ in sorted(line["words"])]
        has_cjk = any(re.search(r"[\u3400-\u9fff]", word) for word in words)
        text = ("".join(words) if has_cjk else " ".join(words)).strip()
        if text and (len(re.sub(r"[^\w\u3400-\u9fff]", "", text)) >= 2):
            blocks.append({
                "text": text,
                "left": line["left"],
                "top": line["top"],
                "width": max(1, line["right"] - line["left"]),
                "height": max(1, line["bottom"] - line["top"]),
                "confidence": sum(confidence for _, _, confidence in line["words"]) / len(line["words"]),
            })
    return sorted(blocks, key=lambda item: (item["top"], item["left"]))


def _ocr_image_variant(image, lang: str, psm: int) -> tuple[list[dict], float]:
    import pytesseract

    data = pytesseract.image_to_data(
        image,
        lang=lang,
        config=f"--oem 3 --psm {psm}",
        output_type=pytesseract.Output.DICT,
    )
    blocks = _group_image_ocr_data(data)
    confidences = []
    for value in data.get("conf") or []:
        try:
            confidence = float(value)
        except (TypeError, ValueError):
            continue
        if confidence >= 35:
            confidences.append(confidence)
    average_confidence = sum(confidences) / len(confidences) if confidences else 0
    return blocks, average_confidence


def _image_block_overlap(left: dict, right: dict) -> float:
    x0 = max(left["left"], right["left"])
    y0 = max(left["top"], right["top"])
    x1 = min(left["left"] + left["width"], right["left"] + right["width"])
    y1 = min(left["top"] + left["height"], right["top"] + right["height"])
    if x1 <= x0 or y1 <= y0:
        return 0
    intersection = (x1 - x0) * (y1 - y0)
    union = left["width"] * left["height"] + right["width"] * right["height"] - intersection
    return intersection / union if union else 0


def _image_block_contains(left: dict, right: dict) -> bool:
    x0 = max(left["left"], right["left"])
    y0 = max(left["top"], right["top"])
    x1 = min(left["left"] + left["width"], right["left"] + right["width"])
    y1 = min(left["top"] + left["height"], right["top"] + right["height"])
    if x1 <= x0 or y1 <= y0:
        return False
    intersection = (x1 - x0) * (y1 - y0)
    smaller = min(left["width"] * left["height"], right["width"] * right["height"])
    return smaller > 0 and intersection / smaller >= 0.7


def _merge_image_ocr_blocks(block_sets: list[list[dict]]) -> list[dict]:
    """Keep complementary sparse-text OCR results while removing repeated detections."""
    merged = []
    for block in sorted((item for blocks in block_sets for item in blocks), key=lambda item: item.get("confidence", 0), reverse=True):
        normalized = re.sub(r"\s+", "", block["text"]).lower()
        duplicate_index = next((
            index for index, existing in enumerate(merged)
            if _image_block_overlap(block, existing) >= 0.55
            or _image_block_contains(block, existing)
            or (normalized and normalized == re.sub(r"\s+", "", existing["text"]).lower())
        ), None)
        if duplicate_index is None:
            merged.append(block)
        elif block.get("confidence", 0) > merged[duplicate_index].get("confidence", 0):
            merged[duplicate_index] = block
    for block in merged:
        block.pop("confidence", None)
    return sorted(merged, key=lambda item: (item["top"], item["left"]))


def _detect_confirmation_button_blocks(image, blocks: list[dict]) -> list[dict]:
    """Recover tiny yes/no labels from a standard confirmation dialog's paired buttons."""
    def resolve_button_labels(text: str):
        normalized = re.sub(r"\s+", " ", text or "").strip()
        compact = re.sub(r"\s+", "", normalized)
        if re.match(r"^是否", compact):
            return "否", "是"
        if normalized.endswith(("?", "？")) and re.search(r"[A-Za-z]", normalized):
            return "No", "Yes"
        return None

    question_blocks = []
    button_labels = None
    for block in blocks:
        labels = resolve_button_labels(block["text"])
        if labels:
            question_blocks.append(block)
            button_labels = labels
    if not question_blocks:
        return []

    from PIL import ImageOps

    grayscale = ImageOps.grayscale(image)
    pixels = grayscale.load()
    candidates = []
    start_y = max(block["top"] + block["height"] for block in question_blocks)
    for y in range(start_y, max(start_y, int(image.height * 0.9))):
        runs = []
        in_run = False
        for x in range(image.width):
            is_border = pixels[x, y] < 180
            if is_border and not in_run:
                run_start = x
                in_run = True
            if in_run and (not is_border or x == image.width - 1):
                run_end = x if is_border else x - 1
                if run_end - run_start >= 35:
                    runs.append((run_start, run_end))
                in_run = False
        if len(runs) >= 2:
            left, right = runs[:2]
            if abs((left[1] - left[0]) - (right[1] - right[0])) <= 20:
                candidates = [left, right, y]
                break
    if not candidates:
        return []

    left, right, top = candidates

    def find_bottom_border(button, start_y):
        start, end = button
        expected_width = end - start + 1
        for y in range(start_y + 1, min(image.height, start_y + 50)):
            dark_pixels = sum(1 for x in range(start, end + 1) if pixels[x, y] < 180)
            if dark_pixels >= expected_width * 0.8:
                return y
        return min(image.height - 1, start_y + max(20, int(image.height * 0.13)))

    left_bottom = find_bottom_border(left, top)
    right_bottom = find_bottom_border(right, top)
    border_inset = 2
    left_label, right_label = button_labels or ("否", "是")
    shared_font_size = max(8, min(14, min(left_bottom, right_bottom) - top - 5))
    return [
        {
            "text": label,
            # Clear only the button interior so the original label disappears
            # while the surrounding button border remains intact.
            "left": start + border_inset,
            "top": top + border_inset,
            "width": max(1, end - start + 1 - border_inset * 2),
            "height": max(1, bottom - top - border_inset * 2),
            "font_size": shared_font_size,
            "draw_background": True,
            "center_text": True,
            "confidence": 999,
        }
        for start, end, bottom, label in ((left[0], left[1], left_bottom, left_label), (right[0], right[1], right_bottom, right_label))
    ]


def _extract_image_ocr_blocks(fpath: str) -> tuple:
    try:
        from PIL import Image, ImageEnhance, ImageFilter, ImageOps
        import pytesseract  # noqa: F401
    except ImportError as exc:
        raise ValueError("图片翻译需要 Pillow 和 Tesseract OCR 运行环境") from exc

    try:
        with Image.open(fpath) as source_image:
            image = source_image.convert("RGB")
        scale = 2 if max(image.size) < 2200 else 1
        work_image = image.resize((image.width * scale, image.height * scale), Image.Resampling.LANCZOS)
        grayscale = ImageOps.grayscale(work_image)
        grayscale = ImageOps.autocontrast(grayscale)
        enhanced = ImageEnhance.Sharpness(ImageEnhance.Contrast(grayscale).enhance(1.35)).enhance(1.5)
        variants = [
            (enhanced, 11),
            (enhanced, 12),
            (enhanced.filter(ImageFilter.SHARPEN), 6),
            (enhanced.point(lambda value: 255 if value > 180 else 0), 11),
        ]
        block_sets = []
        for variant, psm in variants:
            blocks, confidence = _ocr_image_variant(variant, "chi_sim+eng", psm)
            if blocks:
                block_sets.append(blocks)
        if not block_sets:
            return image, []
        blocks = _merge_image_ocr_blocks(block_sets)
        if scale > 1:
            for block in blocks:
                for key in ("left", "top", "width", "height"):
                    block[key] = max(1, int(round(block[key] / scale)))
        blocks = _merge_image_ocr_blocks([blocks, _detect_confirmation_button_blocks(image, blocks)])
    except Exception as exc:
        raise ValueError(f"图片 OCR 识别失败: {exc}") from exc
    return image, blocks


def _blocks_to_ocr_text(blocks) -> str:
    ordered = sorted(
        blocks or [],
        key=lambda item: (int(item.get("top") or 0), int(item.get("left") or 0)),
    )
    lines = [str(block.get("text") or "").strip() for block in ordered]
    return "\n".join(line for line in lines if line)


def _ocr_image_file_to_text(fpath: str) -> str:
    text = _ocr_document_image_to_text(fpath)
    if text:
        return text
    _, blocks = _extract_image_ocr_blocks(fpath)
    text = _blocks_to_ocr_text(blocks)
    if not text:
        raise ValueError("图片中未识别到文字")
    return text


def _scale_image_for_document_ocr(image):
    width, height = image.size
    min_side = min(width, height)
    if min_side >= 480:
        return image
    scale = max(2, (480 + min_side - 1) // min_side)
    scale = min(scale, 4)
    from PIL import Image

    return image.resize((width * scale, height * scale), Image.Resampling.LANCZOS)


def _ocr_run_document_variant(image, lang: str, psm: int) -> str:
    import pytesseract

    return pytesseract.image_to_string(
        image,
        lang=lang,
        config=f"--oem 3 --psm {psm}",
    )


def _ocr_score_document_text(text: str) -> tuple:
    cleaned = (text or "").strip()
    if not cleaned:
        return (0, 0, 0)
    cjk = len(re.findall(r"[\u3400-\u9fff]", cleaned))
    chips = cleaned.count("芯片")
    wafer = cleaned.count("晶圆")
    model = len(re.findall(r"G\d{2,}", cleaned))
    fov = 1 if re.search(r"Fov", cleaned, re.I) else 0
    latin_tokens = re.findall(r"[A-Za-z]{3,}", cleaned)
    noise = sum(1 for token in latin_tokens if token.lower() not in {"fov"})
    score = cjk + chips * 8 + wafer * 8 + model * 6 + fov * 4 - noise * 8
    return (score, cjk, len(cleaned))


OCR_LETTER_TO_DIGIT = {
    "O": "0",
    "o": "0",
    "D": "0",
    "I": "1",
    "l": "1",
    "Z": "2",
    "z": "2",
    "S": "5",
    "s": "5",
    "G": "6",
    "g": "6",
    "B": "8",
}


def _alnum_digit_lookalike(token: str) -> str:
    return "".join(OCR_LETTER_TO_DIGIT.get(char, char) for char in token or "")


def _iter_ocr_mixed_alnum_tokens(text: str):
    seen = set()
    for match in re.finditer(r"[A-Za-z][A-Za-z0-9]*\d[A-Za-z0-9]*|\d+[A-Za-z][A-Za-z0-9]*", text or ""):
        token = match.group(0)
        if token in seen:
            continue
        if re.search(r"[A-Za-z]", token) and re.search(r"\d", token):
            seen.add(token)
            yield token


def _restore_ocr_alnum_tokens(best_text: str, candidate_texts) -> str:
    result = best_text or ""
    attested = []
    for text in candidate_texts or []:
        attested.extend(_iter_ocr_mixed_alnum_tokens(text))
    unique = []
    for token in attested:
        if token not in unique:
            unique.append(token)
    unique.sort(key=len, reverse=True)
    for token in unique:
        lookalike = _alnum_digit_lookalike(token)
        if not lookalike or lookalike == token:
            continue
        pattern = rf"(?<![A-Za-z0-9]){re.escape(lookalike)}(?![A-Za-z0-9])"
        if re.search(pattern, result):
            result = re.sub(pattern, token, result)
    return result


def _iter_ocr_latin_tokens(text: str):
    for match in re.finditer(r"[A-Za-z]{3,}", text or ""):
        yield match.group(0)


def _latin_token_distance(left: str, right: str) -> int:
    if len(left) != len(right):
        return 99
    return sum(a != b for a, b in zip(left, right))


def _restore_ocr_latin_letters(best_text: str, scored_candidates) -> str:
    result = best_text or ""
    weights = {}
    for score, text in scored_candidates or []:
        weight = 1
        if score:
            try:
                weight = max(int(score[0]), 1)
            except (TypeError, ValueError, IndexError):
                weight = 1
        for token in _iter_ocr_latin_tokens(text):
            key = token.lower()
            current = weights.get(key)
            if current is None:
                weights[key] = (weight, token)
            else:
                if weight > current[0]:
                    weights[key] = (weight, token)
    for token in list(_iter_ocr_latin_tokens(result)):
        key = token.lower()
        current_weight = weights.get(key, (0, token))[0]
        winner = token
        winner_weight = current_weight
        for other_key, (other_weight, other_form) in weights.items():
            if _latin_token_distance(key, other_key) != 1:
                continue
            if other_weight > winner_weight:
                winner = other_form
                winner_weight = other_weight
        if winner != token:
            result = re.sub(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", winner, result)
    return result


def _is_ocr_list_item(line: str) -> bool:
    return bool(re.match(r"^\d+\s*[.、．:：\-]", line or ""))


def _is_junk_ocr_line(line: str) -> bool:
    stripped = (line or "").strip()
    if not stripped:
        return True
    cjk_chars = re.findall(r"[\u3400-\u9fff]", stripped)
    alnum = re.sub(r"[^A-Za-z0-9\u3400-\u9fff]", "", stripped)
    if not alnum:
        return True
    if cjk_chars:
        return len(cjk_chars) == 1 and len(stripped) >= 6
    return len(alnum) <= 8 and not re.search(r"\d", alnum)


def _line_has_sentence_end(line: str) -> bool:
    return bool(re.search(r"[。！？；;!?]$", (line or "").strip()))


def _clean_ocr_document_text(text: str) -> str:
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if _is_junk_ocr_line(line):
            continue
        line = re.sub(r"^[：:。.\-–—·•]+\s*", "", line)
        line = re.sub(r"[。．]{2,}", "。", line)
        line = re.sub(r"\.{2,}", ".", line)
        if line:
            lines.append(line)
    merged = []
    for line in lines:
        if merged and not _line_has_sentence_end(merged[-1]) and not _is_ocr_list_item(line):
            extra = re.sub(r"^[：:。.\s]+", "", line)
            merged[-1] = merged[-1] + extra
        else:
            merged.append(line)
    result = "\n".join(merged).strip()
    result = result.replace("〈", "（").replace("〉", "）")
    result = result.replace("（参考起始点)", "（参考起始点）")
    result = result.replace("(参考起始点）", "（参考起始点）")
    result = result.replace("(参考起始点)", "（参考起始点）")
    return result


def _ocr_document_image_to_text(fpath: str) -> str:
    try:
        from PIL import Image
        import pytesseract  # noqa: F401
    except ImportError as exc:
        raise ValueError("图片文字识别需要 Pillow 和 Tesseract OCR 运行环境") from exc

    try:
        with Image.open(fpath) as source:
            original = source.convert("RGB")
        scaled = _scale_image_for_document_ocr(original)
        variants = [
            (scaled, "chi_sim+eng", 6),
            (scaled, "chi_sim+eng", 4),
            (original, "chi_sim", 6),
            (original, "chi_sim+eng", 6),
        ]
        candidate_texts = []
        scored_candidates = []
        best_text = ""
        best_score = (0, 0, 0)
        for image, lang, psm in variants:
            raw = _ocr_run_document_variant(image, lang, psm)
            cleaned = _clean_ocr_document_text(raw)
            score = _ocr_score_document_text(cleaned)
            if score > best_score:
                best_score = score
                best_text = cleaned
            candidate_texts.append(raw)
            candidate_texts.append(cleaned)
            scored_candidates.append((score, cleaned))
            scored_candidates.append((score, raw))
        text = _restore_ocr_alnum_tokens(best_text, candidate_texts)
        return _restore_ocr_latin_letters(text, scored_candidates)
    except ValueError:
        raise
    except Exception as exc:
        message = str(exc)
        if "tesseract" in message.lower():
            raise ValueError("图片文字识别需要安装 Tesseract OCR（含 chi_sim、eng 语言包）") from exc
        raise ValueError(f"图片 OCR 识别失败: {exc}") from exc


def _get_image_translation_font(size: int):
    from PIL import ImageFont

    for path in (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if os.path.exists(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default(size=max(8, size))


def _fit_image_translation(draw, text: str, box: dict):
    left, top = box["left"], box["top"]
    width, height = box["width"], box["height"]
    base_size = box.get("font_size") or max(8, min(48, int(height * 0.8) - 1))
    for font_size in range(max(8, int(base_size)), 7, -1):
        font = _get_image_translation_font(font_size)
        lines = []
        current = ""
        for char in text:
            candidate = current + char
            if current and draw.textlength(candidate, font=font) > width:
                lines.append(current)
                current = char
            else:
                current = candidate
        if current:
            lines.append(current)
        line_height = max(font_size + 2, int(font_size * 1.2))
        if len(lines) * line_height <= height:
            fitted_text = "\n".join(lines)
            if box.get("center_text"):
                text_width = max(draw.textlength(line, font=font) for line in lines)
                left = int(left + max(0, (width - text_width) / 2))
                top = int(top + max(0, (height - len(lines) * line_height) / 2))
            return font, fitted_text, (left, top)
    fallback = _get_image_translation_font(8)
    return fallback, text, (left, top)


def _translate_image(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    from PIL import ImageDraw

    image, blocks = _extract_image_ocr_blocks(fpath)
    if not blocks:
        raise ValueError("图片中未识别到可翻译文字")

    original_texts = [block["text"] for block in blocks]
    translated_texts = _translate_text_items(original_texts, engine, model, source_lang, target_lang, db)
    canvas = image.copy()
    draw = ImageDraw.Draw(canvas)
    for block, translated_text in zip(blocks, translated_texts):
        translated_text = str(translated_text or "").strip()
        if not translated_text:
            continue
        font, fitted_text, position = _fit_image_translation(draw, translated_text, block)
        if block.get("draw_background", True):
            draw.rectangle(
                (block["left"], block["top"], block["left"] + block["width"], block["top"] + block["height"]),
                fill="white",
            )
        try:
            draw.multiline_text(position, fitted_text, fill="black", font=font, spacing=2)
        except UnicodeError as exc:
            raise ValueError("图片译文绘制需要支持目标语言的字体") from exc

    output = io.BytesIO()
    image_format = "PNG" if os.path.splitext(fpath)[1].lower() == ".png" else "JPEG"
    if image_format == "JPEG" and canvas.mode != "RGB":
        canvas = canvas.convert("RGB")
    canvas.save(output, format=image_format, quality=95)
    return output.getvalue(), original_texts, [str(item or "") for item in translated_texts]


def _translate_markdown(fpath: str, engine: str, model: str, source_lang: str, target_lang: str, db: Session) -> tuple:
    """Translate Markdown preserving all syntax (headings, links, code blocks, tables, lists)."""
    import re as md_re

    with open(fpath, "r", encoding="utf-8") as f:
        content = f.read()

    code_blocks = []
    inline_codes = []
    links = []
    images = []

    def _preserve_code_blocks(text):
        def _repl(m):
            code_blocks.append(m.group(0))
            return f"%%CODEBLOCK{len(code_blocks) - 1}%%"
        return md_re.sub(r'```[\s\S]*?```', _repl, text)

    def _preserve_inline_code(text):
        def _repl(m):
            inline_codes.append(m.group(0))
            return f"%%INLINECODE{len(inline_codes) - 1}%%"
        return md_re.sub(r'`[^`]+`', _repl, text)

    def _preserve_links(text):
        def _repl(m):
            links.append(m.group(0))
            return f"%%LINK{len(links) - 1}%%"
        return md_re.sub(r'\[([^\]]*)\]\([^)]+\)', _repl, text)

    def _preserve_images(text):
        def _repl(m):
            images.append(m.group(0))
            return f"%%IMAGE{len(images) - 1}%%"
        return md_re.sub(r'!\[([^\]]*)\]\([^)]+\)', _repl, text)

    protected = content
    protected = _preserve_code_blocks(protected)
    protected = _preserve_inline_code(protected)
    protected = _preserve_images(protected)
    protected = _preserve_links(protected)

    translated = _do_translate(protected, engine, model, source_lang, target_lang, db)

    for i, cb in enumerate(code_blocks):
        translated = translated.replace(f"%%CODEBLOCK{i}%%", cb)
    for i, ic in enumerate(inline_codes):
        translated = translated.replace(f"%%INLINECODE{i}%%", ic)
    for i, img in enumerate(images):
        translated = translated.replace(f"%%IMAGE{i}%%", img)
    for i, link in enumerate(links):
        translated = translated.replace(f"%%LINK{i}%%", link)

    return translated.encode("utf-8"), [content], [translated]


def _looks_like_hallucination(result: str, original: str) -> bool:
    if not result or not original:
        return False
    hallucination_signals = [
        "译文如下",
        "翻译规则",
        "Translation Rules",
        "Translation begins",
        "你是一个专业",
        "请将以下",
        "原文：",
        "只输出翻译",
        "严格将原文",
        "Only output the translated",
        "must be strictly translated",
    ]
    result_lower = result.lower()
    for signal in hallucination_signals:
        if signal.lower() in result_lower:
            return True
    if len(result) > max(len(original) * 5, 500):
        return True
    return False


def _looks_like_invalid_translation(result: str, original: str, source_lang: str, target_lang: str) -> bool:
    normalized = str(result or "").strip()
    source_text = str(original or "").strip()
    if not normalized:
        return True
    if normalized.lower() in {"ok", "okay", "done", "success", "received", "ack"}:
        return True
    source_units = _count_text_units(source_text)
    if len(normalized) <= 3 and len(source_text) >= 20 and source_units >= 4:
        return True
    if target_lang == "zh" and re.search(r"[A-Za-z]", source_text) and not re.search(r"[\u4e00-\u9fff]", normalized):
        alpha_tokens = re.findall(r"[A-Za-z]{2,}", source_text)
        placeholder_markers = ("%%CODEBLOCK", "%%INLINECODE", "%%LINK", "%%IMAGE")
        has_placeholder_marker = any(marker in source_text for marker in placeholder_markers)
        looks_like_structured_token = bool(re.fullmatch(r"[A-Za-z0-9._:/#%+\-=]{1,120}", source_text))
        if len(alpha_tokens) >= 4 and source_units >= 4 and not has_placeholder_marker and not looks_like_structured_token:
            return True
    return False


def translate_with_ai(content: str, model: str, source_lang: str, target_lang: str,
                      glossary=None, batch_separator: str = None,
                      extra_instructions: str = "") -> str:
    model = _normalize_ai_model(model)
    resolved_model = ai_client.resolve_translation_model(model) or model
    lang_names = {
        "zh": "中文", "en": "英文", "ja": "日文", "ko": "韩文",
        "fr": "法文", "de": "德文", "es": "西班牙文", "ru": "俄文"
    }
    src_name = lang_names.get(source_lang, source_lang)
    tgt_name = lang_names.get(target_lang, target_lang)

    glossary_lines = ""
    if glossary:
        glossary_pairs = []
        for entry in glossary:
            source_text = (entry.get("source_text") or "").strip()
            translated_text = (entry.get("translated_text") or "").strip()
            if source_text and translated_text:
                glossary_pairs.append(f"- {source_text} => {translated_text}")
        if glossary_pairs:
            glossary_lines = "\n6. 必须优先采用以下术语映射，保持术语译法一致\n\n术语映射：\n" + "\n".join(glossary_pairs) + "\n"

    batch_delimiter_rule = ""
    separator_token = (batch_separator or "").strip()
    if separator_token:
        batch_delimiter_rule = f"\n7. 原文中若出现分隔符 {separator_token}，必须在译文中原样保留每一个分隔符，不能翻译、删除、改写或增减。\n"
    elif "---DOCSEG---" in content:
        batch_delimiter_rule = "\n7. 原文中若出现分隔符 ---DOCSEG---，必须在译文中原样保留每一个分隔符，不能翻译、删除、改写或增减。\n"

    repair_rules = ""
    if str(extra_instructions or "").strip():
        repair_rules = f"\n8. 返修要求：{str(extra_instructions).strip()}\n"

    markup_token_rule = ""
    if "[[T" in content or "[[S" in content:
        markup_token_rule = (
            "\n9. 原文中的 [[T0]]...[[/T0]]、[[S0]] 是行内标签占位符，代表格式（加粗、"
            "交叉引用、图片等）。必须原样保留每个占位符的方括号、字母和数字，只翻译占位符"
            "之外的文字，并按语义把它们保留在译文中对应的位置；不得删除、改写、合并或移动"
            "到句首句尾。\n"
        )

    prompt = f"""你是一个专业的技术文档翻译引擎。请将以下{src_name}文本翻译为{tgt_name}。

翻译规则：
1. 必须严格将原文内容翻译为{tgt_name}，输出必须是纯{tgt_name}文本，不得包含{src_name}
2. 保持原文的段落结构和列表层级；中文序号（如 一、二、三……）必须转换为罗马数字（I、II、III……），不得遗漏、重复或改变编号顺序
3. 使用专业准确的技术术语
4. 只输出翻译后的{tgt_name}结果，不要添加任何解释、注释或原始文本
5. 若目标语言区分大小写，表头、标题、页眉页脚中的项目、图注、表注以及其他形似标题的内容，一律使用 Sentence case：仅首词、专有名词、缩写、型号和商标保留大写，其余单词使用小写，不得使用 Title case（例如英文写 "Product overview"，不要写 "Product Overview"）
{glossary_lines}
{batch_delimiter_rule}
{markup_token_rule}
{repair_rules}

原文：
{content[:8000]}"""
    messages = [{"role": "user", "content": prompt}]

    if resolved_model == "qwen":
        result = ai_client.call_qwen(messages, max_tokens=4096, request_label="translation.text")
        if result is None:
            result = ai_client.chat(messages, max_tokens=4096, fallback=True, request_label="translation.text.fallback", excluded_providers={"qwen"})
    elif resolved_model == "kimi":
        result = ai_client.call_kimi(messages, max_tokens=4096, request_label="translation.text")
        if result is None:
            result = ai_client.chat(messages, max_tokens=4096, fallback=True, request_label="translation.text.fallback", excluded_providers={"kimi"})
    elif resolved_model == "deepseek":
        result = ai_client.call_deepseek(messages, max_tokens=4096, request_label="translation.text")
        if result is None:
            result = ai_client.chat(messages, max_tokens=4096, fallback=True, request_label="translation.text.fallback", excluded_providers={"deepseek"})
    elif resolved_model == "arkclaw":
        result = ai_client.call_arkclaw(messages, max_tokens=4096, request_label="translation.text")
        if result is None:
            result = ai_client.chat(messages, max_tokens=4096, fallback=True, request_label="translation.text.fallback", excluded_providers={"arkclaw"})
    else:
        result = ai_client.chat(messages, max_tokens=4096, fallback=True, request_label="translation.text")

    if result is None:
        available = ", ".join(ai_client.available_providers()) or "none"
        provider_errors = " | ".join(ai_client.last_provider_errors())
        detail = (
            f"AI翻译引擎不可用。当前已配置提供商: {available}。"
            "请检查 `/api/translation/providers/status`，并确认 QWEN_API_KEY、KIMI_API_KEY、DEEPSEEK_API_KEY 或 ARKCLAW_API_KEY 已注入当前服务进程。"
        )
        if provider_errors:
            detail += f" 最近调用错误: {provider_errors}"
        raise HTTPException(
            status_code=500,
            detail=detail
        )

    if _looks_like_hallucination(result, content):
        return content

    if _looks_like_invalid_translation(result, content, source_lang, target_lang):
        raise HTTPException(
            status_code=500,
            detail="AI 翻译结果无效，当前提供商返回了非译文内容，请检查可用模型提供商配置。",
        )

    return result


def _clear_translation_stats_cache(batch_id: str | None = None):
    with _translation_stats_cache_lock:
        if batch_id is None:
            _translation_stats_cache.clear()
            return
        normalized_batch_id = (batch_id or "").strip()
        _translation_stats_cache.pop(normalized_batch_id, None)
        _translation_stats_cache.pop("", None)


def _get_cached_translation_stats(batch_id: str | None):
    normalized_batch_id = (batch_id or "").strip()
    with _translation_stats_cache_lock:
        cached = _translation_stats_cache.get(normalized_batch_id)
    if not cached:
        return None
    if datetime.utcnow() - cached["created_at"] > timedelta(seconds=TRANSLATION_STATS_CACHE_TTL_SECONDS):
        with _translation_stats_cache_lock:
            _translation_stats_cache.pop(normalized_batch_id, None)
        return None
    return cached["payload"]


def _set_cached_translation_stats(batch_id: str | None, payload: dict):
    normalized_batch_id = (batch_id or "").strip()
    with _translation_stats_cache_lock:
        _translation_stats_cache[normalized_batch_id] = {
            "created_at": datetime.utcnow(),
            "payload": payload,
        }


def _refresh_missing_translation_doc_word_counts(db: Session):
    docs = (
        db.query(TranslationDoc)
        .filter(
            TranslationDoc.source_word_count == 0,
            TranslationDoc.ai_word_count == 0,
            TranslationDoc.memory_word_count == 0,
            (TranslationDoc.source_char_count > 0)
            | (TranslationDoc.ai_char_count > 0)
            | (TranslationDoc.memory_char_count > 0)
            | (TranslationDoc.original_content != "")
        )
        .all()
    )
    docs_updated = False
    for doc in docs:
        word_counts = _normalize_doc_word_counts(doc)
        if word_counts["dirty"]:
            doc.source_word_count = word_counts["source_word_count"]
            doc.ai_word_count = word_counts["ai_word_count"]
            doc.memory_word_count = word_counts["memory_word_count"]
            docs_updated = True
    if docs_updated:
        db.commit()
        _clear_translation_stats_cache()


def _query_translation_doc_summary(db: Session, file_type: str | None = None, batch_id: str | None = None):
    query = db.query(
        func.count(TranslationDoc.id),
        func.coalesce(func.sum(TranslationDoc.source_word_count), 0),
        func.coalesce(func.sum(TranslationDoc.ai_word_count), 0),
        func.coalesce(func.sum(TranslationDoc.memory_word_count), 0),
    )
    if file_type == "text":
        query = query.filter(TranslationDoc.file_type == "text")
    elif file_type == "file":
        query = query.filter(TranslationDoc.file_type != "text")
    if batch_id:
        query = query.filter(TranslationDoc.batch_id == batch_id)
    doc_count, doc_word_count, ai_word_count, memory_word_count = query.one()
    return {
        "doc_count": int(doc_count or 0),
        "doc_word_count": int(doc_word_count or 0),
        "ai_word_count": int(ai_word_count or 0),
        "memory_word_count": int(memory_word_count or 0),
    }


def _build_translation_stats_payload(db: Session, batch_id: str | None):
    _refresh_missing_translation_doc_word_counts(db)

    overall_usage = _query_translation_doc_summary(db)
    text_usage = _query_translation_doc_summary(db, file_type="text")
    overall_docs = _query_translation_doc_summary(db, file_type="file")

    latest_batch_id = (batch_id or "").strip() or None
    if not latest_batch_id:
        latest_batch_doc = (
            db.query(TranslationDoc.batch_id)
            .filter(TranslationDoc.file_type != "text", TranslationDoc.batch_id != "")
            .order_by(TranslationDoc.created_at.desc(), TranslationDoc.id.desc())
            .first()
        )
        latest_batch_id = latest_batch_doc[0] if latest_batch_doc else None

    current_upload = {
        "batch_id": latest_batch_id,
        "doc_count": 0,
        "doc_word_count": 0,
        "ai_word_count": 0,
        "memory_word_count": 0,
    }
    if latest_batch_id:
        current_upload = {
            "batch_id": latest_batch_id,
            **_query_translation_doc_summary(db, file_type="file", batch_id=latest_batch_id),
        }

    latest_text_doc = (
        db.query(
            TranslationDoc.source_word_count,
            TranslationDoc.ai_word_count,
            TranslationDoc.memory_word_count,
            TranslationDoc.created_at,
        )
        .filter(TranslationDoc.file_type == "text")
        .order_by(TranslationDoc.created_at.desc(), TranslationDoc.id.desc())
        .first()
    )
    latest_text_translation = None
    if latest_text_doc is not None:
        latest_text_translation = {
            "source_word_count": int(latest_text_doc[0] or 0),
            "ai_word_count": int(latest_text_doc[1] or 0),
            "memory_word_count": int(latest_text_doc[2] or 0),
            "created_at": latest_text_doc[3].isoformat() if latest_text_doc[3] else None,
        }

    return {
        "text_word_count": text_usage["doc_word_count"],
        "text_ai_word_count": text_usage["ai_word_count"],
        "text_memory_word_count": text_usage["memory_word_count"],
        "total_word_count": overall_usage["doc_word_count"],
        "doc_count": overall_docs["doc_count"],
        "doc_word_count": overall_docs["doc_word_count"],
        "ai_word_count": overall_usage["ai_word_count"],
        "memory_word_count": overall_usage["memory_word_count"],
        "current_upload": current_upload,
        "latest_text_translation": latest_text_translation,
    }


def translate_with_memory(content: str, source_lang: str, target_lang: str,
                          db: Session, bank: str = None, memory_file_ids=None, memory_file_id: int = None,
                          allow_partial: bool = True) -> tuple:
    """Translate via memory with a per-task result cache (duplicate segments are common)."""
    cache = getattr(_thread_locals, "memory_lookup_cache", None)
    if cache is None:
        cache = {}
        _thread_locals.memory_lookup_cache = cache
    normalized_file_ids = tuple(_normalize_memory_file_ids(
        memory_file_ids=memory_file_ids, memory_file_id=memory_file_id
    ))
    cache_key = (content, bool(allow_partial), source_lang, target_lang, bank or "", normalized_file_ids)
    cached = cache.get(cache_key)
    if cached is not None:
        result, hit, qualified, used, trace_snapshot = cached
        _thread_locals.last_memory_hit_stats_qualified = qualified
        _thread_locals.memory_used_for_translation = used
        if trace_snapshot:
            trace = getattr(_thread_locals, "memory_match_trace", None)
            if trace is None:
                trace = []
                _thread_locals.memory_match_trace = trace
            trace.extend(trace_snapshot)
        return result, hit

    trace_start = len(getattr(_thread_locals, "memory_match_trace", None) or [])
    result, hit = _translate_with_memory_uncached(
        content, source_lang, target_lang, db,
        bank=bank, memory_file_ids=memory_file_ids,
        memory_file_id=memory_file_id, allow_partial=allow_partial,
    )
    trace_snapshot = list(getattr(_thread_locals, "memory_match_trace", None) or [])[trace_start:]
    cache[cache_key] = (
        result,
        hit,
        bool(getattr(_thread_locals, "last_memory_hit_stats_qualified", False)),
        bool(getattr(_thread_locals, "memory_used_for_translation", False)),
        trace_snapshot,
    )
    return result, hit


def _translate_with_memory_uncached(content: str, source_lang: str, target_lang: str,
                                    db: Session, bank: str = None, memory_file_ids=None, memory_file_id: int = None,
                                    allow_partial: bool = True) -> tuple:
    bundle = _get_memory_candidate_bundle(
        db,
        source_lang,
        target_lang,
        bank=bank,
        memory_file_ids=memory_file_ids,
        memory_file_id=memory_file_id,
    )

    _thread_locals.last_memory_hit_stats_qualified = False
    exact_match = _lookup_memory_exact_match(content, bundle)
    if exact_match:
        _thread_locals.memory_used_for_translation = True
        _thread_locals.last_memory_hit_stats_qualified = True
        return exact_match, True

    memory_result = _match_memory_candidates(content, bundle, threshold=0.8, preserve_sentence_unmatched=allow_partial)
    if memory_result:
        _thread_locals.memory_used_for_translation = True
        _thread_locals.last_memory_hit_stats_qualified = _memory_match_qualifies_for_stats(content)
        return memory_result, True

    if not allow_partial:
        return None, False

    segmented_result, matched_segments = _translate_by_memory_segments(content, bundle, threshold=0.8)
    if segmented_result and matched_segments > 0:
        _thread_locals.memory_used_for_translation = True
        _thread_locals.last_memory_hit_stats_qualified = True
        return segmented_result, True

    clause_result, matched_clauses = _translate_by_memory_clauses(content, bundle, threshold=0.8)
    if clause_result and matched_clauses > 0:
        _thread_locals.memory_used_for_translation = True
        _thread_locals.last_memory_hit_stats_qualified = True
        return clause_result, True

    glossary = _find_memory_glossary(content, bundle["entries"])
    if glossary:
        if glossary[0].get("full_match"):
            _thread_locals.memory_used_for_translation = True
            _thread_locals.last_memory_hit_stats_qualified = True
            return glossary[0]["translated_text"], True
        replaced_text, replaced = _apply_memory_glossary(content, glossary)
        if replaced:
            _thread_locals.memory_used_for_translation = True
            _thread_locals.last_memory_hit_stats_qualified = False
            return replaced_text, True
    return None, False


_TRANSLATED_FILENAME_SUFFIXES = ("_单语", "_原文-译文", "_译文-原文", "_双语对照", "_双语")


def _sanitize_translated_filename(
    translated: str, original: str, target_lang: str = ""
) -> str | None:
    cleaned = str(translated or "").strip().strip('"').strip("'")
    cleaned = cleaned.replace("/", "_").replace("\\", "_").replace(":", "_")
    cleaned = re.sub(r'[<>|"?*]', "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\.(?:docx?|xlsx?|pptx?|txt|md)$", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip(" ._-")
    if not cleaned or cleaned == original:
        return None
    if "does not contain" in cleaned.lower():
        return None
    if len(cleaned) > max(len(original) * 5, 300):
        return None
    if target_lang and not str(target_lang).lower().startswith("zh") and re.search(
        r"[\u3400-\u9fff]", cleaned
    ):
        return None
    for repeated in re.finditer(r"(.{1,8}?)\1{3,}", cleaned):
        unit = repeated.group(1)
        if not unit.isdigit() and (len(unit) > 1 or not unit.isalnum()):
            return None
    if target_lang and not str(target_lang).lower().startswith("zh") and not re.search(
        r"[A-Za-z]{2,}", cleaned
    ):
        return None
    return cleaned


def _keeps_original_filename(ext: str) -> bool:
    """DITA/XLIFF identities are referenced by href/xref and CAT tooling.

    Their delivered file names must stay byte-identical to the uploaded ones,
    including packages that carry them.
    """
    ext = (ext or "").lower()
    return ext == ".zip" or ext in DITA_TRANSLATION_EXTENSIONS or ext in XLIFF_TRANSLATION_EXTENSIONS


def _translate_filename(filename: str, source_lang: str, target_lang: str, model: str = None,
                        engine: str = "hybrid", db: Session | None = None) -> str:
    if source_lang == target_lang:
        return filename
    if _filename_looks_non_translatable(filename, source_lang):
        return filename

    engine = (engine or "hybrid").strip().lower()
    if db is not None and engine in {"memory", "hybrid"}:
        memory_result, hit = translate_with_memory(
            filename,
            source_lang,
            target_lang,
            db,
            bank=_get_memory_bank(),
            memory_file_ids=_get_memory_file_ids(),
            allow_partial=True,
        )
        if hit:
            sanitized = _sanitize_translated_filename(memory_result, filename, target_lang)
            if sanitized:
                _record_qualified_memory_usage(filename)
                return sanitized

    if engine == "memory":
        return filename

    model = _normalize_ai_model(model)
    resolved_model = ai_client.resolve_translation_model(model) or model

    lang_names = {
        "zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean",
        "fr": "French", "de": "German", "es": "Spanish", "ru": "Russian"
    }
    src_name = lang_names.get(source_lang, source_lang)
    tgt_name = lang_names.get(target_lang, target_lang)

    base_prompt = (
        f'Translate only the Chinese or non-{tgt_name} parts of this filename stem from '
        f'{src_name} to {tgt_name}. Output ONLY a concise, natural {tgt_name} filename stem, '
        "without extension, quotes, labels, explanations, or repeated characters. "
        "Preserve model numbers, acronyms, units, and product codes exactly as written "
        '(for example "DNBSEQ-G99", "OQC", "MBL", "PP-000-024"). '
        f'Filename stem: "{filename}"'
    )
    for attempt in range(2):
        prompt = base_prompt
        if attempt:
            prompt += (
                "\nThe previous answer was invalid. Return a clean filename stem only, "
                "with no Chinese characters and no repeated fragments."
            )
        messages = [{"role": "user", "content": prompt}]
        result = None
        if resolved_model == "qwen":
            result = ai_client.call_qwen(messages, max_tokens=500, request_label="translation.filename")
        elif resolved_model == "kimi":
            result = ai_client.call_kimi(messages, max_tokens=500, request_label="translation.filename")
        elif resolved_model == "deepseek":
            result = ai_client.call_deepseek(messages, max_tokens=500, request_label="translation.filename")
        elif resolved_model == "arkclaw":
            result = ai_client.call_arkclaw(messages, max_tokens=500, request_label="translation.filename")

        if result is None:
            result = ai_client.chat(messages, max_tokens=500, fallback=True, request_label="translation.filename.fallback", excluded_providers={resolved_model})

        sanitized = _sanitize_translated_filename(result, filename, target_lang) if result else None
        if sanitized:
            return sanitized

    return filename


def _run_translate_thread(doc_id: int, file_path: str, ext: str, filename: str,
                          engine: str, model: str, source_lang: str, target_lang: str,
                          memory_bank: str = "", memory_file_ids=None):
    """Background thread that performs the actual translation and updates the DB record."""
    db = SessionLocal()
    legacy_workdir = ""
    _set_memory_bank(memory_bank)
    _set_memory_file_ids(memory_file_ids=memory_file_ids)
    _reset_translation_usage_stats()
    try:
        started_at = time.perf_counter()
        timeout_seconds = _translation_task_timeout_seconds()
        _set_current_translation_doc(doc_id, deadline=time.monotonic() + timeout_seconds)
        with _translate_tasks_lock:
            _translate_tasks[doc_id] = {
                "status": "processing",
                "error": None,
                "stage": "preparing",
                "progress": 0.0,
                "started_at": datetime.utcnow().isoformat(),
                "updated_at": datetime.utcnow().isoformat(),
            }
        _set_translation_progress("preparing", 0)

        source_lang = _resolve_source_language(source_lang, target_lang, file_path=file_path, ext=ext)
        _ensure_translation_direction(source_lang, target_lang)

        doc = db.query(TranslationDoc).filter(TranslationDoc.id == doc_id).first()
        if doc and doc.source_lang != source_lang:
            doc.source_lang = source_lang
            db.commit()

        if not os.path.exists(TRANSLATION_OUTPUT_DIR):
            os.makedirs(TRANSLATION_OUTPUT_DIR, exist_ok=True)

        base_name = os.path.splitext(filename)[0]
        if _keeps_original_filename(ext):
            # DITA/XLIFF identities are referenced by href/xref and CAT tooling,
            # so the delivered file keeps its original name verbatim.
            translated_filename = base_name
        else:
            translated_filename = _translate_filename(base_name, source_lang, target_lang, model, engine=engine, db=db)
        output_filename = f"{translated_filename}{ext}"
        output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
        bilingual_filename = ""

        # Legacy binary Office files are translated through their OOXML twin so
        # the formatting-preserving handlers apply, then converted back on write.
        ooxml_ext = LEGACY_OFFICE_TO_OOXML.get(ext)
        working_ext = f".{ooxml_ext}" if ooxml_ext else ext
        working_path = file_path
        if working_ext != ext:
            _set_translation_progress("preparing", 2)
            legacy_workdir = tempfile.mkdtemp(prefix="legacy_src_")
            try:
                working_path = _convert_office_format(
                    file_path, working_ext.lstrip("."), legacy_workdir
                )
            except Exception:
                shutil.rmtree(legacy_workdir, ignore_errors=True)
                raise

        all_original_parts = []
        all_translated_parts = []
        _set_translation_progress("translating", 5)

        if working_ext == ".zip":
            zip_bytes, orig, trans = _translate_zip_archive(
                working_path, engine, model, source_lang, target_lang, db
            )
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            with open(output_path, "wb") as f:
                f.write(zip_bytes)
        elif working_ext in DITA_TRANSLATION_EXTENSIONS:
            translated_xml, orig, trans = _translate_dita_xml(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(translated_xml)
        elif working_ext in XLIFF_TRANSLATION_EXTENSIONS:
            translated_xml, orig, trans = _translate_xlf_xml(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(translated_xml)
        elif working_ext == ".pptx":
            translated_bytes, orig, trans = _translate_pptx_xml(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            output_filename = f"{translated_filename}_单语{ext}"
            output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
            bilingual_filename = f"{translated_filename}_原文-译文{ext}"
            reverse_bilingual_filename = f"{translated_filename}_译文-原文{ext}"
            _write_translation_output(output_path, translated_bytes, working_ext, ext)
            try:
                translation_map = dict(zip(orig, trans))
                bilingual_bytes = _build_bilingual_pptx(working_path, translation_map, "source")
                bilingual_output = os.path.join(TRANSLATION_OUTPUT_DIR, bilingual_filename)
                _write_translation_output(bilingual_output, bilingual_bytes, working_ext, ext)
                reverse_bilingual_bytes = _build_bilingual_pptx(
                    working_path, translation_map, "target"
                )
                reverse_bilingual_output = os.path.join(TRANSLATION_OUTPUT_DIR, reverse_bilingual_filename)
                _write_translation_output(reverse_bilingual_output, reverse_bilingual_bytes, working_ext, ext)
            except Exception as bilingual_exc:
                # Single-language output is still valid; do not fail the whole job.
                bilingual_filename = ""
                print(f"[translation] bilingual pptx build failed: {bilingual_exc}", file=sys.stderr)
        elif working_ext == ".idml":
            translated_bytes, orig, trans = _translate_idml(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.append("\n".join(orig))
            all_translated_parts.append("\n".join(trans))
            with open(output_path, "wb") as f:
                f.write(translated_bytes)
        elif working_ext == ".docx":
            translated_bytes, orig, trans = _translate_docx(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            output_filename = f"{translated_filename}_单语{ext}"
            output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
            bilingual_filename = f"{translated_filename}_原文-译文{ext}"
            reverse_bilingual_filename = f"{translated_filename}_译文-原文{ext}"
            _write_translation_output(output_path, translated_bytes, working_ext, ext)
            try:
                translation_map = dict(zip(orig, trans))
                bilingual_bytes = _build_bilingual_docx(
                    working_path, translation_map, "source", target_lang
                )
                bilingual_output = os.path.join(TRANSLATION_OUTPUT_DIR, bilingual_filename)
                _write_translation_output(bilingual_output, bilingual_bytes, working_ext, ext)
                reverse_bilingual_bytes = _build_bilingual_docx(
                    working_path, translation_map, "target", target_lang
                )
                reverse_bilingual_output = os.path.join(TRANSLATION_OUTPUT_DIR, reverse_bilingual_filename)
                _write_translation_output(reverse_bilingual_output, reverse_bilingual_bytes, working_ext, ext)
            except Exception as bilingual_exc:
                # Single-language output is still valid; do not fail the whole job.
                bilingual_filename = ""
                print(f"[translation] bilingual docx build failed: {bilingual_exc}", file=sys.stderr)
        elif working_ext == ".xlsx":
            translated_bytes, orig, trans = _translate_xlsx(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            output_filename = f"{translated_filename}_单语{ext}"
            output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)
            bilingual_filename = f"{translated_filename}_原文-译文{ext}"
            reverse_bilingual_filename = f"{translated_filename}_译文-原文{ext}"
            _write_translation_output(output_path, translated_bytes, working_ext, ext)
            try:
                translation_map = dict(zip(orig, trans))
                bilingual_bytes = _build_bilingual_xlsx(working_path, translation_map, "source")
                bilingual_output = os.path.join(TRANSLATION_OUTPUT_DIR, bilingual_filename)
                _write_translation_output(bilingual_output, bilingual_bytes, working_ext, ext)
                reverse_bilingual_bytes = _build_bilingual_xlsx(
                    working_path, translation_map, "target"
                )
                reverse_bilingual_output = os.path.join(TRANSLATION_OUTPUT_DIR, reverse_bilingual_filename)
                _write_translation_output(reverse_bilingual_output, reverse_bilingual_bytes, working_ext, ext)
            except Exception as bilingual_exc:
                bilingual_filename = ""
                print(f"[translation] bilingual xlsx build failed: {bilingual_exc}", file=sys.stderr)
        elif working_ext == ".md":
            translated_bytes, orig, trans = _translate_markdown(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            with open(output_path, "wb") as f:
                f.write(translated_bytes)
        elif working_ext == ".pdf":
            translated_bytes, orig, trans = _translate_pdf(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            with open(output_path, "wb") as f:
                f.write(translated_bytes)
        elif working_ext in IMAGE_TRANSLATION_EXTENSIONS:
            translated_bytes, orig, trans = _translate_image(working_path, engine, model, source_lang, target_lang, db)
            all_original_parts.extend(orig)
            all_translated_parts.extend(trans)
            with open(output_path, "wb") as f:
                f.write(translated_bytes)
        elif working_ext == ".txt":
            content = _read_text_file_with_fallback(working_path)
            if not content.strip():
                raise Exception("无法从文件中提取文本内容")
            translated = _do_translate(content, engine, model, source_lang, target_lang, db)
            all_original_parts.append(content)
            all_translated_parts.append(translated)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(translated)
        else:
            content = parse_file(working_path)
            if not content.strip():
                raise Exception("无法从文件中提取文本内容")
            translated = _do_translate(content, engine, model, source_lang, target_lang, db)
            all_original_parts.append(content)
            all_translated_parts.append(translated)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(translated)

        original_content = "\n\n".join(all_original_parts)
        translated_content = "\n\n".join(all_translated_parts)
        bilingual_pairs = _dump_bilingual_pairs(
            (orig, trans) for orig, trans in zip_longest(all_original_parts, all_translated_parts, fillvalue="")
        )
        _set_translation_progress("saving", 95)

        doc = db.query(TranslationDoc).filter(TranslationDoc.id == doc_id).first()
        if doc:
            doc.translated_filename = output_filename
            doc.bilingual_filename = bilingual_filename
            doc.original_content = original_content[:8000]
            doc.translated_content = translated_content[:8000]
            doc.bilingual_pairs = bilingual_pairs
            doc.original_preview = original_content[:500] + "..." if len(original_content) > 500 else original_content
            doc.translated_preview = translated_content[:500] + "..." if len(translated_content) > 500 else translated_content
            try:
                _run_translation_self_check(doc, db)
            except Exception as self_check_exc:
                # A failed self-check must never discard a finished translation.
                logger.warning("翻译自检失败: %s", self_check_exc)
            usage_stats = _snapshot_translation_usage_stats()
            doc.memory_matches = _serialize_memory_matches(_collect_fuzzy_memory_matches())
            total_chars = len(original_content)
            total_words = _count_translatable_text_units(original_content)
            doc.source_char_count = total_chars
            doc.ai_char_count = min(total_chars, usage_stats["ai_char_count"])
            doc.memory_char_count = min(total_chars, usage_stats["memory_char_count"])
            doc.source_word_count = total_words
            doc.ai_word_count = min(total_words, usage_stats["ai_word_count"])
            doc.memory_word_count = min(total_words, usage_stats["memory_word_count"])
            doc.duration_ms = max(0, int((time.perf_counter() - started_at) * 1000))
            _fill_translation_doc_file_size(doc)
            db.commit()
            _clear_translation_stats_cache(doc.batch_id)
            bilingual_filename = str(doc.bilingual_filename or bilingual_filename)

        with _translate_tasks_lock:
            _translate_tasks[doc_id] = {
                "status": "completed",
                "error": None,
                "translated_filename": output_filename,
                "bilingual_filename": bilingual_filename,
            }

    except Exception as e:
        error_msg = str(e)
        canceled = isinstance(e, TranslationCancelled)
        doc = db.query(TranslationDoc).filter(TranslationDoc.id == doc_id).first()
        if doc:
            prefix = CANCELED_TRANSLATION_PREFIX if canceled else "ERROR:"
            doc.translated_filename = f"{prefix}{error_msg[:200]}"
            db.commit()
            _clear_translation_stats_cache(doc.batch_id)
        with _translate_tasks_lock:
            _translate_tasks[doc_id] = {
                "status": "canceled" if canceled else "error",
                "error": error_msg,
            }
    finally:
        _set_current_translation_doc(None, deadline=None)
        if legacy_workdir:
            shutil.rmtree(legacy_workdir, ignore_errors=True)
        db.close()


OCR_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


@router.post("/ocr-image")
async def ocr_pasted_image(
    file: UploadFile = File(...),
    current_user: UserOut = Depends(get_current_active_user),
):
    filename = file.filename or "pasted-image.png"
    ext = os.path.splitext(filename)[1].lower()
    content_type = (file.content_type or "").lower()
    if ext not in OCR_IMAGE_EXTENSIONS and not content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="仅支持粘贴 PNG、JPG 等图片进行文字识别")
    suffix = ext if ext in OCR_IMAGE_EXTENSIONS else ".png"
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
            tmp_path = tmp_file.name
            content = await file.read()
            if not content:
                raise HTTPException(status_code=400, detail="图片内容为空")
            tmp_file.write(content)
        try:
            text = _ocr_image_file_to_text(tmp_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"text": text}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


@router.post("/translate", response_model=TranslationResponse)
async def translate_text(
    req: TranslationRequest,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    req.model = _normalize_ai_model(req.model)
    engine = req.engine
    _set_memory_bank(req.memory_bank)
    _set_memory_file_ids(memory_file_ids=req.memory_file_ids, memory_file_id=req.memory_file_id)
    _reset_translation_usage_stats()
    _reset_memory_match_trace()
    resolved_source_lang = _resolve_source_language(req.source_lang, req.target_lang, text=req.content)
    _ensure_translation_direction(resolved_source_lang, req.target_lang)
    source_char_count = len(req.content)
    source_word_count = _count_translatable_text_units(req.content)

    translated = _do_translate(req.content, engine, req.model, resolved_source_lang, req.target_lang, db)
    doc_record = TranslationDoc(
        filename=f"text_{datetime.now().strftime('%Y%m%d%H%M%S')}",
        file_type="text",
        source_lang=resolved_source_lang,
        target_lang=req.target_lang,
        engine=engine,
        model=req.model,
        original_content=req.content[:8000],
        translated_content=translated[:8000],
        bilingual_pairs=_dump_bilingual_pairs([(req.content, translated)]),
        user_id=current_user.id,
    )
    try:
        _run_translation_self_check(doc_record, db)
        repaired_pairs = _load_bilingual_pairs(doc_record)
        if repaired_pairs:
            translated = str(repaired_pairs[0].get("target") or translated)
    except Exception as exc:
        logger.warning("文本翻译自检失败: %s", exc)

    usage_stats = _snapshot_translation_usage_stats()
    from_memory = usage_stats["memory_char_count"] > 0 or bool(getattr(_thread_locals, "memory_used_for_translation", False))
    from_ai = usage_stats["ai_char_count"] > 0

    memory_bank_created = False
    if engine == "hybrid" and from_ai and not from_memory:
        _, memory_bank_created = _ensure_memory_bank_entry(
            db=db,
            source_text=req.content,
            translated_text=translated,
            source_lang=resolved_source_lang,
            target_lang=req.target_lang,
            tags=req.memory_bank or ""
        )

    memory_matches = _collect_fuzzy_memory_matches() if from_memory else []
    doc_record.translated_content = translated[:8000]
    doc_record.bilingual_pairs = _dump_bilingual_pairs([(req.content, translated)])
    doc_record.source_char_count = source_char_count
    doc_record.ai_char_count = usage_stats["ai_char_count"]
    doc_record.memory_char_count = usage_stats["memory_char_count"]
    doc_record.source_word_count = source_word_count
    doc_record.ai_word_count = usage_stats["ai_word_count"]
    doc_record.memory_word_count = usage_stats["memory_word_count"]
    doc_record.memory_matches = _serialize_memory_matches(memory_matches)
    db.add(doc_record)
    db.commit()
    _clear_translation_stats_cache()
    if memory_bank_created:
        _clear_memory_candidate_cache()

    return TranslationResponse(
        original=req.content,
        translated=translated,
        engine_used="memory" if engine == "memory" else engine,
        from_memory=from_memory,
        from_ai=from_ai,
        source_word_count=source_word_count,
        ai_word_count=usage_stats["ai_word_count"],
        memory_word_count=usage_stats["memory_word_count"],
        memory_matches=memory_matches,
    )


@router.get("/stats")
async def get_translation_stats(
    batch_id: str = Query(None),
    db: Session = Depends(get_db),
    _: UserOut = Depends(require_admin),
):
    cached = _get_cached_translation_stats(batch_id)
    if cached is not None:
        return cached

    all_docs = db.query(TranslationDoc).all()
    docs_updated = False
    for doc in all_docs:
        word_counts = _normalize_doc_word_counts(doc)
        if word_counts["dirty"]:
            doc.source_word_count = word_counts["source_word_count"]
            doc.ai_word_count = word_counts["ai_word_count"]
            doc.memory_word_count = word_counts["memory_word_count"]
            docs_updated = True
    if docs_updated:
        db.commit()

    payload = _build_translation_stats_payload(db, batch_id)
    _set_cached_translation_stats(batch_id, payload)
    return payload


@router.get("/providers/status")
async def get_translation_provider_status(_: UserOut = Depends(get_current_active_user)):
    return ai_client.provider_status(include_health=True)


@router.post("/translate/file")
async def translate_file(
    file: UploadFile = File(...),
    engine: str = Form("hybrid"),
    model: str = Form("kimi"),
    source_lang: str = Form("auto"),
    target_lang: str = Form("en"),
    memory_bank: str = Form(""),
    memory_file_id: int = Form(None),
    memory_file_ids: list[int] = Form([]),
    batch_id: str = Form(""),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    model = _normalize_ai_model(model)
    if not os.path.exists(UPLOAD_DIR):
        os.makedirs(UPLOAD_DIR, exist_ok=True)

    filename = file.filename
    file_path = os.path.join(UPLOAD_DIR, filename)

    try:
        with open(file_path, "wb") as buffer:
            while chunk := await file.read(1024 * 1024):
                buffer.write(chunk)
    except Exception as e:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise HTTPException(status_code=500, detail=f"文件保存失败: {str(e)}")

    ext = os.path.splitext(filename)[1].lower()
    if ext in UNSUPPORTED_TRANSLATION_EXTENSIONS:
        raise HTTPException(status_code=400, detail="当前文件格式暂不支持文档翻译，请改用 Word、Excel、PPT、PDF、Markdown、TXT、DITA、XLF 或 DITA 包（ZIP）文件")

    resolved_source_lang = _resolve_source_language(source_lang, target_lang, file_path=file_path, ext=ext)
    _ensure_translation_direction(resolved_source_lang, target_lang)

    doc = TranslationDoc(
        filename=filename,
        file_type=ext.replace(".", ""),
        source_lang=resolved_source_lang,
        target_lang=target_lang,
        engine=engine,
        model=model if engine != "memory" else "memory",
        original_content="",
        translated_content="",
        translated_filename="",
        original_preview="",
        translated_preview="",
        batch_id=(batch_id or "").strip(),
        user_id=current_user.id,
        file_size=os.path.getsize(file_path) if os.path.exists(file_path) else 0,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    _clear_translation_stats_cache(doc.batch_id)

    thread = threading.Thread(
        target=_run_translate_thread,
        args=(doc.id, file_path, ext, filename, engine, model, resolved_source_lang, target_lang, memory_bank, _normalize_memory_file_ids(memory_file_ids=memory_file_ids, memory_file_id=memory_file_id)),
        daemon=True
    )
    thread.start()

    return {
        "message": "翻译任务已提交",
        "doc_id": doc.id,
        "original_filename": filename,
        "download_url": f"/api/translation/download/{doc.id}"
    }


@router.get("/translate/file/{doc_id}/status")
async def get_translate_file_status(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)

    orig_filename = doc.filename or ""
    fn = doc.translated_filename or ""
    usage = _normalize_doc_word_counts(doc)

    def _status_payload(**kwargs):
        return {
            "doc_id": doc_id,
            "original_filename": orig_filename,
            "source_word_count": usage["source_word_count"],
            "ai_word_count": usage["ai_word_count"],
            "memory_word_count": usage["memory_word_count"],
            **kwargs,
        }

    # Prefer persisted terminal states so stale in-memory task flags cannot keep
    # the frontend stuck in a perpetual "processing" state.
    if fn.startswith("ERROR:"):
        with _translate_tasks_lock:
            _translate_tasks[doc_id] = {"status": "error", "error": fn[6:]}
        return _status_payload(status="error", error=fn[6:])

    if fn.startswith(CANCELED_TRANSLATION_PREFIX):
        cancel_message = fn[len(CANCELED_TRANSLATION_PREFIX):] or "翻译已停止"
        with _translate_tasks_lock:
            _translate_tasks[doc_id] = {"status": "canceled", "error": cancel_message}
        return _status_payload(status="canceled", error=cancel_message)

    if fn:
        with _translate_tasks_lock:
            _translate_tasks[doc_id] = {
                "status": "completed",
                "error": None,
                "translated_filename": fn,
            }
        return _status_payload(
            status="completed",
            translated_filename=fn,
            bilingual_filename=doc.bilingual_filename or "",
            download_url=f"/api/translation/download/{doc_id}",
            bilingual_download_url=(
                f"/api/translation/download/{doc_id}?variant=bilingual"
                if doc.bilingual_filename else None
            ),
            memory_matches=_load_doc_memory_matches(doc),
            self_check=_self_check_payload(doc),
            error=None,
        )

    with _translate_tasks_lock:
        task = _translate_tasks.get(doc_id)

    if task:
        stage = task.get("stage")
        progress = task.get("progress")
        if task.get("status") == "processing":
            now = datetime.utcnow()
            started = _task_started_at(task) or doc.created_at
            updated = _task_updated_at(task)
            total_timeout = _translation_task_timeout_seconds()
            stall_timeout = _translation_task_stall_timeout_seconds()
            stalled = bool(updated and now - updated > timedelta(seconds=stall_timeout))
            expired = bool(started and now - started > timedelta(seconds=total_timeout))
            if stalled or expired:
                # A stuck thread must not keep the frontend in "processing" forever.
                error_msg = (
                    f"翻译停滞超过 {stall_timeout // 60} 分钟，已自动终止，请重试或拆分文档"
                    if stalled
                    else f"翻译任务超时（超过 {total_timeout // 60} 分钟），请拆分文档后重试"
                )
                with _translate_tasks_lock:
                    current = _translate_tasks.get(doc_id)
                    if current is None or current.get("status") == "processing":
                        _translate_tasks[doc_id] = {"status": "error", "error": error_msg}
                if not str(doc.translated_filename or "").startswith("ERROR:"):
                    doc.translated_filename = f"ERROR:{error_msg[:200]}"
                    db.commit()
                    _clear_translation_stats_cache(doc.batch_id)
                return _status_payload(status="error", error=error_msg)
        task_bilingual = task.get("bilingual_filename", "")
        return _status_payload(
            status=task["status"],
            error=task.get("error"),
            translated_filename=task.get("translated_filename", ""),
            bilingual_filename=task_bilingual,
            download_url=f"/api/translation/download/{doc_id}" if task["status"] == "completed" else None,
            bilingual_download_url=(
                f"/api/translation/download/{doc_id}?variant=bilingual"
                if task["status"] == "completed" and task_bilingual else None
            ),
            memory_matches=_load_doc_memory_matches(doc),
            self_check=_self_check_payload(doc),
            stage=stage,
            progress=progress,
        )

    if fn == "":
        if doc.created_at and datetime.utcnow() - doc.created_at > timedelta(minutes=10):
            error_msg = "翻译任务已中断，请重新提交文件翻译"
            doc.translated_filename = f"ERROR:{error_msg}"
            db.commit()
            return _status_payload(status="error", error=error_msg)
        return _status_payload(status="processing", error=None)
    return _status_payload(status="processing", error=None)


@router.post("/translate/file/{doc_id}/cancel")
async def cancel_translate_file(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)

    fn = str(doc.translated_filename or "")
    usage = _normalize_doc_word_counts(doc)

    def _cancel_payload(**kwargs):
        return {
            "doc_id": doc_id,
            "original_filename": doc.filename or "",
            "source_word_count": usage["source_word_count"],
            "ai_word_count": usage["ai_word_count"],
            "memory_word_count": usage["memory_word_count"],
            **kwargs,
        }

    if fn.startswith("ERROR:"):
        return _cancel_payload(status="error", error=fn[6:])
    if fn.startswith(CANCELED_TRANSLATION_PREFIX):
        cancel_message = fn[len(CANCELED_TRANSLATION_PREFIX):] or "翻译已停止"
        return _cancel_payload(status="canceled", error=cancel_message)
    if fn:
        return _cancel_payload(
            status="completed",
            translated_filename=fn,
            download_url=f"/api/translation/download/{doc_id}",
            error=None,
        )

    _mark_translation_canceled(doc_id, db)
    return _cancel_payload(status="canceled", error="翻译已停止")


@router.get("/download/{doc_id}")
async def download_translated_file(
    doc_id: int,
    variant: str = Query("monolingual", pattern="^(monolingual|bilingual)$"),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)

    if variant == "bilingual":
        # Rebuild from stored pairs so downloads always reflect the current
        # pairing logic instead of a file generated by an older build.
        pairs = _load_bilingual_pairs(doc)
        file_type = _translation_doc_file_type(doc)
        can_rebuild = (
            pairs
            and file_type in {"docx", "xlsx", "xlsm", "xltx", "xltm", "doc", "xls", "pptx", "ppt"}
            and _translation_source_path(doc)
            and _is_completed_translation_filename(str(doc.translated_filename or ""))
        )
        if can_rebuild:
            try:
                content, filename = _render_bilingual_export(doc, pairs, "source")
            except Exception as exc:
                logger.warning("双语下载重建失败，改用已存文件: %s", exc)
            else:
                media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                if filename.lower().endswith((".xls",)):
                    media_type = "application/vnd.ms-excel"
                elif filename.lower().endswith((".doc",)):
                    media_type = "application/msword"
                elif filename.lower().endswith((".xlsx", ".xlsm", ".xltx", ".xltm")):
                    media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                elif filename.lower().endswith(".ppt"):
                    media_type = "application/vnd.ms-powerpoint"
                elif filename.lower().endswith(".pptx"):
                    media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
                headers = {
                    "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
                }
                return StreamingResponse(
                    io.BytesIO(content),
                    media_type=media_type,
                    headers=headers,
                )
        output_filename = doc.bilingual_filename or ""
        if not output_filename:
            raise HTTPException(status_code=404, detail="该文档没有双语译文")
    else:
        output_filename = doc.translated_filename
    if not output_filename or output_filename.startswith("ERROR:"):
        raise HTTPException(status_code=404, detail="翻译尚未完成或失败")

    output_path = os.path.join(TRANSLATION_OUTPUT_DIR, output_filename)

    if os.path.exists(output_path):
        media_type = "application/octet-stream"
        if output_filename.endswith(".zip"):
            media_type = "application/zip"
        elif output_filename.endswith((".xlf", ".xliff")):
            media_type = "application/xliff+xml"
        elif output_filename.endswith((".dita", ".ditamap", ".xml")):
            media_type = "application/xml"
        elif output_filename.endswith(".idml"):
            media_type = "application/vnd.adobe.indesign-idml-package"
        elif output_filename.endswith(".doc"):
            media_type = "application/msword"
        elif output_filename.endswith(".xls"):
            media_type = "application/vnd.ms-excel"
        elif output_filename.endswith(".ppt"):
            media_type = "application/vnd.ms-powerpoint"
        elif output_filename.endswith((".docx", ".docm")):
            media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        elif output_filename.endswith((".xlsx", ".xlsm", ".xltx", ".xltm")):
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif output_filename.endswith(".pptx"):
            media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        return FileResponse(
            path=output_path,
            filename=output_filename,
            media_type=media_type
        )

    raise HTTPException(status_code=404, detail="文件不存在")


@router.get("/docs/{doc_id}/export/bilingual")
async def export_bilingual_document(
    doc_id: int,
    order: str = "source",
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    if not _is_completed_translation_filename(str(doc.translated_filename or "")):
        raise HTTPException(status_code=404, detail="翻译尚未完成或失败")

    pairs = _load_bilingual_pairs(doc)
    if not pairs:
        raise HTTPException(status_code=404, detail="暂无可导出的双语对照内容")

    content, filename = _render_bilingual_export(doc, pairs, order)
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"}
    media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if filename.lower().endswith((".xls",)):
        media_type = "application/vnd.ms-excel"
    elif filename.lower().endswith((".doc",)):
        media_type = "application/msword"
    elif filename.lower().endswith((".ppt",)):
        media_type = "application/vnd.ms-powerpoint"
    elif filename.lower().endswith(".pptx"):
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    elif filename.lower().endswith((".xlsx", ".xlsm", ".xltx", ".xltm")):
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return StreamingResponse(
        io.BytesIO(content),
        media_type=media_type,
        headers=headers,
    )


@router.post("/export/bilingual")
async def export_bilingual_text(
    req: BilingualExportRequest,
    _: UserOut = Depends(get_current_active_user),
):
    source_text = str(req.source_text or "").strip()
    translated_text = str(req.translated_text or "").strip()
    if not source_text and not translated_text:
        raise HTTPException(status_code=400, detail="原文和译文不能为空")

    doc = TranslationDoc(
        filename=req.filename or "text",
        source_lang=req.source_lang,
        target_lang=req.target_lang,
    )
    pairs = _split_text_pairs(source_text, translated_text)
    content, filename = _build_bilingual_text_docx(
        doc,
        pairs,
        req.order,
    )
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"}
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=headers,
    )


def _split_text_pairs(source_text: str, translated_text: str) -> list[dict]:
    """Split blank-line separated text so each paragraph keeps its own pair."""
    source_parts = [part.strip() for part in source_text.split("\n\n") if part.strip()]
    target_parts = [part.strip() for part in translated_text.split("\n\n") if part.strip()]
    if source_parts and len(source_parts) == len(target_parts):
        return [{"source": s, "target": t} for s, t in zip(source_parts, target_parts)]
    return [{"source": source_text, "target": translated_text}]


@router.get("/docs/{doc_id}/preview")
async def preview_translated_file(
    doc_id: int,
    variant: str = Query("monolingual", pattern="^(monolingual|bilingual)$"),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    return _build_translation_preview_payload(doc, variant)


@router.get("/docs/{doc_id}/raw")
async def get_raw_translated_file(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    output_path = _translation_output_path(doc)
    if not output_path or not os.path.exists(output_path):
        raise HTTPException(status_code=404, detail="译文文件不存在")
    output_filename = os.path.basename(output_path)
    file_type = _translation_doc_file_type(doc)
    media_types = {
        "pdf": "application/pdf",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "bmp": "image/bmp",
        "webp": "image/webp",
        "svg": "image/svg+xml",
    }
    return FileResponse(
        path=output_path,
        media_type=media_types.get(file_type, "application/octet-stream"),
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(output_filename, safe='')}"
        },
    )


@router.get("/reviewed-docs")
async def get_reviewed_documents(db: Session = Depends(get_db), _: UserOut = Depends(require_admin)):
    reviews = get_reviews(db)
    reviewed_doc_ids = set()
    for review in reviews:
        if review.status == "completed":
            reviewed_doc_ids.add(review.document_id)

    documents = get_documents(db, limit=500)
    result = []
    for doc in documents:
        if doc.id in reviewed_doc_ids:
            result.append({
                "id": doc.id,
                "filename": doc.filename,
                "file_type": doc.file_type,
                "preview": doc.preview,
                "created_at": doc.created_at.isoformat() if doc.created_at else None
            })

    return result


@router.get("/memory/banks")
async def get_banks(db: Session = Depends(get_db), _: UserOut = Depends(require_admin)):
    """Return list of distinct memory bank names (tags) available for translation."""
    banks = get_memory_banks(db)
    return {"banks": banks}


@router.get("/memory", response_model=list[MemoryEntryOut])
async def list_memory_entries(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, le=500),
    keyword: str = Query(None),
    db: Session = Depends(get_db),
    _: UserOut = Depends(require_admin),
):
    return get_memory_entries(db, skip=skip, limit=limit, keyword=keyword)


@router.post("/memory", response_model=MemoryEntryOut)
async def add_memory_entry(entry: MemoryEntry, db: Session = Depends(get_db), _: UserOut = Depends(require_admin)):
    return create_memory_entry(
        db=db,
        source_text=entry.source_text,
        translated_text=entry.translated_text,
        source_lang=entry.source_lang,
        target_lang=entry.target_lang,
        tags=entry.tags
    )


@router.post("/memory/file-entry")
async def add_memory_file_entry(entry: MemoryFileEntryRequest, db: Session = Depends(get_db), _: UserOut = Depends(require_admin)):
    memory_file = db.query(KnowledgeFile).filter(KnowledgeFile.id == entry.memory_file_id).first()
    if not memory_file:
        raise HTTPException(status_code=404, detail="记忆库文件不存在")

    if not os.path.exists(memory_file.file_path):
        raise HTTPException(status_code=404, detail="记忆库源文件不存在")

    file_type = str(memory_file.file_type or "").lower()
    if file_type not in WRITABLE_MEMORY_FILE_TYPES:
        raise HTTPException(status_code=400, detail="当前仅支持写入 Excel/CSV/TSV 记忆库文件")

    source_text = (entry.source_text or "").strip()
    translated_text = (entry.translated_text or "").strip()
    if not source_text or not translated_text:
        raise HTTPException(status_code=400, detail="原文和译文不能为空")

    resolved_source_lang = _resolve_source_language(entry.source_lang, entry.target_lang, text=source_text)
    _ensure_translation_direction(resolved_source_lang, entry.target_lang)

    original_file_bytes = b""
    try:
        with open(memory_file.file_path, "rb") as existing_file:
            original_file_bytes = existing_file.read()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取记忆库源文件失败: {str(exc)}")

    seed_file_path = _build_memory_seed_file_path(memory_file)
    seed_file_existed = seed_file_path.exists()
    seed_original_bytes = b""
    if seed_file_existed:
        try:
            with open(seed_file_path, "rb") as seed_file:
                seed_original_bytes = seed_file.read()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"读取记忆库 seed 文件失败: {str(exc)}")

    try:
        if file_type in {"csv", "tsv"}:
            _append_memory_entry_to_delimited_file(
                memory_file=memory_file,
                source_text=source_text,
                translated_text=translated_text,
                source_lang=resolved_source_lang,
                target_lang=entry.target_lang,
            )
        else:
            _append_memory_entry_to_excel(
                memory_file=memory_file,
                source_text=source_text,
                translated_text=translated_text,
                source_lang=resolved_source_lang,
                target_lang=entry.target_lang,
            )
        _sync_memory_file_to_seed(memory_file)
        _, memory_bank_created = _ensure_memory_bank_entry(
            db=db,
            source_text=source_text,
            translated_text=translated_text,
            source_lang=resolved_source_lang,
            target_lang=entry.target_lang,
        )
        memory_file.file_size = os.path.getsize(memory_file.file_path)
        memory_file.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(memory_file)
        if memory_bank_created:
            _clear_memory_candidate_cache()
        _invalidate_memory_file_cache(memory_file.id)
    except HTTPException:
        db.rollback()
        try:
            with open(memory_file.file_path, "wb") as existing_file:
                existing_file.write(original_file_bytes)
        except OSError:
            pass
        try:
            if seed_file_existed:
                with open(seed_file_path, "wb") as seed_file:
                    seed_file.write(seed_original_bytes)
            elif seed_file_path.exists():
                seed_file_path.unlink()
        except OSError:
            pass
        raise
    except Exception as exc:
        db.rollback()
        try:
            with open(memory_file.file_path, "wb") as existing_file:
                existing_file.write(original_file_bytes)
        except OSError:
            pass
        try:
            if seed_file_existed:
                with open(seed_file_path, "wb") as seed_file:
                    seed_file.write(seed_original_bytes)
            elif seed_file_path.exists():
                seed_file_path.unlink()
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"写入记忆库文件失败: {str(exc)}")

    return {
        "message": "已写入记忆库文件",
        "memory_file_id": memory_file.id,
        "filename": memory_file.filename,
        "file_type": file_type,
        "saved_to_memory_bank": True,
    }


@router.delete("/memory/{entry_id}")
async def remove_memory_entry(entry_id: int, db: Session = Depends(get_db), _: UserOut = Depends(require_admin)):
    entry = delete_memory_entry(db, entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Memory entry not found")
    return {"message": "Memory entry deleted successfully"}


@router.get("/docs", response_model=list[TranslationDocOut])
async def list_translation_docs(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, le=500),
    batch_id: str = Query(""),
    completed_only: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    query = _apply_translation_doc_scope(db.query(TranslationDoc), current_user)
    normalized_batch_id = (batch_id or "").strip()
    if normalized_batch_id:
        query = query.filter(TranslationDoc.batch_id == normalized_batch_id)
    if completed_only:
        query = query.filter(TranslationDoc.translated_filename != "")
        query = query.filter(~TranslationDoc.translated_filename.like("ERROR:%"))
        query = query.filter(~TranslationDoc.translated_filename.like(f"{CANCELED_TRANSLATION_PREFIX}%"))
    docs = query.order_by(TranslationDoc.created_at.desc()).offset(skip).limit(limit).all()
    docs_updated = False
    for doc in docs:
        word_counts = _normalize_doc_word_counts(doc)
        if word_counts["dirty"]:
            doc.source_word_count = word_counts["source_word_count"]
            doc.ai_word_count = word_counts["ai_word_count"]
            doc.memory_word_count = word_counts["memory_word_count"]
            docs_updated = True
        if _fill_translation_doc_file_size(doc):
            docs_updated = True
    if docs_updated:
        db.commit()
    return docs


@router.get("/docs/{doc_id}", response_model=TranslationDocOut)
async def get_translation_doc(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    word_counts = _normalize_doc_word_counts(doc)
    if word_counts["dirty"]:
        doc.source_word_count = word_counts["source_word_count"]
        doc.ai_word_count = word_counts["ai_word_count"]
        doc.memory_word_count = word_counts["memory_word_count"]
        db.commit()
    return doc


@router.get("/docs/{doc_id}/self-check", response_model=TranslationSelfCheckResult)
async def get_translation_self_check(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    return _self_check_payload(doc)


@router.post("/docs/{doc_id}/self-check", response_model=TranslationSelfCheckResult)
async def rerun_translation_self_check(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    if not _is_completed_translation_filename(str(doc.translated_filename or "")):
        raise HTTPException(status_code=400, detail="翻译尚未完成，无法自检")
    if not _load_bilingual_pairs(doc):
        raise HTTPException(status_code=400, detail="暂无可自检的翻译内容")
    try:
        _run_translation_self_check(doc, db)
    except Exception as exc:
        logger.warning("手动触发翻译自检失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"自检失败: {exc}") from exc
    db.commit()
    return _self_check_payload(doc)


@router.delete("/docs/{doc_id}")
async def delete_translation_doc(
    doc_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    doc = _require_translation_doc_access(db, doc_id, current_user)
    affected_batch_id = doc.batch_id
    db.delete(doc)
    db.commit()
    _clear_translation_stats_cache(affected_batch_id)
    return {"message": "Translation doc deleted successfully"}
