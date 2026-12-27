"""Local credit allocations. Callers own commit and rollback."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from pipeline.models.entities import CreditLedger, WorkspaceAccount


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _lots(db: Session, workspace_id: str, at: datetime):
    entries = db.scalars(select(CreditLedger).where(CreditLedger.workspace_id == workspace_id)
                         .order_by(CreditLedger.created_at, CreditLedger.id)).all()
    applied = {}
    for entry in entries:
        if entry.entry_type != "grant":
            applied[entry.grant_id] = applied.get(entry.grant_id, Decimal(0)) + Decimal(str(entry.delta))

    monthly, packs = [], []
    for entry in entries:
        if entry.entry_type != "grant":
            continue
        remaining = Decimal(str(entry.delta)) + applied.get(entry.id, Decimal(0))
        if remaining <= 0:
            continue
        if entry.bucket == "monthly" and entry.expires_at and _utc(entry.expires_at) > at:
            monthly.append((entry, remaining))
        elif entry.bucket == "pack":
            packs.append((entry, remaining))
    monthly.sort(key=lambda lot: _utc(lot[0].expires_at))
    legacy = applied.get(None, Decimal(0))
    if legacy > 0:
        packs.insert(0, (None, legacy))
    return {"monthly": monthly, "pack": packs}


def bucket_balances(db: Session, workspace_id: str) -> dict:
    lots = _lots(db, workspace_id, datetime.now(timezone.utc))
    balances = {bucket: float(sum(amount for _, amount in entries)) for bucket, entries in lots.items()}
    return {**balances, "total": round(sum(balances.values()), 3)}


def grant_credits(db: Session, workspace_id: str, amount: Decimal, bucket: str, reason: str,
                  expires_at: datetime | None = None) -> CreditLedger:
    if bucket == "monthly":
        if expires_at is None or expires_at.tzinfo is None or _utc(expires_at) <= datetime.now(timezone.utc):
            raise ValueError("Monthly credits require a future reset time with a time zone.")
    elif bucket != "pack" or expires_at is not None:
        raise ValueError("Prepaid credits do not expire.")
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Credits must be positive.")
    entry = CreditLedger(workspace_id=workspace_id, delta=float(amount), bucket=bucket,
                         entry_type="grant", reason=reason, expires_at=_utc(expires_at) if expires_at else None)
    db.add(entry)
    return entry


def lock_workspace_credits(db: Session, workspace_id: str) -> bool:
    # Acquire a write lock before reading the balance, including under SQLite.
    result = db.execute(update(WorkspaceAccount).where(WorkspaceAccount.id == workspace_id)
                        .values(name=WorkspaceAccount.name))
    return result.rowcount == 1


def consume_credits(db: Session, workspace_id: str, amount: Decimal, reason: str,
                    project_id: str | None = None) -> None:
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Credits must be positive.")
    if not lock_workspace_credits(db, workspace_id):
        raise ValueError("Credit workspace not found.")
    lots = _lots(db, workspace_id, datetime.now(timezone.utc))
    if sum(value for entries in lots.values() for _, value in entries) < amount:
        raise ValueError("Insufficient credits.")
    for bucket, entries in lots.items():
        for grant, available in entries:
            used = min(amount, available)
            db.add(CreditLedger(workspace_id=workspace_id, delta=-float(used), reason=reason, bucket=bucket,
                                entry_type="consume", project_id=project_id, grant_id=grant.id if grant else None))
            amount -= used
            if amount == 0:
                return
