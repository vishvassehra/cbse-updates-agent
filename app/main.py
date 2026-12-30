"""FastAPI app: admin portal, review links, mock Academic App API and (demo only) fixture sources."""
from __future__ import annotations

import hmac
import json
import logging
import threading
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select
from starlette.middleware.sessions import SessionMiddleware

from . import db as m
from .analyzer import CATEGORIES, DATE_TYPES, PRIORITIES, provider_name
from .auth import (check_login, check_review_token, clear_failures, new_csrf, record_failure, throttled)
from .config import get_settings
from .publisher import MOCK_MODES, build_payload, mock_receive, publish
from .sources import SOURCES, register_demo_source
from .workflow import WorkflowError, approve, reject, reopen, save_edit

log = logging.getLogger("cbse")
BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.globals["STATUS_LABELS"] = m.STATUS_LABELS


class NotAuthenticated(Exception):
    def __init__(self, next_url: str):
        self.next_url = next_url


def create_app() -> FastAPI:
    s = get_settings()
    problems = s.validate()
    if problems and s.is_production:
        raise RuntimeError("Configuration problems: " + " | ".join(problems))
    if not s.secret_key:
        raise RuntimeError("SECRET_KEY is required (see .env.example).")
    m.init_db()
    if s.demo_mode:
        register_demo_source(s.base_url)

    app = FastAPI(title="CBSE Updates Agent", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="cbse_admin",
                       max_age=s.session_max_age_hours * 3600, same_site="lax", https_only=s.session_cookie_secure)
    app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; frame-src 'self'; script-src 'self'; "
            "form-action 'self'; base-uri 'none'")
        if request.url.path.startswith(("/circulars", "/review", "/emails", "/publications", "/settings", "/sources")):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(NotAuthenticated)
    async def _na(request: Request, exc: NotAuthenticated):
        return RedirectResponse(f"/login?next={quote(exc.next_url)}", status_code=303)

    register_routes(app)
    if s.scheduler_enabled and not getattr(app.state, "scheduler", None):
        from .scheduler import start_scheduler
        app.state.scheduler = start_scheduler()
    return app


# ---------------------------------------------------------------- helpers

def get_db():
    db = m.SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request) -> str:
    user = request.session.get("user")
    if not user:
        raise NotAuthenticated(request.url.path + (f"?{request.url.query}" if request.url.query else ""))
    return user


def csrf_ok(request: Request, token: str) -> None:
    expected = request.session.get("csrf")
    if not expected or not token or not hmac.compare_digest(expected, token):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token. Reload the page and try again.")


