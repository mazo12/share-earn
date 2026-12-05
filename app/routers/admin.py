from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ..config import config
from ..db import get_db, sum_int, utcnow
from ..models import (AdRevenue, AdSlot, Admin, AuditLog, Campaign, FraudLog, Link, MediaFile,
                      SupportMessage, Tier, Transaction, User, View, Withdrawal)
from ..money import MoneyError, to_micro
from ..security import hash_password, rate_limit, verify_password
from ..services import ledger
from ..services.settings import DEFAULTS, SiteSettings, set_setting
from ..services.views import invalidate_view
from ..web import current_admin, flash, get_settings, render, require_admin

router = APIRouter(prefix="/admin")

VIDEO_EXT = {".mp4", ".webm", ".m4v", ".mov"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
PAGE = 50


def audit(db: Session, admin: Admin | None, action: str, details: str = "") -> None:
    db.add(AuditLog(admin_id=admin.id if admin else None, action=action, details=details[:1000]))


def go(url: str):
    return RedirectResponse(url, status_code=303)


def A(request: Request, name: str, ctx: dict, s: SiteSettings, admin: Admin, status_code: int = 200):
    return render(request, name, ctx, s=s, admin=admin, status_code=status_code)


IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".webp": "image/webp", ".gif": "image/gif"}
EPHEMERAL_VIDEO_MSG = ("Video file upload is disabled on this host (STORAGE_EPHEMERAL=1: the disk is "
                       "wiped on every restart/deploy). Use a YouTube link, an external MP4 URL "
                       "(e.g. a CDN / object storage) or an embed.")


class UploadRejected(Exception):
    pass


async def save_upload(f: UploadFile | None, allowed: set[str]) -> str | None:
    """Video files -> local disk (VPS only). Returns /media/<name>."""
    if f is None or not f.filename:
        return None
    if config.STORAGE_EPHEMERAL:
        raise UploadRejected(EPHEMERAL_VIDEO_MSG)
    ext = Path(f.filename).suffix.lower()
    if ext not in allowed:
        raise HTTPException(400, f"File type {ext} not allowed")
    name = f"{utcnow():%Y%m%d}_{secrets.token_hex(8)}{ext}"
    dest = config.UPLOAD_DIR / name
    size, limit = 0, config.MAX_UPLOAD_MB * 1024 * 1024
    with dest.open("wb") as out:
        while chunk := await f.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "File too large")
            out.write(chunk)
    return f"/media/{name}"


async def save_image_db(db: Session, f: UploadFile | None) -> str | None:
    """Small images (logo / thumbnails) -> media_files table. Survives ephemeral disks.
    Returns /m/<key>."""
    if f is None or not f.filename:
        return None
    ext = Path(f.filename).suffix.lower()
    if ext not in IMAGE_TYPES:
        raise UploadRejected(f"Image type {ext or '?'} not allowed (jpg, png, webp, gif)")
    limit = config.MAX_IMAGE_KB * 1024
    data = await f.read(limit + 1)
    if len(data) > limit:
        raise UploadRejected(f"Image too large (max {config.MAX_IMAGE_KB} KB)")
    if not data:
        return None
    key = f"{secrets.token_hex(12)}{ext}"
    db.add(MediaFile(key=key, content_type=IMAGE_TYPES[ext], size=len(data), data=data))
    return f"/m/{key}"


def opt_money(v: str | None) -> int | None:
    v = (v or "").strip()
    if not v:
        return None
    m = to_micro(v)
    if m < 0:
        raise MoneyError("negative")
    return m


def opt_int(v: str | None) -> int | None:
    v = (v or "").strip()
    return int(v) if v else None


def parse_dt(v: str | None) -> datetime | None:
    v = (v or "").strip()
    if not v:
        return None
    for f in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v, f)
        except ValueError:
            pass
    raise ValueError("bad date")


# ------------------------------------------------------------------ auth

