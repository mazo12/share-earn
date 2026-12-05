from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Tier, User, Withdrawal
from ..services.settings import SiteSettings
from ..web import current_user, get_settings, render

router = APIRouter()


def mask_name(name: str) -> str:
    name = name or "user"
    if len(name) <= 2:
        return name[0] + "*"
    return name[:2] + "*" * min(4, len(name) - 2) + name[-1]


@router.get("/")
def landing(request: Request, ref: str = "", db: Session = Depends(get_db),
            s: SiteSettings = Depends(get_settings), user: User | None = Depends(current_user)):
    if ref and not user and db.query(User.id).filter(User.ref_code == ref.removeprefix("ref_")).first():
        request.session["ref"] = ref.removeprefix("ref_")
    tiers = db.query(Tier).order_by(Tier.id).all()
    recent = (db.query(Withdrawal).filter(Withdrawal.status == "approved")
              .order_by(Withdrawal.processed_at.desc()).limit(10).all())
    proofs = [{"name": mask_name(w.user.display_name if w.user else "user"),
               "amount": w.amount_micro, "method": w.method, "at": w.processed_at} for w in recent]
    return render(request, "landing.html", {"tiers": tiers, "proofs": proofs}, s=s, user=user)


@router.get("/lang/{code}")
def set_lang(code: str, request: Request, next: str = "/"):
    if code in ("ar", "en"):
        request.session["lang"] = code
    if not next.startswith("/") or next.startswith("//"):
        next = "/"
    resp = RedirectResponse(next, status_code=303)
    if code in ("ar", "en"):
        resp.set_cookie("lang", code, max_age=365 * 86400, samesite="lax")
    return resp


@router.get("/r/{code}")
def referral(code: str, request: Request, db: Session = Depends(get_db)):
    ref = db.query(User).filter(User.ref_code == code).first()
    resp = RedirectResponse("/signup", status_code=303)
    if ref:
        request.session["ref"] = code
        resp.set_cookie("ref", code, max_age=30 * 86400, samesite="lax", httponly=True)
    return resp
