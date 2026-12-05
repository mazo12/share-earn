"""Passwords, CSRF, Telegram initData verification, signed tokens, rate limiting, client IP."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import string
import threading
import time
from collections import defaultdict, deque
from urllib.parse import parse_qsl

import bcrypt
from fastapi import HTTPException, Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .config import config

# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed or password is None:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], hashed.encode())
    except ValueError:
        return False


# ---------------------------------------------------------------- random codes

_ALPHABET = string.ascii_letters + string.digits


def random_code(n: int = 8) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(n))


def random_password(n: int = 16) -> str:
    return secrets.token_urlsafe(n)[:n]


# ---------------------------------------------------------------- CSRF

CSRF_EXEMPT_PREFIXES = ("/api/view/",)  # protected by one-time signed token instead


def get_csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


async def csrf_protect(request: Request) -> None:
    """Router-level dependency: validates CSRF token on state-changing methods."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.url.path.startswith(CSRF_EXEMPT_PREFIXES):
        return
    expected = request.session.get("csrf")
    sent = request.headers.get("x-csrf-token")
    if not sent:
        ctype = request.headers.get("content-type", "")
        if "form" in ctype:
            form = await request.form()  # cached by Starlette; endpoint can re-read
            sent = form.get("csrf_token")
    if not expected or not sent or not hmac.compare_digest(str(expected), str(sent)):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")


# ---------------------------------------------------------------- Telegram

def verify_telegram_init_data(init_data: str, bot_token: str | None = None,
                              max_age: int | None = None, now: float | None = None) -> dict | None:
    """Validate Telegram WebApp initData. Returns parsed dict (with 'user' decoded) or None.

    Algorithm (core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app):
      secret_key = HMAC_SHA256(key="WebAppData", msg=bot_token)
      hash == hex(HMAC_SHA256(key=secret_key, msg=data_check_string))
    """
    bot_token = bot_token if bot_token is not None else config.BOT_TOKEN
    max_age = config.TG_AUTH_MAX_AGE if max_age is None else max_age
    if not init_data or not bot_token:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    data = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        return None
    # NB: the newer 'signature' field (Ed25519) stays inside the check string, per Telegram docs.
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received_hash):
        return None
    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError:
        return None
    now = time.time() if now is None else now
    if max_age and (now - auth_date > max_age or auth_date - now > 300):
        return None
    if "user" in data:
        try:
            data["user"] = json.loads(data["user"])
        except ValueError:
            return None
    return data


def build_telegram_init_data(user: dict, bot_token: str, auth_date: int | None = None,
                             extra: dict | None = None) -> str:
    """Helper (used by tests / local dev) producing a correctly signed initData string."""
    from urllib.parse import urlencode
    fields = {"auth_date": str(auth_date or int(time.time())),
              "query_id": "AAH" + random_code(10),
              "user": json.dumps(user, separators=(",", ":"))}
    if extra:
        fields.update({k: str(v) for k, v in extra.items()})
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


# ---------------------------------------------------------------- signed view tokens

_view_serializer = URLSafeTimedSerializer(config.SECRET_KEY, salt="view-token-v1")
VIEW_TOKEN_MAX_AGE = 3 * 3600


def sign_view_token(payload: dict) -> str:
    return _view_serializer.dumps(payload)


def load_view_token(token: str) -> dict | None:
    try:
        return _view_serializer.loads(token, max_age=VIEW_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None


# ---------------------------------------------------------------- client IP

def client_ip(request: Request) -> str:
    h = request.headers
    if config.TRUST_CLOUDFLARE and h.get("cf-connecting-ip"):
        return h["cf-connecting-ip"].strip()
    if config.TRUST_PROXY_HEADERS:
        if h.get("x-real-ip"):
            return h["x-real-ip"].strip()
        if h.get("x-forwarded-for"):
            return h["x-forwarded-for"].split(",")[0].strip()
    return request.client.host if request.client else "0.0.0.0"


# ---------------------------------------------------------------- rate limiting

class RateLimiter:
    """In-memory sliding-window limiter (per process). Use 1 worker or swap for Redis."""

    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 50_000:  # crude memory guard
                self._hits.clear()
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def rate_limit(bucket: str, limit: int, window: int = 60):
    async def dep(request: Request) -> None:
        if not config.RATE_LIMIT:
            return
        if not limiter.hit(f"{bucket}:{client_ip(request)}", limit, window):
            raise HTTPException(status_code=429, detail="Too many requests, slow down.")
    return dep
