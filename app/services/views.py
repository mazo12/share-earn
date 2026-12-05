"""View token issuing + server-side validation + crediting (the anti-fraud core)."""
from __future__ import annotations

import re
import secrets
import threading
from datetime import datetime, timedelta

from fastapi import Request
from sqlalchemy import and_, func, or_, update
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Campaign, FraudLog, Link, Tier, User, View, ViewToken
from ..money import per_view, percent_of
from ..security import load_view_token, sign_view_token
from . import geo
from .ledger import credit
from .settings import SiteSettings

BOT_UA_RE = re.compile(
    r"bot|crawl|spider|slurp|curl|wget|python|httpx|aiohttp|requests|scrapy|headless|phantom|"
    r"selenium|puppeteer|playwright|webdriver|facebookexternalhit|facebot|whatsapp|telegrambot|"
    r"preview|go-http|java/|okhttp|axios|node-fetch|libwww|httpclient|lighthouse|pingdom|"
    r"uptime|monitor|testclient|postman|insomnia|embedly|quora link|discord|skype",
    re.I,
)

_complete_lock = threading.Lock()  # serializes validation+credit within this process


def is_bot_ua(ua: str | None) -> bool:
    if not ua or len(ua) < 20:
        return True
    return bool(BOT_UA_RE.search(ua))


def tier_for_country(db: Session, country: str) -> Tier:
    tiers = {t.id: t for t in db.query(Tier).all()}
    c = (country or "").upper()
    for tid in (1, 2, 3):
        t = tiers.get(tid)
        if t and c and c in {x.strip().upper() for x in t.countries.split(",") if x.strip()}:
            return t
    return tiers[3]


def campaign_rate(campaign: Campaign, tier: Tier) -> int:
    override = {1: campaign.rate_t1_micro, 2: campaign.rate_t2_micro, 3: campaign.rate_t3_micro}.get(tier.id)
    return override if override is not None else tier.rate_micro


def issue_token(db: Session, link: Link, ip: str, fp: str) -> str:
    jti = secrets.token_urlsafe(24)
    if secrets.randbelow(200) == 0:  # opportunistic cleanup of stale tokens
        db.query(ViewToken).filter(ViewToken.issued_at < utcnow() - timedelta(days=1)).delete()
    db.add(ViewToken(jti=jti, link_id=link.id, ip=ip, fp=fp, issued_at=utcnow()))
    db.commit()
    return sign_view_token({"j": jti, "l": link.id})


def _fraud(db: Session, reason: str, *, link: Link | None, ip: str, fp: str, ua: str,
           country: str = "", details: str = "") -> None:
    db.add(FraudLog(link_id=link.id if link else None, user_id=link.user_id if link else None,
                    ip=ip, fp=fp[:64], ua=(ua or "")[:300], country=country, reason=reason,
                    details=details[:500]))
    if link is not None:
        db.execute(update(Link).where(Link.id == link.id).values(invalid_views=Link.invalid_views + 1))


def _day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def complete_view(db: Session, request: Request, s: SiteSettings, *, token: str, ip: str,
                  fp: str, client_fp: str | None, session_uid: int | None,
                  now: datetime | None = None) -> tuple[bool, str]:
    with _complete_lock:
        try:
            result = _complete_view(db, request, s, token=token, ip=ip, fp=fp, client_fp=client_fp,
                                    session_uid=session_uid, now=now or utcnow())
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise


def _complete_view(db, request, s, *, token, ip, fp, client_fp, session_uid, now):
    ua = request.headers.get("user-agent", "")[:300]
    payload = load_view_token(token or "")
    if not payload:
        _fraud(db, "invalid_token", link=None, ip=ip, fp=fp, ua=ua)
        return False, "invalid_token"
    link = db.get(Link, payload.get("l"))
    vt = db.get(ViewToken, payload.get("j"))
    if link is None or vt is None or vt.link_id != link.id:
        _fraud(db, "invalid_token", link=link, ip=ip, fp=fp, ua=ua)
        return False, "invalid_token"
    # one-time use: atomic flip used 0 -> 1
    res = db.execute(update(ViewToken).where(ViewToken.jti == vt.jti, ViewToken.used.is_(False))
                     .values(used=True))
    if res.rowcount != 1:
        _fraud(db, "token_reused", link=link, ip=ip, fp=fp, ua=ua)
        return False, "token_reused"

    def reject(reason: str, country: str = "", details: str = ""):
        _fraud(db, reason, link=link, ip=ip, fp=fp, ua=ua, country=country, details=details)
        return False, reason

    if not fp or vt.fp != fp:
        return reject("fp_mismatch")
    if s.require_same_ip and vt.ip != ip:
        return reject("ip_changed", details=f"issued to {vt.ip}")
    elapsed = (now - vt.issued_at).total_seconds()
    if elapsed < s.min_watch_seconds:
        return reject("too_fast", details=f"{elapsed:.1f}s < {s.min_watch_seconds}s")
    if is_bot_ua(ua):
        return reject("bot_ua")

    campaign = db.get(Campaign, link.campaign_id)
    owner = db.get(User, link.user_id)
    if campaign is None or not campaign.is_live(now):
        return reject("campaign_inactive")
    if owner is None or owner.is_banned:
        return reject("owner_banned")
    if session_uid and session_uid == owner.id:
        return reject("self_view")
    if s.block_owner_ip and owner.last_ip and owner.last_ip == ip:
        return reject("owner_ip")
    if owner.last_fp and owner.last_fp == fp:
        return reject("owner_device")
    if s.block_vpn:
        why = geo.vpn_suspicion(request, db, ip)
        if why:
            return reject("vpn_datacenter", details=why)

    window_start = now - timedelta(hours=max(1, s.unique_window_hours))
    fps = [fp] + ([client_fp] if client_fp else [])
    dup = db.query(View.id).filter(
        View.link_id == link.id, View.valid.is_(True), View.created_at >= window_start,
        or_(View.ip == ip, View.fp.in_(fps), and_(View.client_fp.isnot(None), View.client_fp.in_(fps))),
    ).first()
    if dup:
        return reject("duplicate")

    day = _day_start(now)
    link_today = db.query(func.count(View.id)).filter(
        View.link_id == link.id, View.valid.is_(True), View.created_at >= day).scalar()
    if link_today >= s.daily_cap_per_link:
        return reject("link_daily_cap")
    ip_today = db.query(func.count(View.id)).filter(
        View.ip == ip, View.valid.is_(True), View.created_at >= day).scalar()
    if ip_today >= s.daily_cap_per_ip:
        return reject("ip_daily_cap")

    country = geo.detect_country(request, db, ip)
    tier = tier_for_country(db, country)
    earn = per_view(campaign_rate(campaign, tier))

    # Atomic budget reservation
    conds = [Campaign.id == campaign.id]
    if campaign.max_views:
        conds.append(Campaign.views_count < campaign.max_views)
    if campaign.budget_micro:
        conds.append(Campaign.spent_micro + earn <= campaign.budget_micro)
    res = db.execute(update(Campaign).where(*conds).values(
        views_count=Campaign.views_count + 1, spent_micro=Campaign.spent_micro + earn))
    if res.rowcount != 1:
        return reject("budget_exhausted", country=country)

    ref_amt = 0
    referrer_id = owner.referrer_id
    if referrer_id:
        ref_amt = percent_of(earn, s.referral_percent)
    view = View(link_id=link.id, user_id=owner.id, campaign_id=campaign.id, ip=ip, fp=fp,
                client_fp=(client_fp or None), ua=ua, country=country, tier=tier.id,
                earned_micro=earn, referrer_id=referrer_id if ref_amt else None,
                ref_earned_micro=ref_amt, watch_seconds=int(elapsed), valid=True, created_at=now)
    db.add(view)
    db.flush()
    db.execute(update(Link).where(Link.id == link.id).values(
        views=Link.views + 1, earned_micro=Link.earned_micro + earn))
    if earn:
        credit(db, owner.id, earn, "view", ref_id=view.id, note=f"View on {link.code}", earned=True)
    if ref_amt:
        credit(db, referrer_id, ref_amt, "referral", ref_id=view.id,
               note=f"Referral {s.referral_percent}% from user #{owner.id}", referral=True)
    return True, "ok"


def invalidate_view(db: Session, view_id: int, admin_id: int | None, reason: str = "") -> bool:
    """Admin deducts an already-credited view (reverses owner + referral earnings). Caller commits."""
    view = db.get(View, view_id)
    if view is None:
        return False
    res = db.execute(update(View).where(View.id == view_id, View.valid.is_(True))
                     .values(valid=False, invalidated_at=utcnow()))
    if res.rowcount != 1:
        return False
    db.execute(update(Link).where(Link.id == view.link_id).values(
        views=Link.views - 1, invalid_views=Link.invalid_views + 1,
        earned_micro=Link.earned_micro - view.earned_micro))
    db.execute(update(Campaign).where(Campaign.id == view.campaign_id).values(
        views_count=Campaign.views_count - 1, spent_micro=Campaign.spent_micro - view.earned_micro))
    note = f"Invalid view #{view.id}" + (f": {reason}" if reason else "")
    if view.earned_micro:
        credit(db, view.user_id, -view.earned_micro, "fraud_deduct", ref_id=view.id, note=note,
               admin_id=admin_id, earned=True)
    if view.referrer_id and view.ref_earned_micro:
        credit(db, view.referrer_id, -view.ref_earned_micro, "fraud_deduct", ref_id=view.id,
               note=note + " (referral)", admin_id=admin_id, referral=True)
    db.add(FraudLog(link_id=view.link_id, user_id=view.user_id, ip=view.ip, fp=view.fp, ua=view.ua,
                    country=view.country, reason="admin_invalidated", details=reason[:500]))
    return True