@router.get("/login")
def login_page(request: Request, s: SiteSettings = Depends(get_settings),
               admin: Admin | None = Depends(current_admin)):
    if admin:
        return go("/admin")
    return render(request, "admin/login.html", {"error": None}, s=s)


@router.post("/login", dependencies=[Depends(rate_limit("admin_login", 8, 300))])
def login_submit(request: Request, username: str = Form(...), password: str = Form(...),
                 db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings)):
    admin = db.query(Admin).filter(Admin.username == username.strip()).first()
    if not admin or not verify_password(password, admin.password_hash):
        return render(request, "admin/login.html", {"error": "Invalid username or password"}, s=s,
                      status_code=400)
    request.session["aid"] = admin.id
    audit(db, admin, "login")
    db.commit()
    return go("/admin")


@router.post("/logout")
def logout(request: Request):
    request.session.pop("aid", None)
    return go("/admin/login")


# ------------------------------------------------------------------ dashboard

@router.get("")
@router.get("/")
def dashboard(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
              admin: Admin = Depends(require_admin)):
    now = utcnow()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    q = db.query
    sum_ = sum_int
    stats = {
        "users": q(func.count(User.id)).scalar(),
        "users_today": q(func.count(User.id)).filter(User.created_at >= day0).scalar(),
        "views_today": q(func.count(View.id)).filter(View.valid.is_(True), View.created_at >= day0).scalar(),
        "views_total": q(func.count(View.id)).filter(View.valid.is_(True)).scalar(),
        "invalid_today": q(func.count(FraudLog.id)).filter(FraudLog.created_at >= day0).scalar(),
        "earned_today": q(sum_(Transaction.amount_micro)).filter(
            Transaction.kind.in_(["view", "referral"]), Transaction.created_at >= day0).scalar(),
        "credited_total": q(sum_(Transaction.amount_micro)).filter(
            Transaction.kind.in_(["view", "referral", "fraud_deduct", "admin_adjust"])).scalar(),
        "pending_count": q(func.count(Withdrawal.id)).filter(Withdrawal.status == "pending").scalar(),
        "pending_sum": q(sum_(Withdrawal.amount_micro)).filter(Withdrawal.status == "pending").scalar(),
        "paid_sum": q(sum_(Withdrawal.amount_micro)).filter(Withdrawal.status == "approved").scalar(),
        "balances_sum": q(sum_(User.balance_micro)).scalar(),
        "revenue_total": q(sum_(AdRevenue.amount_micro)).scalar(),
        "campaigns_active": q(func.count(Campaign.id)).filter(Campaign.active.is_(True)).scalar(),
        "open_tickets": q(func.count(SupportMessage.id)).filter(SupportMessage.status == "open").scalar(),
    }
    stats["liability"] = stats["balances_sum"] + stats["pending_sum"]
    stats["profit"] = stats["revenue_total"] - stats["credited_total"]
    top_links = q(Link).order_by(Link.views.desc()).limit(10).all()
    return A(request, "admin/dashboard.html", {"st": stats, "top_links": top_links}, s, admin)


# ------------------------------------------------------------------ campaigns

@router.get("/campaigns")
def campaigns(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
              admin: Admin = Depends(require_admin)):
    items = db.query(Campaign).order_by(Campaign.id.desc()).all()
    return A(request, "admin/campaigns.html", {"items": items}, s, admin)


@router.get("/campaigns/new")
def campaign_new(request: Request, s: SiteSettings = Depends(get_settings),
                 admin: Admin = Depends(require_admin)):
    return A(request, "admin/campaign_form.html", {"c": None, "error": None}, s, admin)


@router.get("/campaigns/{cid}")
def campaign_edit(cid: int, request: Request, db: Session = Depends(get_db),
                  s: SiteSettings = Depends(get_settings), admin: Admin = Depends(require_admin)):
    c = db.get(Campaign, cid)
    if not c:
        raise HTTPException(404)
    return A(request, "admin/campaign_form.html", {"c": c, "error": None}, s, admin)


