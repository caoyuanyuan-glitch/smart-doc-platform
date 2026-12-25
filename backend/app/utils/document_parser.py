import io
import os
import re
import shutil
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from docx import Document as DocxDocument
import markdown
from app.utils.file_utils import read_file_safe as _read_file_safe
from app.utils.office_convert import LEGACY_OFFICE_TO_OOXML, legacy_bytes_to_ooxml


@dataclass
class TextBlock:
    text: str
    page_num: int
    block_type: str
    bbox: tuple


_CAPTION_LABEL_RE = re.compile(
    r'^\s*(?:图|表|Figure|Fig\.?|Table)\s*[\d一二三四五六七八九十]+(?:[.\-]\d+)*',
    re.IGNORECASE,
)
_TABLE_DETECT_MAX_PAGES = 300
_TABLE_EXTRACT_MAX_ROWS = 200


def _is_caption_label(block: TextBlock) -> bool:
    text = str(getattr(block, 'text', '') or '').strip()
    if block.block_type == 'caption':
        return True
    if not text or '\n' in text or len(text) > 80:
        return False
    return bool(_CAPTION_LABEL_RE.match(text))


def _column_sort_key(blocks: list, page_width: float = 0.0):
    """Route-side sort key: keep multi-column pages read in column order.

    Blocks are assigned to left/right columns only when there is a horizontal
    gutter wider than 6% of the page width. Single-column pages retain the
    legacy (y, x) order so existing extraction remains byte-stable.
    """
    def legacy_key(block: TextBlock):
        return (block.page_num, round(block.bbox[1], 1), round(block.bbox[0], 1))

    if not page_width or len(blocks) < 2:
        return legacy_key

    gutter_threshold = max(1.0, float(page_width) * 0.06)
    spans = []
    for block in blocks:
        try:
            x0, _, x1, _ = [float(value or 0.0) for value in block.bbox[:4]]
        except (TypeError, ValueError):
            continue
        if x1 > x0:
            spans.append((block, x0, x1))
    if len(spans) < 2:
        return legacy_key

    mid = float(page_width) / 2.0
    right_starts = [x0 for _, x0, _ in spans if x0 >= mid]
    left_ends = [x1 for _, _, x1 in spans if x1 <= mid]
    gutter = max(0.0, min(right_starts) - max(left_ends)) if right_starts and left_ends else 0.0
    if gutter <= gutter_threshold:
        return legacy_key

    split_x = (max(left_ends) + min(right_starts)) / 2.0

    def column_index(block: TextBlock) -> int:
        try:
            x0, _, x1, _ = [float(value or 0.0) for value in block.bbox[:4]]
        except (TypeError, ValueError):
            return 1
        if x1 <= split_x:
            return 0
        if x0 >= split_x:
            return 1
        # A block crossing the gutter is full-width: keep it in flow order.
        return 2

    return lambda block: (
        block.page_num,
        column_index(block),
        round(block.bbox[1], 1),
        round(block.bbox[0], 1),
    )


def _caption_aware_sort_key(blocks: list, page_width: float = 0.0):
    """Keep a caption label and its continuation/object in adjacent order."""
    base_key = _column_sort_key(blocks, page_width)
    caption_followers = _caption_follower_ids(blocks)

    def contextual_key(block: TextBlock):
        if id(block) in caption_followers:
            return (*base_key(block)[:2], base_key(block)[2] - 0.01)
        return base_key(block)

    return contextual_key


def _caption_follower_ids(blocks: list) -> set:
    """标记紧跟题注标签后的短块，排序时与题注保持相邻。"""
    followers = set()
    ordered = sorted(blocks or [], key=_block_sort_key)
    for index, block in enumerate(ordered[:-1]):
        if not _is_caption_label(block):
            continue
        candidate = ordered[index + 1]
        if candidate.page_num != block.page_num:
            continue
        text = str(candidate.text or '').strip()
        if not text or '\n' in text or len(text) > 80:
            continue
        try:
            gap = float(candidate.bbox[1]) - float(block.bbox[3])
            height = max(1.0, float(block.bbox[3]) - float(block.bbox[1]))
        except (TypeError, ValueError, IndexError):
            continue
        if -height * 1.5 <= gap <= 24.0:
            followers.add(id(candidate))
    return followers


def _block_sort_key(block: TextBlock):
    return (block.page_num, round(block.bbox[1], 1), round(block.bbox[0], 1))


def _merge_pdf_paragraph_lines(text: str) -> str:
    paragraphs = re.split(r'\n{2,}', text)
    merged = []

    for paragraph in paragraphs:
        lines = [re.sub(r'\s+', ' ', line).strip() for line in paragraph.split('\n') if line.strip()]
        if not lines:
            continue

        current = lines[0]
        for line in lines[1:]:
            if re.match(r'^(?:\d+[\.)]|[-*•])\s*', line):
                current += '\n' + line
                continue
            if len(line.split()) <= 6 and re.match(r'^[A-Z][A-Za-z0-9 /&()_\-]{0,48}$', line):
                current += '\n' + line
                continue
            current += _paragraph_join_separator(current, line) + line
        merged.append(current)

    return '\n\n'.join(merged)


_CJK_TAIL_RE = re.compile(r'[\u3400-\u9fff]$')
_CJK_HEAD_RE = re.compile(r'^[\u3400-\u9fff]')


def _boundary_repeat_length(previous: str, next_line: str, max_unit: int = 8) -> int:
    """返回相邻两行在接缝处直接重复片段的最长长度（X 至少 2 个字符）。"""
    limit = min(len(previous), len(next_line), max_unit)
    for size in range(limit, 1, -1):
        if previous[-size:] == next_line[:size]:
            return size
    return 0


