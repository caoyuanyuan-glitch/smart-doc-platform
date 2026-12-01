"""Localize Chinese enumeration markers in translated text."""

from __future__ import annotations

import re

_CHINESE_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CHINESE_NUMBER = r"[一二三四五六七八九十两]+"

SOURCE_PLAIN_RE = re.compile(
    rf"^(?P<indent>[ \t]*)(?P<number>{_CHINESE_NUMBER})(?P<separator>[、.．:：])(?P<spacing>[ \t]*)"
)
SOURCE_BRACKET_RE = re.compile(
    rf"^(?P<indent>[ \t]*)(?P<opening>[（(])(?P<number>{_CHINESE_NUMBER})(?P<closing>[）)])(?P<spacing>[ \t]*)"
)
TARGET_MARKER_RE = re.compile(
    rf"^(?P<indent>[ \t]*)(?:"
    rf"(?P<opening>[（(])(?P<bracket_label>[0-9]{{1,3}}|[IVXLCDMivxlcdm]{{1,7}}|{_CHINESE_NUMBER}|[A-Za-z])(?P<closing>[）)])"
    rf"|(?P<label>[0-9]{{1,3}}|[IVXLCDMivxlcdm]{{1,7}}|{_CHINESE_NUMBER}|[A-Za-z])(?P<separator>[、.．:：)）])"
    rf")[ \t]*"
)


def chinese_number_to_int(value: str) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    if "十" not in text:
        if len(text) != 1:
            return None
        return _CHINESE_DIGITS.get(text)
    if text.count("十") != 1:
        return None

    tens_text, _, ones_text = text.partition("十")
    if len(tens_text) > 1 or len(ones_text) > 1:
        return None
    tens = _CHINESE_DIGITS.get(tens_text, 1) if tens_text else 1
    ones = _CHINESE_DIGITS.get(ones_text, 0) if ones_text else 0
    if not tens or ones is None:
        return None
    return tens * 10 + ones


def int_to_roman(value: int) -> str:
    if value < 1 or value > 3999:
        return ""
    numerals = (
        (1000, "M"),
        (900, "CM"),
        (500, "D"),
        (400, "CD"),
        (100, "C"),
        (90, "XC"),
        (50, "L"),
        (40, "XL"),
        (10, "X"),
        (9, "IX"),
        (5, "V"),
        (4, "IV"),
        (1, "I"),
    )
    result = []
    remaining = value
    for amount, numeral in numerals:
        while remaining >= amount:
            result.append(numeral)
            remaining -= amount
    return "".join(result)


def roman_to_int(value: str) -> int | None:
    text = str(value or "").upper()
    if not text or not re.fullmatch(r"[IVXLCDM]+", text):
        return None
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total = 0
    previous = 0
    for char in reversed(text):
        current = values[char]
        if current < previous:
            total -= current
        else:
            total += current
            previous = current
    return total if total > 0 else None


def _source_marker(line: str):
    bracket = SOURCE_BRACKET_RE.match(str(line or ""))
    if bracket:
        value = chinese_number_to_int(bracket.group("number"))
        if value:
            return {
                "kind": "bracket",
                "value": value,
                "indent": bracket.group("indent"),
                "separator": "",
            }
        return None

    plain = SOURCE_PLAIN_RE.match(str(line or ""))
    if plain:
        value = chinese_number_to_int(plain.group("number"))
        if value:
            return {
                "kind": "plain",
                "value": value,
                "indent": plain.group("indent"),
                "separator": plain.group("separator"),
            }
    return None


def _strip_target_marker(line: str) -> str:
    match = TARGET_MARKER_RE.match(str(line or ""))
    return str(line or "")[match.end():] if match else str(line or "")


def _replace_line_marker(line: str, marker: dict) -> str:
    roman = int_to_roman(marker["value"])
    if not roman:
        return line
    body = _strip_target_marker(line).lstrip()
    indent = marker["indent"]
    if marker["kind"] == "bracket":
        prefix = f"({roman})"
        return f"{indent}{prefix} {body}" if body else f"{indent}{prefix}"
    separator = ": " if marker["separator"] in {":", "："} else ". "
    return f"{indent}{roman}{separator}{body}" if body else f"{indent}{roman}{separator}".rstrip()


def localize_chinese_enumeration(source_text: str, target_text: str, target_lang: str = "") -> str:
    """Convert Chinese numbering at line starts to Roman numerals.

    The source marker decides whether a line is an enumeration, so ordinary
    Chinese characters inside prose are never rewritten. A translated line can
    already use Chinese, Arabic or Roman numbering; the marker is replaced only
    when the source line starts with a supported Chinese enumeration.
    """

    if str(target_lang or "").lower().startswith("zh"):
        return target_text

    source_value = str(source_text or "")
    target_value = str(target_text or "")
    source_lines = source_value.splitlines()
    target_lines = target_value.splitlines()
    if not source_lines or not target_lines:
        return target_text

    newline = "\r\n" if "\r\n" in target_value else "\n"
    trailing_newline = target_value.endswith(("\n", "\r"))
    localized = list(target_lines)
    if len(source_lines) == len(target_lines):
        for index, source_line in enumerate(source_lines):
            marker = _source_marker(source_line)
            if marker:
                localized[index] = _replace_line_marker(localized[index], marker)
    else:
        marker = _source_marker(source_lines[0])
        if marker:
            localized[0] = _replace_line_marker(localized[0], marker)

    result = newline.join(localized)
    if trailing_newline:
        result += newline
    return result


def enumeration_value(marker: str):
    """Return a comparable enumeration value for a leading list marker."""

    text = str(marker or "").strip()
    if not text:
        return None

    bracket = re.match(
        rf"^[（(](?P<label>[0-9]{{1,3}}|[IVXLCDMivxlcdm]{{1,7}}|{_CHINESE_NUMBER}|[^）)])[）)]",
        text,
    )
    plain = re.match(
        rf"^(?P<label>[0-9]{{1,3}}|[IVXLCDMivxlcdm]{{1,7}}|{_CHINESE_NUMBER}|[A-Za-z]|[\u2460-\u2473])[、.．:：)）]",
        text,
    )
    match = bracket or plain
    if not match:
        return ("literal", text)

    label = match.group("label")
    if label in _CHINESE_DIGITS or "十" in label:
        value = chinese_number_to_int(label)
        return ("number", value) if value else ("literal", label)
    if label.isdigit():
        return ("number", int(label))
    if re.fullmatch(r"[IVXLCDM]+", label):
        return ("number", roman_to_int(label))
    if re.fullmatch(r"[ivxlcdm]+", label):
        return ("number", roman_to_int(label))
    return ("literal", label.lower())


def is_chinese_enumeration_marker(marker: str) -> bool:
    text = str(marker or "")
    return bool(re.search(_CHINESE_NUMBER, text))
