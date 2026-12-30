"""The monitoring agent: fetch sources, detect new/revised circulars, store, analyse, notify."""
from __future__ import annotations

import logging
import re
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import select

from . import db as m
from .analyzer import AnalysisInput, analyze
from .config import get_settings
from .fetcher import FetchError, fetch
from .pdf_extract import extract_pdf
from .sources import SOURCES, ListingItem, Source, parse_listing
from .textutil import (detect_change_type, find_circular_number, find_issue_date, is_hindi, normalize_circular_number,
                       referenced_numbers, sha256_bytes, title_fingerprint)
import calendar
import hashlib


def number_key(number: str | None, source_key: str) -> str | None:
    """Canonical key for a circular number. Bare numbers like '17/2026' (SARAS) are only unique within
    their own source, so they are namespaced; prefixed ones like 'ACAD-88/2026' are global."""
    n = normalize_circular_number(number)
    if not n:
        return None
    if re.fullmatch(r"\d{1,4}/\d{4}", n):
        return f"num:{source_key}:{n}"
    return f"num:{n}"


def _month_end(month_hint: str) -> date:
    y, mth = map(int, month_hint.split("-"))
    return date(y, mth, calendar.monthrange(y, mth)[1])

log = logging.getLogger(__name__)


def acquire_lock(db, name: str, minutes: int = 45) -> str | None:
    token = uuid.uuid4().hex
    now = m.utcnow()
    row = db.get(m.JobLock, name)
    if row is None:
        db.add(m.JobLock(name=name, holder=token, locked_until=now + timedelta(minutes=minutes)))
        try:
            db.commit()
            return token
        except Exception:
            db.rollback()
            return None
    res = db.execute(m.JobLock.__table__.update()
                     .where(m.JobLock.name == name)
                     .where((m.JobLock.locked_until.is_(None)) | (m.JobLock.locked_until < now))
                     .values(holder=token, locked_until=now + timedelta(minutes=minutes)))
    db.commit()
    return token if res.rowcount == 1 else None


def release_lock(db, name: str, token: str) -> None:
    db.execute(m.JobLock.__table__.update().where(m.JobLock.name == name).where(m.JobLock.holder == token)
               .values(holder=None, locked_until=None))
    db.commit()


def _canonical_key(number: str | None, sha: str, title: str, issue: date | None, source_key: str = "") -> str:
    k = number_key(number, source_key)
    if k:
        return k
    if issue:
        return f"tf:{issue.isoformat()}:{title_fingerprint(title)[:150]}"
    return f"sha:{sha}"


def _find_existing(db, item: ListingItem, number: str | None, sha: str, title: str, issue: date | None):
    lst = db.scalar(select(m.SourceListing).where(m.SourceListing.source_key == item.source_key,
                                                  m.SourceListing.url == item.url))
    if lst:
        return lst.circular, "listing"
    k = number_key(number, item.source_key)
    if k:
        c = db.scalar(select(m.Circular).where(m.Circular.canonical_key == k))
        if c:
            return c, "number"
    v = db.scalar(select(m.DocumentVersion).where(m.DocumentVersion.sha256 == sha))
    if v:
        return v.circular, "hash"
    if issue:
        c = db.scalar(select(m.Circular).where(m.Circular.canonical_key == f"tf:{issue.isoformat()}:{title_fingerprint(title)[:150]}"))
        if c:
            return c, "title"
    # language version: same issue date and the same PDF file name apart from a Hindi marker
    return None, None


class RunStats:
    def __init__(self):
        self.new_circulars: list[int] = []
        self.revised: list[int] = []
        self.errors: list[str] = []


