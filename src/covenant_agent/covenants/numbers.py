"""Locale-tolerant numeric anchors shared by deterministic/model compilers."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from covenant_agent.documents.ocr_text import canon

_SEPARATORS = " \t\u00a0\u202f'"
_NUMBER_TOKEN = re.compile(
    rf"[+-]?(?:"
    rf"\d{{1,3}}(?:[{_SEPARATORS}]\d{{3}})+(?:[,.]\d+)?"
    rf"|\d[\d,.]*\d"
    rf"|\d"
    rf")"
)
_STRIP_SEPARATORS = re.compile(rf"[{_SEPARATORS}]")


def numbers_in(text: str) -> set[Decimal]:
    found: set[Decimal] = set()
    for match in _NUMBER_TOKEN.finditer(canon(text)):
        value = normalize_number(match.group(0))
        if value is not None:
            found.add(value)
    return found


def normalize_number(token: str) -> Decimal | None:
    """Resolve decimal versus grouping separators without using floats."""

    cleaned = _STRIP_SEPARATORS.sub("", token).strip(".,")
    if not cleaned:
        return None
    sign = ""
    if cleaned[0] in "+-":
        sign, cleaned = cleaned[0], cleaned[1:]
    if not cleaned:
        return None
    last = max(cleaned.rfind("."), cleaned.rfind(","))
    if last == -1:
        digits, fraction = cleaned, ""
    else:
        head, tail, separator = cleaned[:last], cleaned[last + 1 :], cleaned[last]
        other = "." if separator == "," else ","
        if len(tail) <= 2 and (other in head or separator not in head):
            digits, fraction = head, tail
        else:
            digits, fraction = cleaned, ""
    digits = re.sub(r"[.,]", "", digits)
    if not digits.isdigit() or (fraction and not fraction.isdigit()):
        return None
    try:
        unsigned = f"{digits}.{fraction}" if fraction else digits
        return Decimal(f"{sign}{unsigned}")
    except InvalidOperation:
        return None
