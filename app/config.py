"""All configuration comes from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    v = os.getenv(name)
    return int(v) if v not in (None, "") else default


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass
class Settings:
    # Core
    app_env: str = field(default_factory=lambda: os.getenv("APP_ENV", "development"))
    base_url: str = field(default_factory=lambda: os.getenv("BASE_URL", "http://localhost:8000").rstrip("/"))
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/cbse_updates.db"))
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "./data")))
    timezone: str = field(default_factory=lambda: os.getenv("TIMEZONE", "Asia/Kolkata"))

    # Admin auth
    admin_username: str = field(default_factory=lambda: os.getenv("ADMIN_USERNAME", "admin"))
    admin_password_hash: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD_HASH", ""))
    session_cookie_secure: bool = field(default_factory=lambda: _bool("SESSION_COOKIE_SECURE", False))
    session_max_age_hours: int = field(default_factory=lambda: _int("SESSION_MAX_AGE_HOURS", 12))
    review_link_ttl_hours: int = field(default_factory=lambda: _int("REVIEW_LINK_TTL_HOURS", 72))

    # Monitoring
    sources_enabled: list[str] = field(default_factory=lambda: _list("SOURCES_ENABLED", "academic,examination,affiliation"))
    monitor_cron_hours: str = field(default_factory=lambda: os.getenv("MONITOR_CRON_HOURS", "9,17"))
    monitor_cron_minute: str = field(default_factory=lambda: os.getenv("MONITOR_CRON_MINUTE", "0"))
    scheduler_enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", True))
    initial_lookback_days: int = field(default_factory=lambda: _int("INITIAL_LOOKBACK_DAYS", 30))
    http_timeout_seconds: int = field(default_factory=lambda: _int("HTTP_TIMEOUT_SECONDS", 45))
    http_user_agent: str = field(default_factory=lambda: os.getenv(
        "HTTP_USER_AGENT", "OkieDokie-CBSE-Monitor/0.1 (+circular monitoring; contact via BASE_URL)"))
    max_pdfs_per_run: int = field(default_factory=lambda: _int("MAX_PDFS_PER_RUN", 60))
    max_pdf_mb: int = field(default_factory=lambda: _int("MAX_PDF_MB", 25))

    # AI
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "auto"))  # auto | anthropic | rules
    anthropic_model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-opus-5-6"))
    anthropic_effort: str = field(default_factory=lambda: os.getenv("ANTHROPIC_EFFORT", "medium"))
    llm_send_pdf: str = field(default_factory=lambda: os.getenv("LLM_SEND_PDF", "auto").strip().lower())  # auto | true | false
    llm_max_text_chars: int = field(default_factory=lambda: _int("LLM_MAX_TEXT_CHARS", 120000))

    # Email
    email_mode: str = field(default_factory=lambda: os.getenv("EMAIL_MODE", "test"))  # test | smtp | disabled
    approver_emails: list[str] = field(default_factory=lambda: _list("APPROVER_EMAILS", "approver@example.com"))
    email_from: str = field(default_factory=lambda: os.getenv("EMAIL_FROM", "cbse-updates@example.com"))
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST", ""))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_username: str = field(default_factory=lambda: os.getenv("SMTP_USERNAME", ""))
    smtp_password: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD", ""))
    smtp_starttls: bool = field(default_factory=lambda: _bool("SMTP_STARTTLS", True))

    # Publication
    publish_mode: str = field(default_factory=lambda: os.getenv("PUBLISH_MODE", "mock"))  # mock | http | disabled
    publish_real_enabled: bool = field(default_factory=lambda: _bool("PUBLISH_REAL_ENABLED", False))
    publish_api_url: str = field(default_factory=lambda: os.getenv("PUBLISH_API_URL", ""))
    publish_auth_header: str = field(default_factory=lambda: os.getenv("PUBLISH_AUTH_HEADER", "Authorization"))
    publish_auth_value: str = field(default_factory=lambda: os.getenv("PUBLISH_AUTH_VALUE", ""))
    publish_timeout_seconds: int = field(default_factory=lambda: _int("PUBLISH_TIMEOUT_SECONDS", 20))
    publish_auto_after_approval: bool = field(default_factory=lambda: _bool("PUBLISH_AUTO_AFTER_APPROVAL", True))
    mock_api_token: str = field(default_factory=lambda: os.getenv("MOCK_API_TOKEN", "mock-token-change-me"))

    # Demo
    demo_mode: bool = field(default_factory=lambda: _bool("DEMO_MODE", False))

    @property
    def anthropic_api_key(self) -> str | None:
        """Read from ANTHROPIC_API_KEY or from a file named by ANTHROPIC_API_KEY_FILE (Docker/K8s secret).
        Never stored in the database, never logged, never shown in the UI."""
        key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if key:
            return key
        path = os.getenv("ANTHROPIC_API_KEY_FILE", "").strip()
        if path:
            try:
                return Path(path).read_text().strip() or None
            except OSError:
                return None
        return None

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    def validate(self) -> list[str]:
        problems = []
        if not self.secret_key or len(self.secret_key) < 32:
            problems.append("SECRET_KEY must be set to a random string of at least 32 characters.")
        if not self.admin_password_hash:
            problems.append("ADMIN_PASSWORD_HASH is not set. Run: python -m app.cli hash-password")
        if self.publish_mode == "http" and not (self.publish_real_enabled and self.publish_api_url):
            problems.append("PUBLISH_MODE=http needs PUBLISH_API_URL and PUBLISH_REAL_ENABLED=true; real delivery stays off.")
        if self.email_mode == "smtp" and not self.smtp_host:
            problems.append("EMAIL_MODE=smtp needs SMTP_HOST.")
        if self.is_production and self.demo_mode:
            problems.append("DEMO_MODE must be false in production.")
        return problems


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> Settings:
    """Re-read the environment (used by tests)."""
    global _settings
    _settings = Settings()
    return _settings
