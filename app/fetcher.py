"""HTTP fetching with size limits and an allow-list of official hosts."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .config import get_settings
from .sources import OFFICIAL_HOSTS


class FetchError(Exception):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


@dataclass
class FetchResult:
    url: str
    status: int
    content: bytes
    content_type: str


def allowed_host(url: str) -> bool:
    s = get_settings()
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    if host in OFFICIAL_HOSTS:
        return True
    if s.demo_mode and url.startswith(s.base_url):
        return True
    return False


_transport: httpx.BaseTransport | None = None


def set_transport(t: httpx.BaseTransport | None) -> None:
    """Tests inject an httpx.MockTransport here."""
    global _transport
    _transport = t


def fetch(url: str, max_bytes: int | None = None) -> FetchResult:
    s = get_settings()
    if not allowed_host(url):
        raise FetchError(f"Host not on the official allow-list: {urlparse(url).hostname}")
    limit = max_bytes or s.max_pdf_mb * 1024 * 1024
    headers = {"User-Agent": s.http_user_agent, "Accept": "text/html,application/pdf,*/*;q=0.8"}
    try:
        with httpx.Client(timeout=s.http_timeout_seconds, follow_redirects=True, headers=headers,
                          transport=_transport) as client:
            with client.stream("GET", url) as r:
                final = str(r.url)
                if not allowed_host(final):
                    raise FetchError(f"Redirected off the allow-list to {urlparse(final).hostname}")
                if r.status_code >= 400:
                    raise FetchError(f"HTTP {r.status_code} for {url}", r.status_code)
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > limit:
                        raise FetchError(f"Response larger than {limit} bytes: {url}")
                return FetchResult(final, r.status_code, bytes(buf), r.headers.get("content-type", ""))
    except httpx.HTTPError as e:
        raise FetchError(f"{type(e).__name__}: {e}") from e