@router.post("/campaigns/{cid}")
@router.post("/campaigns/new")
async def campaign_save(request: Request, cid: int | None = None, title: str = Form(...),
                        description: str = Form(""), video_type: str = Form("youtube"),
                        video_url: str = Form(""), thumbnail_url: str = Form(""),
                        active: str | None = Form(None), rate_t1: str = Form(""), rate_t2: str = Form(""),
                        rate_t3: str = Form(""), max_views: str = Form(""), budget: str = Form(""),
                        expires_at: str = Form(""), video_file: UploadFile | None = File(None),
                        thumbnail_file: UploadFile | None = File(None),
                        db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
                        admin: Admin = Depends(require_admin)):
    c = db.get(Campaign, cid) if cid else Campaign()
    if cid and c is None:
        raise HTTPException(404)
    if video_type not in ("upload", "mp4", "youtube", "embed"):
        video_type = "youtube"
    try:
        c.rate_t1_micro, c.rate_t2_micro, c.rate_t3_micro = opt_money(rate_t1), opt_money(rate_t2), opt_money(rate_t3)
        c.budget_micro = opt_money(budget)
        c.max_views = opt_int(max_views)
        c.expires_at = parse_dt(expires_at)
    except (MoneyError, ValueError):
        return A(request, "admin/campaign_form.html", {"c": c if cid else None,
                                                        "error": "Invalid number or date"}, s, admin, 400)
    c.title = title.strip()[:200] or "Untitled"
    c.description = description.strip()
    c.video_type = video_type
    c.active = active is not None
    try:
        up = await save_upload(video_file, VIDEO_EXT)
        th = await save_image_db(db, thumbnail_file)
    except UploadRejected as e:
        db.rollback()
        return A(request, "admin/campaign_form.html", {"c": c if cid else None, "error": str(e)},
                 s, admin, 400)
    if up:
        c.video_type, c.video_url = "upload", up
    elif video_type != "upload" or video_url.strip():
        c.video_url = video_url.strip()
    if c.video_type == "upload" and config.STORAGE_EPHEMERAL and not up:
        # an "uploaded file" campaign can't work here: the file would vanish on restart
        ext_url = (c.video_url or "").startswith(("http://", "https://"))
        c.video_type = "mp4" if ext_url else c.video_type
        if not ext_url:
            db.rollback()
            return A(request, "admin/campaign_form.html", {"c": c if cid else None,
                                                            "error": EPHEMERAL_VIDEO_MSG}, s, admin, 400)
    if th:
        c.thumbnail_url = th
    elif thumbnail_url.strip() or not cid:
        c.thumbnail_url = thumbnail_url.strip()
    if not c.video_url:
        return A(request, "admin/campaign_form.html", {"c": c if cid else None,
                                                        "error": "Video URL or upload is required"},
                 s, admin, 400)
    if not cid:
        db.add(c)
    db.flush()
    audit(db, admin, "campaign_save", f"#{c.id} {c.title}")
    db.commit()
    flash(request, "Campaign saved")
    return go("/admin/campaigns")


@router.post("/campaigns/{cid}/toggle")
def campaign_toggle(cid: int, request: Request, db: Session = Depends(get_db),
                    admin: Admin = Depends(require_admin)):
    c = db.get(Campaign, cid)
    if c:
        c.active = not c.active
        audit(db, admin, "campaign_toggle", f"#{cid} -> {c.active}")
        db.commit()
    return go("/admin/campaigns")


@router.post("/campaigns/{cid}/delete")
def campaign_delete(cid: int, request: Request, db: Session = Depends(get_db),
                    admin: Admin = Depends(require_admin)):
    c = db.get(Campaign, cid)
    if c:
        if db.query(Link.id).filter(Link.campaign_id == cid).first():
            c.active = False
            flash(request, "Campaign has share links/views, so it was deactivated instead of deleted.", "err")
        else:
            db.delete(c)
            flash(request, "Campaign deleted")
        audit(db, admin, "campaign_delete", f"#{cid}")
        db.commit()
    return go("/admin/campaigns")


