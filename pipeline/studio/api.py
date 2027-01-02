"""Local Channel Studio API: persisted profiles, review, approval and exports."""
import json
import math
import shutil
from pathlib import Path
from threading import Lock
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from pipeline.core.config import settings
from pipeline.assets.broll import BROLL_PROVIDERS
from pipeline.audio.master import audio_duration
from pipeline.models.entities import Channel, Avatar, Project, Job, RenderHistory, CostEntry
from pipeline.storage.db import get_db
from pipeline.models.schemas import AvatarCreate
from pipeline.product import ConsentStatus, Niche, ProductionMode, profile_catalog
from pipeline.director.editorial import PlanChanged
from pipeline.studio.planning import ProductionOptions, build_plan, broll_estimate, export_plan, uncovered_visuals
from pipeline.studio.shot_budget import presenter_count, presenter_estimate as estimate_presenter, require_shot_budget
from pipeline.studio.commercial import router as commercial_router, commercial_status, ensure_workspace
from pipeline.studio.credits import bucket_balances
from pipeline.studio.render_billing import render_credits
from pipeline.render.profile import AspectRatio, Resolution
from pipeline.studio.profile_fields import validate_channel_settings
from pipeline.studio.profiles import edit_profile, reference_path, resolve_profiles, revisions
from pipeline.studio.authorization import authorization_errors
from pipeline.studio.library import router as library_router
from pipeline.studio.library_media import probe_upload
from pipeline.studio.library_flow import review_visuals, pinned_matches

router = APIRouter(prefix="/studio", tags=["Channel Studio"])
_submission_lock = Lock()
router.include_router(commercial_router)
router.include_router(library_router)


def row(item):
    return {column.name: getattr(item, column.name) for column in item.__table__.columns}


