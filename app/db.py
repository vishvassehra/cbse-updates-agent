"""Standalone database: SQLite by default, PostgreSQL via DATABASE_URL."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import get_settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# Workflow statuses (approval workflow is separate from delivery outcome).
PENDING = "pending_approval"
APPROVED = "approved"
PUBLISHED = "published"
REJECTED = "rejected"
PUBLICATION_FAILED = "publication_failed"
SUPERSEDED = "superseded"
WITHDRAWN = "withdrawn"
STATUSES = [PENDING, APPROVED, PUBLISHED, REJECTED, PUBLICATION_FAILED, SUPERSEDED, WITHDRAWN]
STATUS_LABELS = {
    PENDING: "Pending Approval", APPROVED: "Approved", PUBLISHED: "Published", REJECTED: "Rejected",
    PUBLICATION_FAILED: "Publication Failed", SUPERSEDED: "Superseded", WITHDRAWN: "Withdrawn",
}


class Circular(Base):
    __tablename__ = "circulars"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: f"cbse-{uuid.uuid4().hex[:16]}")
    canonical_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    circular_number: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(Text)
    issue_date: Mapped[date | None] = mapped_column(Date, index=True)  # as printed on the circular
    listing_date: Mapped[date | None] = mapped_column(Date)  # as shown on the CBSE listing page (may differ)
    listing_month: Mapped[str | None] = mapped_column(String(7))  # "YYYY-MM" where the page shows only a month
    primary_source: Mapped[str] = mapped_column(String(50))
    language: Mapped[str] = mapped_column(String(10), default="en")
    change_type: Mapped[str] = mapped_column(String(30), default="new")  # new/amendment/corrigendum/extension/revised_date/withdrawal/revision
    related_circular_id: Mapped[int | None] = mapped_column(ForeignKey("circulars.id"))
    superseded_by_id: Mapped[int | None] = mapped_column(ForeignKey("circulars.id"))
    status: Mapped[str] = mapped_column(String(30), default=PENDING, index=True)
    current_version_no: Mapped[int] = mapped_column(Integer, default=1)
    approved_summary_id: Mapped[int | None] = mapped_column(Integer)
    published_summary_id: Mapped[int | None] = mapped_column(Integer)
    publish_lock: Mapped[str | None] = mapped_column(String(64))
    publish_lock_at: Mapped[datetime | None] = mapped_column(DateTime)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    listings: Mapped[list["SourceListing"]] = relationship(back_populates="circular", cascade="all, delete-orphan")
    versions: Mapped[list["DocumentVersion"]] = relationship(
        back_populates="circular", cascade="all, delete-orphan", order_by="DocumentVersion.version_no")
    summaries: Mapped[list["Summary"]] = relationship(
        back_populates="circular", cascade="all, delete-orphan", order_by="Summary.id")

    @property
    def latest_summary(self) -> "Summary | None":
        return self.summaries[-1] if self.summaries else None

    @property
    def latest_version(self) -> "DocumentVersion | None":
        return self.versions[-1] if self.versions else None


class SourceListing(Base):
    """Every place (source page / language) a circular was seen. Used for de-duplication."""
    __tablename__ = "source_listings"
    __table_args__ = (UniqueConstraint("source_key", "url", name="uq_listing_source_url"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int] = mapped_column(ForeignKey("circulars.id"), index=True)
    source_key: Mapped[str] = mapped_column(String(50))
    page_url: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    raw_title: Mapped[str] = mapped_column(Text)
    raw_date: Mapped[str | None] = mapped_column(String(100))
    language: Mapped[str] = mapped_column(String(10), default="en")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    circular: Mapped[Circular] = relationship(back_populates="listings")


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (UniqueConstraint("circular_id", "sha256", name="uq_version_hash"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int] = mapped_column(ForeignKey("circulars.id"), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    pdf_url: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    file_path: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    extracted_text: Mapped[str] = mapped_column(Text, default="")  # with [[PAGE n]] markers
    extraction_method: Mapped[str] = mapped_column(String(50), default="")
    is_scanned: Mapped[bool] = mapped_column(Boolean, default=False)
    unreadable_pages: Mapped[list] = mapped_column(JSON, default=list)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    circular: Mapped[Circular] = relationship(back_populates="versions")


class Summary(Base):
    """AI draft or admin edit. Every edit is a new row, so history is never lost."""
    __tablename__ = "summaries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int] = mapped_column(ForeignKey("circulars.id"), index=True)
    document_version_id: Mapped[int | None] = mapped_column(ForeignKey("document_versions.id"))
    revision_no: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict] = mapped_column(JSON)
    review_flags: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(20))  # ai | rules | admin_edit
    model: Mapped[str | None] = mapped_column(String(100))
    created_by: Mapped[str] = mapped_column(String(100), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    circular: Mapped[Circular] = relationship(back_populates="summaries")


class ApprovalEvent(Base):
    __tablename__ = "approval_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int] = mapped_column(ForeignKey("circulars.id"), index=True)
    summary_id: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))  # approved | rejected | reopened
    actor: Mapped[str] = mapped_column(String(100))
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int | None] = mapped_column(Integer, index=True)
    action: Mapped[str] = mapped_column(String(60))
    actor: Mapped[str] = mapped_column(String(100), default="system")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class EmailNotification(Base):
    __tablename__ = "email_notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_key: Mapped[str] = mapped_column(String(64), unique=True)
    subject: Mapped[str] = mapped_column(Text)
    recipients: Mapped[list] = mapped_column(JSON)
    body_html: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))  # sent | logged | failed
    error: Mapped[str | None] = mapped_column(Text)
    items: Mapped[list] = mapped_column(JSON)  # [{"circular_id":..,"summary_id":..}]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NotifiedItem(Base):
    """One row per circular summary that has been included in an approval email (prevents duplicates)."""
    __tablename__ = "notified_items"
    __table_args__ = (UniqueConstraint("circular_id", "document_version_id", name="uq_notified"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int] = mapped_column(Integer)
    document_version_id: Mapped[int] = mapped_column(Integer)
    email_id: Mapped[int] = mapped_column(Integer)


class PublicationAttempt(Base):
    __tablename__ = "publication_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    circular_id: Mapped[int] = mapped_column(ForeignKey("circulars.id"), index=True)
    summary_id: Mapped[int] = mapped_column(Integer)
    publication_id: Mapped[str] = mapped_column(String(100), index=True)  # idempotency key
    attempt_no: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(20))
    endpoint: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON)
    http_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(20))  # success | failed | uncertain
    error: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SourceRun(Base):
    __tablename__ = "source_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    source_key: Mapped[str] = mapped_column(String(50), index=True)
    trigger: Mapped[str] = mapped_column(String(20))  # scheduled | manual | initial
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20), default="running")  # ok | partial | error
    http_status: Mapped[int | None] = mapped_column(Integer)
    items_found: Mapped[int] = mapped_column(Integer, default=0)
    new_circulars: Mapped[int] = mapped_column(Integer, default=0)
    new_versions: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[list] = mapped_column(JSON, default=list)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class JobLock(Base):
    __tablename__ = "job_locks"
    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    holder: Mapped[str | None] = mapped_column(String(64))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)


class MockReceivedPublication(Base):
    """What the built-in mock Academic App API has received (test environment only)."""
    __tablename__ = "mock_received_publications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True)
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        kwargs = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        _engine = create_engine(url, future=True, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _pragmas(dbapi_conn, _):  # pragma: no cover - trivial
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def SessionLocal():
    get_engine()
    return _SessionLocal()


def init_db() -> None:
    s = get_settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    (s.data_dir / "pdfs").mkdir(exist_ok=True)
    (s.data_dir / "outbox").mkdir(exist_ok=True)
    Base.metadata.create_all(get_engine())
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Tiny forward-only migration: add nullable columns that newer versions introduced."""
    from sqlalchemy import inspect, text
    eng = get_engine()
    insp = inspect(eng)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name not in have and col.nullable:
                with eng.begin() as conn:
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(eng.dialect)}'))


def reset_engine() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def audit(db, action: str, circular_id: int | None = None, actor: str = "system", **detail) -> None:
    db.add(AuditLog(circular_id=circular_id, action=action, actor=actor,
                    detail=json.loads(json.dumps(detail, default=str))))


def get_setting(db, key: str, default: str | None = None) -> str | None:
    row = db.get(AppSetting, key)
    return row.value if row else default


def set_setting(db, key: str, value: str) -> None:
    row = db.get(AppSetting, key)
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))
