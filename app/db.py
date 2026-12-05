"""Engine/session setup for SQLite (default, VPS) or PostgreSQL (DATABASE_URL, e.g. Neon)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import BigInteger, cast, create_engine, event, func
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import config

_is_sqlite = config.IS_SQLITE

if _is_sqlite:
    engine = create_engine(
        config.DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _rec):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()
else:
    connect_args = {}
    if config.IS_POSTGRES:
        # prepare_threshold=None: no server-side prepared statements, so Neon's pooled endpoint
        # (PgBouncer in transaction mode, "-pooler" host) works too.
        connect_args = {"prepare_threshold": None, "connect_timeout": 15,
                        "application_name": "share_earn"}
    engine = create_engine(
        config.DATABASE_URL,
        connect_args=connect_args,
        # Neon suspends idle computes and Render sleeps: drop dead connections transparently.
        pool_pre_ping=True,
        pool_recycle=280,
        pool_size=config.DB_POOL_SIZE,
        max_overflow=config.DB_MAX_OVERFLOW,
        future=True,
    )

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC timestamp (stored in DB)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sum_int(col):
    """COALESCE(SUM(col), 0) typed as BIGINT, so PostgreSQL returns int (not Decimal) like SQLite."""
    return cast(func.coalesce(func.sum(col), 0), BigInteger)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
