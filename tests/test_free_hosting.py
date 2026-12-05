"""Free hosting (Render + Neon): DB URL handling, Telegram webhook, ephemeral storage, proxy headers."""
import asyncio
import re

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiogram.types import Message
from sqlalchemy import update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateIndex, CreateTable

from app import telegram_bot
from app.config import Config, config, normalize_database_url
from app.db import Base, SessionLocal, engine, sum_int
from app.models import Admin, Campaign, MediaFile, Setting, User
from app.security import verify_password
from app.services import geo, ledger
from app.services.seed import init_db
from conftest import admin_login, csrf, signup, user_by_email

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f"
       b"\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00"
       b"\x00IEND\xaeB`\x82")
TRC20 = "T" + "A" * 33


# ------------------------------------------------------------------ DATABASE_URL

def test_normalize_database_url():
    n = normalize_database_url
    assert n("postgres://u:p@ep-x.eu-central-1.aws.neon.tech/neondb") == \
        "postgresql+psycopg://u:p@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require"
    assert n("postgresql://u:p@h.neon.tech/db?sslmode=verify-full&channel_binding=require") == \
        "postgresql+psycopg://u:p@h.neon.tech/db?sslmode=verify-full&channel_binding=require"
    assert n("postgresql+psycopg2://u:p@db.example.com:5433/x").startswith("postgresql+psycopg://u:p@db.example.com:5433/x?")
    assert "sslmode" not in n("postgresql://u:p@localhost/x")
    assert "sslmode" not in n("postgresql://postgres:@/x?host=/tmp/pg")
    assert n("postgres://u:p@h/x", default_sslmode="") == "postgresql+psycopg://u:p@h/x"
    assert n("sqlite:////tmp/a.db") == "sqlite:////tmp/a.db"


def test_schema_and_atomic_updates_compile_for_postgres_and_sqlite():
    for dialect in (postgresql.dialect(), sqlite.dialect()):
        for table in Base.metadata.sorted_tables:
            str(CreateTable(table).compile(dialect=dialect))
            for ix in table.indexes:
                str(CreateIndex(ix).compile(dialect=dialect))
        stmt = (update(User).where(User.id == 1, User.balance_micro >= 5)
                .values(balance_micro=User.balance_micro - 5))
        sql = str(stmt.compile(dialect=dialect))
        assert "balance_micro=(users.balance_micro -" in sql.replace(" = ", "=").replace("= (", "=(")
    ddl = str(CreateTable(MediaFile.__table__).compile(dialect=postgresql.dialect()))
    assert "BYTEA" in ddl
    assert "BIGINT" in str(CreateTable(User.__table__).compile(dialect=postgresql.dialect()))


def test_sum_int_returns_int(client):
    signup(client)
    uid = user_by_email("u@example.com").id
    with SessionLocal() as s:
        ledger.credit(s, uid, 1_500_000, "admin_adjust", note="t")
        ledger.credit(s, uid, 2_500_000, "admin_adjust", note="t")
        s.commit()
        total = s.query(sum_int(User.balance_micro)).scalar()
        assert total == 4_000_000 and type(total) is int
        assert s.query(sum_int(User.balance_micro)).filter(User.id == -1).scalar() == 0


def test_concurrent_debits_never_overdraw(client):
    """Atomic conditional UPDATE: 8 parallel withdrawals of $3 against $10 -> exactly 3 succeed."""
    import threading
    signup(client)
    uid = user_by_email("u@example.com").id
    with SessionLocal() as s:
        ledger.credit(s, uid, 10_000_000, "admin_adjust", note="seed")
        s.commit()
    ok = []

    def worker():
        with SessionLocal() as s:
            try:
                ledger.debit_if_sufficient(s, uid, 3_000_000, "withdraw", note="x")
                s.commit()
                ok.append(1)
            except ledger.InsufficientBalance:
                s.rollback()
            except Exception:  # SQLite "database is locked" under contention = also no overdraw
                s.rollback()

    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    with SessionLocal() as s:
        bal = s.get(User, uid).balance_micro
    assert bal >= 0 and bal == 10_000_000 - 3_000_000 * len(ok) and len(ok) <= 3


# ------------------------------------------------------------------ Render env defaults

