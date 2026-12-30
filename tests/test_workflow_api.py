"""Approval workflow, publication safety and access control, through the real web routes."""
import re

from sqlalchemy import func, select

from app import db as m
from app.monitor import run_monitor
from app.publisher import publish
from tests.conftest import PASSWORD, csrf_of, login


def _first(db, number="Acad-901/2026"):
    c = db.scalar(select(m.Circular).where(m.Circular.circular_number == number))
    if c is not None:  # load relationships so the object is usable after the session closes
        list(c.summaries), list(c.versions), list(c.listings)
    return c


def _approve(client, tok, c, ack=True):
    return client.post(f"/circulars/{c.id}/approve", data={"summary_id": c.latest_summary.id, "csrf_token": tok,
                                                          "flags_ack": "1" if ack else ""})


def _set_mock(mode):
    with m.SessionLocal() as db:
        m.set_setting(db, "mock_api_mode", mode)
        db.commit()


# ------------------------------------------------------------------ access control

def test_pages_require_login(client):
    for path in ["/", "/circulars", "/circulars/1", "/sources", "/emails", "/publications", "/settings"]:
        r = client.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), path


def test_actions_require_login_and_csrf(client, env):
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        c = _first(db)
    r = client.post(f"/circulars/{c.id}/approve", data={"summary_id": c.latest_summary.id, "flags_ack": "1"})
    assert r.status_code == 303 and "/login" in r.headers["location"]
    login(client)
    r = client.post(f"/circulars/{c.id}/approve", data={"summary_id": c.latest_summary.id, "flags_ack": "1", "csrf_token": "forged"})
    assert r.status_code == 403
    with m.SessionLocal() as db:
        assert _first(db).status == m.PENDING


def test_wrong_password_and_throttling(client):
    for _ in range(5):
        tok = csrf_of(client)
        r = client.post("/login", data={"username": "admin", "password": "nope", "csrf_token": tok})
        assert r.headers["location"].startswith("/login")
    tok = csrf_of(client)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": tok})
    assert client.get("/").status_code == 303  # still locked out


def test_review_link_never_approves_and_needs_login(client, env):
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        body = db.scalar(select(m.EmailNotification)).body_html
        c = _first(db)
    link = re.search(rf'href="http://demo.test(/review/{c.id}\?t=[^"]+)"', body).group(1).replace("&amp;", "&")
    r = client.get(link)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert "invalid" in client.get(f"/review/{c.id}?t=tampered").text
    login(client)
    assert client.get(link).headers["location"] == f"/circulars/{c.id}"
    with m.SessionLocal() as db:
        assert _first(db).status == m.PENDING
        assert db.scalar(select(func.count()).select_from(m.ApprovalEvent)) == 0


