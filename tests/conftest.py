import os
import re
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="se_test_")
os.environ.update({
    "DATA_DIR": _tmp,
    # Run the suite on PostgreSQL with:  TEST_DATABASE_URL=postgresql://user:pw@host/db pytest
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db",
    "SECRET_KEY": "test-secret-key",
    "BOT_TOKEN": "123456:TEST-BOT-TOKEN",
    "BASE_URL": "http://testserver",
    "ADMIN_USERNAME": "admin",
    "ADMIN_PASSWORD": "admin-pass-123",
    "TRUST_PROXY_HEADERS": "1",
    "TRUST_CLOUDFLARE": "1",
    "IP_LOOKUP": "0",
    "SESSION_SAMESITE": "lax",
    "RATE_LIMIT": "1",
    "ADMIN_TELEGRAM_IDS": "81918540",
    "WEBAPP_URL": "https://app.example.com",
})
for _k in ("RENDER", "RENDER_EXTERNAL_URL", "PUBLIC_URL", "BOT_MODE", "STORAGE_EPHEMERAL",
           "WEBHOOK_SECRET", "WEBHOOK_PATH_SECRET", "SESSION_HTTPS_ONLY", "UPLOAD_DIR"):
    os.environ.pop(_k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine, utcnow  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Campaign, Link, User, ViewToken  # noqa: E402
from app.security import limiter  # noqa: E402
from app.services.seed import init_db  # noqa: E402

BROWSER_UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0.0.0 Mobile Safari/537.36")


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    init_db(print_credentials=False)
    limiter.reset()
    yield


def make_client(ip="9.9.9.9", country="US", ua=BROWSER_UA) -> TestClient:
    headers = {"User-Agent": ua, "X-Real-IP": ip}
    if country:
        headers["CF-IPCountry"] = country
    return TestClient(app, headers=headers)


@pytest.fixture
def client():
    with make_client() as c:
        yield c


def csrf(c: TestClient, path: str = "/login") -> str:
    r = c.get(path)
    m = re.search(r'name="csrf-token" content="([^"]+)"', r.text) or \
        re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    assert m, f"no csrf on {path}: {r.status_code}"
    return m.group(1)


def signup(c: TestClient, email="u@example.com", password="password123", name="U"):
    tok = csrf(c, "/signup")
    return c.post("/signup", data={"email": email, "password": password, "name": name,
                                   "csrf_token": tok}, follow_redirects=False)


def admin_login(c: TestClient, password="admin-pass-123"):
    tok = csrf(c, "/admin/login")
    return c.post("/admin/login", data={"username": "admin", "password": password, "csrf_token": tok},
                  follow_redirects=False)


def db():
    return SessionLocal()


def make_campaign(**kw) -> int:
    with SessionLocal() as s:
        c = Campaign(title=kw.pop("title", "Test video"), video_type="youtube",
                     video_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", active=True, **kw)
        s.add(c)
        s.commit()
        return c.id


def user_by_email(email) -> User:
    with SessionLocal() as s:
        return s.query(User).filter(User.email == email).first()


def get_link_code(c: TestClient, campaign_id: int, email: str) -> str:
    tok = csrf(c, "/campaigns")
    r = c.post(f"/campaigns/{campaign_id}/link", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    u = user_by_email(email)
    with SessionLocal() as s:
        return s.query(Link).filter(Link.user_id == u.id, Link.campaign_id == campaign_id).first().code


def get_view_token(c: TestClient, code: str) -> str:
    r = c.get(f"/v/{code}")
    assert r.status_code == 200, r.text[:500]
    m = re.search(r'data-token="([^"]*)"', r.text)
    assert m and m.group(1), "no view token on watch page"
    return m.group(1)


def age_tokens(seconds=30):
    """Pretend every issued view token was issued `seconds` ago (simulates watching)."""
    with SessionLocal() as s:
        for t in s.query(ViewToken).all():
            t.issued_at = utcnow() - timedelta(seconds=seconds)
        s.commit()


def complete(c: TestClient, token: str, cfp: str | None = None) -> bool:
    body = {"token": token}
    if cfp:
        body["cfp"] = cfp
    r = c.post("/api/view/complete", json=body)
    assert r.status_code == 200, r.text
    return r.json()["counted"]


def pytest_report_header(config):
    return f"database: {engine.dialect.name} ({engine.url.render_as_string(hide_password=True)})"