# ------------------------------------------------------------------ tiers

@router.get("/tiers")
def tiers(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
          admin: Admin = Depends(require_admin)):
    return A(request, "admin/tiers.html", {"tiers": db.query(Tier).order_by(Tier.id).all()}, s, admin)


@router.post("/tiers")
async def tiers_save(request: Request, db: Session = Depends(get_db),
                     admin: Admin = Depends(require_admin)):
    form = await request.form()
    try:
        for t in db.query(Tier).all():
            rate = to_micro(str(form.get(f"rate_{t.id}", "")))
            if rate < 0:
                raise MoneyError("negative")
            codes = [c.strip().upper() for c in str(form.get(f"countries_{t.id}", "")).replace("\n", ",").split(",")]
            t.countries = ",".join(sorted({c for c in codes if len(c) == 2 and c.isalpha()}))
            t.rate_micro = rate
            t.name = str(form.get(f"name_{t.id}", t.name))[:32] or t.name
    except MoneyError:
        db.rollback()
        flash(request, "Invalid rate", "err")
        return go("/admin/tiers")
    audit(db, admin, "tiers_save")
    db.commit()
    flash(request, "Tiers saved")
    return go("/admin/tiers")


# ------------------------------------------------------------------ ads

@router.get("/ads")
def ads(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
        admin: Admin = Depends(require_admin)):
    slots = db.query(AdSlot).order_by(AdSlot.key).all()
    return A(request, "admin/ads.html", {"slots": slots}, s, admin)


@router.post("/ads")
async def ads_save(request: Request, db: Session = Depends(get_db), admin: Admin = Depends(require_admin)):
    form = await request.form()
    for slot in db.query(AdSlot).all():
        slot.html = str(form.get(f"html_{slot.key}", ""))
        slot.enabled = form.get(f"enabled_{slot.key}") is not None
    audit(db, admin, "ads_save")
    db.commit()
    flash(request, "Ad slots saved")
    return go("/admin/ads")


# ------------------------------------------------------------------ users