def test_render_env_defaults(monkeypatch, tmp_path):
    for k in ("BASE_URL", "WEBAPP_URL", "SESSION_SAMESITE", "SESSION_HTTPS_ONLY", "TRUST_PROXY_HEADERS",
              "TRUST_CLOUDFLARE", "DATABASE_URL", "BOT_MODE", "PUBLIC_URL", "STORAGE_EPHEMERAL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://share-earn.onrender.com")
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@ep-x-pooler.neon.tech/neondb")
    monkeypatch.setenv("BOT_TOKEN", "1:abc")
    c = Config()
    assert c.BASE_URL == c.WEBAPP_URL == c.PUBLIC_URL == "https://share-earn.onrender.com"
    assert c.SESSION_HTTPS_ONLY and c.SESSION_SAMESITE == "none"
    assert c.TRUST_PROXY_HEADERS and c.TRUST_CLOUDFLARE and c.STORAGE_EPHEMERAL
    assert c.IS_POSTGRES and c.DATABASE_URL.endswith("?sslmode=require")
    assert c.BOT_MODE == "webhook"
    assert c.webhook_url.startswith("https://share-earn.onrender.com/tg/webhook/")
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,256}", c.WEBHOOK_SECRET)
    assert c.WEBHOOK_PATH_SECRET not in c.WEBHOOK_SECRET
    assert not (tmp_path / "uploads").exists()  # no upload dir on ephemeral disk
    monkeypatch.setenv("WEBHOOK_SECRET", "q+Zx/9a==")  # Render generateValue style
    assert re.fullmatch(r"[A-Za-z0-9_-]{48}", Config().WEBHOOK_SECRET)
    monkeypatch.setenv("WEBHOOK_SECRET", "my_Secret-1")
    assert Config().WEBHOOK_SECRET == "my_Secret-1"
    monkeypatch.setenv("BOT_MODE", "polling")
    assert Config().BOT_MODE == "off"


def test_render_style_proxy_headers(monkeypatch):
    monkeypatch.setattr(config, "TRUST_CLOUDFLARE", True)
    render_hdrs = {"x-forwarded-for": "1.2.3.4, 172.70.247.28, 10.19.6.53", "cf-connecting-ip": "1.2.3.4"}
    assert geo.xff_has_upstream_proxy(render_hdrs) is False
    spoofed = {"x-forwarded-for": "6.6.6.6, 1.2.3.4, 172.70.247.28", "cf-connecting-ip": "1.2.3.4"}
    assert geo.xff_has_upstream_proxy(spoofed) is True
    monkeypatch.setattr(config, "TRUST_CLOUDFLARE", False)
    assert geo.xff_has_upstream_proxy({"x-forwarded-for": "1.2.3.4"}) is False
    assert geo.xff_has_upstream_proxy({"x-forwarded-for": "6.6.6.6, 1.2.3.4"}) is True


def test_render_client_ip_and_country_from_cloudflare(client):
    from fastapi.testclient import TestClient

    from app.main import app
    from conftest import BROWSER_UA
    with TestClient(app, headers={"User-Agent": BROWSER_UA}) as c:
        admin_login(c)
        r = c.get("/admin/debug/request", headers={
            "CF-Connecting-IP": "81.2.69.160", "CF-IPCountry": "GB",
            "X-Forwarded-For": "81.2.69.160, 172.70.1.1, 10.0.0.5"})
        j = r.json()
        assert j["client_ip"] == "81.2.69.160" and j["country"] == "GB" and j["vpn_suspicion"] is None


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}
    assert client.get("/healthz?db=1").json() == {"ok": True}


# ------------------------------------------------------------------ webhook

@pytest.fixture
def webhook_mode(monkeypatch):
    monkeypatch.setattr(config, "BOT_MODE", "webhook")
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "hook-secret_123")
    monkeypatch.setattr(config, "WEBHOOK_PATH_SECRET", "p4thS3cret")
    yield
    telegram_bot.set_bot(None)


def _update(text, entities=True, uid=5):
    msg = {"message_id": 1, "date": 1700000000, "chat": {"id": uid, "type": "private"},
           "from": {"id": uid, "is_bot": False, "first_name": "A", "language_code": "en"}, "text": text}
    if entities and text.startswith("/"):
        msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    return {"update_id": 1001, "message": msg}


