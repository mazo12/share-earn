"""Shared web plumbing: templates, render(), current user/admin dependencies, flash messages."""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from .config import BASE_DIR, config
from .db import get_db, utcnow
from .i18n import translate
from .models import Admin, User
from .money import fmt, plain
from .security import client_ip, get_csrf_token
from .services.settings import SiteSettings, load_settings

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
templates.env.globals.update(fmt=fmt, plain=plain, quote=quote, config=config)
templates.env.filters["dt"] = lambda d: d.strftime("%Y-%m-%d %H:%M") if isinstance(d, datetime) else ""
templates.env.filters["d"] = lambda d: d.strftime("%Y-%m-%d") if isinstance(d, datetime) else ""

FP_COOKIE = "_vfp"
FP_COOKIE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class LoginRequired(Exception):
    def __init__(self, next_url: str = "/dashboard"):
        self.next_url = next_url


class AdminRequired(Exception):
    pass


def get_settings(request: Request, db: Session = Depends(get_db)) -> SiteSettings:
    s = getattr(request.state, "site_settings", None)
    if s is None:
        s = load_settings(db)
        request.state.site_settings = s
    return s


def get_lang(request: Request, s: SiteSettings) -> str:
    lang = request.session.get("lang") or request.cookies.get("lang") or s.default_lang
    langs = s.language_list
    if lang not in langs:
        lang = s.default_lang if s.default_lang in langs else langs[0]
    return lang


def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(User, uid)
    if user is None or user.session_version != request.session.get("uv"):
        request.session.pop("uid", None)
        return None
    if user.is_banned:
        request.session.pop("uid", None)
        return None
    return user


def require_user(request: Request, db: Session = Depends(get_db),
                 user: User | None = Depends(current_user)) -> User:
    if user is None:
        raise LoginRequired(request.url.path)
    # Track owner IP / device for self-view blocking (cheap: only writes on change)
    ip = client_ip(request)
    fp = request.cookies.get(FP_COOKIE)
    if fp and not FP_COOKIE_RE.match(fp):  # client-controlled: keep it inside VARCHAR(64)
        fp = None
    changed = False
    if user.last_ip != ip:
        user.last_ip, changed = ip, True
    if fp and user.last_fp != fp:
        user.last_fp, changed = fp, True
    if changed:
        db.commit()
    return user


def current_admin(request: Request, db: Session = Depends(get_db)) -> Admin | None:
    aid = request.session.get("aid")
    return db.get(Admin, aid) if aid else None


def require_admin(admin: Admin | None = Depends(current_admin)) -> Admin:
    if admin is None:
        raise AdminRequired()
    return admin


def login_user(request: Request, user: User) -> None:
    csrf = request.session.get("csrf")
    lang = request.session.get("lang")
    aid = request.session.get("aid")
    request.session.clear()  # session fixation defence
    if csrf:
        request.session["csrf"] = csrf
    if aid:
        request.session["aid"] = aid
    request.session["uid"] = user.id
    request.session["uv"] = user.session_version
    request.session["lang"] = lang or user.lang


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session.setdefault("_flash", [])
    request.session["_flash"] = request.session["_flash"] + [[kind, msg]]


def pop_flashes(request: Request) -> list:
    return request.session.pop("_flash", []) or []


def render(request: Request, name: str, ctx: dict | None = None, *, s: SiteSettings,
           user: User | None = None, status_code: int = 200, admin: Admin | None = None):
    lang = get_lang(request, s)

    def t(key: str, **kw) -> str:
        return translate(key, lang, **kw)

    announcement = s.get("announcement_ar") if lang == "ar" else s.get("announcement_en")
    data = {
        "request": request, "s": s, "user": user, "admin": admin, "lang": lang,
        "dir": "rtl" if lang == "ar" else "ltr", "t": t, "csrf_token": get_csrf_token(request),
        "flashes": pop_flashes(request), "announcement": announcement, "now": utcnow(),
        "base_url": config.BASE_URL,
    }
    if ctx:
        data.update(ctx)
    return templates.TemplateResponse(request, name, data, status_code=status_code)