@router.get("/users")
def users(request: Request, q: str = "", page: int = 1, db: Session = Depends(get_db),
          s: SiteSettings = Depends(get_settings), admin: Admin = Depends(require_admin)):
    query = db.query(User)
    if q.strip():
        like = f"%{q.strip()}%"
        conds = [User.email.ilike(like), User.name.ilike(like), User.tg_username.ilike(like),
                 User.ref_code == q.strip(), User.last_ip == q.strip()]
        if q.strip().isdigit():
            conds += [User.id == int(q.strip()), User.tg_id == int(q.strip())]
        query = query.filter(or_(*conds))
    page = max(1, page)
    total = query.count()
    items = query.order_by(User.id.desc()).offset((page - 1) * PAGE).limit(PAGE).all()
    return A(request, "admin/users.html", {"items": items, "q": q, "page": page, "total": total,
                                           "pages": max(1, (total + PAGE - 1) // PAGE)}, s, admin)


@router.get("/users/{uid}")
def user_detail(uid: int, request: Request, db: Session = Depends(get_db),
                s: SiteSettings = Depends(get_settings), admin: Admin = Depends(require_admin)):
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404)
    ctx = {
        "u": u,
        "links": db.query(Link).filter(Link.user_id == uid).order_by(Link.id.desc()).all(),
        "invitees": db.query(User).filter(User.referrer_id == uid).order_by(User.id.desc()).limit(200).all(),
        "txs": db.query(Transaction).filter(Transaction.user_id == uid).order_by(Transaction.id.desc()).limit(100).all(),
        "withdrawals": db.query(Withdrawal).filter(Withdrawal.user_id == uid).order_by(Withdrawal.id.desc()).all(),
        "frauds": db.query(FraudLog).filter(FraudLog.user_id == uid).order_by(FraudLog.id.desc()).limit(50).all(),
    }
    return A(request, "admin/user_detail.html", ctx, s, admin)


@router.post("/users/{uid}/ban")
def user_ban(uid: int, request: Request, reason: str = Form(""), db: Session = Depends(get_db),
             admin: Admin = Depends(require_admin)):
    u = db.get(User, uid)
    if u:
        u.is_banned, u.ban_reason = True, reason[:255]
        u.session_version += 1
        audit(db, admin, "user_ban", f"#{uid} {reason}")
        db.commit()
    return go(f"/admin/users/{uid}")


@router.post("/users/{uid}/unban")
def user_unban(uid: int, request: Request, db: Session = Depends(get_db),
               admin: Admin = Depends(require_admin)):
    u = db.get(User, uid)
    if u:
        u.is_banned, u.ban_reason = False, None
        audit(db, admin, "user_unban", f"#{uid}")
        db.commit()
    return go(f"/admin/users/{uid}")


@router.post("/users/{uid}/balance")
def user_balance(uid: int, request: Request, delta: str = Form(...), reason: str = Form(...),
                 db: Session = Depends(get_db), admin: Admin = Depends(require_admin)):
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404)
    sign = -1 if delta.strip().startswith("-") else 1
    try:
        amt = to_micro(delta.strip().lstrip("+-"))
    except MoneyError:
        flash(request, "Invalid amount", "err")
        return go(f"/admin/users/{uid}")
    if not reason.strip():
        flash(request, "A reason is required", "err")
        return go(f"/admin/users/{uid}")
    if amt:
        ledger.credit(db, uid, sign * amt, "admin_adjust", note=reason.strip(), admin_id=admin.id)
        audit(db, admin, "balance_adjust", f"#{uid} {sign * amt} micro: {reason.strip()}")
        db.commit()
        flash(request, "Balance updated")
    return go(f"/admin/users/{uid}")


# ------------------------------------------------------------------ withdrawals

@router.get("/withdrawals")
def withdrawals(request: Request, status: str = "pending", db: Session = Depends(get_db),
                s: SiteSettings = Depends(get_settings), admin: Admin = Depends(require_admin)):
    q = db.query(Withdrawal)
    if status in ("pending", "approved", "rejected"):
        q = q.filter(Withdrawal.status == status)
    items = q.order_by(Withdrawal.id.desc()).limit(300).all()
    return A(request, "admin/withdrawals.html", {"items": items, "status": status}, s, admin)


@router.post("/withdrawals/{wid}/approve")
def withdrawal_approve(wid: int, request: Request, tx_hash: str = Form(...), note: str = Form(""),
                       db: Session = Depends(get_db), admin: Admin = Depends(require_admin)):
    if not tx_hash.strip():
        flash(request, "Tx hash required", "err")
        return go("/admin/withdrawals")
    if ledger.approve_withdrawal(db, wid, admin.id, tx_hash.strip(), note):
        audit(db, admin, "withdrawal_approve", f"#{wid} {tx_hash.strip()}")
        db.commit()
        flash(request, f"Withdrawal #{wid} approved")
    else:
        db.rollback()
        flash(request, f"Withdrawal #{wid} is not pending", "err")
    return go("/admin/withdrawals")


@router.post("/withdrawals/{wid}/reject")
def withdrawal_reject(wid: int, request: Request, note: str = Form(""), db: Session = Depends(get_db),
                      admin: Admin = Depends(require_admin)):
    if ledger.reject_withdrawal(db, wid, admin.id, note):
        audit(db, admin, "withdrawal_reject", f"#{wid} {note}")
        db.commit()
        flash(request, f"Withdrawal #{wid} rejected and refunded")
    else:
        db.rollback()
        flash(request, f"Withdrawal #{wid} is not pending", "err")
    return go("/admin/withdrawals")


# ------------------------------------------------------------------ settings

SETTING_KEYS = [k for k in DEFAULTS if k != "min_withdraw_micro"]


@router.get("/settings")
def settings_page(request: Request, s: SiteSettings = Depends(get_settings),
                  admin: Admin = Depends(require_admin)):
    return A(request, "admin/settings.html", {"defaults": DEFAULTS}, s, admin)


@router.post("/settings")
async def settings_save(request: Request, db: Session = Depends(get_db),
                        admin: Admin = Depends(require_admin)):
    form = await request.form()
    try:
        mw = to_micro(str(form.get("min_withdraw", "5")))
        if mw <= 0:
            raise MoneyError("min")
        pct = to_micro(str(form.get("referral_percent", "10")))
        if not 0 <= pct <= 100 * 1_000_000:
            raise MoneyError("pct")
        for k in ("min_watch_seconds", "daily_cap_per_link", "daily_cap_per_ip", "unique_window_hours"):
            if int(str(form.get(k, "0"))) < 0:
                raise ValueError(k)
    except (MoneyError, ValueError):
        flash(request, "Invalid numeric value", "err")
        return go("/admin/settings")
    logo = form.get("logo_file")
    logo_url = None
    if logo is not None and hasattr(logo, "filename") and logo.filename:
        try:
            logo_url = await save_image_db(db, logo)
        except UploadRejected as e:
            db.rollback()
            flash(request, str(e), "err")
            return go("/admin/settings")
    set_setting(db, "min_withdraw_micro", mw)
    for key in SETTING_KEYS:
        typ = DEFAULTS[key][1]
        if typ == "bool":
            set_setting(db, key, form.get(key) is not None)
        elif key == "languages":
            langs = [x for x in ("ar", "en") if form.get(f"lang_{x}") is not None] or ["ar"]
            set_setting(db, key, ",".join(langs))
        elif key == "withdraw_methods":
            ms = [x for x in ("USDT_TRC20", "TON") if form.get(f"method_{x}") is not None] or ["USDT_TRC20"]
            set_setting(db, key, ",".join(ms))
        elif key in form:
            val = str(form.get(key, "")).strip()
            if typ == "int":
                val = str(int(val or DEFAULTS[key][0]))
            set_setting(db, key, val)
    if logo_url:
        set_setting(db, "logo_url", logo_url)
    elif form.get("logo_remove") is not None:
        set_setting(db, "logo_url", "")
    audit(db, admin, "settings_save")
    db.commit()
    flash(request, "Settings saved")
    return go("/admin/settings")


# ------------------------------------------------------------------ fraud / views

@router.get("/fraud")
def fraud(request: Request, reason: str = "", page: int = 1, db: Session = Depends(get_db),
          s: SiteSettings = Depends(get_settings), admin: Admin = Depends(require_admin)):
    q = db.query(FraudLog)
    if reason:
        q = q.filter(FraudLog.reason == reason)
    page = max(1, page)
    items = q.order_by(FraudLog.id.desc()).offset((page - 1) * PAGE).limit(PAGE).all()
    reasons = db.query(FraudLog.reason, func.count(FraudLog.id)).group_by(FraudLog.reason).all()
    return A(request, "admin/fraud.html", {"items": items, "reason": reason, "reasons": reasons,
                                           "page": page}, s, admin)


@router.get("/views")
def views(request: Request, link: str = "", ip: str = "", user_id: str = "", page: int = 1,
          db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
          admin: Admin = Depends(require_admin)):
    q = db.query(View)
    if link.strip():
        lk = db.query(Link).filter(Link.code == link.strip()).first()
        q = q.filter(View.link_id == (lk.id if lk else -1))
    if ip.strip():
        q = q.filter(View.ip == ip.strip())
    if user_id.strip().isdigit():
        q = q.filter(View.user_id == int(user_id))
    page = max(1, page)
    items = q.order_by(View.id.desc()).offset((page - 1) * PAGE).limit(PAGE).all()
    return A(request, "admin/views.html", {"items": items, "link": link, "ip": ip, "user_id": user_id,
                                           "page": page}, s, admin)


@router.post("/views/{vid}/invalidate")
def view_invalidate(vid: int, request: Request, reason: str = Form(""), db: Session = Depends(get_db),
                    admin: Admin = Depends(require_admin)):
    if invalidate_view(db, vid, admin.id, reason or "admin"):
        audit(db, admin, "view_invalidate", f"#{vid} {reason}")
        db.commit()
        flash(request, f"View #{vid} invalidated and earnings deducted")
    else:
        flash(request, "View not found or already invalid", "err")
    return go("/admin/views")


@router.post("/views/invalidate-ip")
def view_invalidate_ip(request: Request, ip: str = Form(...), hours: int = Form(24),
                       reason: str = Form(""), db: Session = Depends(get_db),
                       admin: Admin = Depends(require_admin)):
    since = utcnow() - timedelta(hours=max(1, min(hours, 24 * 90)))
    ids = [v.id for v in db.query(View.id).filter(View.ip == ip.strip(), View.valid.is_(True),
                                                  View.created_at >= since).all()]
    n = sum(1 for vid in ids if invalidate_view(db, vid, admin.id, reason or f"bulk ip {ip}"))
    audit(db, admin, "view_invalidate_ip", f"{ip} {n} views")
    db.commit()
    flash(request, f"{n} views from {ip} invalidated")
    return go(f"/admin/views?ip={ip.strip()}")


# ------------------------------------------------------------------ support

@router.get("/support")
def support(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
            admin: Admin = Depends(require_admin)):
    items = db.query(SupportMessage).order_by(SupportMessage.status.desc(), SupportMessage.id.desc()).limit(200).all()
    return A(request, "admin/support.html", {"items": items}, s, admin)


@router.post("/support/{mid}/reply")
def support_reply(mid: int, request: Request, reply: str = Form(...), db: Session = Depends(get_db),
                  admin: Admin = Depends(require_admin)):
    m = db.get(SupportMessage, mid)
    if m:
        m.reply, m.status, m.replied_at = reply.strip()[:5000], "answered", utcnow()
        db.commit()
    return go("/admin/support")


# ------------------------------------------------------------------ revenue

@router.get("/revenue")
def revenue(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
            admin: Admin = Depends(require_admin)):
    items = db.query(AdRevenue).order_by(AdRevenue.day.desc(), AdRevenue.id.desc()).limit(365).all()
    return A(request, "admin/revenue.html", {"items": items}, s, admin)


@router.post("/revenue")
def revenue_add(request: Request, day: str = Form(...), amount: str = Form(...), network: str = Form(""),
                note: str = Form(""), db: Session = Depends(get_db), admin: Admin = Depends(require_admin)):
    try:
        datetime.strptime(day, "%Y-%m-%d")
        amt = to_micro(amount)
    except (ValueError, MoneyError):
        flash(request, "Invalid date or amount", "err")
        return go("/admin/revenue")
    db.add(AdRevenue(day=day, amount_micro=amt, network=network[:64], note=note[:300]))
    audit(db, admin, "revenue_add", f"{day} {amt}")
    db.commit()
    return go("/admin/revenue")


@router.post("/revenue/{rid}/delete")
def revenue_delete(rid: int, request: Request, db: Session = Depends(get_db),
                   admin: Admin = Depends(require_admin)):
    r = db.get(AdRevenue, rid)
    if r:
        db.delete(r)
        audit(db, admin, "revenue_delete", f"#{rid}")
        db.commit()
    return go("/admin/revenue")


# ------------------------------------------------------------------ admins / password / audit

@router.get("/password")
def password_page(request: Request, s: SiteSettings = Depends(get_settings),
                  admin: Admin = Depends(require_admin)):
    return A(request, "admin/password.html", {}, s, admin)


@router.post("/password")
def password_save(request: Request, current_password: str = Form(...), new_password: str = Form(...),
                  db: Session = Depends(get_db), admin: Admin = Depends(require_admin)):
    if not verify_password(current_password, admin.password_hash):
        flash(request, "Current password is wrong", "err")
    elif len(new_password) < 10:
        flash(request, "New password must be at least 10 characters", "err")
    else:
        admin.password_hash = hash_password(new_password)
        audit(db, admin, "password_change")
        db.commit()
        flash(request, "Password changed")
    return go("/admin/password")


@router.get("/admins")
def admins(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
           admin: Admin = Depends(require_admin)):
    return A(request, "admin/admins.html", {"items": db.query(Admin).order_by(Admin.id).all()}, s, admin)


@router.post("/admins")
def admins_add(request: Request, username: str = Form(...), password: str = Form(...),
               is_super: str | None = Form(None), db: Session = Depends(get_db),
               admin: Admin = Depends(require_admin)):
    if not admin.is_super:
        raise HTTPException(403, "Only super admins can manage admins")
    username = username.strip()
    if not username or len(password) < 10:
        flash(request, "Username required and password must be at least 10 characters", "err")
    elif db.query(Admin.id).filter(Admin.username == username).first():
        flash(request, "Username exists", "err")
    else:
        db.add(Admin(username=username[:64], password_hash=hash_password(password), is_super=is_super is not None))
        audit(db, admin, "admin_add", username)
        db.commit()
        flash(request, "Admin added")
    return go("/admin/admins")


@router.post("/admins/{aid}/delete")
def admins_delete(aid: int, request: Request, db: Session = Depends(get_db),
                  admin: Admin = Depends(require_admin)):
    if not admin.is_super:
        raise HTTPException(403, "Only super admins can manage admins")
    if aid == admin.id:
        flash(request, "You cannot delete yourself", "err")
        return go("/admin/admins")
    target = db.get(Admin, aid)
    if target:
        db.delete(target)
        audit(db, admin, "admin_delete", target.username)
        db.commit()
    return go("/admin/admins")


@router.get("/audit")
def audit_page(request: Request, db: Session = Depends(get_db), s: SiteSettings = Depends(get_settings),
               admin: Admin = Depends(require_admin)):
    items = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(300).all()
    names = {a.id: a.username for a in db.query(Admin).all()}
    return A(request, "admin/audit.html", {"items": items, "names": names}, s, admin)


# ------------------------------------------------------------------ diagnostics

@router.get("/debug/request")
def debug_request(request: Request, db: Session = Depends(get_db),
                  admin: Admin = Depends(require_admin)):
    """What the app sees behind the proxy (Render/Cloudflare/nginx): IP, country, scheme."""
    from fastapi.responses import JSONResponse

    from ..security import client_ip
    from ..services import geo
    from .. import telegram_bot
    ip = client_ip(request)
    keep = ("x-forwarded-for", "x-forwarded-proto", "x-real-ip", "cf-connecting-ip", "true-client-ip",
            "cf-ipcountry", "cf-visitor", "via", "forwarded", "host", "user-agent")
    return JSONResponse({
        "client_ip": ip, "country": geo.detect_country(request, db, ip),
        "vpn_suspicion": geo.vpn_suspicion(request, db, ip), "scheme": request.url.scheme,
        "headers": {k: v for k, v in request.headers.items() if k.lower() in keep},
        "config": {"TRUST_PROXY_HEADERS": config.TRUST_PROXY_HEADERS,
                   "TRUST_CLOUDFLARE": config.TRUST_CLOUDFLARE,
                   "SESSION_HTTPS_ONLY": config.SESSION_HTTPS_ONLY,
                   "SESSION_SAMESITE": config.SESSION_SAMESITE,
                   "STORAGE_EPHEMERAL": config.STORAGE_EPHEMERAL,
                   "BOT_MODE": config.BOT_MODE, "webhook_enabled": telegram_bot.webhook_enabled(),
                   "database": "postgresql" if config.IS_POSTGRES else ("sqlite" if config.IS_SQLITE else "other")},
    })
