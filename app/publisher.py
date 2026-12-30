"""Publication adapter for the Academic App.

Modes (PUBLISH_MODE):
  mock     – default. Delivered in-process to the built-in mock API (records what it would receive).
  http     – real delivery to PUBLISH_API_URL. Needs PUBLISH_REAL_ENABLED=true as a second switch.
  disabled – nothing is sent; approvals stay "Approved".

Safety rules:
  * Only an approved summary revision is ever sent, and only that revision.
  * One publication_id per approved revision, sent as the Idempotency-Key header, so the same
    approval can never create two records on a receiver that honours the key.
  * A per-circular lock stops two clicks or two workers publishing at the same time.
  * "Published" is set only on a confirmed success response. Timeouts, 202s and ambiguous
    errors are recorded as "uncertain" and never retried automatically.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import timedelta

import httpx
from sqlalchemy import select

from . import db as m
from .config import get_settings

SUCCESS_STATUSES = {200, 201}
SAFE_RETRY_STATUSES = {429, 503}  # receiver explicitly did not process the request
MAX_AUTO_RETRIES = 2


def publication_id(c: m.Circular, summary: m.Summary) -> str:
    return f"{c.external_id}-r{summary.revision_no}"


def build_payload(c: m.Circular, summary: m.Summary) -> dict:
    """Maps an approved summary to the Academic App contract.
    TODO when the real API spec arrives: adapt field names/shapes here only."""
    ct = summary.content
    v = c.versions[-1] if c.versions else None
    return {
        "externalId": c.external_id,
        "publicationId": publication_id(c, summary),
        "version": summary.revision_no,
        "changeType": c.change_type,
        "title": ct.get("title", ""),
        "circularNumber": ct.get("circular_number", ""),
        "issueDate": ct.get("issue_date", ""),
        "category": ct.get("category", ""),
        "summary": ct.get("summary", ""),
        "highlights": ct.get("highlights", []),
        "applicableClasses": ct.get("applicable_classes", []),
        "academicSession": ct.get("academic_session", ""),
        "applicability": ct.get("applicability", ""),
        "actionRequired": ct.get("action_required", ""),
        "deadlines": [{"date": d.get("date"), "type": d.get("date_type"), "description": d.get("description")}
                      for d in ct.get("deadlines", [])],
        "priority": ct.get("priority", ""),
        "originalCircularUrl": v.pdf_url if v else "",
        "sourcePageReferences": [{"page": p.get("page"), "topic": p.get("topic")} for p in ct.get("page_references", [])],
        "targetBoard": "CBSE",
    }


class PublishError(Exception):
    pass


# ---------------------------------------------------------------- mock receiver (test environment only)
MOCK_MODES = ["success", "fail_400", "fail_500", "unavailable_503", "timeout_after_receipt", "accepted_202"]


def mock_receive(db, payload: dict, idempotency_key: str) -> tuple[int, dict]:
    mode = m.get_setting(db, "mock_api_mode", "success")
    existing = db.scalar(select(m.MockReceivedPublication).where(m.MockReceivedPublication.idempotency_key == idempotency_key))
    if mode == "fail_400":
        return 400, {"status": "error", "message": "Mock: payload rejected (validation error)."}
    if mode == "fail_500":
        return 500, {"status": "error", "message": "Mock: internal server error."}
    if mode == "unavailable_503":
        return 503, {"status": "error", "message": "Mock: service unavailable, request not processed."}
    if existing:
        return 200, {"status": "duplicate", "message": "Already received; not stored again.", "receiptId": existing.id}
    rec = m.MockReceivedPublication(idempotency_key=idempotency_key, payload=payload)
    db.add(rec)
    db.flush()
    if mode == "timeout_after_receipt":
        raise httpx.ReadTimeout("Mock: stored the record but the response never arrived")
    if mode == "accepted_202":
        return 202, {"status": "queued", "receiptId": rec.id}
    return 201, {"status": "published", "receiptId": rec.id}


# ---------------------------------------------------------------- delivery

def _classify(status: int | None, exc: Exception | None) -> str:
    if exc is not None:
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            return "failed"  # never reached the receiver
        return "uncertain"  # read timeout, reset mid-response...: may or may not have been stored
    if status in SUCCESS_STATUSES:
        return "success"
    if status is not None and 400 <= status < 500 and status not in (408, 409, 429):
        return "failed"
    if status in SAFE_RETRY_STATUSES:
        return "failed"
    return "uncertain"  # 202, 408, 409, 5xx other than 503


def _deliver(db, payload: dict, key: str) -> tuple[str, int | None, str, str | None, str]:
    s = get_settings()
    if s.publish_mode == "mock":
        try:
            status, body = mock_receive(db, payload, key)
            return _classify(status, None), status, json.dumps(body), None, "in-process mock"
        except Exception as e:
            return _classify(None, e), None, "", f"{type(e).__name__}: {e}", "in-process mock"
    if s.publish_mode == "http":
        if not (s.publish_real_enabled and s.publish_api_url):
            raise PublishError("Real delivery is switched off (PUBLISH_REAL_ENABLED / PUBLISH_API_URL).")
        headers = {"Content-Type": "application/json", "Idempotency-Key": key}
        if s.publish_auth_value:
            headers[s.publish_auth_header] = s.publish_auth_value
        try:
            r = httpx.post(s.publish_api_url, json=payload, headers=headers, timeout=s.publish_timeout_seconds)
            return _classify(r.status_code, None), r.status_code, r.text[:4000], None, s.publish_api_url
        except httpx.HTTPError as e:
            return _classify(None, e), None, "", f"{type(e).__name__}: {e}", s.publish_api_url
    raise PublishError("Publication is disabled (PUBLISH_MODE=disabled).")


def _lock(db, c_id: int) -> str | None:
    token = uuid.uuid4().hex
    stale = m.utcnow() - timedelta(minutes=5)
    t = m.Circular.__table__
    res = db.execute(t.update().where(t.c.id == c_id)
                     .where((t.c.publish_lock.is_(None)) | (t.c.publish_lock_at < stale))
                     .values(publish_lock=token, publish_lock_at=m.utcnow()))
    db.commit()
    return token if res.rowcount == 1 else None


def _unlock(db, c_id: int, token: str) -> None:
    t = m.Circular.__table__
    db.execute(t.update().where(t.c.id == c_id).where(t.c.publish_lock == token).values(publish_lock=None, publish_lock_at=None))
    db.commit()


def publish(db, circular_id: int, actor: str, manual_retry: bool = False) -> dict:
    s = get_settings()
    if s.publish_mode == "disabled":
        return {"result": "disabled", "message": "Publication is disabled; the circular stays Approved."}
    token = _lock(db, circular_id)
    if not token:
        return {"result": "busy", "message": "A publication for this circular is already in progress."}
    try:
        db.expire_all()
        c = db.get(m.Circular, circular_id)
        if c.status not in (m.APPROVED, m.PUBLICATION_FAILED) or not c.approved_summary_id:
            return {"result": "not_allowed", "message": f"Only approved circulars can be published (status: {c.status})."}
        summary = db.get(m.Summary, c.approved_summary_id)
        pub_id = publication_id(c, summary)
        attempts = list(db.scalars(select(m.PublicationAttempt).where(m.PublicationAttempt.publication_id == pub_id)
                                   .order_by(m.PublicationAttempt.attempt_no)))
        if any(a.outcome == "success" for a in attempts):
            c.status, c.published_summary_id = m.PUBLISHED, summary.id
            db.commit()
            return {"result": "already_published", "message": "This approved version was already delivered."}
        if attempts and attempts[-1].outcome == "uncertain" and not manual_retry:
            return {"result": "needs_manual_retry",
                    "message": "The last attempt has an uncertain outcome. Check the Academic App, then retry by hand."}
        if s.publish_mode == "http" and not (s.publish_real_enabled and s.publish_api_url):
            return {"result": "not_configured",
                    "message": "Real delivery is switched off (needs PUBLISH_REAL_ENABLED=true and PUBLISH_API_URL)."}
        payload = build_payload(c, summary)
        outcome = None
        for i in range(MAX_AUTO_RETRIES + 1):
            outcome, status, body, err, endpoint = _deliver(db, payload, pub_id)
            att = m.PublicationAttempt(circular_id=c.id, summary_id=summary.id, publication_id=pub_id,
                                       attempt_no=len(attempts) + 1, mode=s.publish_mode, endpoint=endpoint,
                                       payload=payload, http_status=status, response_body=body, outcome=outcome,
                                       error=err, actor=actor)
            db.add(att)
            attempts.append(att)
            db.commit()
            safe_to_retry = outcome == "failed" and (status in SAFE_RETRY_STATUSES or (status is None and err and "Connect" in err))
            if outcome != "failed" or not safe_to_retry or i == MAX_AUTO_RETRIES:
                break
            time.sleep(min(2 ** i, 5) if s.publish_mode == "http" else 0)
        if outcome == "success":
            c.status, c.published_summary_id = m.PUBLISHED, summary.id
            m.audit(db, "published", c.id, actor=actor, publication_id=pub_id, attempts=len(attempts))
            msg = ("Delivered to the MOCK Academic App API (test mode; nothing reached a real system)."
                   if s.publish_mode == "mock" else "Delivered and confirmed by the Academic App API.")
        else:
            c.status = m.PUBLICATION_FAILED
            m.audit(db, "publication_failed", c.id, actor=actor, publication_id=pub_id, outcome=outcome)
            msg = ("Delivery outcome is uncertain. It was not marked Published and will not be retried automatically."
                   if outcome == "uncertain" else "Delivery failed. It was not marked Published.")
        db.commit()
        return {"result": outcome, "message": msg, "publication_id": pub_id}
    finally:
        _unlock(db, circular_id, token)