def test_mock_api_requires_token(client):
    r = client.post("/mock-academic-api/v1/circulars", json={}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 401


# ------------------------------------------------------------------ approval / rejection

def test_approve_publishes_to_mock_api(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
    assert _approve(client, tok, c).status_code == 303
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.status == m.PUBLISHED and c.published_summary_id == c.approved_summary_id
        rec = db.scalar(select(m.MockReceivedPublication))
        assert rec.payload["externalId"] == c.external_id and rec.payload["targetBoard"] == "CBSE"
        assert rec.payload["circularNumber"] == "Acad-901/2026"
    page = client.get(f"/circulars/{c.id}")
    assert "Published" in page.text and "&#34;externalId&#34;" in page.text or "externalId" in page.text


def test_flags_must_be_acknowledged_and_stale_form_rejected(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.latest_summary.review_flags  # rules drafts are always flagged
    _approve(client, tok, c, ack=False)
    with m.SessionLocal() as db:
        assert _first(db).status == m.PENDING
    stale_id = c.latest_summary.id
    client.post(f"/circulars/{c.id}/edit", data={
        "csrf_token": tok, "base_summary_id": stale_id, "title": "Edited title", "category": "Training & Capacity Building",
        "priority": "Important", "summary": "Nominate two teachers.", "issue_date": "", "dl_date": [], "page_references": ""})
    client.post(f"/circulars/{c.id}/approve", data={"summary_id": stale_id, "csrf_token": tok, "flags_ack": "1"})
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.status == m.PENDING and len(c.summaries) == 2


def test_reject_blocks_publication(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
    client.post(f"/circulars/{c.id}/reject", data={"comment": "Not relevant for our schools", "csrf_token": tok})
    with m.SessionLocal() as db:
        assert _first(db).status == m.REJECTED
        assert publish(db, c.id, "test")["result"] == "not_allowed"
        assert db.scalar(select(func.count()).select_from(m.MockReceivedPublication)) == 0


def test_edit_after_approval_resets_approval(client, env, monkeypatch):
    monkeypatch.setenv("PUBLISH_AUTO_AFTER_APPROVAL", "false")
    from app.config import reset_settings
    reset_settings()
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
    _approve(client, tok, c)
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.status == m.APPROVED
    client.post(f"/circulars/{c.id}/edit", data={"csrf_token": tok, "base_summary_id": c.latest_summary.id,
                                                 "title": "Changed", "category": "Other", "priority": "Informational",
                                                 "summary": "Changed text"})
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.status == m.PENDING and c.approved_summary_id is None


# ------------------------------------------------------------------ delivery safety

def test_failed_delivery_is_not_marked_published_then_retry_succeeds(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    _set_mock("fail_400")
    with m.SessionLocal() as db:
        c = _first(db)
    _approve(client, tok, c)
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.status == m.PUBLICATION_FAILED
        assert db.scalar(select(m.PublicationAttempt)).outcome == "failed"
    _set_mock("success")
    client.post(f"/circulars/{c.id}/publish", data={"csrf_token": tok})
    with m.SessionLocal() as db:
        assert _first(db).status == m.PUBLISHED


def test_uncertain_delivery_is_not_retried_blindly_and_never_duplicated(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    _set_mock("timeout_after_receipt")  # receiver stores it, but the response is lost
    with m.SessionLocal() as db:
        c = _first(db)
    _approve(client, tok, c)
    with m.SessionLocal() as db:
        c = _first(db)
        assert c.status == m.PUBLICATION_FAILED
        assert db.scalar(select(m.PublicationAttempt)).outcome == "uncertain"
        assert publish(db, c.id, "scheduler")["result"] == "needs_manual_retry"  # no automatic retry
    _set_mock("success")
    client.post(f"/circulars/{c.id}/publish", data={"csrf_token": tok})  # manual retry, same Idempotency-Key
    with m.SessionLocal() as db:
        assert _first(db).status == m.PUBLISHED
        assert db.scalar(select(func.count()).select_from(m.MockReceivedPublication)) == 1


def test_503_is_retried_automatically_but_stays_failed(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    _set_mock("unavailable_503")
    with m.SessionLocal() as db:
        c = _first(db)
    _approve(client, tok, c)
    with m.SessionLocal() as db:
        assert _first(db).status == m.PUBLICATION_FAILED
        assert db.scalar(select(func.count()).select_from(m.PublicationAttempt)) == 3


def test_same_approval_cannot_publish_twice(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
    _approve(client, tok, c)
    with m.SessionLocal() as db:
        c = _first(db)
        c.status = m.APPROVED  # simulate a second worker that still sees "approved"
        db.commit()
        assert publish(db, c.id, "x")["result"] == "already_published"
        assert db.scalar(select(func.count()).select_from(m.MockReceivedPublication)) == 1
        assert db.scalar(select(func.count()).select_from(m.PublicationAttempt)) == 1


def test_publish_lock_blocks_concurrent_attempt(client, env):
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
        c.status, c.approved_summary_id = m.APPROVED, c.latest_summary.id
        c.publish_lock, c.publish_lock_at = "other-worker", m.utcnow()
        db.commit()
        assert publish(db, c.id, "x")["result"] == "busy"


def test_real_delivery_stays_off_without_both_switches(client, env, monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "http")
    monkeypatch.setenv("PUBLISH_API_URL", "https://academic-app.invalid/api")
    from app.config import reset_settings
    reset_settings()
    run_monitor(source_keys=["demo"])
    tok = login(client)
    with m.SessionLocal() as db:
        c = _first(db)
    _approve(client, tok, c)
    with m.SessionLocal() as db:
        assert _first(db).status == m.APPROVED
        assert db.scalar(select(func.count()).select_from(m.PublicationAttempt)) == 0


def test_settings_page_never_shows_api_key(client, env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-never-appear-42")
    from app.config import reset_settings
    reset_settings()
    login(client)
    page = client.get("/settings").text
    assert "sk-ant-should-never-appear-42" not in page and "API key configured" in page


def test_dashboard_and_detail_pages_render(client, env):
    run_monitor(source_keys=["demo"])
    login(client)
    for path in ["/", "/circulars", "/circulars?status=pending_approval&priority=Important", "/sources",
                 "/emails", "/publications", "/settings", "/circulars/1", "/circulars/1/text/1"]:
        assert client.get(path).status_code == 200, path
    assert client.get("/circulars/1/pdf/1").headers["content-type"] == "application/pdf"