def _has_trailing_doubling(text: str, max_unit: int = 8) -> bool:
    """判断文本结尾是否为「X+X」形式的重复（X 至少 2 个字符）。"""
    length = len(text)
    for size in range(2, min(max_unit, length // 2) + 1):
        if text[-size:] == text[-2 * size:-size]:
            return True
    return False


def _paragraph_join_separator(previous: str, next_line: str) -> str:
    """拼接 PDF 折行时，中文与中文之间不加空格（中文换行处不产生空格）。

    英文/数字折行需要空格分隔，中文折行若补空格会把「再通\\n过ZLIMS」变成
    「再通 过ZLIMS」，在审核里表现为「中文文字间多余空格」的伪影。

    若去掉空格会让接缝处拼出重复片段（如表格相邻单元格「宿主判定 / 宿主判定」或
    「状态/空闲/状态/空闲」），说明这些是彼此独立的条目而非同一句的折行，此时保留
    换行，避免生成「宿主判定宿主判定」「状态空闲状态空闲」这类重复内容伪影。
    """
    if not previous or not next_line:
        return ' '
    if _CJK_TAIL_RE.search(previous) and _CJK_HEAD_RE.match(next_line):
        if _boundary_repeat_length(previous, next_line) >= 2:
            return '\n'
        if _has_trailing_doubling(previous + next_line):
            return '\n'
        return ''
    return ' '


def _normalize_pdf_extraction_artifacts(text: str) -> str:
    text = str(text or '')
    text = re.sub(r'(?<=\s)\|(?=\s)', ' ', text)
    text = re.sub(r'\b([A-Z])\s+([A-Z])\s+([A-Z])(?:\s+([A-Z]))?\b', lambda m: ''.join(part for part in m.groups() if part), text)
    text = re.sub(r'\b([A-Za-z])\s+([a-z])\s+([a-z])\s+([a-z])\b', r'\1\2\3\4', text)
    text = re.sub(r'(?<=[A-Za-z\)])\s*([<>]=?|=)\s*(?=\d)', r' \1 ', text)
    text = re.sub(r'(?<=\d)\s*([<>]=?|=)\s*(?=[A-Za-z])', r' \1 ', text)
    text = re.sub(r'\b(μ|u)\s+L\b', lambda m: f"{m.group(1)}L", text, flags=re.IGNORECASE)
    text = re.sub(r'\b([mknpμu])\s+(L|g|m)\b', r'\1\2', text, flags=re.IGNORECASE)
    # 注意：不要在这里把「数字 + 单位」规整成带空格的形式（54min -> 54 min、
    # ＞300bp -> ＞300 bp、2℃ -> 2 °C）。审核规则 DOC-SPACE-003/006 检的正是
    # 「数字与单位连写」「温度写法不一致」，解析阶段先插空格会把待检缺陷抹掉，
    # 表现为规则永远报不出来（实测中文手册 54min/300bp 均被此前的规整改写）。
    # PDF 折行导致的 5\nmL 已由 _paragraph_join_separator 在拼接时补空格，不会误判。
    text = re.sub(r'\b(Cat\.)\s*(No\.)\s*:', r'\1 \2:', text, flags=re.IGNORECASE)
    text = re.sub(r'\b(PCR|DNB|DNA|RNA)\s+([A-Z]{2,})\b', r'\1 \2', text)
    return text


def _is_toc_dot_line(line: str) -> bool:
    stripped = str(line or '').strip()
    return bool(re.match(r'^.{2,80}\s*\.{3,}\s*\d+\s*$', stripped))


def _remove_repeated_page_noise(page_texts: list[str]) -> list[str]:
    if len(page_texts) < 3:
        return page_texts

    candidates: dict[str, dict[str, int | str]] = {}
    for page in page_texts:
        lines = [line.strip() for line in str(page or '').splitlines() if line.strip()]
        edge_lines = lines[:3] + lines[-3:]
        for line in edge_lines:
            compact = re.sub(r'\s+', ' ', line).strip()
            if not compact or len(compact) > 90:
                continue
            if re.search(r'^(?:\d+|page\s+\d+)$', compact, re.IGNORECASE):
                continue
            key = compact.lower()
            entry = candidates.setdefault(key, {'text': compact, 'count': 0})
            entry['count'] = int(entry['count']) + 1

    repeated = {str(entry['text']) for entry in candidates.values() if int(entry['count']) >= 3}
    if not repeated:
        return page_texts

    cleaned_pages = []
    for page in page_texts:
        lines = []
        for line in str(page or '').splitlines():
            compact = re.sub(r'\s+', ' ', line).strip()
            if compact in repeated:
                continue
            lines.append(line)
        cleaned_pages.append('\n'.join(lines))
    return cleaned_pages


def clean_pdf_text(text: str) -> str:
    text = str(text or '')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if '\f' in text:
        # 页边界必须补足换行：否则上一页末尾与下一页首行会被拼成同一行
        # （题注索引、项目符号清理等以行为单位的规则会同时失效）。
        # 注意不能改用 text.replace('\f', '\n\f\n') —— 那样不是幂等的，
        # 重复清洗会不断累积换行。只改 join 的分隔符。
        # 同时保留 \f 本身：reference_index._page_at 依赖它做页码定位。
        return '\n\f\n'.join(clean_pdf_text(page) for page in text.split('\f'))
    # PDF 项目符号伪影：形如 "y 载片运输温度……" / "y Modified the descriptions"。
    # 三点必须同时放宽，否则真实伪影会漏掉：
    #   1) 前导不限于 \n —— 页首的 y 前面是 \f；
    #   2) y 与正文之间必须有空白（原正则 y 后直接跟字母，会误伤 yes/you）；
    #   3) 后继除字母外还要认中文（真实语料多为 "y + 中文"）。
    # 必须"消费式"匹配：Python re 不支持变长 lookbehind，无法用
    # (?<=^|\n|\f) 表达"行首或 \n 或 \f 之后"，只能把前缀写成可消费分支。
    # 后继要求空白 + 字母/中文，即可保证不误伤 yes/you/y axis/y label/y 轴标注。
    text = re.sub(
        r'(?:^|(?<=\n)|(?<=\f))[ \t]*y[ \t]+(?=[\u4e00-\u9fffA-Za-z])',
        ' ',
        text,
    )
    text = re.sub(r'(?<=[A-Za-z])\s*-\s*\n\s*(?=[A-Za-z])', '', text)
    text = re.sub(r'[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]', '', text)
    text = _normalize_pdf_extraction_artifacts(text)
    text = re.sub(r'\.{4,}', ' ', text)
    text = '\n'.join(line for line in text.splitlines() if not _is_toc_dot_line(line))
    text = _merge_pdf_paragraph_lines(text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


_TERMINAL_PUNCT_RE = re.compile(r'[。！？；：!?;:…]["\'）)】》]*\s*$')


def _should_soft_join(prev: TextBlock, nxt: TextBlock, page_width: float) -> bool:
    """判断相邻两个正文块是否应视为同一行折行的续写。

    PDF 抽取有时会把一行文字拆成两个块（如「…所设定的配置」+「信息治理…」）。若
    用空行分隔，审核会把段落间隔误读成「中文文字间多余空格」。仅当两块都是单行正文、
    上一块不以句末标点结尾、上一块已排到页面右侧、且下一块在同一行内缩进续写时才视为
    续行，避免误合并目录条目、表格行、流程图节点或独立段落。
    """
    if prev.block_type != 'body' or nxt.block_type != 'body':
        return False
    if prev.page_num != nxt.page_num:
        return False
    if '\n' in (prev.text or '') or '\n' in (nxt.text or ''):
        return False
    if _TERMINAL_PUNCT_RE.search(prev.text or ''):
        return False
    try:
        px0, py0, px1, py1 = prev.bbox
        nx0, ny0, nx1, _ = nxt.bbox
    except (TypeError, ValueError):
        return False
    if page_width and px1 < 0.82 * page_width:
        return False
    if not (py0 < ny0 <= py1):
        return False
    if not (0.5 < (nx0 - px0) < 60):
        return False
    if nx0 > px1:
        return False
    return True


def _join_page_blocks(blocks: list, page_width: float = 0.0) -> str:
    page_blocks = list(blocks or [])
    ordered = sorted(page_blocks, key=_caption_aware_sort_key(page_blocks, page_width))
    ordered = _group_caption_continuations(ordered)
    parts = []
    for index, block in enumerate(ordered):
        if index:
            parts.append('\n' if _should_soft_join(ordered[index - 1], block, page_width) else '\n\n')
        parts.append(block.text)
    return ''.join(parts)


def _group_caption_continuations(ordered: list) -> list:
    """Move a short continuation immediately after a preceding caption label.

    PDF extraction often emits ``Figure 3`` and ``System overview`` as separate
    blocks with slightly different y coordinates. Sorting purely by y can put
    nearby body text between them, breaking the caption anchor used by review.
    """
    if len(ordered) < 2:
        return ordered
    remaining = list(ordered)
    result = []
    while remaining:
        block = remaining.pop(0)
        result.append(block)
        if not _is_caption_label(block):
            continue
        if not remaining:
            continue
        candidate = remaining[0]
        if candidate.page_num != block.page_num:
            continue
        if '\n' in str(candidate.text or '') or len(str(candidate.text or '').strip()) > 80:
            continue
        try:
            gap = float(candidate.bbox[1]) - float(block.bbox[3])
            block_height = max(1.0, float(block.bbox[3]) - float(block.bbox[1]))
        except (TypeError, ValueError, IndexError):
            continue
        if -block_height * 1.5 <= gap <= 24.0:
            result.append(remaining.pop(0))
    return result


def _pdf_page_body_font_size(page_dict: dict) -> float:
    """Return the character-weighted median font size on a PDF page."""
    sizes = []
    for block in page_dict.get("blocks", []) or []:
        for line in block.get("lines", []) or []:
            for span in line.get("spans", []) or []:
                text = str(span.get("text", "") or "")
                weight = len(re.sub(r"\s+", "", text))
                if not weight:
                    continue
                try:
                    size = float(span.get("size", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if size > 0:
                    sizes.extend([size] * weight)
    if not sizes:
        return 0.0
    sizes.sort()
    return sizes[len(sizes) // 2]


def _pdf_span_baseline(span: dict) -> float | None:
    origin = span.get("origin")
    if isinstance(origin, (list, tuple)) and len(origin) > 1:
        try:
            return float(origin[1])
        except (TypeError, ValueError):
            return None
    bbox = span.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) > 3:
        try:
            return float(bbox[3])
        except (TypeError, ValueError):
            return None
    return None


def _pdf_line_body_baseline(line: dict, page_body_size: float) -> float | None:
    spans = line.get("spans", []) or []
    body_baselines = []
    for span in spans:
        try:
            size = float(span.get("size", 0) or 0)
        except (TypeError, ValueError):
            continue
        if page_body_size and size < page_body_size * 0.85:
            continue
        baseline = _pdf_span_baseline(span)
        if baseline is not None:
            body_baselines.append(baseline)
    if not body_baselines:
        return None
    body_baselines.sort()
    return body_baselines[len(body_baselines) // 2]


def _extract_pdf_block_text(block: dict, page_body_size: float = 0.0) -> str:
    lines = []
    for line in block.get("lines", []):
        body_baseline = _pdf_line_body_baseline(line, page_body_size)
        span_texts = []
        for span in line.get("spans", []) or []:
            text = str(span.get("text", "") or "")
            try:
                size = float(span.get("size", 0) or 0)
            except (TypeError, ValueError):
                size = 0.0
            baseline = _pdf_span_baseline(span)
            is_raised_footnote = bool(
                page_body_size
                and text.strip()
                and size > 0
                and size < page_body_size * 0.85
                and body_baseline is not None
                and baseline is not None
                and baseline < body_baseline - 0.5
            )
            span_texts.append(f"[{text.strip()}]" if is_raised_footnote else text)
        line_text = "".join(span_texts)
        line_text = re.sub(r'\s+', ' ', line_text).strip()
        if line_text:
            lines.append(line_text)
    return "\n".join(lines).strip()


def _extract_pdf_table_context(page, page_num: int) -> tuple[list[dict], str]:
    """通过 find_tables 提取表格文本，仅作为模型上下文，不进入正文。"""
    if not hasattr(page, "find_tables"):
        return [], "当前 PyMuPDF 版本不支持 find_tables，表格上下文不可用"
    try:
        found = page.find_tables()
        tables = getattr(found, "tables", None) or []
    except Exception:
        return [], "表格识别失败，表格上下文不可用"
    table_context = []
    for table in tables:
        try:
            rows = table.extract() or []
            bbox = tuple(getattr(table, "bbox", (0, 0, 0, 0)) or (0, 0, 0, 0))
        except Exception:
            continue
        lines = []
        for row in rows[:_TABLE_EXTRACT_MAX_ROWS]:
            cells = [re.sub(r'\s+', ' ', str(cell or '')).strip() for cell in (row or [])]
            if any(cells):
                lines.append(" | ".join(cells))
        if lines:
            table_context.append({
                "page_number": page_num + 1,
                "bbox": tuple(float(value or 0.0) for value in bbox[:4]),
                "rows": len(lines),
                "text": "\n".join(lines),
                "context_only": True,
            })
    return table_context, ""


def _classify_pdf_block(text: str, block: dict, page_height: float) -> str:
    y0 = float(block.get("bbox", [0, 0, 0, 0])[1] or 0)
    if y0 < max(50.0, page_height * 0.06):
        return 'header'
    if y0 > max(0.0, page_height - 50.0):
        return 'footer'

    lines = block.get("lines", [])
    first_span = lines[0].get("spans", [])[0] if lines and lines[0].get("spans") else {}
    font_size = float(first_span.get("size", 12) or 12)
    font_name = str(first_span.get("font", "") or "")
    is_bold = 'Bold' in font_name
    line_count = len(lines)

    if (is_bold or font_size > 14) and line_count <= 2:
        if any(keyword in text for keyword in ['Table', 'Figure', 'FIGURE']):
            return 'caption'
        return 'title'

    digit_ratio = sum(1 for ch in text if ch.isdigit()) / max(len(text), 1)
    if line_count >= 3 and digit_ratio > 0.15:
        return 'table'

    if digit_ratio > 0.2 and len(text.split()) <= 12:
        return 'table'

    return 'body'


def _pdf_image_block_ratio(page_dict: dict, page_rect) -> float:
    page_area = max(float(page_rect.width or 0.0) * float(page_rect.height or 0.0), 1.0)
    image_area = 0.0
    for block in page_dict.get("blocks", []) or []:
        if int(block.get("type") or 0) != 1:
            continue
        bbox = block.get("bbox") or (0, 0, 0, 0)
        try:
            x0, y0, x1, y1 = (float(value or 0.0) for value in bbox[:4])
        except (TypeError, ValueError):
            continue
        image_area += max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return round(min(1.0, image_area / page_area), 4)


def _looks_like_table_row(blocks):
    if len(blocks) < 2:
        return False

    texts = [block.text.strip() for block in blocks if block.text.strip()]
    if len(texts) < 2:
        return False

    joined = ' '.join(texts)
    short_blocks = sum(1 for text in texts if len(text) <= 40 and '\n' not in text)
    table_like_keywords = re.search(r'\b(?:revision|history|version|date|table|figure|well|tube|sample|reagent)\b', joined, re.IGNORECASE)
    numeric_hits = len(re.findall(r'\d+(?:\.\d+)?', joined))
    unit_hits = len(re.findall(r'\b(?:mL|μL|uL|mg|ng|mm|cm|kg|rpm|min|sec|h)\b', joined, re.IGNORECASE))
    explicit_table_blocks = sum(1 for block in blocks if block.block_type == 'table')

    if explicit_table_blocks >= 1 and short_blocks >= 2:
        return True
    if short_blocks >= 3 and (numeric_hits >= 1 or unit_hits >= 1):
        return True
    if short_blocks >= 2 and table_like_keywords:
        return True
    return False


def _merge_table_like_blocks(blocks, y_threshold=5.0):
    merged = []
    current_group = []
    current_key = None

    def flush_group():
        nonlocal current_group, current_key
        if not current_group:
            return
        row_blocks = sorted(current_group, key=lambda block: block.bbox[0])
        if _looks_like_table_row(row_blocks):
            row_text = '  |  '.join(block.text.strip().replace('\n', ' ') for block in row_blocks if block.text.strip())
            merged.append(TextBlock(
                text=row_text,
                page_num=row_blocks[0].page_num,
                block_type='table_row',
                bbox=row_blocks[0].bbox,
            ))
        else:
            merged.extend(row_blocks)
        current_group = []
        current_key = None

    for block in sorted(blocks, key=_block_sort_key):
        block_key = (block.page_num, round(block.bbox[1] / y_threshold))
        if current_key is None or block_key == current_key:
            current_group.append(block)
            current_key = block_key
            continue
        flush_group()
        current_group = [block]
        current_key = block_key

    flush_group()
    return merged


def extract_pdf(file_path):
    try:
        import fitz
    except ImportError as exc:
        raise ValueError("PDF解析依赖缺失: 请安装 PyMuPDF") from exc

    try:
        doc = fitz.open(file_path)
        blocks = []
        page_texts = []
        page_diagnostics = []
        table_context = []
        table_context_note = ""
        page_count = int(getattr(doc, "page_count", 0) or 0)
        pages = list(doc)
        if page_count > _TABLE_DETECT_MAX_PAGES or len(pages) > _TABLE_DETECT_MAX_PAGES:
            table_context_note = (
                f"页数超过 {_TABLE_DETECT_MAX_PAGES}，跳过表格上下文提取以控制耗时"
            )
        elif pages and not hasattr(pages[0], "find_tables"):
            table_context_note = "当前 PyMuPDF 版本不支持 find_tables，表格上下文不可用"

        for page_num, page in enumerate(pages):
            page_body_size = 0.0
            if not table_context_note:
                page_tables, table_error = _extract_pdf_table_context(page, page_num)
                table_context.extend(page_tables)
                if table_error:
                    table_context_note = table_error
            page_dict = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
            page_body_size = _pdf_page_body_font_size(page_dict)
            page_blocks = []
            for block in page_dict.get("blocks", []):
                if int(block.get("type") or 0) == 1 and "lines" not in block:
                    # 图片块没有文本层，仍记录占位与 bbox，供逐页诊断和视觉复核使用。
                    page_blocks.append(TextBlock(
                        text='[IMAGE]',
                        page_num=page_num,
                        block_type='image',
                        bbox=tuple(block.get("bbox", (0, 0, 0, 0))),
                    ))
                    continue
                if "lines" not in block:
                    continue

                block_text = _extract_pdf_block_text(block, page_body_size)
                if not block_text:
                    continue

                block_type = _classify_pdf_block(block_text, block, page.rect.height)
                text_block = TextBlock(
                    text=block_text,
                    page_num=page_num,
                    block_type=block_type,
                    bbox=tuple(block.get("bbox", (0, 0, 0, 0))),
                )
                page_blocks.append(text_block)

            image_blocks = [block for block in page_blocks if block.block_type == 'image']
            text_blocks = _merge_table_like_blocks(
                [block for block in page_blocks if block.block_type != 'image']
            )
            page_blocks = sorted(text_blocks + image_blocks, key=_block_sort_key)
            page_text = _join_page_blocks(text_blocks, page.rect.width)
            blocks.extend(page_blocks)
            page_texts.append(page_text)
            raw_page_text = "\n".join(
                block.text for block in text_blocks
                if str(block.text or "").strip()
            )
            text_without_images = "".join(block.text for block in text_blocks)
            page_area = max(float(page.rect.width or 0.0) * float(page.rect.height or 0.0), 1.0)
            text_area = sum(
                max(0.0, float(block.bbox[2]) - float(block.bbox[0]))
                * max(0.0, float(block.bbox[3]) - float(block.bbox[1]))
                for block in page_blocks
                if block.block_type not in {'image', 'header', 'footer'}
            )
            non_whitespace = re.sub(r'\s+', '', text_without_images)
            garble_chars = len(re.findall(r'[\ue000-\uf8ff\ufffd\x00-\x1f]', non_whitespace))
            page_diagnostics.append({
                'page_number': page_num + 1,
                'text_chars': len(non_whitespace),
                'text_coverage': round(min(1.0, text_area / page_area), 4),
                'garble_ratio': round(garble_chars / max(len(non_whitespace), 1), 4),
                'char_count': len(text_without_images),
                'line_count': len([line for line in text_without_images.splitlines() if line.strip()]),
                'page_kind': '',
                'page_kind_reason': '',
                'image_block_count': sum(
                    1 for block in page_blocks if block.block_type == 'image'
                ),
                'image_block_ratio': _pdf_image_block_ratio(page_dict, page.rect),
                'block_types': {
                    block_type: sum(1 for block in page_blocks if block.block_type == block_type)
                    for block_type in ('body', 'table', 'table_row', 'header', 'footer', 'caption', 'title', 'image')
                },
                'text': text_without_images,
                'raw_text': raw_page_text,
                'cleaned_text': clean_pdf_text(text_without_images),
            })

        try:
            from app.review_engine.page_kind import classify_page
            table_counts: dict[int, int] = {}
            table_rows: dict[int, int] = {}
            table_areas: dict[int, float] = {}
            page_areas = {
                page_num + 1: max(
                    float(page.rect.width or 0.0) * float(page.rect.height or 0.0),
                    1.0,
                )
                for page_num, page in enumerate(pages)
            }
            for item in table_context:
                page_number = int(item.get('page_number') or 0)
                table_counts[page_number] = table_counts.get(page_number, 0) + 1
                table_rows[page_number] = table_rows.get(page_number, 0) + int(item.get('rows') or 0)
                bbox = item.get('bbox') or (0.0, 0.0, 0.0, 0.0)
                try:
                    x0, y0, x1, y1 = (float(value or 0.0) for value in bbox[:4])
                    area_ratio = max(0.0, x1 - x0) * max(0.0, y1 - y0) / page_areas.get(page_number, 1.0)
                except (TypeError, ValueError):
                    area_ratio = 0.0
                table_areas[page_number] = table_areas.get(page_number, 0.0) + area_ratio
            for item in page_diagnostics:
                page_number = int(item.get('page_number') or 0)
                classification_text = str(
                    item.get('raw_text') or item.get('text') or ''
                )
                page_kind, reason = classify_page(
                    classification_text,
                    block_counts=dict(item.get('block_types') or {}),
                    line_count=int(item.get('line_count') or 0),
                    table_context_count=table_counts.get(page_number, 0),
                    table_row_count=table_rows.get(page_number, 0),
                    table_area_ratio=min(1.0, table_areas.get(page_number, 0.0)),
                )
                item['page_kind'] = page_kind
                item['page_kind_reason'] = reason
        except Exception:
            for item in page_diagnostics:
                item.setdefault('page_kind', 'body')
                item.setdefault('page_kind_reason', '')

        _attach_repeated_noise_ratio(page_diagnostics)

        return {
            'blocks': blocks,
            'page_texts': page_texts,
            'full_text': "\n\f\n".join(page_texts),
            'page_diagnostics': page_diagnostics,
            'table_context': table_context,
            'table_context_note': table_context_note,
        }
    except Exception as e:
        raise ValueError(f"PDF解析失败: {str(e)}")
    finally:
        try:
            doc.close()
        except Exception:
            pass


def _attach_repeated_noise_ratio(page_diagnostics: list[dict]) -> None:
    if len(page_diagnostics) < 3:
        for item in page_diagnostics:
            item.setdefault('noise_repeat_ratio', 0.0)
        return
    counts: dict[str, int] = {}
    for item in page_diagnostics:
        lines = [
            re.sub(r'\s+', ' ', line).strip()
            for line in str(item.get('text') or '').splitlines()
            if line.strip()
        ]
        for line in set(lines[:3] + lines[-3:]):
            if 2 <= len(line) <= 90:
                counts[line] = counts.get(line, 0) + 1
    repeated = {line for line, count in counts.items() if count >= 3}
    for item in page_diagnostics:
        lines = [
            re.sub(r'\s+', ' ', line).strip()
            for line in str(item.get('text') or '').splitlines()
            if line.strip()
        ]
        if not lines:
            item['noise_repeat_ratio'] = 0.0
            continue
        item['noise_repeat_ratio'] = round(
            sum(1 for line in lines if line in repeated) / len(lines), 4
        )


def _review_parse_diagnostics_enabled() -> bool:
    return str(os.getenv('REVIEW_PARSE_DIAGNOSTICS', '1')).strip().lower() not in {
        '0', 'false', 'no', 'off'
    }


def _review_parse_ocr_per_page_enabled() -> bool:
    return str(os.getenv('REVIEW_PARSE_OCR_PER_PAGE', '1')).strip().lower() not in {
        '0', 'false', 'no', 'off'
    }


def _ocr_pdf_page_text(page) -> str:
    try:
        import fitz
        from PIL import Image, ImageEnhance, ImageFilter
    except ImportError:
        return ''
    try:
        zoom = 3.0
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        image = Image.open(io.BytesIO(pix.tobytes('png'))).convert('L')
        image = ImageEnhance.Contrast(image).enhance(1.5).filter(ImageFilter.SHARPEN)
    except Exception:
        return ''
    try:
        from app.utils.doc_parser import _ocr_image_doc_parser
        return str(_ocr_image_doc_parser(image) or '').strip()
    except Exception:
        return ''


_OCR_LINE_CONFUSABLES = str.maketrans({
    "O": "0", "o": "0",
    "I": "1", "l": "1", "|": "1",
})


def _ocr_line_fingerprint(line: str) -> str:
    key = re.sub(r"\s+", "", str(line or ""))
    key = re.sub(r"[^\w]+", "", key, flags=re.UNICODE)
    return key.translate(_OCR_LINE_CONFUSABLES).lower()


def _ocr_line_within_one_edit(left: str, right: str) -> bool:
    if left == right:
        return True
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    longer, shorter = (left, right) if len(left) > len(right) else (right, left)
    i = j = diffs = 0
    while i < len(longer) and j < len(shorter):
        if longer[i] == shorter[j]:
            i += 1
            j += 1
            continue
        diffs += 1
        if diffs > 1:
            return False
        i += 1
    return diffs + (len(longer) - i) <= 1


def _ocr_line_is_duplicate(key: str, seen: set[str]) -> bool:
    if key in seen:
        return True
    # 短编号差 1 个字符可能是真不同（SN/货号）；单字符近似只用于较长行。
    if len(key) < 10:
        return False
    for existing in seen:
        if len(existing) < 10 or abs(len(existing) - len(key)) > 1:
            continue
        if _ocr_line_within_one_edit(existing, key):
            return True
    return False


def _merge_ocr_page_text(existing: str, ocr_text: str) -> str:
    """稀疏文本页的 OCR 结果与文本层合并：保留原文，只追加文本层没有的行。

    直接替换会把文本层里可靠的部分（页码、型号、参数）换成 OCR 的错字；
    只追加则能补齐图形排版里的正文，同时把重复内容控制住。
    去重按去空白、去标点和常见 OCR 形近字归一化，并允许单字符差。
    """
    base = str(existing or "")
    seen = {_ocr_line_fingerprint(line) for line in base.splitlines() if line.strip()}
    extra = []
    for line in str(ocr_text or "").splitlines():
        key = _ocr_line_fingerprint(line)
        if len(key) < 6 or _ocr_line_is_duplicate(key, seen):
            continue
        seen.add(key)
        extra.append(line.strip())
    if not extra:
        return base
    return (base.rstrip() + "\n" + "\n".join(extra)).strip()


def _classify_pdf_page_diagnostic(item: dict, source_text: str = '') -> dict:
    text_chars = int(item.get('text_chars') or 0)
    coverage = float(item.get('text_coverage') or 0.0)
    garble = float(item.get('garble_ratio') or 0.0)
    image_ratio = float(item.get('image_block_ratio') or 0.0)
    source_chars = len(re.sub(r'\s+', '', str(source_text or '')))
    if text_chars <= 2 and (image_ratio >= 0.55 or source_chars <= 2):
        grade = 'image_only'
    elif text_chars < 40 or (coverage < 0.015 and image_ratio >= 0.45) or garble >= 0.2:
        grade = 'poor'
    elif text_chars < 400 and coverage < 0.30:
        # 文本层很稀疏但又不是空白页：说明书类文档的正文/表格常以图形排版，
        # 文本层只有页眉页脚，靠它审几乎检不出问题。这类页补一次 OCR 并合并，
        # 否则「字符/页」会长期停留在 300~400，候选密度上不去。
        grade = 'sparse_text'
    else:
        grade = 'good'
    notes = []
    if grade != 'good':
        notes.append(f'text_chars={text_chars}, coverage={coverage}, garble={garble}, image_ratio={image_ratio}')
    payload = {
        'page_number': int(item.get('page_number') or 0),
        'text_chars': text_chars,
        'text_coverage': round(coverage, 4),
        'garble_ratio': round(garble, 4),
        'image_block_ratio': round(image_ratio, 4),
        'block_types': dict(item.get('block_types') or {}),
        'noise_repeat_ratio': round(float(item.get('noise_repeat_ratio') or 0.0), 4),
        'grade': grade,
        'route': 'text' if grade == 'good' else 'ocr_page',
        'notes': notes,
    }
    return payload


def diagnose_pdf_pages(file_path, extracted: dict | None = None) -> list[dict]:
    """逐页返回解析质量诊断；只用于路由与人工提示，不产出确认问题。"""
    if not _review_parse_diagnostics_enabled():
        return []
    if extracted is None:
        try:
            extracted = extract_pdf(file_path)
        except Exception:
            return []
    raw_pages = list(extracted.get('page_texts') or [])
    diagnostics = []
    for item in extracted.get('page_diagnostics') or []:
        index = int(item.get('page_number') or 0) - 1
        source_text = raw_pages[index] if 0 <= index < len(raw_pages) else ''
        diagnostics.append(_classify_pdf_page_diagnostic(item, source_text))
    return diagnostics


def parse_pdf(file_path):
    extracted = extract_pdf(file_path)
    page_texts = extracted.get('page_texts', []) or []
    if page_texts:
        diagnostics = diagnose_pdf_pages(file_path, extracted=extracted) or [
            _classify_pdf_page_diagnostic(item, page_texts[index])
            for index, item in enumerate(extracted.get('page_diagnostics') or [])
        ]
        if diagnostics:
            page_texts = _apply_pdf_page_ocr_routing(
                file_path, page_texts, diagnostics, extracted.get('page_diagnostics') or []
            )
        page_texts = _remove_repeated_page_noise(page_texts)
        cleaned_pages = [clean_pdf_text(page_text) for page_text in page_texts]
        # 空页必须保留占位：丢弃会让后续所有页码整体前移，
        # 依据字符偏移反推的 issue 页码全部失真。
        return '\n\f\n'.join(cleaned_pages)
    return clean_pdf_text(extracted.get('full_text', ''))


def _apply_pdf_page_ocr_routing(file_path, page_texts, diagnostics, raw_diagnostics):
    if not _review_parse_ocr_per_page_enabled():
        for item in diagnostics:
            item['route'] = 'text'
        return page_texts
    routes = {int(item.get('page_number') or 0): item for item in diagnostics}
    ocr_pages = [
        page_number for page_number, item in routes.items()
        if item.get('route') == 'ocr_page'
    ]
    if not ocr_pages:
        return page_texts
    # OCR 单页约 2~3 秒，稀疏文本页可能很多；按「文本最少」优先，并用预算封顶，
    # 避免一份 200 页手册把审核拖到十几分钟。REVIEW_PARSE_OCR_MAX_PAGES=0 表示不限。
    budget = 0
    try:
        budget = int(os.getenv('REVIEW_PARSE_OCR_MAX_PAGES', '60') or 0)
    except (TypeError, ValueError):
        budget = 60
    if budget > 0 and len(ocr_pages) > budget:
        ocr_pages.sort(key=lambda page: int(routes.get(page, {}).get('text_chars') or 0))
        skipped = ocr_pages[budget:]
        ocr_pages = ocr_pages[:budget]
        for page in skipped:
            item = routes.get(page) or {}
            item['route'] = 'text'
            item['notes'] = list(item.get('notes') or []) + ['ocr_skipped_budget']
    try:
        import fitz
    except ImportError:
        for item in diagnostics:
            if item.get('route') == 'ocr_page':
                item['notes'] = list(item.get('notes') or []) + ['ocr_dependency_missing']
        return page_texts
    output = list(page_texts)
    raw_by_page = {
        int(item.get('page_number') or 0): item
        for item in raw_diagnostics
    }
    try:
        with fitz.open(str(file_path)) as doc:
            for page_number in ocr_pages:
                item = routes.get(page_number) or {}
                if page_number < 1 or page_number > len(doc):
                    item['notes'] = list(item.get('notes') or []) + ['page_out_of_range']
                    continue
                ocr_text = _ocr_pdf_page_text(doc.load_page(page_number - 1))
                if not ocr_text:
                    item['ocr_applied'] = False
                    item['notes'] = list(item.get('notes') or []) + ['ocr_empty_or_unavailable']
                    continue
                if str(item.get('grade') or '').lower() == 'image_only':
                    output[page_number - 1] = ocr_text
                    raw = raw_by_page.get(page_number)
                    if raw is not None:
                        raw['text'] = ocr_text
                    item['ocr_applied'] = True
                    item['notes'] = list(item.get('notes') or []) + [f'ocr_chars={len(ocr_text)}']
                    continue
                if str(item.get('grade') or '').lower() == 'sparse_text':
                    merged = _merge_ocr_page_text(output[page_number - 1], ocr_text)
                    added = len(merged) - len(str(output[page_number - 1] or ''))
                    output[page_number - 1] = merged
                    raw = raw_by_page.get(page_number)
                    if raw is not None:
                        raw['text'] = merged
                    item['ocr_applied'] = added > 0
                    item['notes'] = list(item.get('notes') or []) + [f'ocr_merged_chars=+{max(added, 0)}']
                    continue
                # poor 页已有文本层：只有 OCR 文本明显更丰富时才替换，避免降级。
                old_text = str(output[page_number - 1] or '')
                old_chars = len(re.sub(r'\s+', '', old_text))
                ocr_chars = len(re.sub(r'\s+', '', ocr_text))
                if ocr_chars >= max(old_chars * 1.1, old_chars + 4):
                    output[page_number - 1] = ocr_text
                    raw = raw_by_page.get(page_number)
                    if raw is not None:
                        raw['text'] = ocr_text
                    item['ocr_applied'] = True
                    item['notes'] = list(item.get('notes') or []) + [f'ocr_chars={ocr_chars}']
                else:
                    item['ocr_applied'] = False
                    item['notes'] = list(item.get('notes') or []) + [
                        f'ocr_not_richer(old_chars={old_chars},ocr_chars={ocr_chars})'
                    ]
    except Exception as exc:
        for item in diagnostics:
            if item.get('route') == 'ocr_page':
                item['notes'] = list(item.get('notes') or []) + [f'ocr_error:{str(exc)[:80]}']
        return page_texts
    return output

def parse_docx(file_path):
    try:
        doc = DocxDocument(file_path)
        text = ""
        for paragraph in doc.paragraphs:
            text += paragraph.text + "\n"
        # Extract table text — critical for technical documents with spec tables
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells)
                if row_text.strip():
                    text += row_text + "\n"
        return text.strip()
    except Exception as e:
        raise ValueError(f"DOCX解析失败: {str(e)}")

def parse_markdown(file_path):
    try:
        content = _read_file_safe(file_path)
        return content.strip()
    except Exception as e:
        raise ValueError(f"MD解析失败: {str(e)}")

def parse_dita_zip(file_path):
    """Read text from a DITA/XLIFF package, skipping non-translatable members."""
    try:
        chunks = []
        with zipfile.ZipFile(file_path, 'r') as zip_ref:
            for name in zip_ref.namelist():
                if name.endswith("/"):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext not in {'.dita', '.ditamap', '.xml', '.xlf', '.xliff'}:
                    continue
                try:
                    raw = zip_ref.read(name)
                    root = ET.fromstring(raw)
                except Exception:
                    continue
                root_name = str(getattr(root, "tag", "")).rsplit("}", 1)[-1]
                if root_name == "xliff":
                    # Read only <source> so existing <target> text is excluded.
                    chunks.extend(_iter_xliff_source_texts(root))
                elif ext in {'.dita', '.ditamap'} or root_name in DITA_ROOT_ELEMENTS:
                    chunks.append(' '.join(root.itertext()).strip())
        return "\n".join(chunk for chunk in chunks if chunk).strip()
    except Exception as e:
        raise ValueError(f"DITA ZIP解析失败: {str(e)}")

def parse_text(file_path):
    try:
        return _read_file_safe(file_path).strip()
    except Exception as e:
        raise ValueError(f"文本文件解析失败: {str(e)}")

def parse_idml(file_path):
    try:
        text = ""
        with zipfile.ZipFile(file_path, 'r') as zip_ref:
            for name in zip_ref.namelist():
                if name.endswith('.xml'):
                    with zip_ref.open(name) as f:
                        content = f.read().decode('utf-8')
                        root = ET.fromstring(content)
                        text += ' '.join(root.itertext()) + "\n"
        return text.strip()
    except Exception as e:
        raise ValueError(f"IDML解析失败: {str(e)}")

def parse_dita(file_path):
    try:
        tree = ET.parse(file_path)
        root = tree.getroot()
        ns = {"dita": "http://docs.oasis-open.org/dita/v1.1/ns.dita"}
        text = " ".join(root.itertext())
        return text.strip()
    except Exception as e:
        try:
            content = _read_file_safe(file_path)
            root = ET.fromstring(content)
            return " ".join(root.itertext()).strip()
        except Exception:
            raise ValueError(f"DITA解析失败: {str(e)}")

def parse_xlsx(file_path):
    try:
        from openpyxl import load_workbook
        wb = load_workbook(file_path, read_only=True, data_only=True)
        texts = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            texts.append(f"[Sheet: {sheet_name}]")
            for row in ws.iter_rows(values_only=True):
                row_texts = []
                for cell in row:
                    if cell is not None:
                        row_texts.append(str(cell))
                if row_texts:
                    texts.append("\t".join(row_texts))
        wb.close()
        return "\n".join(texts)
    except Exception as e:
        raise ValueError(f"XLSX解析失败: {str(e)}")


def _clean_excel_header_footer_text(text):
    value = str(text or '').strip()
    if not value:
        return ''
    value = re.sub(r'&\[[^\]]+\]', ' ', value)
    value = re.sub(r'&[A-Za-z0-9]+', ' ', value)
    return re.sub(r'\s+', ' ', value).strip()


def _extract_excel_header_footer_texts(ws):
    texts = []
    for header_footer_name in ['oddHeader', 'oddFooter', 'evenHeader', 'evenFooter', 'firstHeader', 'firstFooter']:
        header_footer = getattr(ws, header_footer_name, None)
        if not header_footer:
            continue
        for part_name in ['left', 'center', 'right']:
            part = getattr(header_footer, part_name, None)
            cleaned = _clean_excel_header_footer_text(getattr(part, 'text', None))
            if cleaned:
                texts.append(cleaned)
    return texts


def _extract_drawingml_paragraph_blocks(root):
    ns = {
        'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    }
    texts = []
    for paragraph in root.findall('.//a:p', ns):
        runs = [node.text for node in paragraph.findall('.//a:t', ns) if node.text and node.text.strip()]
        joined = re.sub(r'\s+', ' ', ' '.join(runs)).strip()
        if joined:
            texts.append(joined)
    return texts


def parse_xlsx_textual_content(file_path):
    try:
        from openpyxl import load_workbook

        wb = load_workbook(file_path, data_only=True)
        texts = []
        for ws in wb.worksheets:
            texts.extend(_extract_excel_header_footer_texts(ws))
            for row in ws.iter_rows():
                row_texts = []
                for cell in row:
                    if isinstance(cell.value, str) and cell.value.strip():
                        row_texts.append(cell.value.strip())
                    if getattr(cell, 'comment', None) and str(cell.comment.text or '').strip():
                        texts.append(str(cell.comment.text).strip())
                if row_texts:
                    texts.append("\t".join(row_texts))
        wb.close()

        with zipfile.ZipFile(file_path, 'r') as zf:
            for drawing_name in sorted(name for name in zf.namelist() if name.startswith('xl/drawings/') and name.endswith('.xml')):
                with zf.open(drawing_name) as f:
                    root = ET.fromstring(f.read())
                    texts.extend(_extract_drawingml_paragraph_blocks(root))

        return "\n".join(texts).strip()
    except Exception as e:
        raise ValueError(f"XLSX文本解析失败: {str(e)}")

def parse_xls(file_path):
    try:
        import xlrd
        wb = xlrd.open_workbook(file_path)
        texts = []
        for sheet in wb.sheets():
            texts.append(f"[Sheet: {sheet.name}]")
            for row_index in range(sheet.nrows):
                row_texts = []
                for col_index in range(sheet.ncols):
                    value = sheet.cell_value(row_index, col_index)
                    if value not in (None, ''):
                        row_texts.append(str(value))
                if row_texts:
                    texts.append("\t".join(row_texts))
        return "\n".join(texts)
    except Exception as e:
        raise ValueError(f"XLS解析失败: {str(e)}")

def parse_pptx(file_path):
    try:
        text = ""
        import re
        with zipfile.ZipFile(file_path, 'r') as zf:
            slide_files = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            slide_files.sort(key=lambda x: int(re.search(r'slide(\d+)', x).group(1)))

            for slide_name in slide_files:
                with zf.open(slide_name) as f:
                    content = f.read().decode('utf-8')
                    root = ET.fromstring(content)
                    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
                    slide_texts = []
                    for t_elem in root.iter(f"{{{ns['a']}}}t"):
                        if t_elem.text:
                            slide_texts.append(t_elem.text)
                    if slide_texts:
                        text += "\n".join(slide_texts) + "\n"
        return text.strip()
    except Exception as e:
        raise ValueError(f"PPTX解析失败: {str(e)}")

_XLIFF_NAMESPACES = (
    "urn:oasis:names:tc:xliff:document:1.2",
    "urn:oasis:names:tc:xliff:document:2.0",
)

DITA_ROOT_ELEMENTS = {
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


def _xliff_namespace_of(root) -> str:
    tag = getattr(root, "tag", "")
    if isinstance(tag, str) and tag.startswith("{"):
        namespace = tag[1:].split("}", 1)[0]
        if namespace in _XLIFF_NAMESPACES:
            return namespace
        raise ValueError(f"无法识别 XLIFF 命名空间: {namespace}")
    if isinstance(tag, str) and tag.rsplit("}", 1)[-1] == "xliff":
        # Tools such as PTC megalink emit XLIFF without xmlns; the elements
        # really have no namespace, so match them unqualified.
        return ""
    version = str(root.get("version") or "").strip()
    if version.startswith("2"):
        return "urn:oasis:names:tc:xliff:document:2.0"
    return "urn:oasis:names:tc:xliff:document:1.2"


def _iter_xliff_source_texts(root):
    namespace = _xliff_namespace_of(root)
    source_tag = f"{{{namespace}}}source" if namespace else "source"
    texts = []
    for source in root.iter(source_tag):
        if source.text and source.text.strip():
            texts.append(source.text.strip())
    return texts


def parse_xlf(file_path):
    try:
        tree = ET.parse(file_path)
        texts = _iter_xliff_source_texts(tree.getroot())
        return "\n".join(texts) if texts else ""
    except Exception as e:
        try:
            content = _read_file_safe(file_path)
            texts = _iter_xliff_source_texts(ET.fromstring(content))
            return "\n".join(texts) if texts else ""
        except Exception:
            raise ValueError(f"XLF解析失败: {str(e)}")

def parse_file(file_path):
    ext = os.path.splitext(file_path)[1].lower()
    
    if ext in LEGACY_OFFICE_TO_OOXML:
        return _parse_legacy_office(file_path, ext)
    if ext == '.pdf':
        return parse_pdf(file_path)
    elif ext == '.docx':
        return parse_docx(file_path)
    elif ext == '.md':
        return parse_markdown(file_path)
    elif ext == '.zip':
        return parse_dita_zip(file_path)
    elif ext in {'.dita', '.ditamap', '.xml'}:
        return parse_dita(file_path)
    elif ext == '.xls':
        return parse_xls(file_path)
    elif ext == '.xlsx':
        return parse_xlsx(file_path)
    elif ext == '.pptx':
        return parse_pptx(file_path)
    elif ext in {'.xlf', '.xliff'}:
        return parse_xlf(file_path)
    elif ext == '.txt':
        return parse_text(file_path)
    elif ext == '.idml':
        return parse_idml(file_path)
    elif ext in {'.png', '.jpg', '.jpeg'}:
        raise ValueError("图片文件需要通过图片翻译 OCR 流程处理")
    else:
        raise ValueError(f"不支持的文件格式: {ext}")


def _parse_legacy_office(file_path, ext):
    """Read legacy .doc/.ppt/.xls by converting to OOXML first."""
    with open(file_path, 'rb') as handle:
        raw = handle.read()
    converted = legacy_bytes_to_ooxml(raw, ext, LEGACY_OFFICE_TO_OOXML[ext])
    work_dir = tempfile.mkdtemp(prefix="legacy_parse_")
    try:
        staged = os.path.join(work_dir, f"document.{LEGACY_OFFICE_TO_OOXML[ext]}")
        with open(staged, 'wb') as handle:
            handle.write(converted)
        return parse_file(staged)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

def get_file_type(file_path):
    ext = os.path.splitext(file_path)[1].lower()
    if ext in LEGACY_OFFICE_TO_OOXML:
        return ext.replace('.', '')
    if ext == '.pdf':
        return 'pdf'
    elif ext == '.docx':
        return 'docx'
    elif ext == '.md':
        return 'md'
    elif ext == '.zip':
        return 'dita'
    elif ext == '.dita':
        return 'dita'
    elif ext == '.ditamap':
        return 'ditamap'
    elif ext == '.xml':
        return 'xml'
    elif ext == '.xls':
        return 'xlsx'
    elif ext == '.xlsx':
        return 'xlsx'
    elif ext == '.pptx':
        return 'pptx'
    elif ext in {'.xlf', '.xliff'}:
        return 'xlf'
    elif ext == '.txt':
        return 'txt'
    elif ext == '.idml':
        return 'idml'
    return 'unknown'