def run_monitor(trigger: str = "manual", source_keys: list[str] | None = None,
                lookback_days: int | None = None, actor: str = "system") -> dict:
    s = get_settings()
    keys = source_keys or s.sources_enabled
    run_id = m.utcnow().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    db = m.SessionLocal()
    token = acquire_lock(db, "monitor")
    if not token:
        db.close()
        return {"run_id": run_id, "skipped": "another monitor run is in progress"}
    summary = {"run_id": run_id, "sources": {}, "email": None}
    stats = RunStats()
    try:
        m.audit(db, "monitor_started", actor=actor, run_id=run_id, trigger=trigger, sources=keys)
        db.commit()
        for key in keys:
            src = SOURCES.get(key)
            if not src:
                summary["sources"][key] = {"status": "error", "error": "unknown source"}
                continue
            summary["sources"][key] = _run_source(db, src, run_id, trigger, lookback_days, stats)
        from .notifier import send_pending_digest
        summary["email"] = send_pending_digest(db)
        m.audit(db, "monitor_finished", actor=actor, run_id=run_id, new=len(stats.new_circulars),
                revised=len(stats.revised), errors=len(stats.errors))
        db.commit()
    finally:
        release_lock(db, "monitor", token)
        db.close()
    summary["new_circulars"] = stats.new_circulars
    summary["revised_circulars"] = stats.revised
    return summary


def _run_source(db, src: Source, run_id: str, trigger: str, lookback_days: int | None, stats: RunStats) -> dict:
    s = get_settings()
    run = m.SourceRun(run_id=run_id, source_key=src.key, trigger=trigger)
    db.add(run)
    db.commit()
    prior_ok = db.scalar(select(m.SourceRun).where(m.SourceRun.source_key == src.key, m.SourceRun.status.in_(["ok", "partial"]),
                                                   m.SourceRun.id != run.id).limit(1))
    days = lookback_days if lookback_days is not None else s.initial_lookback_days
    cutoff = date.today() - timedelta(days=days)
    try:
        page = fetch(src.url, max_bytes=8 * 1024 * 1024)
        run.http_status = page.status
        html = page.content.decode("utf-8", "replace")
        items = parse_listing(html, src, page.url)
    except FetchError as e:
        run.status, run.http_status, run.finished_at = "error", e.status, m.utcnow()
        run.errors = [str(e)]
        m.audit(db, "source_error", source=src.key, error=str(e))
        db.commit()
        stats.errors.append(f"{src.key}: {e}")
        return {"status": "error", "error": str(e)}
    run.items_found = len(items)
    if not items:
        run.errors = (run.errors or []) + ["No document links found on the page; the page layout may have changed."]
    processed = 0
    outcomes: dict[str, int] = {}
    errors = list(run.errors or [])
    en_numbers = {number_key(i.circular_number, src.key) for i in items if i.language == "en" and i.circular_number}
    for item in items:
        if item.language == "hi" and item.circular_number and number_key(item.circular_number, src.key) in en_numbers:
            # Hindi copy of a listed English circular: record where it is, don't download it again.
            circ = db.scalar(select(m.Circular).where(m.Circular.canonical_key == number_key(item.circular_number, src.key)))
            if circ is not None and not db.scalar(select(m.SourceListing).where(
                    m.SourceListing.source_key == src.key, m.SourceListing.url == item.url)):
                db.add(m.SourceListing(circular_id=circ.id, source_key=src.key, page_url=item.page_url, url=item.url,
                                       raw_title=item.title, raw_date=item.raw_date, language="hi"))
                m.audit(db, "language_version_linked", circ.id, url=item.url)
                db.commit()
                outcomes["hindi_linked"] = outcomes.get("hindi_linked", 0) + 1
            continue
        issue = item.issue_date
        if issue and issue < cutoff:
            continue
        if not issue and item.month_hint and _month_end(item.month_hint) < cutoff:
            continue
        if m.get_setting(db, _skip_key(item.url)):
            continue  # downloaded earlier and found to be older than the lookback window
        known = db.scalar(select(m.SourceListing).where(m.SourceListing.source_key == src.key, m.SourceListing.url == item.url))
        if known:
            known.last_seen_at = m.utcnow()
            changed = (known.raw_title != item.title) or (known.raw_date != item.raw_date)
            recent = issue and issue >= date.today() - timedelta(days=7)
            if not changed and not recent:
                db.commit()
                continue
        if processed >= s.max_pdfs_per_run:
            errors.append(f"Stopped after {s.max_pdfs_per_run} documents (MAX_PDFS_PER_RUN); the rest wait for the next run.")
            break
        processed += 1
        try:
            outcome = process_item(db, src, item, stats, cutoff=cutoff)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if outcome == "new":
                run.new_circulars += 1
            elif outcome == "revised":
                run.new_versions += 1
            db.commit()
        except Exception as e:  # one bad PDF must not stop the run
            db.rollback()
            log.exception("item failed: %s", item.url)
            errors.append(f"{item.url}: {type(e).__name__}: {e}"[:500])
    run.errors = errors
    run.status = "ok" if not errors else ("partial" if items else "error")
    run.finished_at = m.utcnow()
    db.add(run)
    db.commit()
    return {"status": run.status, "items_found": run.items_found, "new": run.new_circulars,
            "revised": run.new_versions, "outcomes": outcomes, "errors": errors, "first_run": prior_ok is None}