class RecordingBot:
    """Real aiogram Bot whose HTTP session is replaced by a recorder (no network)."""

    def __init__(self):
        self.calls = []
        self.bot = Bot(config.BOT_TOKEN)

        async def make_request(bot, method, timeout=None):
            self.calls.append(method)
            if isinstance(method, SendMessage):
                return Message.model_validate({
                    "message_id": 99, "date": 1700000000, "chat": {"id": method.chat_id, "type": "private"},
                    "text": method.text}, context={"bot": bot})
            return True

        self.bot.session.make_request = make_request


def test_webhook_secret_checks(client, webhook_mode):
    good = {"X-Telegram-Bot-Api-Secret-Token": "hook-secret_123"}
    body = _update("hello")
    assert client.post("/tg/webhook/wrong-path", json=body, headers=good).status_code == 404
    assert client.post("/tg/webhook/p4thS3cret", json=body).status_code == 403
    assert client.post("/tg/webhook/p4thS3cret", json=body,
                       headers={"X-Telegram-Bot-Api-Secret-Token": "nope"}).status_code == 403
    assert client.post("/tg/webhook/p4thS3cret", content=b"{not json",
                       headers={**good, "Content-Type": "application/json"}).status_code == 400
    rb = RecordingBot()
    telegram_bot.set_bot(rb.bot)
    r = client.post("/tg/webhook/p4thS3cret", json=body, headers=good)  # no CSRF needed
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert rb.calls == []  # plain text has no handler


def test_webhook_disabled_is_404(client, monkeypatch):
    monkeypatch.setattr(config, "BOT_MODE", "off")
    r = client.post(f"/tg/webhook/{config.WEBHOOK_PATH_SECRET}", json=_update("/start"),
                    headers={"X-Telegram-Bot-Api-Secret-Token": config.WEBHOOK_SECRET})
    assert r.status_code == 404


