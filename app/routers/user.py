from __future__ import annotations

import re
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import telegram_bot
from ..config import config
from ..db import get_db, sum_int, utcnow
from ..i18n import translate
from ..models import Campaign, Link, SupportMessage, Tier, Transaction, User, View, Withdrawal
from ..money import MoneyError, to_micro
from ..security import hash_password, random_code, rate_limit, verify_password
from ..services.ledger import InsufficientBalance, create_withdrawal
from ..services.settings import SiteSettings
from ..web import flash, get_lang, get_settings, render, require_user

router = APIRouter()

ADDRESS_RE = {
    "USDT_TRC20": re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$"),
    "TON": re.compile(r"^(?:[EUk0]Q[A-Za-z0-9_-]{46}|-?\d:[0-9a-fA-F]{64})$"),
}


def valid_address(method: str, address: str) -> bool:
    rx = ADDRESS_RE.get(method)
    return bool(rx and rx.match(address or ""))


def share_url(code: str) -> str:
    return f"{config.BASE_URL}/v/{code}"


@router.get("/dashboard")
def dashboard(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
              user: User = Depends(require_user)):
    now = utcnow()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = day0 - timedelta(days=13)
    today_earn = db.query(sum_int(Transaction.amount_micro)).filter(
        Transaction.user_id == user.id, Transaction.kind.in_(["view", "referral"]),
        Transaction.created_at >= day0).scalar()
    rows = db.query(View.created_at).filter(View.user_id == user.id, View.valid.is_(True),
                                            View.created_at >= start).all()
    counts: dict[str, int] = {}
    for (ts,) in rows:
        k = ts.strftime("%Y-%m-%d")
        counts[k] = counts.get(k, 0) + 1
    chart = []
    for i in range(14):
        d = start + timedelta(days=i)
        k = d.strftime("%Y-%m-%d")
        chart.append({"label": d.strftime("%m/%d"), "count": counts.get(k, 0)})
    total_views = db.query(sum_int(Link.views)).filter(Link.user_id == user.id).scalar()
    recent = (db.query(Transaction).filter(Transaction.user_id == user.id)
              .order_by(Transaction.id.desc()).limit(8).all())
    return render(request, "user/dashboard.html", {
        "today_earn": today_earn, "chart": chart, "chart_max": max([c["count"] for c in chart] + [1]),
        "total_views": total_views, "recent": recent}, s=s, user=user)


@router.get("/campaigns")
def campaigns(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
              user: User = Depends(require_user)):
    now = utcnow()
    items = [c for c in db.query(Campaign).filter(Campaign.active.is_(True))
             .order_by(Campaign.id.desc()).all() if c.is_live(now)]
    links = {lk.campaign_id: lk for lk in db.query(Link).filter(Link.user_id == user.id).all()}
    tiers = {t.id: t for t in db.query(Tier).all()}
    return render(request, "user/campaigns.html", {"items": items, "links": links, "tiers": tiers,
                                                   "share_url": share_url}, s=s, user=user)


@router.post("/campaigns/{cid}/link", dependencies=[Depends(rate_limit("mklink", 30, 60))])
def create_link(cid: int, request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_user)):
    camp = db.get(Campaign, cid)
    if camp is None or not camp.is_live(utcnow()):
        raise HTTPException(404, "Campaign not found")
    existing = db.query(Link).filter(Link.user_id == user.id, Link.campaign_id == cid).first()
    if not existing:
        for _ in range(5):
            code = random_code(8)
            if db.query(Link.id).filter(Link.code == code).first():
                continue
            db.add(Link(user_id=user.id, campaign_id=cid, code=code))
            try:
                db.commit()
                break
            except IntegrityError:
                db.rollback()
    return RedirectResponse(f"/campaigns#c{cid}", status_code=303)


@router.get("/links")
def my_links(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
             user: User = Depends(require_user)):
    links = db.query(Link).filter(Link.user_id == user.id).order_by(Link.id.desc()).all()
    day0 = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today = dict(db.query(View.link_id, func.count(View.id)).filter(
        View.user_id == user.id, View.valid.is_(True), View.created_at >= day0)
        .group_by(View.link_id).all())
    return render(request, "user/links.html", {"links": links, "today": today, "share_url": share_url},
                  s=s, user=user)


@router.get("/referrals")
def referrals(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
              user: User = Depends(require_user)):
    invitees = db.query(User).filter(User.referrer_id == user.id).order_by(User.id.desc()).limit(500).all()
    from_each = dict(db.query(View.user_id, sum_int(View.ref_earned_micro))
                     .filter(View.referrer_id == user.id, View.valid.is_(True))
                     .group_by(View.user_id).all())
    tg_link = ""
    if s.tg_bot_username and s.tg_app_short_name:
        tg_link = f"https://t.me/{s.tg_bot_username}/{s.tg_app_short_name}?startapp=ref_{user.ref_code}"
    elif s.tg_bot_username:
        tg_link = f"https://t.me/{s.tg_bot_username}?startapp=ref_{user.ref_code}"
    return render(request, "user/referrals.html", {
        "invitees": invitees, "from_each": from_each,
        "ref_link": f"{config.BASE_URL}/r/{user.ref_code}", "tg_link": tg_link}, s=s, user=user)


