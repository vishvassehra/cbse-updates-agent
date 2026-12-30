"""Pure text helpers: dates, circular numbers, language and change-type detection."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

_NUM_DATE = re.compile(r"(?<!\d)(\d{1,2})[./\-](\d{1,2})[./\-](\d{4}|\d{2})(?!\d)")
_DMY_WORD = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s\-.,]*(?:of\s+)?([A-Za-z]{3,9})[\s\-.,]*(\d{4})", re.I)
_MDY_WORD = re.compile(r"([A-Za-z]{3,9})[\s.]+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I)

# Typical CBSE references: "Acad-45/2026", "CBSE/Acad/2026/45", "CBSE/CE/2026", "F.No. ...", "No. ..."
_CIRC_NO = [
    re.compile(r"\b((?:Acad|ACAD|Exam|EXAM|Aff|AFF|Skill|Coord|Trg|SE|CE)[\-–/ ]\s?\d{1,4}\s?/\s?\d{4})\b"),
    re.compile(r"\b(CBSE\s?/\s?[A-Za-z.&\-]+(?:\s?/\s?[A-Za-z0-9.&()\-–—]+){1,6})"),
    re.compile(r"\b(?:Circular\s+No\.?|No\.|F\.?\s?No\.?)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9./\-– ]{3,60}?\d)(?=[\s,;)]|$)", re.I),
]


def _mk_date(d: int, m: int, y: int) -> date | None:
    if y < 100:
        y += 2000
    try:
        if 2000 <= y <= 2100:
            return date(y, m, d)
    except ValueError:
        return None
    return None


def find_dates_pos(text: str) -> list[tuple[date, str, int]]:
    """(date, matched_text, position) in reading order. Numeric dates are Indian DD/MM/YYYY."""
    out: list[tuple[date, str, int]] = []
    text = text or ""
    for m in _NUM_DATE.finditer(text):
        d = _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            out.append((d, m.group(0), m.start()))
    for m in _DMY_WORD.finditer(text):
        mon = MONTHS.get(m.group(2)[:3].lower())
        if mon:
            d = _mk_date(int(m.group(1)), mon, int(m.group(3)))
            if d:
                out.append((d, m.group(0), m.start()))
    for m in _MDY_WORD.finditer(text):
        mon = MONTHS.get(m.group(1)[:3].lower())
        if mon:
            d = _mk_date(int(m.group(2)), mon, int(m.group(3)))
            if d:
                out.append((d, m.group(0), m.start()))
    out.sort(key=lambda x: x[2])
    return out


def find_dates(text: str) -> list[tuple[date, str]]:
    return [(d, raw) for d, raw, _ in find_dates_pos(text)]


_DATED_LABEL = re.compile(r"\b(?:date|dated)\b\s*[:\-.]?\s*(?:of\s*)?\(?", re.I)


def find_issue_date(first_page: str) -> date | None:
    """The circular's own date: a date right after 'Date'/'Dated' in the header, else the first date at the top.
    Dates that follow 'dated' later in the body usually refer to older circulars, so only the header is used."""
    head = (first_page or "")[:1500]
    for d, raw, pos in find_dates_pos(head):
        before = head[max(0, pos - 12):pos]
        if re.search(r"\bdate\s*[:\-.]?\s*\(?\s*$", before, re.I):
            return d
    top = head[:700]
    found = find_dates_pos(top)
    return found[0][0] if found else None


def parse_date(text: str | None) -> date | None:
    if not text:
        return None
    found = find_dates(text)
    return found[0][0] if found else None


_TRAILING_DATE = re.compile(r"\s*/?\s*\d{1,2}\s?[/.]\s?\d{1,2}\s?[/.]\s?\d{4}\.?$")


def find_circular_number(text: str) -> str | None:
    for rx in _CIRC_NO:
        m = rx.search(text or "")
        if m:
            num = re.sub(r"\s+", " ", m.group(1)).strip(" .,-)")
            num = _TRAILING_DATE.sub("", num).strip(" ./,-")  # "CBSE/Coord/Sports/2026-2027/ 09/12/2026" -> drop the date
            return num or None
    return None


def normalize_circular_number(num: str | None) -> str | None:
    if not num:
        return None
    n = unicodedata.normalize("NFKC", num).upper().replace("–", "-")
    n = re.sub(r"\s+", "", n)
    n = re.sub(r"^(CIRCULARNO\.?|NO\.?|F\.?NO\.?)[:\-]?", "", n)
    return n or None


def is_hindi(text: str) -> bool:
    if not text:
        return False
    dev = sum(1 for ch in text if "\u0900" <= ch <= "\u097F")
    letters = sum(1 for ch in text if ch.isalpha())
    return letters > 0 and dev / letters > 0.3


def title_fingerprint(title: str) -> str:
    t = unicodedata.normalize("NFKC", title or "").lower()
    t = re.sub(r"[^a-z0-9\u0900-\u097f]+", " ", t)
    words = [w for w in t.split() if w not in {"the", "of", "for", "and", "to", "in", "regarding", "reg", "circular", "cbse"}]
    return " ".join(words)[:200]


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


CHANGE_PATTERNS = [
    ("withdrawal", re.compile(r"\b(withdraw(?:n|al)?|cancell?ation of circular|stands? cancell?ed|rescind)", re.I)),
    ("corrigendum", re.compile(r"\b(corrigendum|erratum)\b", re.I)),
    ("extension", re.compile(r"\b(extension|extended|extend(?:ing)?)\b", re.I)),
    ("revised_date", re.compile(r"\b(revised|rescheduled|postponed|preponed|change (?:in|of) (?:date|schedule))", re.I)),
    ("amendment", re.compile(r"\b(amendment|addendum|modification|partial modification|supersession|in continuation)\b", re.I)),
]


def detect_change_type(title: str, text: str = "") -> str:
    head = f"{title}\n{text[:1500]}"
    for name, rx in CHANGE_PATTERNS:
        if rx.search(title or ""):
            return name
    for name, rx in CHANGE_PATTERNS:
        if rx.search(head):
            return name
    return "new"


def referenced_numbers(text: str, own: str | None) -> list[str]:
    """Earlier circular numbers referenced in a document (e.g. 'in continuation of circular Acad-12/2026')."""
    own_n = normalize_circular_number(own)
    found = []
    for rx in _CIRC_NO[:2]:
        for m in rx.finditer(text or ""):
            n = normalize_circular_number(m.group(1))
            if n and n != own_n and n not in found:
                found.append(n)
    return found


def norm_for_match(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s or "")).strip().lower()
