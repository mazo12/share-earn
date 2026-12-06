"""Runtime configuration loaded from environment / .env file.

Works the same on a VPS (nginx + SQLite + bot.py polling) and on free hosting
(Render web service + Neon Postgres + Telegram webhook inside the web process).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _id_list(raw: str) -> set[int]:
    out: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


_LOCAL_HOSTS = ("", "localhost", "127.0.0.1", "::1")


def normalize_database_url(url: str, default_sslmode: str = "require") -> str:
    """postgres://... / postgresql://...  ->  postgresql+psycopg://...?sslmode=require

    * Heroku/Render/Neon style 'postgres://' scheme is rewritten for SQLAlchemy + psycopg 3.
    * sslmode=require is added for remote hosts unless the URL already sets sslmode
      (Neon requires TLS). Local hosts / unix sockets are left alone.
    * sqlite:// and any other URL is returned unchanged.
    """
    url = (url or "").strip()
    if not url:
        return url
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    low = scheme.lower()
    if low in ("postgres", "postgresql", "postgresql+psycopg2", "postgresql+psycopg"):
        url = "postgresql+psycopg://" + rest
    else:
        return url
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    host = (parts.hostname or "").lower()
    if "host" in query:  # unix socket: ?host=/var/run/postgresql
        host = query["host"]
    is_local = host in _LOCAL_HOSTS or host.startswith("/")
    if "sslmode" not in query and default_sslmode and not is_local:
        query["sslmode"] = default_sslmode
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _derive(secret: str, label: str, n: int = 32) -> str:
    return hmac.new(secret.encode(), label.encode(), hashlib.sha256).hexdigest()[:n]


class Config:
    def __init__(self) -> None:
        self.ENV = os.getenv("ENV", "development")
        # Render sets RENDER=true and RENDER_EXTERNAL_URL=https://<name>.onrender.com automatically
        self.ON_RENDER = _bool("RENDER", False)
        self.SECRET_KEY = os.getenv("SECRET_KEY", "")
        if not self.SECRET_KEY:
            # Dev fallback only; README tells you to set a real one.
            self.SECRET_KEY = "dev-insecure-secret-change-me"
        _raw_tok = os.getenv("BOT_TOKEN", "").strip()
        _m = re.search(r"\d{5,}:[A-Za-z0-9_-]{20,}", _raw_tok)
        self.BOT_TOKEN = _m.group(0) if _m else _raw_tok

        # Public HTTPS URL of the site. PUBLIC_URL > BASE_URL > RENDER_EXTERNAL_URL > localhost
        self.PUBLIC_URL = (os.getenv("PUBLIC_URL", "") or os.getenv("RENDER_EXTERNAL_URL", "")).strip().rstrip("/")
        self.BASE_URL = (os.getenv("BASE_URL", "") or self.PUBLIC_URL or "http://localhost:8000").rstrip("/")
        # URL the bot's WebApp button opens (defaults to BASE_URL)
        self.WEBAPP_URL = (os.getenv("WEBAPP_URL", "") or self.BASE_URL).rstrip("/")

        self.DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
        raw_db = os.getenv("DATABASE_URL", "").strip()
        self.DATABASE_URL = (normalize_database_url(raw_db, os.getenv("DB_SSLMODE", "require"))
                             if raw_db else f"sqlite:///{self.DATA_DIR / 'app.db'}")
        self.IS_SQLITE = self.DATABASE_URL.startswith("sqlite")
        self.IS_POSTGRES = self.DATABASE_URL.startswith("postgresql")
        self.DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
        self.DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "5"))

        self.UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(self.DATA_DIR / "uploads")))
        # Ephemeral disk (Render free): video uploads are disabled; images go to the DB.
        self.STORAGE_EPHEMERAL = _bool("STORAGE_EPHEMERAL", self.ON_RENDER)
        self.ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
        self.ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
        # Trust X-Real-IP / X-Forwarded-For (1 behind nginx or Render)
        self.TRUST_PROXY_HEADERS = _bool("TRUST_PROXY_HEADERS", self.ON_RENDER)
        # Trust CF-IPCountry / CF-Connecting-IP (1 behind Cloudflare; Render is always behind Cloudflare)
        self.TRUST_CLOUDFLARE = _bool("TRUST_CLOUDFLARE", self.ON_RENDER)
        # Free ip-api.com lookups for country / hosting detection (cached in the DB)
        self.IP_LOOKUP = _bool("IP_LOOKUP", True)
        https_public = self.BASE_URL.startswith("https://")
        self.SESSION_HTTPS_ONLY = _bool("SESSION_HTTPS_ONLY", self.ON_RENDER)
        # "lax" for normal web; "none" (requires HTTPS) for Telegram Web iframe
        self.SESSION_SAMESITE = os.getenv(
            "SESSION_SAMESITE", "none" if (self.ON_RENDER and https_public) else "lax").lower()
        self.RATE_LIMIT = _bool("RATE_LIMIT", True)
        self.TG_AUTH_MAX_AGE = int(os.getenv("TG_AUTH_MAX_AGE", "86400"))
        self.MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "200"))
        self.MAX_IMAGE_KB = int(os.getenv("MAX_IMAGE_KB", "1024"))
        # Telegram user IDs that become admins automatically when they open the Mini App
        self.ADMIN_TELEGRAM_IDS = _id_list(os.getenv("ADMIN_TELEGRAM_IDS", ""))
        self.BOT_POLL_SECONDS = int(os.getenv("BOT_POLL_SECONDS", "20"))
        # Webhook mode: optional periodic sweep for un-alerted withdrawals while awake (0 = only
        # alert on each request + one sweep at boot; keeps Neon free compute able to sleep)
        self.WITHDRAW_SWEEP_SECONDS = int(os.getenv("WITHDRAW_SWEEP_SECONDS", "0"))

        # Bot mode inside the web process:
        #   webhook - web process receives updates at /tg/webhook/<path> (free hosting)
        #   off     - web process does not touch the bot (VPS: run `python bot.py` = polling)
        default_mode = "webhook" if (self.BOT_TOKEN and self.PUBLIC_URL) else "off"
        self.BOT_MODE = (os.getenv("BOT_MODE", "") or default_mode).strip().lower()
        if self.BOT_MODE == "polling":
            self.BOT_MODE = "off"
        # Header Telegram sends back (X-Telegram-Bot-Api-Secret-Token). 1-256 chars [A-Za-z0-9_-].
        raw_ws = os.getenv("WEBHOOK_SECRET", "").strip()
        if raw_ws and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", raw_ws):
            # e.g. Render's generateValue (base64 with + / =): map to a valid token deterministically
            raw_ws = _derive(raw_ws, "tg-webhook-secret", 48)
        self.WEBHOOK_SECRET = raw_ws or _derive(self.SECRET_KEY, "tg-webhook-secret", 48)
        # Unguessable path segment: /tg/webhook/<WEBHOOK_PATH_SECRET>
        self.WEBHOOK_PATH_SECRET = (os.getenv("WEBHOOK_PATH_SECRET", "").strip()
                                    or _derive(self.WEBHOOK_SECRET, "tg-webhook-path", 24))

        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        if not self.STORAGE_EPHEMERAL:
            self.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    @property
    def webhook_path(self) -> str:
        return f"/tg/webhook/{self.WEBHOOK_PATH_SECRET}"

    @property
    def webhook_url(self) -> str:
        return f"{self.PUBLIC_URL or self.BASE_URL}{self.webhook_path}"


config = Config()
