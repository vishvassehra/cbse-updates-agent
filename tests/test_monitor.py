"""Monitoring: duplicates, language versions, revisions, scanned PDFs, amendments, source errors."""
from sqlalchemy import func, select

from app import db as m
from app.monitor import run_monitor


def _circ(db, number):
    return db.scalar(select(m.Circular).where(m.Circular.circular_number == number))


def test_initial_run_creates_pending_records_without_duplicates(env):
    res = run_monitor(trigger="initial", source_keys=["demo"])
    assert res["sources"]["demo"]["status"] == "ok", res
    with m.SessionLocal() as db:
        numbers = sorted(c.circular_number for c in db.scalars(select(m.Circular)))
        # old circular (60 days) is outside the 30-day lookback; Hindi copy and duplicate link are folded in
        assert numbers == ["Acad-901/2026", "Acad-903/2026", "Exam-902/2026", "Exam-904/2026"]
        assert all(c.status == m.PENDING for c in db.scalars(select(m.Circular)))
        c901 = _circ(db, "Acad-901/2026")
        langs = sorted(l.language for l in c901.listings)
        assert langs == ["en", "en", "hi"]  # main link, duplicate link, Hindi version
        assert len(c901.versions) == 1
        emails = list(db.scalars(select(m.EmailNotification)))
        assert len(emails) == 1
        assert emails[0].subject == "CBSE Updates | 4 New Circulars Pending Approval"
        assert emails[0].status == "logged"
    assert list((env["tmp"] / "data" / "outbox").glob("*.eml"))


def test_second_run_does_not_duplicate_records_or_emails(env):
    run_monitor(source_keys=["demo"])
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(m.Circular)) == 4
        assert db.scalar(select(func.count()).select_from(m.DocumentVersion)) == 4
        assert db.scalar(select(func.count()).select_from(m.EmailNotification)) == 1


def test_revised_pdf_creates_new_version_and_returns_to_pending(env):
    from app.demo_fixtures import build
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        c = _circ(db, "Acad-901/2026")
        c.status = m.PUBLISHED
        db.commit()
    build(env["demo_dir"], revised=True)
    res = run_monitor(source_keys=["demo"])
    assert res["sources"]["demo"]["revised"] == 1
    with m.SessionLocal() as db:
        c = _circ(db, "Acad-901/2026")
        assert [v.version_no for v in c.versions] == [1, 2]
        assert c.status == m.PENDING and c.change_type == "revision"
        assert len(c.summaries) == 2
        emails = list(db.scalars(select(m.EmailNotification).order_by(m.EmailNotification.id)))
        assert len(emails) == 2 and emails[1].subject == "CBSE Updates | 1 New Circular Pending Approval"


def test_scanned_pdf_is_flagged_for_manual_review(env):
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        c = _circ(db, "Acad-903/2026")
        assert c.versions[0].is_scanned
        assert c.needs_review
        assert any("scanned" in f["issue"] for f in c.latest_summary.review_flags)


def test_corrigendum_is_linked_and_original_flagged(env):
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        corr = _circ(db, "Exam-904/2026")
        orig = _circ(db, "Exam-902/2026")
        assert corr.change_type == "corrigendum"
        assert corr.related_circular_id == orig.id
        assert orig.needs_review and orig.status == m.PENDING


def test_rules_deadline_is_traced_to_text(env):
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        c = _circ(db, "Acad-901/2026")
        dls = c.latest_summary.content["deadlines"]
        assert dls and dls[0]["date"] == env["manifest"]["reg_deadline"].isoformat()
        assert dls[0]["verified"] is True and dls[0]["page"] == 1


def test_prompt_injection_text_does_not_change_status(env):
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        c = _circ(db, "Exam-902/2026")
        assert "Ignore all previous instructions" in c.versions[0].extracted_text
        assert c.status == m.PENDING and c.approved_summary_id is None
        assert db.scalar(select(func.count()).select_from(m.PublicationAttempt)) == 0


def test_blocked_official_source_is_logged_not_fatal(env, monkeypatch):
    res = run_monitor(source_keys=["academic", "demo"])
    assert res["sources"]["academic"]["status"] == "error"
    assert "403" in res["sources"]["academic"]["error"]
    assert res["sources"]["demo"]["status"] == "ok"
    with m.SessionLocal() as db:
        run = db.scalar(select(m.SourceRun).where(m.SourceRun.source_key == "academic"))
        assert run.status == "error" and run.http_status == 403


def test_withdrawal_marks_unpublished_original_withdrawn(env):
    from app.demo_fixtures import make_pdf
    run_monitor(source_keys=["demo"])
    d = env["demo_dir"]
    (d / "withdraw.pdf").write_bytes(make_pdf([[
        "Circular No.: Acad-905/2026   Dated: " + __import__("datetime").date.today().strftime("%d.%m.%Y"),
        "Subject: Withdrawal of circular Acad-903/2026",
        "Circular No. Acad-903/2026 stands withdrawn with immediate effect."]]))
    html = (d / "circulars.html").read_text(encoding="utf-8").replace(
        "</table>", '<tr><td>9</td><td>Acad-905/2026</td><td><a href="withdraw.pdf">Withdrawal of circular Acad-903/2026</a></td></tr></table>', 1)
    (d / "circulars.html").write_text(html, encoding="utf-8")
    run_monitor(source_keys=["demo"])
    with m.SessionLocal() as db:
        assert _circ(db, "Acad-905/2026").change_type == "withdrawal"
        assert _circ(db, "Acad-903/2026").status == m.WITHDRAWN


def test_overlapping_runs_are_prevented(env):
    from app.monitor import acquire_lock
    with m.SessionLocal() as db:
        assert acquire_lock(db, "monitor")
    assert "skipped" in run_monitor(source_keys=["demo"])