def _same_text(a: str, b: str) -> bool:
    norm = lambda t: re.sub(r"\s+", " ", re.sub(r"\[\[PAGE \d+\]\]", " ", t or "")).strip().lower()
    na, nb = norm(a), norm(b)
    return len(na) > 200 and na == nb


def _skip_key(url: str) -> str:
    return "skip-old:" + hashlib.sha256(url.encode()).hexdigest()[:40]


def _store_pdf(sha: str, content: bytes) -> str:
    path = get_settings().data_dir / "pdfs" / f"{sha}.pdf"
    if not path.exists():
        path.write_bytes(content)
    return str(path)


def process_item(db, src: Source, item: ListingItem, stats: RunStats | None = None, cutoff: date | None = None) -> str:
    """Returns 'new', 'revised', 'language_version', 'duplicate', 'unchanged' or 'too_old'."""
    res = fetch(item.url)
    content = res.content
    if not content.startswith(b"%PDF"):
        raise ValueError(f"Not a PDF (content-type {res.content_type})")
    sha = sha256_bytes(content)
    ext = extract_pdf(content)
    first_page = ext.pages[0] if ext.pages else ""
    number = item.circular_number or find_circular_number(first_page)
    issue = item.issue_date or find_issue_date(first_page)
    lang = "hi" if item.language == "hi" else "en"
    circ, how = _find_existing(db, item, number, sha, item.title, issue)
    if circ is None and cutoff and issue and issue < cutoff:
        m.set_setting(db, _skip_key(item.url), issue.isoformat())
        return "too_old"

    if circ is not None:
        listing = db.scalar(select(m.SourceListing).where(m.SourceListing.source_key == item.source_key,
                                                          m.SourceListing.url == item.url))
        if listing is None:
            db.add(m.SourceListing(circular_id=circ.id, source_key=item.source_key, page_url=item.page_url, url=item.url,
                                   raw_title=item.title, raw_date=item.raw_date, language=lang))
            m.audit(db, "duplicate_listing_linked", circ.id, source=item.source_key, url=item.url, matched_by=how, language=lang)
        else:
            listing.raw_title, listing.raw_date, listing.last_seen_at = item.title, item.raw_date, m.utcnow()
        if any(v.sha256 == sha for v in circ.versions):
            return "duplicate" if listing is None else "unchanged"
        if lang != circ.language:
            m.audit(db, "language_version_seen", circ.id, url=item.url, language=lang)
            return "language_version"
        prev = circ.versions[-1] if circ.versions else None
        if prev and _same_text(prev.extracted_text, ext.text):
            # Same words in a new file (re-upload, new metadata): not a revision.
            m.audit(db, "same_text_new_file", circ.id, url=item.url, sha=sha)
            return "unchanged"
        # Same circular, different document: a revision.
        version = _add_version(db, circ, item, content, sha, ext)
        prev_status = circ.status
        circ.change_type = "revision"
        circ.status = m.PENDING
        circ.approved_summary_id = None
        _analyze_and_store(db, circ, version, src, item, content, ext)
        m.audit(db, "revision_detected", circ.id, version=version.version_no, previous_status=prev_status, url=item.url)
        if stats:
            stats.revised.append(circ.id)
        return "revised"

    circ = m.Circular(canonical_key=_canonical_key(number, sha, item.title, issue, item.source_key), circular_number=number,
                      title=item.title, issue_date=issue, listing_date=item.issue_date, listing_month=item.month_hint,
                      primary_source=src.key, language=lang,
                      change_type=detect_change_type(item.title, ext.text), status=m.PENDING, current_version_no=0)
    db.add(circ)
    db.flush()
    db.add(m.SourceListing(circular_id=circ.id, source_key=item.source_key, page_url=item.page_url, url=item.url,
                           raw_title=item.title, raw_date=item.raw_date, language=lang))
    version = _add_version(db, circ, item, content, sha, ext)
    _analyze_and_store(db, circ, version, src, item, content, ext)
    _link_related(db, circ, ext.text)
    m.audit(db, "circular_discovered", circ.id, source=src.key, url=item.url, change_type=circ.change_type)
    if stats:
        stats.new_circulars.append(circ.id)
    return "new"