def preflight(options: ProductionOptions, db: Session, *, measured_plan: dict | None = None) -> dict:
    channel = db.get(Channel, options.channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    avatar = db.get(Avatar, options.avatar_id) if options.avatar_id else None
    if options.avatar_id and (not avatar or avatar.channel_id != channel.id):
        raise HTTPException(422, "Choose a character belonging to this channel")
    blockers, warnings = [], []
    narration_seconds = None
    if not measured_plan and options.mode == "production" and options.narration_path and Path(options.narration_path).is_file():
        try:
            narration_seconds = audio_duration(Path(options.narration_path))
            if not math.isfinite(narration_seconds) or narration_seconds <= 0:
                raise ValueError("Invalid narration duration")
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            narration_seconds = None
            warnings.append("Could not measure narration. B-roll estimates use script timing.")
    try:
        plan = measured_plan or build_plan(options, narration_seconds)
    except PlanChanged as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    library = review_visuals(db, options, plan, blockers, warnings)
    uncovered = uncovered_visuals(options, plan["scenes"])
    try:
        video_estimate = broll_estimate(options, plan["scenes"])
    except ValueError as exc:
        blockers.append(str(exc))
        video_estimate = 0.0
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        blockers.append("Install FFmpeg and ffprobe on the machine running Aivatar.")
    if options.music_path and not Path(options.music_path).is_file():
        blockers.append("The selected music file is missing on the Aivatar machine.")
    for asset_path in options.asset_paths:
        if not Path(asset_path).is_file():
            blockers.append(f"The supporting asset is missing: {Path(asset_path).name}")
    if options.mode == "demo":
        if options.use_library:
            warnings.append("Demo uses approved library visuals, a test tone and simulated hosts. No provider calls.")
        else:
            warnings.append("Demo renders use test patterns and a tone, not AI speech or realistic characters. No provider calls.")
    else:
        if not avatar and (plan["presenter_seconds"] > 0 or not options.narration_path):
            blockers.append("Choose an authorized character or upload narration for a voiceover-only project.")
        if options.narration_path or measured_plan:
            if not measured_plan and not Path(options.narration_path).is_file():
                blockers.append("The narration file is missing.")
        else:
            voice = avatar.voice_provider if avatar else (channel.settings_json or {}).get("voice_provider", "ai33")
            if avatar and avatar.voice_consent_status != ConsentStatus.CONFIRMED:
                blockers.append("Confirm permission to use this character's voice before generating narration.")
            if avatar and not (avatar.voice_id or "").strip():
                blockers.append("Save a voice ID on this character before generating narration.")
            voice_ready = {"ai33": bool(settings.ai33_api_key and settings.ai33_api_base_url),
                           "69labs": bool(settings.sixty_nine_labs_api_key and settings.sixty_nine_labs_api_base_url)}
            if not voice_ready.get(voice):
                blockers.append(f"Configure {voice} speech credentials and endpoint, or upload narration.")
        if plan["presenter_seconds"] > 0 and avatar:
            if (avatar.likeness_consent_status != ConsentStatus.CONFIRMED
                    or avatar.voice_consent_status != ConsentStatus.CONFIRMED):
                blockers.append("Save the character with permission to use its likeness and voice confirmed.")
            if avatar.presenter_provider == "authorized_heygen":
                if not settings.heygen_api_key or not avatar.provider_avatar_id:
                    blockers.append("Configure HeyGen and set a valid account avatar ID.")
            elif avatar.presenter_provider == "authorized_higgsfield":
                if not settings.higgsfield_api_key:
                    blockers.append("Configure HIGGSFIELD_API_KEY on the server.")
                if not avatar.reference_image_path or not Path(avatar.reference_image_path).is_file():
                    blockers.append("Upload a character reference image.")
            else:
                blockers.append("Automatic production currently supports HeyGen or Higgsfield presenters.")
        if uncovered:
            if options.broll_provider == "seedance_2_6":
                if not settings.higgsfield_api_key:
                    blockers.append("Configure HIGGSFIELD_API_KEY on the server for Seedance 2.6.")
                warnings.append(f"Seedance 2.6 B-roll estimate: ${video_estimate:.2f} before cache savings and discounts.")
            elif options.broll_provider == "kling_v3_4k":
                if not settings.fal_api_key:
                    blockers.append("Configure FAL_API_KEY on the server for Kling V3 4K.")
                if video_estimate:
                    warnings.append(f"Kling V3 4K B-roll estimate: ${video_estimate:.2f} before cache savings and discounts.")
            else:
                ready = (bool(settings.fal_api_key) if settings.aivatar_image_provider == "fal_flux" else
                         bool(settings.runpod_api_key and settings.runpod_flux_endpoint_id and settings.r2_account_id
                              and settings.r2_access_key_id and settings.r2_secret_access_key))
                if not ready:
                    blockers.append("Configure the selected supporting-image provider (fal.ai or RunPod with R2).")
        warnings.append("Provider pricing and duration can vary. Budget is a local planning guard, not a provider billing cap.")
    # Existing presenter adapter uses a conservative per-call minute estimate. Never label it a quotation.
    presenter_estimate = estimate_presenter(options, plan["scenes"])
    if presenter_estimate > options.budget_usd:
        blockers.append(f"The existing presenter guard estimates ${presenter_estimate:.2f}; increase the budget or reduce presenter coverage.")
    elif round(video_estimate + presenter_estimate, 4) > options.budget_usd:
        blockers.append("Estimated B-roll and presenter costs exceed the project budget.")
    credit_estimate = render_credits(plan["duration"], options.mode == "demo")
    if credit_estimate:
        workspace = ensure_workspace(db)
        if bucket_balances(db, workspace.id)["total"] < float(credit_estimate):
            blockers.append(f"Estimated delivery needs {credit_estimate.normalize():f} credits. Add credits before generating.")
    return {**plan, **library, "blockers": blockers, "warnings": warnings, "ready": not blockers,
            "estimated_render_credits": float(credit_estimate),
            "uncovered_visual_count": len(uncovered), "presenter_count": presenter_count(plan["scenes"]),
            "presenter_guard_estimate_usd": presenter_estimate,
            "seedance_estimate_usd": video_estimate if options.broll_provider == "seedance_2_6" else 0.0,
            "kling_estimate_usd": video_estimate if options.broll_provider == "kling_v3_4k" else 0.0,
            "total_cost_usd": None,
            "cost_note": ("Library B-roll uses your approved originals. No visual generation charges."
                          if options.use_library else
                          "Voice and visual costs are not quoted. Actual usage appears when providers report it.")}


@router.get("/workspace")
def workspace(db: Session = Depends(get_db)):
    projects = list(db.scalars(select(Project).order_by(Project.created_at.desc())).all())
    commercial = commercial_status(db)
    return {"production_profiles": profile_catalog(),
            "channels": [row(c) for c in db.scalars(select(Channel).order_by(Channel.created_at)).all()],
            "characters": [row(a) for a in db.scalars(select(Avatar).order_by(Avatar.created_at)).all()],
            "projects": [row(p) for p in projects],
            "jobs": [row(j) for j in db.scalars(select(Job).order_by(Job.created_at.desc()).limit(100)).all()],
            "usage": {"finished_minutes": round(sum((p.final_duration or 0) / 60 for p in projects if p.state == "COMPLETED"), 2),
                      "reported_cost_usd": round(sum(c.actual_cost_usd for c in db.scalars(select(CostEntry)).all()), 4),
                      "cost_note": "Provider-reported amounts only; zero can mean unreported.",
                      "concurrent_projects": settings.aivatar_max_project_jobs},
            "deployment": "local", "billing_enabled": any(commercial["features"][feature] for feature in
                ("stripe_subscriptions", "stripe_prepaid_credits", "render_billing")),
            "remote_team_access": commercial["features"]["team_roles"], "commercial": commercial}


@router.post("/plan")
def review(options: ProductionOptions, db: Session = Depends(get_db)):
    return preflight(resolve_profiles(options, db), db)


@router.post("/productions")
def save_production(options: ProductionOptions, db: Session = Depends(get_db)):
    options = resolve_profiles(options, db)
    review = preflight(options, db)
    # Drafts may be saved before credentials are configured; no provider requests happen here.
    p = Project(channel_id=options.channel_id, avatar_id=options.avatar_id, name=options.name,
                script=options.script, expected_duration=review["duration"], presenter_target=options.presenter_target,
                resolution=options.resolution, aspect_ratio=options.aspect_ratio, budget_usd=options.budget_usd,
                production_json={**options.model_dump(), "review_duration": review["duration"]}, state="CREATED")
    db.add(p); db.commit(); db.refresh(p)
    return {"project": row(p), "review": review}


class Approval(BaseModel):
    model_config = ConfigDict(strict=True)
    approved: bool
    reviewed_visual_count: int | None = Field(default=None, ge=0)
    reviewed_presenter_count: int | None = Field(default=None, ge=0)
    reviewed_broll_estimate_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reviewed_plan_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    reviewed_library_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    reviewed_recut_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def _review_saved(db: Session, project: Project, options: ProductionOptions) -> dict:
    from pipeline.studio.production import check_saved_shots, latest_asset, recorded_plan

    errors = authorization_errors(db, project)
    if errors:
        raise HTTPException(409, "; ".join(errors))
    # A provider can deliver a longer reading than the estimate. Review the
    # existing master so a price change never requires buying that voice twice.
    master = latest_asset(db, project.id, "master_audio")
    if not master or options.director_version != 3:
        return preflight(options, db)
    if not Path(master.path).is_file() or not master.duration:
        raise HTTPException(409, "Saved narration is unavailable. Review a new draft before generating speech.")
    try:
        plan = recorded_plan(options, master)
        if project.scenes and plan.get("plan_id"):
            check_saved_shots(project.scenes, plan)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    review = preflight(options, db, measured_plan=plan)
    if plan.get("recut_id"):
        omitted = plan["omitted_edit_ordinals"]
        if omitted:
            numbers = ", ".join(map(str, omitted))
            review["warnings"].append(
                f"The new cuts leave out edits from original shot numbers {numbers}. "
                "The original draft retains those edits. Check the revised direction before approving."
            )
        else:
            review["warnings"].append("The cuts changed. All edits still match their original narration.")
    return review


@router.get("/productions/{project_id}/review")
def review_saved_project(project_id: str, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project or not project.production_json:
        raise HTTPException(404, "Channel Studio production not found")
    return _review_saved(db, project, ProductionOptions.from_saved(project.production_json))


@router.post("/productions/{project_id}/generate")
def generate(project_id: str, approval: Approval, db: Session = Depends(get_db)):
    from pipeline.queue.manager import job_manager
    if not approval.approved:
        raise HTTPException(422, "Review and approve the production first")
    with _submission_lock:
        p = db.get(Project, project_id)
        if not p or not p.production_json:
            raise HTTPException(404, "Channel Studio production not found")
        active = db.scalars(select(Job).where(Job.project_id == p.id, Job.state.in_(["QUEUED", "RUNNING"]))).first()
        if active:
            return {"job_id": active.id, "state": active.state, "reused": True}
        if p.state == "COMPLETED":
            raise HTTPException(409, "This production is complete. Save a new draft to create another version.")
        options = ProductionOptions.from_saved(p.production_json)
        review = _review_saved(db, p, options)
        if review["blockers"]:
            raise HTTPException(409, "; ".join(review["blockers"]))
        recut_id = review.get("recut_id")
        if approval.reviewed_recut_id != recut_id or (recut_id and None in (
            approval.reviewed_plan_id, approval.reviewed_visual_count, approval.reviewed_presenter_count,
            approval.reviewed_broll_estimate_usd,
        )):
            raise HTTPException(409, "Review and approve the revised shots and costs for the saved recording.")
        if approval.reviewed_plan_id and approval.reviewed_plan_id != review.get("plan_id"):
            raise HTTPException(409, "The reviewed shot plan changed. Review the new plan before generating.")
        try:
            require_shot_budget(options, review["scenes"],
                                approved_visual_count=approval.reviewed_visual_count,
                                approved_presenter_count=approval.reviewed_presenter_count,
                                approved_broll_estimate_usd=approval.reviewed_broll_estimate_usd,
                                expected_duration=options.review_duration or p.expected_duration)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        limits = {"approved_visual_count": review["uncovered_visual_count"]}
        if recut_id:
            limits["approved_recut_id"] = recut_id
        if approval.reviewed_broll_estimate_usd is not None:
            limits["approved_broll_estimate_usd"] = review["kling_estimate_usd"] + review["seedance_estimate_usd"]
        if review["presenter_count"]:
            limits["approved_presenter_count"] = review["presenter_count"]
        if options.use_library:
            if not review["library_id"] or approval.reviewed_library_id != review["library_id"]:
                raise HTTPException(409, "Review the current library selections before generating.")
            limits.update(approved_library_id=review["library_id"], approved_library_plan_id=review["plan_id"],
                          approved_library_matches=pinned_matches(review["library_matches"]))
        job_id = job_manager.enqueue_studio_render(p.id, **limits)
        return {"job_id": job_id, "state": "QUEUED", "reused": False}


@router.get("/productions/{project_id}")
def production(project_id: str, db: Session = Depends(get_db)):
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404, "Project not found")
    return {"project": row(p), "scenes": [row(s) for s in p.scenes],
            "jobs": [row(j) for j in db.scalars(select(Job).where(Job.project_id == p.id).order_by(Job.created_at.desc())).all()],
            "renders": [row(r) for r in db.scalars(select(RenderHistory).where(RenderHistory.project_id == p.id).order_by(RenderHistory.created_at.desc())).all()]}


@router.get("/productions/{project_id}/files/{kind}")
def download(project_id: str, kind: str, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    allowed = {"video": ("final.mp4", "video/mp4"), "captions": ("captions/captions.srt", "application/x-subrip"),
               "plan": ("production-plan.json", "application/json")}
    if kind not in allowed:
        raise HTTPException(404, "Unknown export")
    if kind == "video" and project.state != "COMPLETED":
        raise HTTPException(404, "Export is not ready")
    relative, media_type = allowed[kind]
    base = (settings.aivatar_workspace / "projects" / project_id).resolve()
    path = base / relative
    if kind == "plan" and not path.is_file() and (project.production_json or {}).get("director_version") == 3:
        options = ProductionOptions.from_saved(project.production_json)
        try:
            plan = build_plan(options, options.review_duration or project.expected_duration)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if options.use_library:
            plan.update(review_visuals(db, options, plan, [], []))
            plan["library_matches"] = pinned_matches(plan["library_matches"])
        return JSONResponse(export_plan(options, plan), headers={
            "Content-Disposition": f'attachment; filename="aivatar-{project_id[:8]}-shot-plan.json"'
        })
    if not path.is_file():
        raise HTTPException(404, "Export is not ready")
    return FileResponse(path, media_type=media_type, filename=f"aivatar-{project_id[:8]}-{path.name}")


class ProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    style_preset: str | None = Field(default=None, min_length=1, max_length=80)
    production_mode: ProductionMode | None = None
    niche: Niche | None = None
    aspect_ratio: AspectRatio | None = None
    resolution: Resolution | None = None
    expected_revision: int | None = Field(default=None, ge=1)
    settings_json: dict = Field(default_factory=dict)

    _settings = field_validator("settings_json")(validate_channel_settings)


class CharacterUpdate(AvatarCreate):
    expected_revision: int | None = Field(default=None, ge=1)


@router.patch("/channels/{channel_id}")
def update_channel(channel_id: str, payload: ProfileUpdate, db: Session = Depends(get_db)):
    channel = db.get(Channel, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    changes = payload.model_dump(exclude_unset=True, exclude_none=True, exclude={"expected_revision"})
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise HTTPException(422, "Channel name is required")
    return edit_profile(db, channel, changes, payload.expected_revision)


@router.get("/channels/{channel_id}/revisions")
def channel_revisions(channel_id: str, db: Session = Depends(get_db)):
    channel = db.get(Channel, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    return revisions(db, channel)


@router.get("/characters/{character_id}/revisions")
def character_revisions(character_id: str, db: Session = Depends(get_db)):
    character = db.get(Avatar, character_id)
    if not character:
        raise HTTPException(404, "Character not found")
    return revisions(db, character)


@router.get("/characters/{character_id}/image")
def character_image(character_id: str, index: int = 0, db: Session = Depends(get_db)):
    character = db.get(Avatar, character_id)
    if not character:
        raise HTTPException(404, "Character not found")
    return FileResponse(reference_path(character, index), headers={"Cache-Control": "private, no-store"})


@router.post("/uploads/{kind}")
async def upload(kind: str, request: Request):
    """Stream locally, validate the media, return a managed path. No third party transfer."""
    from uuid import uuid4
    from pipeline.render.ffmpeg import ffprobe
    extensions = {"image": {".png", ".jpg", ".jpeg", ".webp"}, "asset": {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mov"},
                  "music": {".mp3", ".wav", ".m4a"}, "narration": {".mp3", ".wav", ".m4a"}}
    if kind not in extensions: raise HTTPException(422, "Unsupported upload kind")
    suffix = Path(request.headers.get("X-Filename", "")).suffix.lower()
    if suffix not in extensions[kind]: raise HTTPException(422, "Unsupported media extension")
    directory = settings.aivatar_workspace / "uploads"
    if kind == "asset":
        directory /= "asset"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (str(uuid4()) + suffix)
    size = 0
    try:
        with path.open("wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > 100 * 1024 * 1024: raise HTTPException(413, "Media must be smaller than 100 MB")
                handle.write(chunk)
        info = probe_upload(path) if kind in {"image", "asset"} else ffprobe(path)
        # ffprobe exposes still images as video streams, including PNG/JPEG uploads.
        expected = "audio" if kind in {"music", "narration"} else "video"
        streams = [s for s in info.get("streams", []) if s.get("codec_type") == expected
                   and not s.get("disposition", {}).get("attached_pic")]
        if not streams or (expected == "video" and not all(s.get("width", 0) > 0 and s.get("height", 0) > 0 for s in streams)):
            raise ValueError("Wrong media type")
        if suffix in extensions["image"] and streams[0]["codec_name"] not in {"png", "mjpeg", "webp"}:
            raise ValueError("Expected a still image")
    except Exception as exc:
        path.unlink(missing_ok=True)
        if isinstance(exc, HTTPException): raise
        raise HTTPException(422, "The file is not valid supported media") from exc
    return {"path": str(path.resolve()), "name": request.headers.get("X-Filename", path.name), "size": size}


@router.put("/characters/{character_id}")
def update_character(character_id: str, payload: CharacterUpdate, db: Session = Depends(get_db)):
    avatar = db.get(Avatar, character_id)
    if not avatar: raise HTTPException(404, "Character not found")
    if avatar.channel_id != payload.channel_id:
        raise HTTPException(422, "A character cannot be moved between channels")
    changes = payload.model_dump(exclude_unset=True, exclude={"expected_revision", "channel_id"})
    changes["name"] = changes["name"].strip()
    if not changes["name"]:
        raise HTTPException(422, "Character name is required")
    # Studio snapshots isolate edits, but older running jobs still use the live character.
    # Revocation must always be possible, including while a provider job is running.
    project_ids = select(Project.id).where(Project.avatar_id == avatar.id)
    busy = db.scalars(select(Job).where(Job.project_id.in_(project_ids), Job.state.in_(["QUEUED", "RUNNING"]))).first()
    if busy and not any(changes.get(key) == ConsentStatus.REVOKED and getattr(avatar, key) != ConsentStatus.REVOKED
                        for key in
                        ("likeness_consent_status", "voice_consent_status")):
        raise HTTPException(409, "Wait until this character's running productions finish before editing it")
    return edit_profile(db, avatar, changes, payload.expected_revision)


class CharacterImage(BaseModel):
    prompt: str = Field(min_length=10, max_length=2000)
    approved: bool


@router.post("/character-image")
def generate_character_image(payload: CharacterImage):
    from uuid import uuid4
    from pipeline.providers.registry import image_provider
    from pipeline.queue.resources import resource_limits
    if not payload.approved: raise HTTPException(422, "Approve the image provider charge first")
    if settings.aivatar_image_provider not in {"fal_flux", "flux_klein"}:
        raise HTTPException(409, "Configure a production image provider")
    output = settings.aivatar_workspace / "characters" / str(uuid4())
    try:
        with resource_limits.reserve("image_gpu"):
            result = image_provider(settings.aivatar_image_provider).generate(
                f"{payload.prompt}. Single original adult character, front-facing portrait, clear face, natural skin texture, no text, no watermark.",
                output, width=1024, height=1024)
    except Exception as exc:
        raise HTTPException(409, "Character generation failed. Check the configured image provider and server logs.") from exc
    return {"path": str(result.path.resolve()), "provider": result.provider,
            "reported_cost_usd": result.actual_cost_usd}
