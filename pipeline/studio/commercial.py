"""Commercial controls for the local studio and a hosted deployment path.

The local account is intentionally single-user. Stripe and external auth are opt-in through
environment variables; no payment or invitation is sent by merely opening Channel Studio.
"""
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pipeline.core.config import settings
from pipeline.models.entities import Asset, Project, WorkspaceAccount, WorkspaceMember, WorkspaceSubscription
from pipeline.storage.db import get_db
from pipeline.providers.registry import voice_provider
from pipeline.studio.authorization import require_preview_voice
from pipeline.studio.credits import bucket_balances, consume_credits, grant_credits
from pipeline.studio.stripe_billing import checkout_enabled, checkout_metadata, checkout_offer, fulfill_event, verified_event

router = APIRouter(prefix="/commercial", tags=["Commercial controls"])


def ensure_workspace(db: Session) -> WorkspaceAccount:
    account = db.scalars(select(WorkspaceAccount).order_by(WorkspaceAccount.created_at)).first()
    if account:
        return account
    account = WorkspaceAccount(name="Local Studio", owner_email="editor@aivatar.local")
    db.add(account)
    try:
        db.flush()
    except IntegrityError:
        # Two tabs can open Studio simultaneously on the first launch. Only the
        # winner of the unique insert creates the allowance and owner records.
        db.rollback()
        winner = db.scalar(select(WorkspaceAccount).where(WorkspaceAccount.name == "Local Studio"))
        if winner is None:
            raise
        return winner
    db.add(WorkspaceMember(workspace_id=account.id, email=account.owner_email, role="owner"))
    if settings.aivatar_default_credits > 0 and settings.aivatar_auth_mode == "local":
        grant_credits(db, account.id, Decimal(str(settings.aivatar_default_credits)),
                      "pack", "local development allowance")
    db.add(WorkspaceSubscription(workspace_id=account.id, plan="free", status="inactive"))
    db.commit()
    db.refresh(account)
    return account


def commercial_status(db: Session) -> dict:
    account = ensure_workspace(db)
    members = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == account.id)
                         .order_by(WorkspaceMember.created_at)).all()
    subscription = db.scalars(select(WorkspaceSubscription).where(WorkspaceSubscription.workspace_id == account.id)).first()
    credits = bucket_balances(db, account.id)
    return {
        "workspace": {"id": account.id, "name": account.name, "owner_email": account.owner_email},
        "members": [{"id": m.id, "email": m.email, "role": m.role} for m in members],
        "credits": credits["total"],
        "credit_buckets": credits,
        "subscription": {"plan": subscription.plan, "status": subscription.status} if subscription else None,
        "features": {
            "voice_preview": True,
            "automatic_music": True,
            "transitions": ["cut", "crossfade", "fade", "wipeleft", "slideright"],
            "scene_direction": True,
            "team_roles": settings.aivatar_auth_mode != "local",
            "stripe_subscriptions": checkout_enabled("subscription"),
            "stripe_prepaid_credits": checkout_enabled("credits"),
            "render_billing": settings.aivatar_render_credits_per_minute > 0,
        },
        "deployment": {"auth_mode": settings.aivatar_auth_mode, "public_base_url": settings.aivatar_public_base_url,
                       "stripe_configured": bool(settings.stripe_secret_key),
                       "note": "Local mode is single-user. Configure auth and Stripe before inviting real customers."},
    }


@router.get("/status")
def status(db: Session = Depends(get_db)):
    return commercial_status(db)


def require_local_commercial():
    if settings.aivatar_auth_mode != "local":
        raise HTTPException(403, "This control is available only in local Studio.")


