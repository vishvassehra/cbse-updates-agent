import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.auth import hash_password  # noqa: E402

PASSWORD = "correct-horse-battery-staple"
PW_HASH = hash_password(PASSWORD)
BASE = "http://demo.test"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    for k, v in {
        "APP_ENV": "test", "BASE_URL": BASE, "SECRET_KEY": "x" * 48, "ADMIN_USERNAME": "admin",
        "ADMIN_PASSWORD_HASH": PW_HASH, "DATABASE_URL": f"sqlite:///{tmp_path}/t.db", "DATA_DIR": str(tmp_path / "data"),
        "DEMO_MODE": "true", "SCHEDULER_ENABLED": "false", "LLM_PROVIDER": "rules", "EMAIL_MODE": "test",
        "PUBLISH_MODE": "mock", "SOURCES_ENABLED": "demo", "APPROVER_EMAILS": "principal-approver@example.com",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app import analyzer, auth, config, db, fetcher, sources
    from app.demo_fixtures import build
    config.reset_settings()
    db.reset_engine()
    db.init_db()
    sources.register_demo_source(BASE)
    demo_dir = Path(tmp_path / "data" / "demo_sources")
    manifest = build(demo_dir)
    official_blocked = {"cbseacademic.nic.in", "www.cbse.gov.in", "saras.cbse.gov.in"}

    def handler(request: httpx.Request):
        if request.url.host in official_blocked:
            return httpx.Response(403, text="blocked")
        if str(request.url).startswith(f"{BASE}/demo-sources/"):
            f = demo_dir / request.url.path.split("/demo-sources/", 1)[1]
            if f.exists():
                ctype = "application/pdf" if f.suffix == ".pdf" else "text/html"
                return httpx.Response(200, content=f.read_bytes(), headers={"content-type": ctype})
        return httpx.Response(404)

    fetcher.set_transport(httpx.MockTransport(handler))
    auth._attempts.clear()
    analyzer.set_client_factory(None)
    yield {"tmp": tmp_path, "demo_dir": demo_dir, "manifest": manifest}
    fetcher.set_transport(None)
    analyzer.set_client_factory(None)
    db.reset_engine()


@pytest.fixture()
def client(env):
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app()
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        yield c


def csrf_of(client):
    import re
    r = client.get("/login")
    return re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)


def login(client):
    tok = csrf_of(client)
    r = client.post("/login", data={"username": "admin", "password": PASSWORD, "next": "/", "csrf_token": tok})
    assert r.status_code == 303 and r.headers["location"] == "/"
    import re
    page = client.get("/")
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
