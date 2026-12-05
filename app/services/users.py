from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import User
from ..security import random_code


def unique_ref_code(db: Session) -> str:
    while True:
        code = random_code(8)
        if not db.query(User.id).filter(User.ref_code == code).first():
            return code


def resolve_referrer(db: Session, code: str | None) -> User | None:
    if not code:
        return None
    code = code.strip()
    for prefix in ("ref_", "r_", "ref-"):
        if code.startswith(prefix):
            code = code[len(prefix):]
    if not code:
        return None
    ref = db.query(User).filter(User.ref_code == code).first()
    if ref and not ref.is_banned:
        return ref
    return None


def create_user(db: Session, *, email: str | None = None, password_hash: str | None = None,
                tg_id: int | None = None, tg_username: str | None = None, name: str = "",
                lang: str = "ar", ref_code: str | None = None, ip: str | None = None) -> User:
    referrer = resolve_referrer(db, ref_code)
    user = User(email=email, password_hash=password_hash, tg_id=tg_id, tg_username=tg_username,
                name=name[:120], lang=lang, ref_code=unique_ref_code(db),
                referrer_id=referrer.id if referrer else None, last_ip=ip)
    db.add(user)
    db.commit()
    return user
