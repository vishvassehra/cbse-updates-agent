"""Approval workflow: edit, approve, reject, reopen. Approval is always tied to one summary revision."""
from __future__ import annotations

from datetime import date

from . import db as m
from .analyzer import CATEGORIES, PRIORITIES, finalize, AnalysisInput


class WorkflowError(Exception):
    pass


def _inp_for(c: m.Circular) -> AnalysisInput:
    v = c.latest_version
    pages = []
    if v and v.extracted_text:
        import re
        parts = re.split(r"\[\[PAGE \d+\]\]\n?", v.extracted_text)
        pages = [p.strip() for p in parts[1:]]
    lst = c.listings[0] if c.listings else None
    return AnalysisInput(listing_title=lst.raw_title if lst else c.title, listing_date=lst.raw_date if lst else None,
                         listing_number=None, source_name="", source_url="", pdf_url=v.pdf_url if v else "",
                         pdf_bytes=None, text=v.extracted_text if v else "", pages=pages,
                         unreadable_pages=v.unreadable_pages if v else [], is_scanned=v.is_scanned if v else False)


def save_edit(db, c: m.Circular, base_summary_id: int, new_content: dict, actor: str) -> m.Summary:
    latest = c.latest_summary
    if not latest or latest.id != base_summary_id:
        raise WorkflowError("Someone saved a newer version of this summary. Reload the page and edit again.")
    if c.status in (m.WITHDRAWN, m.SUPERSEDED):
        raise WorkflowError("Reopen this circular before editing it.")
    if new_content.get("category") not in CATEGORIES:
        raise WorkflowError("Choose a valid category.")
    if new_content.get("priority") not in PRIORITIES:
        raise WorkflowError("Choose a valid priority.")
    if new_content.get("issue_date"):
        try:
            date.fromisoformat(new_content["issue_date"])
        except ValueError:
            raise WorkflowError("Issue date must be YYYY-MM-DD.")
    merged = dict(latest.content)
    merged.update(new_content)
    merged.pop("review_flags", None)
    res = finalize(merged, _inp_for(c), "admin_edit", None)
    sm = m.Summary(circular_id=c.id, document_version_id=latest.document_version_id, revision_no=latest.revision_no + 1,
                   content=res.content, review_flags=res.flags, source="admin_edit", model=None, created_by=actor)
    db.add(sm)
    c.summaries.append(sm)
    prev = c.status
    if c.status in (m.APPROVED, m.PUBLICATION_FAILED, m.PUBLISHED, m.REJECTED):
        c.status = m.PENDING
        c.approved_summary_id = None
    c.needs_review = bool(res.flags)
    m.audit(db, "summary_edited", c.id, actor=actor, revision=sm.revision_no, previous_status=prev, new_status=c.status)
    db.commit()
    return sm


def approve(db, c: m.Circular, summary_id: int, actor: str, comment: str = "", flags_acknowledged: bool = False) -> None:
    if c.status != m.PENDING:
        raise WorkflowError(f"Only circulars pending approval can be approved (status: {m.STATUS_LABELS[c.status]}).")
    latest = c.latest_summary
    if not latest or latest.id != summary_id:
        raise WorkflowError("The summary changed since you opened the page. Review the latest version and approve again.")
    if latest.review_flags and not flags_acknowledged:
        raise WorkflowError("Tick the box to confirm you checked the flagged items against the original circular.")
    c.status = m.APPROVED
    c.approved_summary_id = latest.id
    db.add(m.ApprovalEvent(circular_id=c.id, summary_id=latest.id, action="approved", actor=actor, comment=comment or None))
    m.audit(db, "approved", c.id, actor=actor, summary_id=latest.id, revision=latest.revision_no,
            flags_acknowledged=bool(latest.review_flags))
    db.commit()


def reject(db, c: m.Circular, actor: str, comment: str) -> None:
    if c.status not in (m.PENDING, m.APPROVED, m.PUBLICATION_FAILED):
        raise WorkflowError(f"This circular cannot be rejected now (status: {m.STATUS_LABELS[c.status]}).")
    if not comment.strip():
        raise WorkflowError("Add a short reason for rejecting.")
    c.status = m.REJECTED
    c.approved_summary_id = None
    db.add(m.ApprovalEvent(circular_id=c.id, summary_id=c.latest_summary.id if c.latest_summary else None,
                           action="rejected", actor=actor, comment=comment))
    m.audit(db, "rejected", c.id, actor=actor, comment=comment)
    db.commit()


def reopen(db, c: m.Circular, actor: str) -> None:
    if c.status not in (m.REJECTED, m.WITHDRAWN, m.SUPERSEDED, m.PUBLICATION_FAILED):
        raise WorkflowError("Only rejected, withdrawn, superseded or failed circulars can be reopened.")
    prev = c.status
    c.status = m.PENDING
    c.approved_summary_id = None
    db.add(m.ApprovalEvent(circular_id=c.id, summary_id=None, action="reopened", actor=actor, comment=f"from {prev}"))
    m.audit(db, "reopened", c.id, actor=actor, previous_status=prev)
    db.commit()
