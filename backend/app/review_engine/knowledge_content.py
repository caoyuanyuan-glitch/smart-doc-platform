"""知识文件正文抽取：把上传的规范文件转成纯文本，供审核依据使用。

为什么要单独一个模块
--------------------
runtime 知识目录（`~/.smart-doc-platform/knowledge`）在部分机器上**文件级 ACL
拒绝读取**——目录 ACL 正常（用户有完全控制），但文件内容读回来是
PermissionError，连平台自己上传后立刻回读都失败。
这意味着「审核依据 = 平台知识库」这条链路一旦依赖物理文件就会断。

解法：**上传/编辑时把正文抽取出来存进 DB**（`knowledge_files.content`），
审核模块优先读 DB 正文，物理文件只作为回退。

正文抽取支持的文件类型与 `review_engine/knowledge_basis.py` 的读取能力保持一致：
md / txt / csv / tsv / json / xlsx / docx / pdf。
"""

from __future__ import annotations

import csv
import io
import json

# 正文入库的体积上限：超过此值的文件（如大 PDF、大 xlsx）不入库，
# 仍走物理文件 / seed 副本，避免 DB 膨胀。
MAX_CONTENT_CHARS = 400_000


def extract_text_from_bytes(raw: bytes, filename: str = "") -> str:
    """从原始字节抽取纯文本。失败返回空串（不抛异常）。"""
    if not raw:
        return ""
    name = (filename or "").lower()
    try:
        if name.endswith((".xlsx", ".xlsm")):
            return _extract_xlsx(raw)
        if name.endswith(".docx"):
            return _extract_docx(raw)
        if name.endswith(".pdf"):
            return _extract_pdf(raw)
        if name.endswith(".csv"):
            return _extract_csv(raw)
        if name.endswith(".json"):
            try:
                return json.dumps(json.loads(raw.decode("utf-8-sig", errors="ignore")),
                                  ensure_ascii=False, indent=2)[:MAX_CONTENT_CHARS]
            except Exception:
                pass
        return raw.decode("utf-8-sig", errors="ignore")
    except Exception:
        return ""


def _extract_xlsx(raw: bytes) -> str:
    try:
        from openpyxl import load_workbook
    except Exception:
        return ""
    try:
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:
        return ""
    lines: list[str] = []
    try:
        for sheet in workbook.worksheets:
            lines.append(f"[{sheet.title}]")
            for row in sheet.iter_rows(values_only=True):
                cells = [str(cell).strip() for cell in row if cell not in (None, "")]
                if cells:
                    lines.append(" | ".join(cells))
    except Exception:
        return ""
    finally:
        try:
            workbook.close()
        except Exception:
            pass
    return "\n".join(lines)[:MAX_CONTENT_CHARS]


def _extract_docx(raw: bytes) -> str:
    try:
        from docx import Document
    except Exception:
        return ""
    try:
        document = Document(io.BytesIO(raw))
    except Exception:
        return ""
    lines: list[str] = []
    try:
        for paragraph in document.paragraphs:
            text = (paragraph.text or "").strip()
            if text:
                lines.append(text)
        for table in document.tables:
            for row in table.rows:
                cells = [((cell.text or "").strip()) for cell in row.cells]
                if any(cells):
                    lines.append(" | ".join(cells))
    except Exception:
        return ""
    return "\n".join(lines)[:MAX_CONTENT_CHARS]


def _extract_pdf(raw: bytes) -> str:
    try:
        import fitz
    except Exception:
        return ""
    try:
        document = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        return ""
    lines: list[str] = []
    try:
        for page in document:
            text = page.get_text("text") or ""
            if text.strip():
                lines.append(text)
    except Exception:
        return ""
    finally:
        try:
            document.close()
        except Exception:
            pass
    return "\n".join(lines)[:MAX_CONTENT_CHARS]


def _extract_csv(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig", errors="ignore")
        reader = csv.reader(io.StringIO(text))
        lines = [" | ".join((cell or "").strip() for cell in row) for row in reader]
    except Exception:
        return ""
    return "\n".join(lines)[:MAX_CONTENT_CHARS]