@router.get("/withdraw")
def withdraw_page(request: Request, db: Session = Depends(get_db),
                  s: SiteSettings = Depends(get_settings), user: User = Depends(require_user)):
    history = db.query(Withdrawal).filter(Withdrawal.user_id == user.id).order_by(Withdrawal.id.desc()).all()
    return render(request, "user/withdraw.html", {"history": history}, s=s, user=user)


@router.post("/withdraw", dependencies=[Depends(rate_limit("withdraw", 10, 300))])
def withdraw_submit(request: Request, background: BackgroundTasks, amount: str = Form(...),
                    method: str = Form(...), address: str = Form(...), db: Session = Depends(get_db),
                    s: SiteSettings = Depends(get_settings), user: User = Depends(require_user)):
    lang = get_lang(request, s)
    address = address.strip()

    def err(key: str):
        flash(request, translate(key, lang), "err")
        return RedirectResponse("/withdraw", status_code=303)

    try:
        amt = to_micro(amount)
    except MoneyError:
        return err("err_amount")
    if amt <= 0:
        return err("err_amount")
    if amt < s.min_withdraw_micro:
        return err("err_min_withdraw")
    if method not in s.method_list or not valid_address(method, address):
        return err("err_address")
    if db.query(Withdrawal.id).filter(Withdrawal.user_id == user.id,
                                      Withdrawal.status == "pending").first():
        return err("err_pending")
    try:
        create_withdrawal(db, user, amt, method, address)
        user.payout_method, user.payout_address = method, address
        db.commit()
    except InsufficientBalance:
        db.rollback()
        return err("err_balance")
    # Webhook mode (free hosting): alert Telegram admins right away from this process.
    background.add_task(telegram_bot.notify_from_web)
    flash(request, translate("withdraw_ok", lang))
    return RedirectResponse("/withdraw", status_code=303)


@router.get("/profile")
def profile(request: Request, s: SiteSettings = Depends(get_settings), user: User = Depends(require_user)):
    return render(request, "user/profile.html", {}, s=s, user=user)


@router.post("/profile")
def profile_save(request: Request, name: str = Form(""), lang: str = Form("ar"),
                 payout_method: str = Form(""), payout_address: str = Form(""),
                 db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
                 user: User = Depends(require_user)):
    user.name = name.strip()[:120]
    if lang in ("ar", "en"):
        user.lang = lang
        request.session["lang"] = lang
    payout_address = payout_address.strip()
    if payout_method in ADDRESS_RE and payout_address:
        if not valid_address(payout_method, payout_address):
            flash(request, translate("err_address", get_lang(request, s)), "err")
            return RedirectResponse("/profile", status_code=303)
        user.payout_method, user.payout_address = payout_method, payout_address
    db.commit()
    flash(request, translate("saved", get_lang(request, s)))
    return RedirectResponse("/profile", status_code=303)


@router.post("/profile/password", dependencies=[Depends(rate_limit("pwchange", 10, 300))])
def profile_password(request: Request, current_password: str = Form(""), new_password: str = Form(...),
                     email: str = Form(""), db: Session = Depends(get_db),
                     s: SiteSettings = Depends(get_settings), user: User = Depends(require_user)):
    lang = get_lang(request, s)
    if user.password_hash and not verify_password(current_password, user.password_hash):
        flash(request, translate("wrong_password", lang), "err")
        return RedirectResponse("/profile", status_code=303)
    if len(new_password) < 8:
        flash(request, translate("weak_password", lang), "err")
        return RedirectResponse("/profile", status_code=303)
    if not user.email and email:  # Telegram user adding an email login
        from .auth import EMAIL_RE
        email = email.strip().lower()
        if not EMAIL_RE.match(email):
            flash(request, translate("invalid_email", lang), "err")
            return RedirectResponse("/profile", status_code=303)
        if db.query(User.id).filter(User.email == email).first():
            flash(request, translate("email_taken", lang), "err")
            return RedirectResponse("/profile", status_code=303)
        user.email = email
    user.password_hash = hash_password(new_password)
    user.session_version += 1  # log out other sessions
    db.commit()
    request.session["uv"] = user.session_version
    flash(request, translate("saved", lang))
    return RedirectResponse("/profile", status_code=303)


@router.get("/support")
def support(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
            user: User = Depends(require_user)):
    tickets = (db.query(SupportMessage).filter(SupportMessage.user_id == user.id)
               .order_by(SupportMessage.id.desc()).limit(50).all())
    return render(request, "user/support.html", {"tickets": tickets}, s=s, user=user)


@router.post("/support", dependencies=[Depends(rate_limit("support", 5, 600))])
def support_submit(request: Request, subject: str = Form(...), message: str = Form(...),
                   db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
                   user: User = Depends(require_user)):
    if subject.strip() and message.strip():
        db.add(SupportMessage(user_id=user.id, subject=subject.strip()[:200], message=message.strip()[:5000]))
        db.commit()
        flash(request, translate("sent", get_lang(request, s)))
    return RedirectResponse("/support", status_code=303)
