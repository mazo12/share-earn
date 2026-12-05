"""Atomic balance operations. Each call issues a single UPDATE ... SET balance = balance + x
(no read-modify-write in Python) and writes a ledger row in the same DB transaction.
Callers commit."""
from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import Transaction, User, Withdrawal
from ..db import utcnow


class InsufficientBalance(Exception):
    pass


def credit(db: Session, user_id: int, amount: int, kind: str, *, ref_id: int | None = None,
           note: str = "", admin_id: int | None = None, earned: bool = False,
           referral: bool = False) -> None:
    """Add (or subtract, when negative) amount to balance. earned/referral also bump totals."""
    values = {"balance_micro": User.balance_micro + amount}
    if earned:
        values["total_earned_micro"] = User.total_earned_micro + amount
    if referral:
        values["ref_earned_micro"] = User.ref_earned_micro + amount
    db.execute(update(User).where(User.id == user_id).values(**values))
    db.add(Transaction(user_id=user_id, amount_micro=amount, kind=kind, ref_id=ref_id,
                       note=note[:500], admin_id=admin_id))


def debit_if_sufficient(db: Session, user_id: int, amount: int, kind: str, *,
                        ref_id: int | None = None, note: str = "") -> None:
    """Conditional atomic debit: fails (no change) if balance < amount."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    res = db.execute(
        update(User)
        .where(User.id == user_id, User.balance_micro >= amount)
        .values(balance_micro=User.balance_micro - amount)
    )
    if res.rowcount != 1:
        raise InsufficientBalance()
    db.add(Transaction(user_id=user_id, amount_micro=-amount, kind=kind, ref_id=ref_id, note=note))


def create_withdrawal(db: Session, user: User, amount: int, method: str, address: str) -> Withdrawal:
    w = Withdrawal(user_id=user.id, amount_micro=amount, method=method, address=address,
                   status="pending")
    db.add(w)
    db.flush()
    debit_if_sufficient(db, user.id, amount, "withdraw", ref_id=w.id,
                        note=f"Withdrawal #{w.id} ({method})")
    return w


def approve_withdrawal(db: Session, wid: int, admin_id: int, tx_hash: str, note: str = "") -> bool:
    """pending -> approved. Balance was already debited at request time. Idempotent."""
    res = db.execute(
        update(Withdrawal)
        .where(Withdrawal.id == wid, Withdrawal.status == "pending")
        .values(status="approved", tx_hash=tx_hash[:160], admin_note=note[:500],
                processed_by=admin_id, processed_at=utcnow())
    )
    return res.rowcount == 1


def reject_withdrawal(db: Session, wid: int, admin_id: int, note: str = "") -> bool:
    """pending -> rejected and refund the amount. The status guard prevents double refunds."""
    w = db.get(Withdrawal, wid)
    if w is None:
        return False
    res = db.execute(
        update(Withdrawal)
        .where(Withdrawal.id == wid, Withdrawal.status == "pending")
        .values(status="rejected", admin_note=note[:500], processed_by=admin_id,
                processed_at=utcnow())
    )
    if res.rowcount != 1:
        return False
    credit(db, w.user_id, w.amount_micro, "refund", ref_id=w.id,
           note=f"Withdrawal #{w.id} rejected" + (f": {note}" if note else ""), admin_id=admin_id)
    return True