def _add_version(db, circ, item, content, sha, ext) -> m.DocumentVersion:
    circ.current_version_no = (circ.current_version_no or 0) + 1
    v = m.DocumentVersion(circular_id=circ.id, version_no=circ.current_version_no, pdf_url=item.url, sha256=sha,
                          file_path=_store_pdf(sha, content), size_bytes=len(content), page_count=ext.page_count,
                          extracted_text=ext.text, extraction_method=ext.method, is_scanned=ext.is_scanned,
                          unreadable_pages=ext.unreadable_pages)
    db.add(v)
    circ.versions.append(v)
    db.flush()
    return v


def _analyze_and_store(db, circ, version, src, item, content, ext) -> m.Summary:
    res = analyze(AnalysisInput(
        listing_title=item.title, listing_date=item.raw_date, listing_number=item.circular_number,
        source_name=src.name, source_url=src.url, pdf_url=item.url, pdf_bytes=content, text=ext.text,
        pages=ext.pages, unreadable_pages=ext.unreadable_pages, is_scanned=ext.is_scanned, category_hint=src.category_hint,
        ocr_pages=ext.ocr_pages))
    if not res.content.get("is_relevant_to_schools", True):
        res.flags.append({"field": "relevance", "issue": "AI judged this not relevant to schools: "
                                                         + str(res.content.get("relevance_reason", ""))[:200]})
        res.content["review_flags"] = res.flags
    rev = len(circ.summaries) + 1
    summ = m.Summary(circular_id=circ.id, document_version_id=version.id, revision_no=rev, content=res.content,
                     review_flags=res.flags, source=res.source, model=res.model, created_by="agent")
    db.add(summ)
    circ.summaries.append(summ)
    if res.content.get("title"):
        circ.title = res.content["title"][:1000]
    if res.content.get("circular_number") and not circ.circular_number:
        circ.circular_number = res.content["circular_number"]
    if res.content.get("issue_date"):
        try:
            circ.issue_date = date.fromisoformat(res.content["issue_date"])
        except ValueError:
            pass
    circ.needs_review = bool(res.flags)
    db.flush()
    return summ


def _link_related(db, circ: m.Circular, text: str) -> None:
    if circ.change_type == "new":
        return
    for ref in referenced_numbers(text[:4000], circ.circular_number):
        other = db.scalar(select(m.Circular).where(m.Circular.canonical_key.in_([f"num:{ref}", f"num:{circ.primary_source}:{ref}"])))
        if not other or other.id == circ.id:
            continue
        circ.related_circular_id = other.id
        if circ.change_type == "withdrawal":
            if other.status in (m.PENDING, m.APPROVED, m.REJECTED, m.PUBLICATION_FAILED):
                other.status = m.WITHDRAWN
                m.audit(db, "marked_withdrawn", other.id, by_circular=circ.id)
            else:
                other.needs_review = True
                m.audit(db, "withdrawal_of_published_circular", other.id, by_circular=circ.id)
        elif "supersession" in text[:3000].lower() and other.status in (m.PENDING, m.APPROVED, m.REJECTED, m.PUBLICATION_FAILED):
            other.status = m.SUPERSEDED
            other.superseded_by_id = circ.id
            m.audit(db, "marked_superseded", other.id, by_circular=circ.id)
        else:
            other.needs_review = True
            m.audit(db, "changed_by_later_circular", other.id, by_circular=circ.id, change_type=circ.change_type)
        break
