"""Meter successful Studio deliveries against the single-workspace ledger."""

from decimal import Decimal, ROUND_CEILING

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import BillingOperation, WorkspaceAccount
from pipeline.studio.credits import consume_credits, lock_workspace_credits


def render_credits(seconds: float, demo: bool) -> Decimal:
    rate = settings.aivatar_render_credits_per_minute
    if demo or not rate:
        return Decimal(0)
    return (Decimal(str(seconds)) * rate / 60).quantize(Decimal("0.001"), rounding=ROUND_CEILING)


def settle_render(db: Session, project_id: str, amount: Decimal) -> float:
    key = f"render:{project_id}"
    if not amount:
        previous = db.get(BillingOperation, key)
        return previous.amount if previous else 0.0
    workspace_id = db.scalar(select(WorkspaceAccount.id).order_by(WorkspaceAccount.created_at).limit(1))
    if workspace_id is None or not lock_workspace_credits(db, workspace_id):
        raise ValueError("Create the Studio workspace before settling render credits.")
    previous = db.get(BillingOperation, key)
    if previous:
        return previous.amount
    consume_credits(db, workspace_id, amount, "Finished Studio render", project_id)
    db.add(BillingOperation(key=key, workspace_id=workspace_id, amount=float(amount)))
    return float(amount)
