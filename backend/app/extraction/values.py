"""Parsing of amounts, quantities and dates found in document text.

All parsers return None when the text is not a value; they never coerce a blank or
an unreadable cell to 0 (missing and zero stay distinct).
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

_CURRENCY_TOKENS = r"(?:INR|Rs\.?|₹|USD|US\$|\$|EUR|€|GBP|£|AED|SGD)"
AMOUNT_RE = re.compile(
    rf"^\s*(?P<neg1>-|\()?\s*{_CURRENCY_TOKENS}?\s*(?P<neg2>-)?\s*(?P<num>\d{{1,3}}(?:,\d{{2,3}})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*\)?\s*(?P<cr>CR|Cr|DR|Dr)?\s*$"
)
AMOUNT_IN_TEXT_RE = re.compile(r"(?<![\w.])-?\(?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\)?(?![\w])|(?<![\w.,])-?\d+\.\d{2}(?![\w])")
QTY_RE = re.compile(r"^\s*(?P<num>-?\d+(?:[.,]\d+)?)\s*(?P<uom>[A-Za-z][A-Za-z./]{0,9})?\s*$")
PCT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")

CURRENCY_MAP = {
    "INR": "INR", "RS": "INR", "RS.": "INR", "₹": "INR",
    "USD": "USD", "US$": "USD", "$": "USD",
    "EUR": "EUR", "€": "EUR", "GBP": "GBP", "£": "GBP", "AED": "AED", "SGD": "SGD",
}

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
DATE_PATTERNS = [
    re.compile(r"\b(?P<d>\d{1,2})[\s\-/.]+(?P<m>[A-Za-z]{3,9})[\s\-/.,]+(?P<y>\d{4})\b"),
    re.compile(r"\b(?P<m>[A-Za-z]{3,9})\s+(?P<d>\d{1,2}),?\s+(?P<y>\d{4})\b"),
    re.compile(r"\b(?P<y>\d{4})-(?P<mn>\d{2})-(?P<d>\d{2})\b"),
    re.compile(r"\b(?P<d>\d{1,2})[/.\-](?P<mn>\d{1,2})[/.\-](?P<y>\d{4})\b"),
]

GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")


def parse_amount(text: str | None) -> Decimal | None:
    if text is None:
        return None
    t = text.strip().replace("−", "-")
    m = AMOUNT_RE.match(t)
    if not m:
        return None
    try:
        v = Decimal(m.group("num").replace(",", ""))
    except InvalidOperation:
        return None
    neg = bool(m.group("neg1")) or bool(m.group("neg2")) or (m.group("cr") or "").upper() == "CR"
    return -v if neg else v


def parse_quantity(text: str | None) -> tuple[Decimal | None, str | None]:
    if not text or not text.strip():
        return None, None
    m = QTY_RE.match(text.strip())
    if not m:
        return None, None
    try:
        v = Decimal(m.group("num").replace(",", "."))
    except InvalidOperation:
        return None, None
    return v, (m.group("uom") or None)


def parse_percent(text: str | None) -> Decimal | None:
    if not text:
        return None
    m = PCT_RE.match(text)
    return Decimal(m.group(1)) if m else None


def find_currency(text: str) -> str | None:
    m = re.search(r"\bcurrency\s*[:\-]?\s*([A-Z]{3})\b", text, re.I)
    if m:
        return m.group(1).upper()
    for tok in ("INR", "USD", "EUR", "GBP", "AED", "SGD"):
        if re.search(rf"\b{tok}\b", text):
            return tok
    for sym, code in (("₹", "INR"), ("€", "EUR"), ("£", "GBP"), ("$", "USD")):
        if sym in text:
            return code
    return None


def parse_date(text: str) -> tuple[str, str] | None:
    """Return (iso_date, matched_text) for the first date in text."""
    for pat in DATE_PATTERNS:
        for m in pat.finditer(text):
            gd = m.groupdict()
            try:
                y = int(gd["y"])
                d = int(gd["d"])
                if gd.get("m"):
                    mon = MONTHS.get(gd["m"][:3].lower())
                    if mon is None:
                        continue
                else:
                    mon = int(gd["mn"])
                return date(y, mon, d).isoformat(), m.group(0)
            except (ValueError, TypeError):
                continue
    return None


def is_numeric_cell(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    return parse_amount(t) is not None or parse_quantity(t)[0] is not None or parse_percent(t) is not None


def dec_to_json(v: Decimal | None):
    if v is None:
        return None
    # Exact decimal strings in JSON: no float drift in money.
    return f"{v:.2f}" if v.as_tuple().exponent >= -2 else format(v, "f")
