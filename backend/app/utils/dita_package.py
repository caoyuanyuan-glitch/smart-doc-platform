"""Structure-preserving helpers for translating IME/DITA zip packages."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


TEXT_FILE_EXTENSIONS = (".dita", ".ditamap", ".xml", ".json")
LANGUAGE_ATTRIBUTES = {"xml:lang", "lang", "cms:lang", "iba_lang", "imeCMS:iba_lang"}
SOURCE_LANGUAGE_ATTRIBUTES = {"sourceLang", "cms:sourceLang", "iba_sourceLang"}
TITLE_ATTRIBUTES = {
    "*.ditamap": {"navtitle", "cms:title"},
    "infotree.xml": {"productname", "name", "cms:title", "navtitle", "title"},
    "*.dita": {"cms:title"},
}
JSON_LANGUAGE_KEYS = {"lang", "iba_lang", "xml:lang", "imeCMS:iba_lang"}
JSON_SOURCE_LANGUAGE_KEYS = {"sourceLang", "iba_sourceLang", "cms:sourceLang"}
JSON_TITLE_KEYS = {"iba_title", "name"}
CONREF_ATTRIBUTE = "conref"
CONREF_MASTER_SCHEME = "com.imecms.doc.XMLDocumentMaster"

_ATTR_RE = re.compile(r'([A-Za-z_:][\w:.-]*)(\s*=\s*)(["\'])(.*?)\3', re.DOTALL)
_CONREF_RE = re.compile(
    rf'({re.escape(CONREF_ATTRIBUTE)}\s*=\s*)(["\'])(.*?)\2', re.DOTALL
)
_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][\w.-]*);")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_TOPIC_ID_RE = re.compile(r'id=["\'](topic-[^"\']+)["\']')
_MASTER_CONREF_RE = re.compile(r"([^\"#]*#)([^/]+)(/[^\"]*)")


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def _is_ignored_member(name: str) -> bool:
    return name.startswith("__MACOSX/") or Path(name).name.startswith("._")


def _is_translatable_xml(name: str) -> bool:
    lower = name.lower()
    if _is_ignored_member(name):
        return False
    if lower.endswith((".dita", ".ditamap")):
        return True
    return lower.endswith(".xml") and Path(name).name.lower() == "infotree.xml"


def _matched_title_attributes(name: str) -> set[str]:
    basename = Path(name).name
    matched: set[str] = set()
    for pattern, attrs in TITLE_ATTRIBUTES.items():
        if pattern.startswith("*."):
            if name.lower().endswith(pattern[1:].lower()) or basename.lower().endswith(pattern[1:].lower()):
                matched.update(attrs)
        elif pattern.lower() == basename.lower():
            matched.update(attrs)
    return matched


def _tokenize_xml(source: str):
    """Yield tag/text tokens without interpreting quoted ``>`` characters."""
    index = 0
    buffer: list[str] = []
    length = len(source)
    while index < length:
        if source[index] != "<":
            buffer.append(source[index])
            index += 1
            continue
        if buffer:
            yield "text", "".join(buffer)
            buffer = []
        cursor = index + 1
        quote = ""
        while cursor < length:
            char = source[cursor]
            if quote:
                if char == quote:
                    quote = ""
            elif char in ('"', "'"):
                quote = char
            elif char == ">":
                break
            cursor += 1
        cursor = min(cursor + 1, length)
        yield "tag", source[index:cursor]
        index = cursor
    if buffer:
        yield "text", "".join(buffer)


def _xml_safe(text: str) -> str:
    """Escape XML metacharacters while preserving already-valid entities."""
    placeholders: dict[str, str] = {}

    def stash(match):
        key = f"\x00ENT{len(placeholders)}\x00"
        placeholders[key] = match.group(0)
        return key

    escaped = _ENTITY_RE.sub(stash, text or "")
    escaped = escaped.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for key, value in placeholders.items():
        escaped = escaped.replace(key, value)
    return escaped


def _xml_attr_safe(text: str, quote: str) -> str:
    escaped = _xml_safe(text)
    if quote == '"':
        return escaped.replace('"', "&quot;")
    return escaped.replace("'", "&apos;")


def _walk_json(value, callback) -> None:
    if isinstance(value, dict):
        for key, child in list(value.items()):
            callback(value, key, child)
            if isinstance(child, (dict, list)):
                _walk_json(child, callback)
    elif isinstance(value, list):
        for child in value:
            _walk_json(child, callback)


def is_dita_package(entries: list[tuple[str, bytes]]) -> bool:
    """Return True when the archive contains DITA topics or maps."""
    return any(
        name.lower().endswith((".dita", ".ditamap")) and not _is_ignored_member(name)
        for name, _raw in entries
    )


def collect_title_values(entries: list[tuple[str, bytes]]) -> list[str]:
    """Collect unique display-title values from XML attributes and JSON fields."""
    titles: Counter[str] = Counter()
    for name, raw in entries:
        if _is_ignored_member(name):
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if name.lower().endswith(".json"):
            try:
                data = json.loads(text)
            except (TypeError, ValueError):
                continue

            def collect_json(container, key, value):
                if key in JSON_TITLE_KEYS and isinstance(value, str) and _has_cjk(value):
                    titles[value] += 1

            _walk_json(data, collect_json)
            continue
        if not _is_translatable_xml(name):
            continue
        attributes = _matched_title_attributes(name)
        if attributes:
            for match in _ATTR_RE.finditer(text):
                value = match.group(4)
                if match.group(1) in attributes and _has_cjk(value):
                    titles[value] += 1
    return list(titles)


def apply_package_metadata(
    entries: list[tuple[str, bytes]],
    title_translations: dict[str, str],
    source_lang: str,
    target_lang: str,
) -> tuple[list[tuple[str, bytes]], list[str], list[str]]:
    """Apply translated titles and language fields to already-translated entries."""
    originals: list[str] = []
    translated_values: list[str] = []
    updated: list[tuple[str, bytes]] = []
    for name, raw in entries:
        if _is_ignored_member(name):
            updated.append((name, raw))
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            updated.append((name, raw))
            continue
        if name.lower().endswith(".json"):
            try:
                data = json.loads(text)
            except (TypeError, ValueError):
                updated.append((name, raw))
                continue
            changed = False

            def update_json(container, key, value):
                nonlocal changed
                if key in JSON_SOURCE_LANGUAGE_KEYS:
                    return
                if key in JSON_LANGUAGE_KEYS and value == source_lang:
                    container[key] = target_lang
                    changed = True
                elif key in JSON_TITLE_KEYS and isinstance(value, str) and value in title_translations:
                    translated = title_translations[value]
                    if translated != value:
                        container[key] = translated
                        originals.append(value)
                        translated_values.append(translated)
                        changed = True

            _walk_json(data, update_json)
            updated.append((
                name,
                json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if changed
                else raw,
            ))
            continue
        if not _is_translatable_xml(name):
            updated.append((name, raw))
            continue

        attributes = _matched_title_attributes(name)
        changed = False

        def replace_attr(match):
            nonlocal changed
            attr_name, equals, quote, value = match.group(1), match.group(2), match.group(3), match.group(4)
            if attr_name in SOURCE_LANGUAGE_ATTRIBUTES:
                return match.group(0)
            if attr_name in LANGUAGE_ATTRIBUTES and value == source_lang:
                changed = True
                return f"{attr_name}{equals}{quote}{target_lang}{quote}"
            if attr_name in attributes and value in title_translations:
                translated = title_translations[value]
                if translated != value:
                    originals.append(value)
                    translated_values.append(translated)
                    changed = True
                    return f"{attr_name}{equals}{quote}{_xml_attr_safe(translated, quote)}{quote}"
            return match.group(0)

        output: list[str] = []
        for kind, token in _tokenize_xml(text):
            if kind == "tag":
                output.append(_ATTR_RE.sub(replace_attr, token))
                continue
            output.append(token)
        updated.append((name, "".join(output).encode("utf-8") if changed else raw))
    return updated, originals, translated_values


def repair_master_conrefs(entries: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """Rewrite IME master-document conrefs to local topic-file references."""
    topic_to_file: dict[str, str] = {}
    for name, raw in entries:
        if not name.lower().endswith(".dita") or _is_ignored_member(name):
            continue
        text = raw.decode("utf-8", errors="ignore")
        match = _TOPIC_ID_RE.search(text)
        if match:
            topic_to_file[match.group(1)] = name

    updated: list[tuple[str, bytes]] = []
    for name, raw in entries:
        if not name.lower().endswith(".dita") or _is_ignored_member(name):
            updated.append((name, raw))
            continue
        text = raw.decode("utf-8", errors="ignore")
        if CONREF_MASTER_SCHEME not in text:
            updated.append((name, raw))
            continue
        changed = False

        def replace_conref(match):
            nonlocal changed
            prefix, quote, value = match.group(1), match.group(2), match.group(3)
            if CONREF_MASTER_SCHEME not in value:
                return match.group(0)
            parts = _MASTER_CONREF_RE.search(value)
            if not parts:
                return match.group(0)
            target_topic = parts.group(2)
            target_file = topic_to_file.get(target_topic)
            if not target_file:
                return match.group(0)
            changed = True
            return f"{prefix}{quote}{target_file}#{target_topic}{parts.group(3)}{quote}"

        repaired = _CONREF_RE.sub(replace_conref, text)
        updated.append((name, repaired.encode("utf-8") if changed else raw))
    return updated


def validate_package_entries(
    entries: list[tuple[str, bytes]],
    source_entries: list[tuple[str, bytes]] | None = None,
) -> None:
    """Raise ``ValueError`` when a changed XML/JSON member is malformed."""
    source_by_name = dict(source_entries or [])
    for name, raw in entries:
        if _is_ignored_member(name):
            continue
        if name.lower().endswith(".json"):
            try:
                json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ValueError(f"JSON 无效: {name}: {exc}") from exc
        elif _is_translatable_xml(name):
            try:
                ET.fromstring(raw, parser=ET.XMLParser())
            except ET.ParseError as exc:
                source = source_by_name.get(name)
                if source is not None:
                    try:
                        ET.fromstring(source, parser=ET.XMLParser())
                    except ET.ParseError:
                        continue
                raise ValueError(f"XML 无效: {name}: {exc}") from exc
