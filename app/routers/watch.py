from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..config import config
from ..db import get_db, utcnow
from ..models import AdSlot, Campaign, Link, User
from ..security import client_ip, limiter, rate_limit
from ..services import views as view_service
from ..services.settings import SiteSettings
from ..web import FP_COOKIE, current_user, get_settings, render

router = APIRouter()

YT_RE = re.compile(r"(?:youtu\.be/|youtube(?:-nocookie)?\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|live/))"
                   r"([A-Za-z0-9_-]{11})")
FP_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def youtube_id(url: str) -> str | None:
    m = YT_RE.search(url or "")
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url or ""):
        return url
    return None


def _fp_from_request(request: Request) -> tuple[str, bool]:
    fp = request.cookies.get(FP_COOKIE, "")
    if FP_RE.match(fp):
        return fp, False
    return secrets.token_urlsafe(18), True


@router.get("/v/{code}")
def watch(code: str, request: Request, db: Session = Depends(get_db),
          s: SiteSettings = Depends(get_settings), user: User | None = Depends(current_user)):
    link = db.query(Link).filter(Link.code == code).first()
    camp = db.get(Campaign, link.campaign_id) if link else None
    fp, new_fp = _fp_from_request(request)
    if link is None or camp is None:
        resp = render(request, "watch.html", {"camp": None}, s=s, user=user, status_code=404)
    else:
        ip = client_ip(request)
        token = None
        live = camp.is_live(utcnow())
        allowed = (not config.RATE_LIMIT) or limiter.hit(f"vtok:{ip}", 60, 60)
        if live and allowed:
            token = view_service.issue_token(db, link, ip, fp)
        ads = {a.key: a.html for a in db.query(AdSlot).filter(AdSlot.enabled.is_(True)).all() if a.html.strip()}
        resp = render(request, "watch.html", {
            "camp": camp, "link": link, "token": token, "live": live, "ads": ads,
            "yt_id": youtube_id(camp.video_url) if camp.video_type == "youtube" else None,
            "min_seconds": s.min_watch_seconds,
        }, s=s, user=user)
    if new_fp:
        resp.set_cookie(FP_COOKIE, fp, max_age=365 * 86400, httponly=True,
                        samesite="none" if config.SESSION_SAMESITE == "none" else "lax",
                        secure=config.SESSION_SAMESITE == "none" or config.SESSION_HTTPS_ONLY)
    return resp


@router.post("/api/view/complete", dependencies=[Depends(rate_limit("vdone", 30, 60))])
def view_complete(request: Request, payload: dict = Body(...), db: Session = Depends(get_db),
                  s: SiteSettings = Depends(get_settings)):
    token = str(payload.get("token", ""))[:2000]
    cfp = str(payload.get("cfp", ""))[:64] or None
    if cfp and not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", cfp):
        cfp = None
    fp = request.cookies.get(FP_COOKIE, "")
    counted, _reason = view_service.complete_view(
        db, request, s, token=token, ip=client_ip(request), fp=fp, client_fp=cfp,
        session_uid=request.session.get("uid"))
    # The reason is deliberately not exposed to visitors (it lives in the admin fraud log).
    return JSONResponse({"ok": True, "counted": counted})