def flash(request: Request, msg: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append({"msg": msg, "kind": kind})


def render(request: Request, name: str, **ctx):
    if "csrf" not in request.session:
        request.session["csrf"] = new_csrf()
    ctx.update(request=request, csrf=request.session["csrf"], user=request.session.get("user"),
               flashes=request.session.pop("flash", []), settings=get_settings())
    return templates.TemplateResponse(request, name, ctx)


def _safe_next(n: str | None) -> str:
    return n if n and n.startswith("/") and not n.startswith("//") else "/"


def _upcoming_deadlines(db, days: int = 45):
    today = date.today()
    horizon = today + timedelta(days=days)
    rows = []
    for c in db.scalars(select(m.Circular).where(m.Circular.status.in_([m.PENDING, m.APPROVED, m.PUBLISHED, m.PUBLICATION_FAILED]))):
        sm = c.latest_summary
        for d in (sm.content.get("deadlines") if sm else []) or []:
            try:
                dd = date.fromisoformat(d["date"])
            except (ValueError, KeyError, TypeError):
                continue
            if today <= dd <= horizon:
                rows.append({"date": dd, "days": (dd - today).days, "circular": c, "deadline": d})
    return sorted(rows, key=lambda r: r["date"])


# ---------------------------------------------------------------- routes

def register_routes(app: FastAPI) -> None:
    s = get_settings()

    @app.get("/health")
    def health(db=Depends(get_db)):
        last = db.scalar(select(m.SourceRun).order_by(m.SourceRun.id.desc()).limit(1))
        return {"ok": True, "last_run": last.started_at.isoformat() if last else None}

    # --- auth
    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = "/"):
        return render(request, "login.html", next=_safe_next(next))

    @app.post("/login")
    def login(request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/"),
              csrf_token: str = Form("")):
        csrf_ok(request, csrf_token)
        ip = request.client.host if request.client else "?"
        if throttled(ip):
            flash(request, "Too many failed attempts. Try again in 15 minutes.", "error")
            return RedirectResponse("/login", status_code=303)
        if not check_login(username, password):
            record_failure(ip)
            flash(request, "Wrong username or password.", "error")
            return RedirectResponse(f"/login?next={quote(_safe_next(next))}", status_code=303)
        clear_failures(ip)
        request.session.clear()
        request.session["user"] = username
        request.session["csrf"] = new_csrf()
        with m.SessionLocal() as db:
            m.audit(db, "login", actor=username, ip=ip)
            db.commit()
        return RedirectResponse(_safe_next(next), status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf_token: str = Form("")):
        csrf_ok(request, csrf_token)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # --- review link from email: validates the link, needs a signed-in admin, never changes anything
    @app.get("/review/{cid}")
    def review_link(request: Request, cid: int, t: str = ""):
        if not check_review_token(t, cid):
            return render(request, "error.html", title="Link expired or invalid",
                          message="This review link is invalid or has expired. Sign in to the portal to find the circular.")
        if not request.session.get("user"):
            return RedirectResponse(f"/login?next={quote(f'/circulars/{cid}')}", status_code=303)
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    # --- dashboard
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, user: str = Depends(current_user), db=Depends(get_db)):
        counts = dict(db.execute(select(m.Circular.status, func.count()).group_by(m.Circular.status)).all())
        total = sum(counts.values())
        failed_attempts = db.scalar(select(func.count()).select_from(m.PublicationAttempt)
                                    .where(m.PublicationAttempt.outcome != "success")) or 0
        runs = []
        for key in get_settings().sources_enabled + (["demo"] if get_settings().demo_mode else []):
            last = db.scalar(select(m.SourceRun).where(m.SourceRun.source_key == key).order_by(m.SourceRun.id.desc()).limit(1))
            runs.append({"key": key, "source": SOURCES.get(key), "last": last})
        pending = list(db.scalars(select(m.Circular).where(m.Circular.status == m.PENDING)
                                  .order_by(m.Circular.issue_date.desc().nulls_last()).limit(8)))
        return render(request, "dashboard.html", counts=counts, total=total, failed_attempts=failed_attempts,
                      deadlines=_upcoming_deadlines(db)[:10], runs=runs, pending=pending, provider=provider_name())

    # --- list
    @app.get("/circulars", response_class=HTMLResponse)
    def circular_list(request: Request, status: str = "", category: str = "", priority: str = "", q: str = "",
                      date_from: str = "", date_to: str = "", flagged: str = "", user: str = Depends(current_user),
                      db=Depends(get_db)):
        stmt = select(m.Circular)
        if status in m.STATUSES:
            stmt = stmt.where(m.Circular.status == status)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(m.Circular.title.ilike(like), m.Circular.circular_number.ilike(like)))
        for val, op in ((date_from, ">="), (date_to, "<=")):
            try:
                d = date.fromisoformat(val) if val else None
            except ValueError:
                d = None
            if d:
                stmt = stmt.where(m.Circular.issue_date >= d if op == ">=" else m.Circular.issue_date <= d)
        if flagged:
            stmt = stmt.where(m.Circular.needs_review.is_(True))
        rows = list(db.scalars(stmt.order_by(m.Circular.issue_date.desc().nulls_last(), m.Circular.id.desc())))
        if category:
            rows = [c for c in rows if c.latest_summary and c.latest_summary.content.get("category") == category]
        if priority:
            rows = [c for c in rows if c.latest_summary and c.latest_summary.content.get("priority") == priority]
        counts = dict(db.execute(select(m.Circular.status, func.count()).group_by(m.Circular.status)).all())
        return render(request, "circulars.html", rows=rows, counts=counts, f=dict(
            status=status, category=category, priority=priority, q=q, date_from=date_from, date_to=date_to, flagged=flagged),
            categories=CATEGORIES, priorities=PRIORITIES, statuses=m.STATUSES)

    def _load(db, cid: int) -> m.Circular:
        c = db.get(m.Circular, cid)
        if not c:
            raise HTTPException(404, "Circular not found")
        return c

    @app.get("/circulars/{cid}", response_class=HTMLResponse)
    def circular_detail(request: Request, cid: int, user: str = Depends(current_user), db=Depends(get_db)):
        c = _load(db, cid)
        sm = c.latest_summary
        approved = db.get(m.Summary, c.approved_summary_id) if c.approved_summary_id else None
        payload = build_payload(c, approved or sm) if sm else {}
        audit_rows = list(db.scalars(select(m.AuditLog).where(m.AuditLog.circular_id == cid).order_by(m.AuditLog.id.desc())))
        approvals = list(db.scalars(select(m.ApprovalEvent).where(m.ApprovalEvent.circular_id == cid).order_by(m.ApprovalEvent.id.desc())))
        attempts = list(db.scalars(select(m.PublicationAttempt).where(m.PublicationAttempt.circular_id == cid)
                                   .order_by(m.PublicationAttempt.id.desc())))
        related = db.get(m.Circular, c.related_circular_id) if c.related_circular_id else None
        changed_by = list(db.scalars(select(m.Circular).where(m.Circular.related_circular_id == cid)))
        return render(request, "circular.html", c=c, sm=sm, approved=approved, payload=json.dumps(payload, indent=2, ensure_ascii=False),
                      audit_rows=audit_rows, approvals=approvals, attempts=attempts, related=related, changed_by=changed_by,
                      categories=CATEGORIES, priorities=PRIORITIES, date_types=DATE_TYPES,
                      publish_mode=get_settings().publish_mode)

    @app.get("/circulars/{cid}/pdf/{version_no}")
    def circular_pdf(cid: int, version_no: int, user: str = Depends(current_user), db=Depends(get_db)):
        v = db.scalar(select(m.DocumentVersion).where(m.DocumentVersion.circular_id == cid,
                                                      m.DocumentVersion.version_no == version_no))
        if not v or not v.file_path or not Path(v.file_path).exists():
            raise HTTPException(404, "PDF not stored")
        return FileResponse(v.file_path, media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="circular-{cid}-v{version_no}.pdf"'})

    @app.get("/circulars/{cid}/text/{version_no}", response_class=HTMLResponse)
    def circular_text(request: Request, cid: int, version_no: int, user: str = Depends(current_user), db=Depends(get_db)):
        v = db.scalar(select(m.DocumentVersion).where(m.DocumentVersion.circular_id == cid,
                                                      m.DocumentVersion.version_no == version_no))
        if not v:
            raise HTTPException(404)
        return render(request, "text.html", c=_load(db, cid), v=v)

    @app.post("/circulars/{cid}/edit")
    async def circular_edit(request: Request, cid: int, user: str = Depends(current_user), db=Depends(get_db)):
        form = await request.form()
        csrf_ok(request, form.get("csrf_token", ""))
        c = _load(db, cid)
        lines = lambda k: [x.strip() for x in str(form.get(k, "")).splitlines() if x.strip()]
        deadlines = []
        for d, t, desc, qt, pg, rm in zip(form.getlist("dl_date"), form.getlist("dl_type"), form.getlist("dl_desc"),
                                          form.getlist("dl_quote"), form.getlist("dl_page"), form.getlist("dl_keep")):
            if not d.strip() or rm != "1":
                continue
            deadlines.append({"date": d.strip(), "date_type": t if t in DATE_TYPES else "other", "description": desc.strip(),
                              "source_quote": qt.strip(), "page": int(pg) if pg.strip().isdigit() else 0})
        refs = []
        for line in lines("page_references"):
            p, _, topic = line.partition(":")
            if p.strip().isdigit():
                refs.append({"page": int(p.strip()), "topic": topic.strip()})
        content = {
            "title": str(form.get("title", "")).strip(), "circular_number": str(form.get("circular_number", "")).strip(),
            "issue_date": str(form.get("issue_date", "")).strip(), "category": form.get("category"),
            "priority": form.get("priority"), "summary": str(form.get("summary", "")).strip(),
            "highlights": lines("highlights"),
            "applicable_classes": [x.strip() for x in str(form.get("applicable_classes", "")).split(",") if x.strip()],
            "academic_session": str(form.get("academic_session", "")).strip(),
            "applicability": str(form.get("applicability", "")).strip(),
            "action_required": str(form.get("action_required", "")).strip(), "deadlines": deadlines, "page_references": refs,
        }
        try:
            sm = save_edit(db, c, int(form.get("base_summary_id", 0)), content, user)
            flash(request, f"Saved as revision {sm.revision_no}." + (" Approval was reset; approve again to publish."
                                                                      if c.status == m.PENDING else ""), "success")
        except WorkflowError as e:
            flash(request, str(e), "error")
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    @app.post("/circulars/{cid}/approve")
    def circular_approve(request: Request, cid: int, summary_id: int = Form(...), comment: str = Form(""),
                         flags_ack: str = Form(""), csrf_token: str = Form(""), user: str = Depends(current_user),
                         db=Depends(get_db)):
        csrf_ok(request, csrf_token)
        c = _load(db, cid)
        try:
            approve(db, c, summary_id, user, comment, flags_acknowledged=flags_ack == "1")
        except WorkflowError as e:
            flash(request, str(e), "error")
            return RedirectResponse(f"/circulars/{cid}", status_code=303)
        msg = "Approved."
        if get_settings().publish_auto_after_approval:
            r = publish(db, cid, user)
            msg += " " + r["message"]
            flash(request, msg, "success" if r["result"] in ("success", "already_published") else "warning")
        else:
            flash(request, msg + " Use Publish to send it.", "success")
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    @app.post("/circulars/{cid}/reject")
    def circular_reject(request: Request, cid: int, comment: str = Form(""), csrf_token: str = Form(""),
                        user: str = Depends(current_user), db=Depends(get_db)):
        csrf_ok(request, csrf_token)
        try:
            reject(db, _load(db, cid), user, comment)
            flash(request, "Rejected. Nothing will be published.", "success")
        except WorkflowError as e:
            flash(request, str(e), "error")
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    @app.post("/circulars/{cid}/reopen")
    def circular_reopen(request: Request, cid: int, csrf_token: str = Form(""), user: str = Depends(current_user),
                        db=Depends(get_db)):
        csrf_ok(request, csrf_token)
        try:
            reopen(db, _load(db, cid), user)
            flash(request, "Moved back to Pending Approval.", "success")
        except WorkflowError as e:
            flash(request, str(e), "error")
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    @app.post("/circulars/{cid}/publish")
    def circular_publish(request: Request, cid: int, csrf_token: str = Form(""), user: str = Depends(current_user),
                         db=Depends(get_db)):
        csrf_ok(request, csrf_token)
        r = publish(db, cid, user, manual_retry=True)
        flash(request, r["message"], "success" if r["result"] in ("success", "already_published") else "warning")
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    @app.post("/circulars/{cid}/reanalyze")
    def circular_reanalyze(request: Request, cid: int, csrf_token: str = Form(""), user: str = Depends(current_user),
                           db=Depends(get_db)):
        csrf_ok(request, csrf_token)
        c = _load(db, cid)
        v = c.latest_version
        if not v or not v.file_path or not Path(v.file_path).exists():
            flash(request, "The stored PDF is missing, so it can't be analysed again.", "error")
            return RedirectResponse(f"/circulars/{cid}", status_code=303)
        from .monitor import _analyze_and_store
        from .pdf_extract import extract_pdf
        from .sources import ListingItem
        content = Path(v.file_path).read_bytes()
        ext = extract_pdf(content)
        lst = c.listings[0]
        src = SOURCES.get(lst.source_key) or SOURCES["academic"]
        item = ListingItem(lst.source_key, lst.page_url, lst.url, lst.raw_title, lst.raw_date, c.circular_number, c.language, "")
        _analyze_and_store(db, c, v, src, item, content, ext)
        if c.status in (m.APPROVED, m.PUBLICATION_FAILED, m.REJECTED, m.PUBLISHED):
            c.status, c.approved_summary_id = m.PENDING, None
        m.audit(db, "reanalyzed", cid, actor=user, provider=provider_name())
        db.commit()
        flash(request, "A new draft was generated. Review it before approving.", "success")
        return RedirectResponse(f"/circulars/{cid}", status_code=303)

    # --- sources
    @app.get("/sources", response_class=HTMLResponse)
    def sources_page(request: Request, user: str = Depends(current_user), db=Depends(get_db)):
        runs = list(db.scalars(select(m.SourceRun).order_by(m.SourceRun.id.desc()).limit(60)))
        lock = db.get(m.JobLock, "monitor")
        running = bool(lock and lock.locked_until and lock.locked_until > m.utcnow())
        keys = list(SOURCES.keys()) if get_settings().demo_mode else [k for k in SOURCES if k != "demo"]
        return render(request, "sources.html", runs=runs, sources=SOURCES, keys=keys, running=running)

    @app.post("/sources/fetch")
    async def sources_fetch(request: Request, user: str = Depends(current_user)):
        form = await request.form()
        csrf_ok(request, form.get("csrf_token", ""))
        keys = [k for k in form.getlist("sources") if k in SOURCES] or None
        lb = form.get("lookback_days", "")
        lookback = int(lb) if str(lb).isdigit() and 0 < int(lb) <= 365 else None
        from .monitor import run_monitor
        threading.Thread(target=run_monitor, kwargs=dict(trigger="manual", source_keys=keys, lookback_days=lookback,
                                                         actor=user), daemon=True).start()
        flash(request, "Fetch started. Refresh this page in a minute to see the results.", "success")
        return RedirectResponse("/sources", status_code=303)

    # --- emails, publications, settings
    @app.get("/emails", response_class=HTMLResponse)
    def emails(request: Request, user: str = Depends(current_user), db=Depends(get_db)):
        rows = list(db.scalars(select(m.EmailNotification).order_by(m.EmailNotification.id.desc())))
        return render(request, "emails.html", rows=rows)

    @app.get("/emails/{eid}/body", response_class=HTMLResponse)
    def email_body(eid: int, user: str = Depends(current_user), db=Depends(get_db)):
        e = db.get(m.EmailNotification, eid)
        if not e:
            raise HTTPException(404)
        return HTMLResponse(e.body_html, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    @app.get("/publications", response_class=HTMLResponse)
    def publications(request: Request, user: str = Depends(current_user), db=Depends(get_db)):
        rows = list(db.scalars(select(m.PublicationAttempt).order_by(m.PublicationAttempt.id.desc()).limit(200)))
        received = list(db.scalars(select(m.MockReceivedPublication).order_by(m.MockReceivedPublication.id.desc()).limit(50)))
        return render(request, "publications.html", rows=rows, received=received)

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, user: str = Depends(current_user), db=Depends(get_db)):
        st = get_settings()
        return render(request, "settings.html", st=st, problems=st.validate(), provider=provider_name(),
                      mock_mode=m.get_setting(db, "mock_api_mode", "success"), mock_modes=MOCK_MODES)

    @app.post("/settings/mock-mode")
    def set_mock_mode(request: Request, mode: str = Form(...), csrf_token: str = Form(""),
                      user: str = Depends(current_user), db=Depends(get_db)):
        csrf_ok(request, csrf_token)
        if mode in MOCK_MODES:
            m.set_setting(db, "mock_api_mode", mode)
            m.audit(db, "mock_api_mode", actor=user, mode=mode)
            db.commit()
            flash(request, f"Mock API now answers: {mode}.", "success")
        return RedirectResponse("/settings", status_code=303)

    # --- mock Academic App API (HTTP form, for testing PUBLISH_MODE=http against something harmless)
    if not get_settings().is_production:
        @app.post("/mock-academic-api/v1/circulars")
        async def mock_api(request: Request, db=Depends(get_db)):
            auth = request.headers.get("authorization", "")
            if not hmac.compare_digest(auth, f"Bearer {get_settings().mock_api_token}"):
                return JSONResponse({"status": "error", "message": "unauthorized"}, status_code=401)
            key = request.headers.get("idempotency-key")
            if not key:
                return JSONResponse({"status": "error", "message": "Idempotency-Key header required"}, status_code=400)
            payload = await request.json()
            try:
                status, body = mock_receive(db, payload, key)
                db.commit()
            except Exception:
                db.commit()
                import asyncio
                await asyncio.sleep(get_settings().publish_timeout_seconds + 1)
                return JSONResponse({"status": "late"}, status_code=504)
            return JSONResponse(body, status_code=status)

    # --- demo fixture source (synthetic documents, never real circulars)
    if get_settings().demo_mode:
        demo_dir = Path(get_settings().data_dir) / "demo_sources"
        demo_dir.mkdir(parents=True, exist_ok=True)
        app.mount("/demo-sources", StaticFiles(directory=str(demo_dir)), name="demo")


app = None


def get_app() -> FastAPI:
    global app
    if app is None:
        app = create_app()
    return app
