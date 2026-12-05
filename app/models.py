"""Database models. All money columns are integer micro-dollars (1 USD = 1_000_000)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    tg_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    tg_username: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120), default="")
    lang: Mapped[str] = mapped_column(String(5), default="ar")
    balance_micro: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    total_earned_micro: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    ref_earned_micro: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    referrer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    ref_code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    ban_reason: Mapped[str | None] = mapped_column(String(255))
    last_ip: Mapped[str | None] = mapped_column(String(64))
    last_fp: Mapped[str | None] = mapped_column(String(64))
    payout_method: Mapped[str | None] = mapped_column(String(20))
    payout_address: Mapped[str | None] = mapped_column(String(128))
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    referrer = relationship("User", remote_side=[id])

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.tg_username:
            return "@" + self.tg_username
        if self.email:
            return self.email.split("@")[0]
        return f"user{self.id}"


class Admin(Base):
    __tablename__ = "admins"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_super: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Campaign(Base):
    __tablename__ = "campaigns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    # upload | mp4 | youtube | embed
    video_type: Mapped[str] = mapped_column(String(16), default="youtube")
    video_url: Mapped[str] = mapped_column(Text, default="")
    thumbnail_url: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    rate_t1_micro: Mapped[int | None] = mapped_column(BigInteger)  # per-1000 override
    rate_t2_micro: Mapped[int | None] = mapped_column(BigInteger)
    rate_t3_micro: Mapped[int | None] = mapped_column(BigInteger)
    max_views: Mapped[int | None] = mapped_column(Integer)  # budget in valid views
    budget_micro: Mapped[int | None] = mapped_column(BigInteger)  # budget in payout
    spent_micro: Mapped[int] = mapped_column(BigInteger, default=0)
    views_count: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    def is_live(self, now: datetime) -> bool:
        if not self.active:
            return False
        if self.expires_at and self.expires_at <= now:
            return False
        if self.max_views and self.views_count >= self.max_views:
            return False
        if self.budget_micro and self.spent_micro >= self.budget_micro:
            return False
        return True


class Link(Base):
    __tablename__ = "links"
    __table_args__ = (UniqueConstraint("user_id", "campaign_id", name="uq_link_user_campaign"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    invalid_views: Mapped[int] = mapped_column(Integer, default=0)
    earned_micro: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user = relationship("User")
    campaign = relationship("Campaign")


class View(Base):
    __tablename__ = "views"
    __table_args__ = (
        Index("ix_views_link_ip_time", "link_id", "ip", "created_at"),
        Index("ix_views_link_fp_time", "link_id", "fp", "created_at"),
        Index("ix_views_ip_time", "ip", "created_at"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    ip: Mapped[str] = mapped_column(String(64))
    fp: Mapped[str] = mapped_column(String(64))
    client_fp: Mapped[str | None] = mapped_column(String(64))
    ua: Mapped[str] = mapped_column(String(300), default="")
    country: Mapped[str] = mapped_column(String(4), default="")
    tier: Mapped[int] = mapped_column(Integer, default=3)
    earned_micro: Mapped[int] = mapped_column(BigInteger, default=0)
    referrer_id: Mapped[int | None] = mapped_column(Integer)
    ref_earned_micro: Mapped[int] = mapped_column(BigInteger, default=0)
    watch_seconds: Mapped[int] = mapped_column(Integer, default=0)
    valid: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    link = relationship("Link")


class ViewToken(Base):
    __tablename__ = "view_tokens"
    jti: Mapped[str] = mapped_column(String(48), primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id"), index=True)
    ip: Mapped[str] = mapped_column(String(64))
    fp: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class Transaction(Base):
    """Balance ledger. Every balance change writes one row."""
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount_micro: Mapped[int] = mapped_column(BigInteger)  # signed
    # view | referral | withdraw | refund | admin_adjust | fraud_deduct
    kind: Mapped[str] = mapped_column(String(20), index=True)
    ref_id: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String(500), default="")
    admin_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Withdrawal(Base):
    __tablename__ = "withdrawals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount_micro: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[str] = mapped_column(String(20))  # USDT_TRC20 | TON
    address: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    tx_hash: Mapped[str | None] = mapped_column(String(160))
    admin_note: Mapped[str | None] = mapped_column(String(500))
    processed_by: Mapped[int | None] = mapped_column(Integer)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    user = relationship("User")


class FraudLog(Base):
    __tablename__ = "fraud_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int | None] = mapped_column(Integer, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, index=True)
    ip: Mapped[str] = mapped_column(String(64), default="")
    fp: Mapped[str] = mapped_column(String(64), default="")
    ua: Mapped[str] = mapped_column(String(300), default="")
    country: Mapped[str] = mapped_column(String(4), default="")
    reason: Mapped[str] = mapped_column(String(64), index=True)
    details: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Tier(Base):
    __tablename__ = "tiers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)  # 1, 2, 3
    name: Mapped[str] = mapped_column(String(32))
    countries: Mapped[str] = mapped_column(Text, default="")  # "US,GB,CA"
    rate_micro: Mapped[int] = mapped_column(BigInteger)  # payout per 1000 valid views


class AdSlot(Base):
    __tablename__ = "ad_slots"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    html: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class GeoCache(Base):
    __tablename__ = "geo_cache"
    ip: Mapped[str] = mapped_column(String(64), primary_key=True)
    country: Mapped[str] = mapped_column(String(4), default="")
    org: Mapped[str] = mapped_column(String(200), default="")
    is_hosting: Mapped[bool] = mapped_column(Boolean, default=False)
    is_proxy: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SupportMessage(Base):
    __tablename__ = "support_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    subject: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    reply: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    replied_at: Mapped[datetime | None] = mapped_column(DateTime)

    user = relationship("User")


class AdRevenue(Base):
    """Ad network revenue entered by admin (to compute platform profit)."""
    __tablename__ = "ad_revenue"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD
    amount_micro: Mapped[int] = mapped_column(BigInteger)
    network: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_id: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(64))
    details: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class MediaFile(Base):
    """Small images (logo, campaign thumbnails) stored in the DB so they survive ephemeral disks
    (Render free). Served at /m/<key>. Videos are never stored here."""
    __tablename__ = "media_files"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # e.g. "a1b2c3d4e5f6.png"
    content_type: Mapped[str] = mapped_column(String(64), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
