"""Create tables and seed defaults (settings, tiers, ad slots, first admin)."""
from __future__ import annotations

import logging

from ..config import config
from ..db import Base, SessionLocal, engine
from ..models import AdSlot, Admin, Setting, Tier
from ..security import hash_password, random_password
from .settings import DEFAULTS

log = logging.getLogger("share_earn")

TIER1 = "US,GB,CA,AU,NZ,IE,DE,NL,BE,LU,CH,AT,NO,SE,DK,FI,IS"
TIER2 = "FR,IT,ES,PT,JP,KR,SG,HK,TW,AE,SA,QA,KW,BH,OM,IL,PL,CZ,EE,SI"
TIER3 = ""  # every country not listed in tier 1/2 falls into tier 3

# Defaults per spec ($30/$10/$5 per 1000). README recommends lowering to ~$3/$1.5/$0.5.
DEFAULT_TIERS = [
    (1, "Tier 1", TIER1, 30_000_000),
    (2, "Tier 2", TIER2, 10_000_000),
    (3, "Tier 3", TIER3, 5_000_000),
]

AD_SLOTS = ["head", "before_video", "after_video", "popunder", "tma"]

INITIAL_ADMIN_FILE = "initial_admin.txt"


def init_db(print_credentials: bool = True) -> str | None:
    """Create tables + seed. Returns generated admin password if one was created."""
    Base.metadata.create_all(engine)
    generated = None
    with SessionLocal() as db:
        existing = {s.key for s in db.query(Setting).all()}
        for k, (default, _t) in DEFAULTS.items():
            if k not in existing:
                db.add(Setting(key=k, value=default))
        for tid, name, countries, rate in DEFAULT_TIERS:
            if db.get(Tier, tid) is None:
                db.add(Tier(id=tid, name=name, countries=countries, rate_micro=rate))
        for key in AD_SLOTS:
            if db.get(AdSlot, key) is None:
                db.add(AdSlot(key=key, html="", enabled=True))
        if db.query(Admin).count() == 0:
            # The admin (bcrypt hash) lives in the DB - that is the source of truth. A generated
            # password is shown once in the logs (Render: "Logs" tab) and, on a persistent disk
            # only, also written to data/initial_admin.txt.
            password = config.ADMIN_PASSWORD or random_password(16)
            if not config.ADMIN_PASSWORD:
                generated = password
            db.add(Admin(username=config.ADMIN_USERNAME, password_hash=hash_password(password),
                         is_super=True))
            if generated:
                saved_to = ""
                if not config.STORAGE_EPHEMERAL:
                    try:
                        path = config.DATA_DIR / INITIAL_ADMIN_FILE
                        path.write_text(
                            "Initial admin credentials (generated on first start).\n"
                            f"username: {config.ADMIN_USERNAME}\npassword: {generated}\n"
                            "CHANGE THIS PASSWORD at /admin/password and then delete this file.\n",
                            encoding="utf-8",
                        )
                        path.chmod(0o600)
                        saved_to = f" (also saved to {path})"
                    except OSError:
                        pass
                if print_credentials:
                    msg = (f"\n{'=' * 60}\n  ADMIN CREATED  username: {config.ADMIN_USERNAME}"
                           f"  password: {generated}\n  Change it at /admin/password!{saved_to}\n"
                           f"{'=' * 60}\n")
                    print(msg, flush=True)
                    log.warning("Initial admin created: username=%s password=%s - change it now",
                                config.ADMIN_USERNAME, generated)
        db.commit()
    return generated
