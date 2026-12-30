"""Consolidated approval emails. Test mode writes .eml files to data/outbox and never sends."""
from __future__ import annotations

import hashlib
import html
import smtplib
import ssl
from email.message import EmailMessage

from sqlalchemy import select

from . import db as m
from .auth import make_review_token
from .config import get_settings


def _pending_unnotified(db) -> list[tuple[m.Circular, m.Summary]]:
    out = []
    notified = {(n.circular_id, n.document_version_id) for n in db.scalars(select(m.NotifiedItem))}
    for c in db.scalars(select(m.Circular).where(m.Circular.status == m.PENDING).order_by(m.Circular.issue_date.desc())):
        v = c.latest_version
        sm = c.latest_summary
        if v and sm and (c.id, v.id) not in notified:
            out.append((c, sm))
    return out


def _deadline_text(content: dict) -> str:
    dls = content.get("deadlines") or []
    if not dls:
        return "No deadline stated"
    parts = []
    for d in dls[:3]:
        mark = "" if d.get("verified") else " (unverified)"
        parts.append(f"{d['date']} – {d.get('description', '')}{mark}")
    return "; ".join(parts)


PRIORITY_COLORS = {"Urgent": "#b42318", "Important": "#b54708", "Informational": "#175cd3"}


def render_digest(items: list[tuple[m.Circular, m.Summary]]) -> tuple[str, str, str]:
    s = get_settings()
    n = len(items)
    subject = f"CBSE Updates | {n} New Circular{'s' if n != 1 else ''} Pending Approval"
    rows_html, rows_txt = [], []
    for c, sm in items:
        ct = sm.content
        link = f"{s.base_url}/review/{c.id}?t={make_review_token(c.id)}"
        pr = ct.get("priority", "")
        flags = len(sm.review_flags or [])
        label = {"revision": "Revised", "withdrawal": "Withdrawal", "corrigendum": "Corrigendum",
                 "extension": "Extension", "revised_date": "Revised date", "amendment": "Amendment"}.get(c.change_type, "New")
        rows_html.append(f"""
<tr><td style="padding:16px;border-bottom:1px solid #eaecf0">
 <div style="font-size:12px;color:#475467">{html.escape(label)} · {html.escape(ct.get('circular_number') or 'No number')} · {html.escape(ct.get('issue_date') or 'date not found')}</div>
 <div style="font-size:16px;font-weight:600;color:#101828;margin:4px 0">{html.escape(ct.get('title') or c.title)}</div>
 <span style="display:inline-block;font-size:12px;font-weight:600;color:#fff;background:{PRIORITY_COLORS.get(pr, '#475467')};padding:2px 8px;border-radius:10px">{html.escape(pr)}</span>
 <p style="font-size:14px;color:#344054;margin:8px 0">{html.escape(ct.get('summary') or '')}</p>
 <p style="font-size:13px;color:#344054;margin:4px 0"><b>Deadline:</b> {html.escape(_deadline_text(ct))}</p>
 {f'<p style="font-size:13px;color:#b54708;margin:4px 0">{flags} item(s) flagged for manual review</p>' if flags else ''}
 <a href="{html.escape(link)}" style="display:inline-block;margin-top:8px;background:#FA5A0A;color:#fff;text-decoration:none;padding:8px 16px;border-radius:6px;font-weight:600">Review</a>
</td></tr>""")
        rows_txt.append(f"- [{pr}] {ct.get('title') or c.title}\n  {ct.get('summary') or ''}\n  Deadline: {_deadline_text(ct)}\n  Review: {link}\n")
    body_html = f"""<!doctype html><html><body style="font-family:Arial,Helvetica,sans-serif;background:#f9fafb;margin:0;padding:24px">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:680px;margin:auto;background:#fff;border:1px solid #eaecf0;border-radius:8px">
<tr><td style="padding:20px 16px;background:#1C2C54;color:#fff;border-radius:8px 8px 0 0">
<div style="font-size:18px;font-weight:700">CBSE Updates – approval needed</div>
<div style="font-size:13px;opacity:.85">{n} circular{'s' if n != 1 else ''} waiting for your review. Nothing is published until you approve it in the portal.</div>
</td></tr>{''.join(rows_html)}
<tr><td style="padding:16px;font-size:12px;color:#667085">Opening this email or a Review link never approves anything. Links expire after {s.review_link_ttl_hours} hours and need you to sign in.</td></tr>
</table></body></html>"""
    body_txt = f"{n} CBSE circular(s) are waiting for your approval.\n\n" + "\n".join(rows_txt) + \
               "\nOpening this email or a Review link never approves anything.\n"
    return subject, body_html, body_txt


def send_pending_digest(db) -> dict | None:
    s = get_settings()
    items = _pending_unnotified(db)
    if not items:
        return None
    batch_key = hashlib.sha256(",".join(f"{c.id}:{c.latest_version.id}" for c, _ in items).encode()).hexdigest()
    existing = db.scalar(select(m.EmailNotification).where(m.EmailNotification.batch_key == batch_key))
    if existing and existing.status != "failed":
        return {"status": "duplicate_skipped", "email_id": existing.id}
    subject, body_html, body_txt = render_digest(items)
    if existing:  # retry a failed send of the same batch
        rec = existing
        rec.subject, rec.body_html, rec.mode, rec.status, rec.error = subject, body_html, s.email_mode, "pending", None
    else:
        rec = m.EmailNotification(batch_key=batch_key, subject=subject, recipients=s.approver_emails, body_html=body_html,
                                  mode=s.email_mode, status="pending",
                                  items=[{"circular_id": c.id, "summary_id": sm.id} for c, sm in items])
        db.add(rec)
    db.flush()
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = s.email_from
    msg["To"] = ", ".join(s.approver_emails)
    msg["X-CBSE-Batch"] = batch_key[:16]
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    try:
        if s.email_mode == "smtp":
            ctx = ssl.create_default_context()
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
                if s.smtp_starttls:
                    smtp.starttls(context=ctx)
                if s.smtp_username:
                    smtp.login(s.smtp_username, s.smtp_password)
                smtp.send_message(msg)
            rec.status = "sent"
        elif s.email_mode == "disabled":
            rec.status = "logged"
        else:  # test mode: write to the outbox, send nothing
            (s.data_dir / "outbox" / f"{rec.id:05d}-{batch_key[:10]}.eml").write_bytes(bytes(msg))
            rec.status = "logged"
        for c, _ in items:
            db.add(m.NotifiedItem(circular_id=c.id, document_version_id=c.latest_version.id, email_id=rec.id))
    except Exception as e:
        rec.status = "failed"
        rec.error = f"{type(e).__name__}: {e}"[:1000]
    m.audit(db, "approval_email", email_id=rec.id, status=rec.status, mode=s.email_mode, count=len(items))
    db.commit()
    return {"status": rec.status, "email_id": rec.id, "count": len(items), "subject": subject}
