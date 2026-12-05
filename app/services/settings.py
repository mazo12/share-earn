"""Key/value site settings with typed accessors and defaults."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from ..models import Setting

# key: (default, type)  type in: str, int, bool, money(micro int stored as int string), decimal
DEFAULTS: dict[str, tuple[str, str]] = {
    "site_name": ("ShareEarn", "str"),
    "logo_url": ("", "str"),
    "min_withdraw_micro": ("5000000", "int"),          # $5.00
    "referral_percent": ("10", "decimal"),
    "min_watch_seconds": ("15", "int"),
    "daily_cap_per_link": ("1000", "int"),             # valid views / link / day
    "daily_cap_per_ip": ("20", "int"),                 # valid views / IP / day (all links)
    "unique_window_hours": ("24", "int"),
    "maintenance": ("0", "bool"),
    "registration_open": ("1", "bool"),
    "languages": ("ar,en", "str"),
    "default_lang": ("ar", "str"),
    "support_telegram": ("", "str"),
    "support_email": ("", "str"),
    "announcement_ar": ("", "str"),
    "announcement_en": ("", "str"),
    "block_vpn": ("0", "bool"),
    "require_same_ip": ("1", "bool"),
    "block_owner_ip": ("1", "bool"),
    "withdraw_methods": ("USDT_TRC20,TON", "str"),
    "tg_bot_username": ("", "str"),
    "tg_app_short_name": ("", "str"),
}


class SiteSettings:
    def __init__(self, raw: dict[str, str]):
        self.raw = raw

    def get(self, key: str):
        default, typ = DEFAULTS.get(key, ("", "str"))
        val = self.raw.get(key, default)
        if typ == "int":
            try:
                return int(val)
            except (TypeError, ValueError):
                return int(default)
        if typ == "bool":
            return str(val).strip().lower() in ("1", "true", "yes", "on")
        if typ == "decimal":
            try:
                return Decimal(str(val))
            except InvalidOperation:
                return Decimal(default)
        return val or ""

    def __getattr__(self, key: str):
        if key in DEFAULTS:
            return self.get(key)
        raise AttributeError(key)

    @property
    def language_list(self) -> list[str]:
        langs = [x.strip() for x in self.get("languages").split(",") if x.strip() in ("ar", "en")]
        return langs or ["ar"]

    @property
    def method_list(self) -> list[str]:
        ms = [x.strip() for x in self.get("withdraw_methods").split(",")]
        return [m for m in ms if m in ("USDT_TRC20", "TON")] or ["USDT_TRC20"]


def load_settings(db: Session) -> SiteSettings:
    rows = db.query(Setting).all()
    return SiteSettings({r.key: r.value for r in rows})


def set_setting(db: Session, key: str, value) -> None:
    if isinstance(value, bool):
        value = "1" if value else "0"
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=str(value)))
    else:
        row.value = str(value)