class CreditChange(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    reason: str = Field(min_length=1, max_length=160)


class CreditGrant(CreditChange):
    bucket: Literal["monthly", "pack"]
    expires_at: datetime | None = None


class CreditConsume(CreditChange):
    project_id: str | None = None


@router.get("/credits", dependencies=[Depends(require_local_commercial)])
def credits(db: Session = Depends(get_db)):
    return bucket_balances(db, ensure_workspace(db).id)


@router.post("/credits/grants", dependencies=[Depends(require_local_commercial)])
def add_credit_grant(payload: CreditGrant, db: Session = Depends(get_db)):
    workspace_id = ensure_workspace(db).id
    try:
        grant_credits(db, workspace_id, payload.amount, payload.bucket, payload.reason, payload.expires_at)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return bucket_balances(db, workspace_id)


@router.post("/credits/consume", dependencies=[Depends(require_local_commercial)])
def spend_credits(payload: CreditConsume, db: Session = Depends(get_db)):
    workspace_id = ensure_workspace(db).id
    if payload.project_id and db.get(Project, payload.project_id) is None:
        raise HTTPException(404, "Project not found")
    try:
        consume_credits(db, workspace_id, payload.amount, payload.reason, payload.project_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return bucket_balances(db, workspace_id)


class AssetRights(BaseModel):
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    status: Literal["unverified", "approved", "restricted", "rejected"]
    license: str = Field(default="", max_length=2000)
    restrictions: str = Field(default="", max_length=2000)

def _production_assets(project: Project) -> dict[str, Asset]:
    tracked = {asset.id: asset for asset in project.assets}
    assets = {}
    options = project.production_json or {}
    sources = [
        ("supporting_media", path) for path in (options.get("asset_paths") or [])
    ] + [("music", options.get("music_path")), ("narration", options.get("narration_path"))]
    for kind, path in sources:
        if not path:
            continue
        asset_id = str(uuid5(NAMESPACE_URL, f"aivatar:production:{project.id}:{kind}:{path}"))
        if asset_id in assets:
            continue
        # Draft attachments already live in production options. Give each one a
        # stable ID and persist its Asset row only when the creator saves rights.
        assets[asset_id] = tracked.pop(asset_id, None) or Asset(
            id=asset_id, project_id=project.id, kind=kind, provider="studio_input", path=path,
        )
    assets.update(tracked)
    return assets


@router.get("/productions/{project_id}/assets", dependencies=[Depends(require_local_commercial)])
def production_assets(project_id: str, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "Production not found")
    return [
        {"id": asset.id, "name": Path(asset.path).name, "kind": asset.kind,
         "rights_json": asset.rights_json or {}}
        for asset in _production_assets(project).values()
    ]


@router.patch("/productions/{project_id}/assets/{asset_id}/rights", dependencies=[Depends(require_local_commercial)])
def update_production_asset_rights(project_id: str, asset_id: str, payload: AssetRights,
                                   db: Session = Depends(get_db)):
    # Serialize edits so simultaneous first saves of the same draft input reuse its row.
    db.execute(update(Project).where(Project.id == project_id).values(name=Project.name))
    project = db.get(Project, project_id)
    asset = _production_assets(project).get(asset_id) if project is not None else None
    if asset is None:
        raise HTTPException(404, "Asset not found in this production")
    db.add(asset)
    return _save_rights(asset, payload, db)


def _save_rights(asset: Asset, payload: AssetRights, db: Session) -> dict:
    if payload.status in {"approved", "restricted"} and not payload.license.strip():
        raise HTTPException(422, "Record the license or permission before approving an asset.")
    asset.rights_json = payload.model_dump()
    db.commit()
    return {"id": asset.id, "rights_json": asset.rights_json}


@router.patch("/assets/{asset_id}/rights", dependencies=[Depends(require_local_commercial)])
def update_asset_rights(asset_id: str, payload: AssetRights, db: Session = Depends(get_db)):
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "Asset not found")
    return _save_rights(asset, payload, db)


class PreviewRequest(BaseModel):
    avatar_id: str = Field(min_length=1, max_length=36)
    channel_id: str | None = None
    text: str = Field(min_length=2, max_length=1200)
    provider: Literal["ai33", "69labs"] = "ai33"
    voice_id: str | None = None


@router.post("/voice-preview")
def voice_preview(payload: PreviewRequest, db: Session = Depends(get_db)):
    """Render a short preview through the configured voice provider; never falls back silently."""
    from pipeline.studio.profiles import epoch

    try:
        avatar = require_preview_voice(db, payload.avatar_id, payload.channel_id, payload.provider, payload.voice_id)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc
    grant = {"avatar_id": avatar.id, "channel_id": avatar.channel_id, "voice_epoch": epoch(avatar, "voice"),
             "provider": avatar.voice_provider, "voice_id": avatar.voice_id}
    output_dir = settings.aivatar_workspace / "previews" / str(uuid4())
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = voice_provider(payload.provider).generate(payload.text, min(12.0, max(1.0, len(payload.text.split()) / 2.2)),
                                                           output_dir, voice_id=avatar.voice_id)
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(409, "Voice preview failed. Check the configured provider and voice ID.") from exc
    (output_dir / "authorization.json").write_text(
        json.dumps({**grant, "filename": result.path.name}), encoding="utf-8")
    return {"preview_url": f"/studio/commercial/previews/{output_dir.name}/{result.path.name}",
            "provider": result.provider, "duration": result.duration, "reported_cost_usd": result.actual_cost_usd}


@router.get("/previews/{preview_id}/{filename}")
def preview_file(preview_id: str, filename: str, db: Session = Depends(get_db)):
    from pipeline.studio.profiles import epoch

    base = (settings.aivatar_workspace / "previews").resolve()
    path = (base / preview_id / filename).resolve()
    if path.parent.parent != base or not path.is_file() or path.suffix.lower() not in {".wav", ".mp3"}:
        raise HTTPException(404, "Preview not found")
    try:
        grant = json.loads((path.parent / "authorization.json").read_text(encoding="utf-8"))
        if grant["filename"] != path.name:
            raise HTTPException(404, "Preview not found")
        avatar = require_preview_voice(db, grant["avatar_id"], grant["channel_id"],
                                       grant["provider"], grant["voice_id"])
        if epoch(avatar, "voice") != grant["voice_epoch"]:
            raise HTTPException(403, "Voice permission has changed. Generate a new preview.")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(403, "Voice preview is no longer authorized.") from exc
    return FileResponse(path, media_type="audio/wav" if path.suffix == ".wav" else "audio/mpeg",
                        headers={"Cache-Control": "private, no-store"})


class DirectionRequest(BaseModel):
    script: str = Field(min_length=1, max_length=100000)
    visual_style: str = Field(default="cinematic documentary", max_length=1000)
    scene_seconds: int = Field(default=5, ge=3, le=15)


@router.post("/scene-direction")
def scene_direction(payload: DirectionRequest):
    """Use the same offline director as the full Studio review."""
    from pipeline.studio.planning import ProductionOptions, build_plan

    try:
        plan = build_plan(ProductionOptions(channel_id="preview", name="Preview", mode="demo",
                                            **payload.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, "Check the script and pacing before reviewing direction.") from exc
    for scene in plan["scenes"]:
        if "plan_id" not in plan:
            scene["direction"] = scene["visual_prompt"]
            continue
        label = "presenter close-up" if scene["type"] == "PRESENTER" else scene["camera"]
        scene["direction"] = f"{label}. {scene['intent']} {scene['action']}"
    return {**plan, "mode": "assisted", "note": "Review the suggested shots before generating."}


@router.get("/music/recommend")
def recommend_music(mood: str = "calm documentary"):
    catalog = settings.aivatar_music_catalog_dir
    candidates = sorted(p for p in catalog.glob("*") if p.suffix.lower() in {".mp3", ".wav", ".m4a"})
    if not candidates:
        return {"selected": None, "mood": mood, "note": "Add licensed tracks to the local music catalog to enable automatic selection."}
    # Deterministic selection keeps previews reproducible and avoids random spend.
    selected = candidates[abs(hash(mood)) % len(candidates)]
    return {"selected": str(selected.resolve()), "mood": mood, "note": "Selected from the licensed local catalog."}


class InviteRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    role: str = Field(default="editor", pattern="^(admin|editor|viewer)$")


@router.post("/members")
def invite_member(payload: InviteRequest, db: Session = Depends(get_db)):
    if settings.aivatar_auth_mode == "local":
        raise HTTPException(409, "Team invitations require a hosted auth mode")
    account = ensure_workspace(db)
    member = WorkspaceMember(workspace_id=account.id, email=payload.email.strip().lower(), role=payload.role)
    db.add(member); db.commit(); db.refresh(member)
    return {"id": member.id, "email": member.email, "role": member.role, "status": "invited"}


class CheckoutRequest(BaseModel):
    kind: str = Field(pattern="^(subscription|credits)$")
    success_url: str | None = None
    cancel_url: str | None = None


@router.post("/checkout")
def checkout(payload: CheckoutRequest, db: Session = Depends(get_db)):
    price_id, amount = checkout_offer(payload.kind)
    if not checkout_enabled(payload.kind):
        raise HTTPException(409, "Configure the Stripe key, webhook secret, price, and credit allotment.")
    account = ensure_workspace(db)
    subscription = db.scalar(select(WorkspaceSubscription).where(WorkspaceSubscription.workspace_id == account.id))
    if payload.kind == "subscription" and subscription and subscription.status == "active":
        raise HTTPException(409, "This workspace already has an active subscription.")
    data = {"mode": "subscription" if payload.kind == "subscription" else "payment",
            "line_items[0][price]": price_id, "line_items[0][quantity]": "1",
            "success_url": payload.success_url or f"{settings.aivatar_public_base_url}/channel-studio?checkout=success",
            "cancel_url": payload.cancel_url or f"{settings.aivatar_public_base_url}/channel-studio?checkout=cancel",
            "client_reference_id": account.id}
    for key, value in checkout_metadata(payload.kind, account.id, price_id, amount).items():
        data[f"metadata[{key}]"] = value
        if payload.kind == "subscription":
            data[f"subscription_data[metadata][{key}]"] = value
    if subscription and subscription.provider_customer_id:
        data["customer"] = subscription.provider_customer_id
    try:
        with httpx.Client(timeout=20) as client:
            response = client.post("https://api.stripe.com/v1/checkout/sessions", data=data,
                                   auth=(settings.stripe_secret_key, ""))
            response.raise_for_status()
            session = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Stripe checkout could not be created") from exc
    return {"checkout_url": session.get("url"), "session_id": session.get("id"), "kind": payload.kind}


async def stripe_event(request: Request) -> dict:
    if not settings.stripe_webhook_secret:
        raise HTTPException(503, "Stripe webhook secret is not configured.")
    try:
        event = verified_event(await request.body(), request.headers.get("Stripe-Signature", ""),
                               settings.stripe_webhook_secret)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Invalid Stripe webhook signature or payload.") from exc
    key = settings.stripe_secret_key or ""
    if key.startswith(("sk_live_", "rk_live_")) and event.get("livemode") is not True:
        raise HTTPException(400, "Stripe event mode does not match the configured API key.")
    if key.startswith(("sk_test_", "rk_test_")) and event.get("livemode") is not False:
        raise HTTPException(400, "Stripe event mode does not match the configured API key.")
    return event


@router.post("/stripe/webhook")
def stripe_webhook(event: dict = Depends(stripe_event), db: Session = Depends(get_db)):
    try:
        outcome = fulfill_event(db, event)
        db.commit()
    except (KeyError, TypeError, AttributeError, ValueError, InvalidOperation, OverflowError) as exc:
        db.rollback()
        raise HTTPException(400, "Invalid Stripe fulfillment data.") from exc
    return {"outcome": outcome}
