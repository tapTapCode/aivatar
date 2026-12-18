"""Fulfill signed Stripe snapshot events in the same transaction as the credit grant."""

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import BillingOperation, WorkspaceSubscription
from pipeline.studio.credits import grant_credits, lock_workspace_credits


def checkout_offer(kind: str) -> tuple[str | None, Decimal]:
    if kind == "subscription":
        return settings.stripe_price_id, settings.stripe_monthly_credits
    return settings.stripe_credit_price_id, settings.stripe_pack_credits


def checkout_enabled(kind: str) -> bool:
    price_id, amount = checkout_offer(kind)
    return bool(settings.stripe_secret_key and settings.stripe_webhook_secret and price_id and amount > 0)


def checkout_metadata(kind: str, workspace_id: str, price_id: str, amount: Decimal) -> dict:
    return {"aivatar_billing": "v1", "workspace_id": workspace_id, "kind": kind,
            "price_id": price_id, "credits": str(amount)}


def verified_event(body: bytes, header: str, secret: str) -> dict:
    fields = [value.strip().partition("=") for value in header.split(",")]
    timestamp = next((value for key, _, value in fields if key == "t"), "")
    if not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 15:
        raise ValueError("Invalid Stripe signature timestamp.")
    if abs(time.time() - int(timestamp)) > 300:
        raise ValueError("Expired Stripe signature.")
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    if not any(key == "v1" and value.isascii() and hmac.compare_digest(value, expected)
               for key, _, value in fields):
        raise ValueError("Invalid Stripe signature.")
    event = json.loads(body)
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise ValueError("Invalid Stripe event.")
    return event


def _invoice_terms(invoice: dict) -> tuple[dict, str, dict | None]:
    parent = invoice.get("parent") or {}
    details = parent.get("subscription_details") or invoice.get("subscription_details") or {}
    metadata = details.get("metadata") or {}
    subscription_id = details.get("subscription") or invoice.get("subscription")
    for line in (invoice.get("lines") or {}).get("data", []):
        price_id = ((line.get("pricing") or {}).get("price_details") or {}).get("price")
        price_id = price_id or (line.get("price") or {}).get("id")
        item = (line.get("parent") or {}).get("subscription_item_details") or {}
        if price_id and price_id == metadata.get("price_id") and not (item.get("proration") or line.get("proration")):
            return metadata, subscription_id, line
    return metadata, subscription_id, None


def fulfill_event(db: Session, event: dict) -> str:
    kind = event["type"]
    if kind not in {"checkout.session.completed", "checkout.session.async_payment_succeeded",
                    "invoice.paid", "customer.subscription.deleted"}:
        return "ignored"
    obj = event["data"]["object"]
    if kind == "invoice.paid":
        if obj.get("status") != "paid" or obj.get("billing_reason") not in {"subscription_create", "subscription_cycle"}:
            return "ignored"
        metadata, subscription_id, line = _invoice_terms(obj)
        if metadata.get("kind") != "subscription" or not line or not subscription_id:
            return "ignored"
        key = f"stripe:invoice:{obj['id']}"
        bucket = "monthly"
        reset = datetime.fromtimestamp(line["period"]["end"], tz=timezone.utc)
    elif kind == "customer.subscription.deleted":
        metadata = obj.get("metadata") or {}
        subscription_id = obj["id"]
        key = f"stripe:canceled:{subscription_id}"
        bucket, reset = None, None
    else:
        if obj.get("mode") != "payment" or obj.get("payment_status") != "paid":
            return "ignored"
        metadata = obj.get("metadata") or {}
        if metadata.get("kind") != "credits" or metadata.get("workspace_id") != obj.get("client_reference_id"):
            return "ignored"
        key = f"stripe:checkout:{obj['id']}"
        bucket, reset = "pack", None

    if metadata.get("aivatar_billing") != "v1":
        return "ignored"
    workspace_id = metadata["workspace_id"]
    if not lock_workspace_credits(db, workspace_id):
        return "ignored"
    if db.get(BillingOperation, key):
        return "duplicate"

    amount = Decimal(0)
    if bucket:
        purchased = Decimal(metadata["credits"])
        if not purchased.is_finite() or not 0 < purchased <= Decimal("999999999.999") or purchased != round(purchased, 3):
            raise ValueError("Invalid Stripe credit entitlement.")
        if reset is None or reset > datetime.now(timezone.utc):
            grant = grant_credits(db, workspace_id, purchased, bucket, key, expires_at=reset)
            grant.provider = "stripe"
            amount = purchased

    if bucket != "pack":
        subscription = db.scalar(select(WorkspaceSubscription).where(WorkspaceSubscription.workspace_id == workspace_id))
        if subscription is None:
            subscription = WorkspaceSubscription(workspace_id=workspace_id)
            db.add(subscription)
        if bucket is None:
            if subscription.provider_subscription_id == subscription_id:
                subscription.status = "canceled"
        elif (amount > 0 and not db.get(BillingOperation, f"stripe:canceled:{subscription_id}")
              and (subscription.provider_subscription_id in (None, subscription_id)
                   or subscription.status == "canceled")):
            subscription.plan = "monthly"
            subscription.status = "active"
            subscription.provider_subscription_id = subscription_id
            subscription.provider_customer_id = obj.get("customer")

    db.add(BillingOperation(key=key, workspace_id=workspace_id, amount=float(amount)))
    return "fulfilled"
