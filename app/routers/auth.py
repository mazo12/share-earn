from __future__ import annotations

import re

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import config
from ..models import Admin, AuditLog, User
from ..security import (client_ip, hash_password, random_password, rate_limit, verify_password,
                        verify_telegram_init_data)
from ..services.settings import SiteSettings
from ..services.users import create_user
from ..web import current_user, get_lang, get_settings, login_user, render

router = APIRouter()

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")


def _safe_next(next_url: str | None) -> str:
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return "/dashboard"


@router.get("/login")
def login_page(request: Request, next: str = "/dashboard", s: SiteSettings = Depends(get_settings),
               user: User | None = Depends(current_user)):
    if user:
        return RedirectResponse(_safe_next(next), status_code=303)
    return render(request, "login.html", {"next": _safe_next(next), "error": None}, s=s)


@router.post("/login", dependencies=[Depends(rate_limit("login", 10, 60))])
def login_submit(request: Request, email: str = Form(...), password: str = Form(...),
                 next: str = Form("/dashboard"), db: Session = Depends(get_db),
                 s: SiteSettings = Depends(get_settings)):
    lang = get_lang(request, s)
    user = db.query(User).filter(User.email == email.strip().lower()).first()
    if not user or not verify_password(password, user.password_hash):
        from ..i18n import translate
        return render(request, "login.html", {"next": _safe_next(next),
                                              "error": translate("invalid_credentials", lang)},
                      s=s, status_code=400)
    if user.is_banned:
        from ..i18n import translate
        return render(request, "login.html", {"next": _safe_next(next),
                                              "error": translate("banned", lang)}, s=s, status_code=403)
    user.last_ip = client_ip(request)
    db.commit()
    login_user(request, user)
    return RedirectResponse(_safe_next(next), status_code=303)


@router.get("/signup")
def signup_page(request: Request, s: SiteSettings = Depends(get_settings),
                user: User | None = Depends(current_user)):
    if user:
        return RedirectResponse("/dashboard", status_code=303)
    ref = request.session.get("ref") or request.cookies.get("ref")
    return render(request, "signup.html", {"error": None, "ref": ref}, s=s)


@router.post("/signup", dependencies=[Depends(rate_limit("signup", 5, 300))])
def signup_submit(request: Request, email: str = Form(...), password: str = Form(...),
                  name: str = Form(""), db: Session = Depends(get_db),
                  s: SiteSettings = Depends(get_settings)):
    from ..i18n import translate
    lang = get_lang(request, s)
    ref = request.session.get("ref") or request.cookies.get("ref")

    def fail(key: str, code: int = 400):
        return render(request, "signup.html", {"error": translate(key, lang), "ref": ref,
                                               "form_email": email, "form_name": name},
                      s=s, status_code=code)

    if not s.registration_open:
        return fail("registration_closed", 403)
    email = email.strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        return fail("invalid_email")
    if len(password) < 8:
        return fail("weak_password")
    if db.query(User.id).filter(User.email == email).first():
        return fail("email_taken")
    user = create_user(db, email=email, password_hash=hash_password(password),
                       name=name.strip(), lang=lang, ref_code=ref, ip=client_ip(request))
    request.session.pop("ref", None)
    login_user(request, user)
    resp = RedirectResponse("/dashboard", status_code=303)
    resp.delete_cookie("ref")
    return resp


@router.post("/logout")
def logout(request: Request):
    request.session.pop("uid", None)
    request.session.pop("uv", None)
    return RedirectResponse("/", status_code=303)


@router.post("/auth/telegram", dependencies=[Depends(rate_limit("tg_auth", 20, 60))])
def telegram_auth(request: Request, payload: dict = Body(...), db: Session = Depends(get_db),
                  s: SiteSettings = Depends(get_settings)):
    """Mini App auto-login: verify initData HMAC, then log in or register the Telegram user."""
    data = verify_telegram_init_data(str(payload.get("init_data", "")))
    if not data or not isinstance(data.get("user"), dict) or "id" not in data["user"]:
        raise HTTPException(status_code=401, detail="Invalid Telegram initData")
    tg = data["user"]
    tg_id = int(tg["id"])
    user = db.query(User).filter(User.tg_id == tg_id).first()
    created = False
    if user is None:
        if not s.registration_open:
            raise HTTPException(status_code=403, detail="Registration closed")
        lang = "ar" if str(tg.get("language_code", "")).startswith("ar") else get_lang(request, s)
        name = " ".join(filter(None, [tg.get("first_name"), tg.get("last_name")])).strip()
        ref = (data.get("start_param") or str(payload.get("ref") or "")[:32] or request.session.get("ref")
               or request.cookies.get("ref"))
        user = create_user(db, tg_id=tg_id, tg_username=tg.get("username"), name=name, lang=lang,
                           ref_code=ref, ip=client_ip(request))
        created = True
    else:
        if user.is_banned:
            raise HTTPException(status_code=403, detail="Banned")
        if tg.get("username") and user.tg_username != tg.get("username"):
            user.tg_username = tg.get("username")
        user.last_ip = client_ip(request)
        db.commit()
    login_user(request, user)
    is_admin = grant_telegram_admin(request, db, tg_id, tg.get("username"))
    return JSONResponse({"ok": True, "created": created, "user_id": user.id, "admin": is_admin})


def grant_telegram_admin(request: Request, db: Session, tg_id: int, tg_username: str | None) -> bool:
    """A verified Telegram user listed in ADMIN_TELEGRAM_IDS gets an admin session (no password).
    Their Admin row is username 'tg_<id>' with an unusable random password."""
    if tg_id not in config.ADMIN_TELEGRAM_IDS:
        return False
    uname = f"tg_{tg_id}"
    admin = db.query(Admin).filter(Admin.username == uname).first()
    if admin is None:
        admin = Admin(username=uname, password_hash=hash_password(random_password(32)), is_super=True)
        db.add(admin)
        db.flush()
    db.add(AuditLog(admin_id=admin.id, action="login_telegram",
                    details=f"tg {tg_id} @{tg_username or ''}"))
    db.commit()
    request.session["aid"] = admin.id
    return True