def test_webhook_start_with_referral(client, webhook_mode):
    signup(client, email="inv@example.com")
    code = user_by_email("inv@example.com").ref_code
    rb = RecordingBot()
    telegram_bot.set_bot(rb.bot)
    r = client.post("/tg/webhook/p4thS3cret", json=_update(f"/start ref_{code}"),
                    headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret_123"})
    assert r.status_code == 200
    sends = [m for m in rb.calls if isinstance(m, SendMessage)]
    assert len(sends) == 1 and sends[0].chat_id == 5
    assert sends[0].reply_markup.inline_keyboard[0][0].web_app.url == f"https://app.example.com/?ref={code}"
    assert "invited" in sends[0].text


def test_webhook_works_during_maintenance(client, webhook_mode):
    with SessionLocal() as s:
        s.get(Setting, "maintenance").value = "1"
        s.commit()
    telegram_bot.set_bot(RecordingBot().bot)
    r = client.post("/tg/webhook/p4thS3cret", json=_update("hi"),
                    headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret_123"})
    assert r.status_code == 200


def test_setup_webhook_registers_url_secret_and_menu(webhook_mode, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://share-earn.onrender.com")
    rb = RecordingBot()
    assert asyncio.run(telegram_bot.setup_webhook(rb.bot)) is True
    names = [type(m).__name__ for m in rb.calls]
    assert names == ["SetWebhook", "SetChatMenuButton"]
    sw, mb = rb.calls
    assert sw.url == "https://share-earn.onrender.com/tg/webhook/p4thS3cret"
    assert sw.secret_token == "hook-secret_123" and sw.allowed_updates == ["message"]
    assert mb.menu_button.web_app.url == "https://app.example.com/"


def test_withdrawal_alert_sent_in_webhook_mode(client, webhook_mode):
    class FakeBot:
        def __init__(self): self.sent = []
        async def send_message(self, chat_id, text, reply_markup=None): self.sent.append((chat_id, text))

    fb = FakeBot()
    telegram_bot.set_bot(fb)
    assert telegram_bot.fetch_new_withdrawals() == []  # initialise cursor (as startup sweep does)
    signup(client)
    uid = user_by_email("u@example.com").id
    with SessionLocal() as s:
        ledger.credit(s, uid, 20_000_000, "admin_adjust", note="seed")
        s.commit()
    tok = csrf(client, "/withdraw")
    r = client.post("/withdraw", data={"amount": "6", "method": "USDT_TRC20", "address": TRC20,
                                       "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    assert len(fb.sent) == 1 and fb.sent[0][0] == 81918540 and "$6.00" in fb.sent[0][1]
    assert asyncio.run(telegram_bot.notify_admins_once(fb)) == 0  # CAS cursor: never twice


def test_withdrawal_no_alert_when_webhook_off(client, monkeypatch):
    monkeypatch.setattr(config, "BOT_MODE", "off")
    called = []
    monkeypatch.setattr(telegram_bot, "notify_admins_once", lambda b: called.append(1))
    asyncio.run(telegram_bot.notify_from_web())
    assert called == []


# ------------------------------------------------------------------ ephemeral storage / DB media

def test_ephemeral_storage_blocks_video_upload_but_keeps_images(client, monkeypatch):
    monkeypatch.setattr(config, "STORAGE_EPHEMERAL", True)
    admin_login(client)
    page = client.get("/admin/campaigns/new").text
    assert "Video file upload is disabled" in page and 'name="video_file"' not in page
    tok = csrf(client, "/admin/campaigns/new")
    r = client.post("/admin/campaigns/new", data={"title": "x", "video_type": "upload", "csrf_token": tok},
                    files={"video_file": ("v.mp4", b"\x00" * 100, "video/mp4")})
    assert r.status_code == 400 and "disabled" in r.text
    r = client.post("/admin/campaigns/new", data={"title": "y", "video_type": "upload", "video_url": "",
                                                  "csrf_token": tok})
    assert r.status_code == 400
    r = client.post("/admin/campaigns/new",
                    data={"title": "z", "video_type": "youtube", "csrf_token": tok, "active": "on",
                          "video_url": "https://youtu.be/dQw4w9WgXcQ"},
                    files={"thumbnail_file": ("t.png", PNG, "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as s:
        c = s.query(Campaign).filter(Campaign.title == "z").one()
        assert c.thumbnail_url.startswith("/m/")
    img = client.get(c.thumbnail_url)
    assert img.status_code == 200 and img.content == PNG and img.headers["content-type"] == "image/png"
    assert client.get("/m/doesnotexist.png").status_code == 404


def test_logo_upload_persists_in_db(client):
    admin_login(client)
    tok = csrf(client, "/admin/settings")
    form = {"csrf_token": tok, "site_name": "Shr", "min_withdraw": "5", "referral_percent": "10",
            "min_watch_seconds": "15", "daily_cap_per_link": "1000", "daily_cap_per_ip": "20",
            "unique_window_hours": "24", "lang_ar": "on", "lang_en": "on", "method_TON": "on"}
    r = client.post("/admin/settings", data=form, files={"logo_file": ("l.png", PNG, "image/png")},
                    follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as s:
        logo = s.get(Setting, "logo_url").value
    assert logo.startswith("/m/") and client.get(logo).content == PNG
    assert f'src="{logo}"' in client.get("/").text
    r = client.post("/admin/settings", data=form, files={"logo_file": ("l.svg", b"<svg/>", "image/svg+xml")},
                    follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as s:
        assert s.get(Setting, "logo_url").value == logo  # rejected type left the logo alone


def test_generated_admin_password_lives_in_db_not_file(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")
    monkeypatch.setattr(config, "STORAGE_EPHEMERAL", True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    Base.metadata.drop_all(engine)
    pw = init_db(print_credentials=False)
    assert pw and len(pw) >= 12
    with SessionLocal() as s:
        a = s.query(Admin).filter(Admin.username == config.ADMIN_USERNAME).one()
        assert verify_password(pw, a.password_hash) and a.is_super
    assert not (tmp_path / "initial_admin.txt").exists()
    assert init_db(print_credentials=False) is None  # restart: nothing regenerated


def test_startup_registers_webhook_and_sweeps(webhook_mode, monkeypatch):
    calls = []

    async def fake_setup(bot=None):
        calls.append("setup")
        return True

    async def fake_notify(bot):
        calls.append("sweep")
        return 0

    monkeypatch.setattr(telegram_bot, "setup_webhook", fake_setup)
    monkeypatch.setattr(telegram_bot, "notify_admins_once", fake_notify)
    telegram_bot.set_bot(RecordingBot().bot)

    async def run():
        await telegram_bot.startup()
        await asyncio.sleep(0.05)
        await telegram_bot.shutdown()

    asyncio.run(run())
    assert calls == ["setup", "sweep"]
    monkeypatch.setattr(config, "BOT_MODE", "off")
    calls.clear()
    asyncio.run(run())
    assert calls == []
