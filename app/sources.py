"""Official CBSE source definitions and a tolerant listing-page parser.

The parser does not depend on one exact HTML layout: it walks every link that points to a
document, reads the surrounding row/list item for the circular number and date, and returns
candidate items. Each source page can still get its own tweaks via `row_selectors`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

import re

from .textutil import find_circular_number, is_hindi, parse_date


@dataclass
class Source:
    key: str
    name: str
    url: str
    category_hint: str
    row_selectors: list[str] = field(default_factory=lambda: ["tr", "li", "p", "div"])


SOURCES: dict[str, Source] = {
    "academic": Source("academic", "CBSE Academic – Circulars", "https://cbseacademic.nic.in/circulars.html", "Academic"),
    "academic_archive": Source("academic_archive", "CBSE Academic – Circulars Archive",
                               "https://cbseacademic.nic.in/circulars_archive.html", "Academic"),
    "examination": Source("examination", "CBSE – Examination Circulars",
                          "https://www.cbse.gov.in/cbsenew/examination_circular.html", "Examination"),
    "affiliation": Source("affiliation", "CBSE SARAS – Affiliation Circulars",
                          "https://saras.cbse.gov.in/saras/Home/Circulars", "Affiliation"),
    "website": Source("website", "CBSE – Official Website", "https://www.cbse.gov.in/", "General"),
}

OFFICIAL_HOSTS = {"cbseacademic.nic.in", "www.cbse.gov.in", "cbse.gov.in", "saras.cbse.gov.in", "cbseit.in", "www.cbseit.in"}


def register_demo_source(base_url: str) -> None:
    """Demo-only source served by this app from synthetic fixtures (never real circulars)."""
    SOURCES["demo"] = Source("demo", "DEMO fixture source (synthetic, not CBSE)", f"{base_url}/demo-sources/circulars.html", "Academic")


def is_document_link(href: str) -> bool:
    h = href.lower().split("#")[0]
    path = urlparse(h).path
    return path.endswith(".pdf") or "/pdf" in path or "download" in path or "getfile" in path or "viewfile" in path


@dataclass
class ListingItem:
    source_key: str
    page_url: str
    url: str
    title: str
    raw_date: str | None
    circular_number: str | None
    language: str
    context: str
    month_hint: str | None = None  # "YYYY-MM" when the page shows only a month (CBSE Academic)

    @property
    def issue_date(self):
        return parse_date(self.raw_date)


def _row_for(a, selectors):
    node = a
    for _ in range(6):
        node = node.parent
        if node is None:
            break
        if node.name in selectors and len(node.get_text(" ", strip=True)) < 1500:
            return node
    return a.parent or a


_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                         "september", "october", "november", "december"], start=1)}
_ACAD_NO = re.compile(r"^[A-Za-z]{2,10}-\d{1,4}/\d{4}$")


def _clean(t: str) -> str:
    return " ".join((t or "").split())


def _leaf_rows(soup):
    return [tr for tr in soup.find_all("tr") if tr.find("tr") is None]


def parse_academic(soup, source: Source, page_url: str) -> list[ListingItem]:
    """cbseacademic.nic.in: rows of [number (EN/HI spans) | month | subject with English and Hindi links].
    The page shows only the month; the exact date is read from the PDF. Rows whose first cell is not a
    circular number (the Skill Education 'Notifications' table) are skipped."""
    items = []
    for tr in _leaf_rows(soup):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        num_el = tds[0].find(class_="english") or tds[0]
        number = _clean(num_el.get_text(" ", strip=True))
        if not _ACAD_NO.match(number):
            continue
        month_txt = _clean((tds[1].find(class_="english") or tds[1]).get_text(" ", strip=True)).lower()
        year = number.rsplit("/", 1)[1]
        month_hint = f"{year}-{_MONTHS[month_txt]:02d}" if month_txt in _MONTHS else None
        en_title = ""
        for a in tds[2].find_all("a", href=True):
            if not is_document_link(urljoin(page_url, a["href"].strip())):
                continue
            span = a.find_parent(class_=["english", "hindi"])
            lang = "hi" if (span is not None and "hindi" in span.get("class", [])) or is_hindi(a.get_text()) else "en"
            title = _clean(a.get_text(" ", strip=True))
            if lang == "en":
                en_title = title
            items.append(ListingItem(source.key, page_url, urljoin(page_url, a["href"].strip()), title if lang == "en" else (en_title or title),
                                     None, number, lang, _clean(tr.get_text(" ", strip=True))[:600], month_hint))
    return items


def parse_examination(soup, source: Source, page_url: str) -> list[ListingItem]:
    """www.cbse.gov.in examination circulars: rows of [dd/mm/yyyy | title | ENGLISH link | HINDI link | type | size]."""
    items = []
    for tr in _leaf_rows(soup):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        raw_date = _clean(tds[0].get_text(" ", strip=True))
        if not parse_date(raw_date):
            continue
        title = _clean(tds[1].get_text(" ", strip=True))
        for a in tr.find_all("a", href=True):
            href = urljoin(page_url, a["href"].strip())
            if not is_document_link(href):
                continue
            label = _clean(a.get_text(" ", strip=True)).lower()
            lang = "hi" if ("hindi" in label or is_hindi(label)) else "en"
            items.append(ListingItem(source.key, page_url, href, title, raw_date, find_circular_number(title), lang, title[:600]))
    return items


_SARAS = re.compile(r"Circular\s*No\.?\s*:?\s*(\d{1,4}\s*/\s*\d{4})\s*Date\s*of\s*\(([^)]*)\)\s*[-–—]?\s*(.*)", re.I | re.S)


def parse_saras(soup, source: Source, page_url: str) -> list[ListingItem]:
    """saras.cbse.gov.in: each link reads 'Circular No : 17/2026 Date of (08 Dec 2026) - <subject>'."""
    items = []
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"].strip())
        if not is_document_link(href):
            continue
        text = _clean(a.get_text(" ", strip=True))
        mt = _SARAS.match(text)
        if not mt:
            continue
        items.append(ListingItem(source.key, page_url, href, _clean(mt.group(3)) or text, mt.group(2),
                                 re.sub(r"\s+", "", mt.group(1)), "hi" if is_hindi(text) else "en", text[:600]))
    return items


SPECIFIC_PARSERS = {"academic": parse_academic, "academic_archive": parse_academic,
                    "examination": parse_examination, "affiliation": parse_saras}


def parse_listing(html: str, source: Source, page_url: str | None = None) -> list[ListingItem]:
    """Use the page-specific reader; fall back to the generic one if it finds nothing (layout change)."""
    page_url = page_url or source.url
    fn = SPECIFIC_PARSERS.get(source.key)
    if fn:
        soup = BeautifulSoup(html, "html.parser")
        items = fn(soup, source, page_url)
        seen, out = set(), []
        for it in items:
            if it.url not in seen:
                seen.add(it.url)
                out.append(it)
        if out:
            return out
    return parse_generic(html, source, page_url)


def parse_generic(html: str, source: Source, page_url: str | None = None) -> list[ListingItem]:
    page_url = page_url or source.url
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    items: list[ListingItem] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("javascript:", "mailto:")):
            continue
        url = urljoin(page_url, href)
        if not is_document_link(url) or url in seen:
            continue
        seen.add(url)
        row = _row_for(a, source.row_selectors)
        context = " ".join(row.get_text(" ", strip=True).split())
        link_text = " ".join(a.get_text(" ", strip=True).split())
        title = link_text if len(link_text) >= 12 else context
        if len(title) > 400:
            title = title[:400]
        date_text = None
        from .textutil import find_dates
        found = find_dates(context)
        if found:
            date_text = found[0][1]
        items.append(ListingItem(
            source_key=source.key, page_url=page_url, url=url, title=title or url.rsplit("/", 1)[-1],
            raw_date=date_text, circular_number=find_circular_number(context),
            language="hi" if (is_hindi(link_text) or "hindi" in link_text.lower() or "हिंदी" in context[:80]) else "en",
            context=context[:600],
        ))
    return items
