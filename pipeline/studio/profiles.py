"""Reusable Studio profiles. Drafts pin creative direction, never a grant of permission."""
from copy import deepcopy
from pathlib import Path

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from pipeline.core.config import settings
from pipeline.models.entities import Avatar, Channel, Project
from pipeline.product import ConsentStatus
from pipeline.studio.planning import ProductionOptions

DEFAULT_KEYS = ("audience", "narration_tone", "visual_style", "music_strategy", "music_mood",
                "music_volume", "captions", "caption_size", "words_per_minute", "layout", "presenter_target")


def epoch(avatar: Avatar, kind: str) -> int:
    return getattr(avatar, f"{kind}_epoch", 1) or 1


def profile_data(item: Avatar | Channel) -> dict:
    # Keep non-JSON timestamps and mutable SQLAlchemy state out of version snapshots.
    return {column.name: deepcopy(getattr(item, column.name))
            for column in item.__table__.columns if column.name != "created_at"}


def project_avatar(db: Session, project: Project) -> Avatar | None:
    if not project.avatar_id:
        return None
    saved = ((project.production_json or {}).get("profile_snapshot") or {}).get("character")
    if not saved:
        return db.get(Avatar, project.avatar_id)
    if saved.get("id") != project.avatar_id or saved.get("channel_id") != project.channel_id:
        raise ValueError("Saved character does not belong to this project")
    # This detached copy is never written back into the active profile.
    return Avatar(**deepcopy(saved))


def resolve_profiles(options: ProductionOptions, db: Session) -> ProductionOptions:
    """Only public plan/save requests enter here. Workers consume the saved settings verbatim."""
    if options.director_version != 3:
        raise HTTPException(422, "New drafts must use the current editorial director")
    if options.review_duration is not None:
        raise HTTPException(422, "Review timing is managed by Studio")
    if options.profile_snapshot:
        raise HTTPException(422, "Profile snapshots are managed by Studio")
    channel = db.get(Channel, options.channel_id)
    if channel is None:
        raise HTTPException(404, "Channel not found")
    character = db.get(Avatar, options.avatar_id) if options.avatar_id else None
    if options.avatar_id and (not character or character.channel_id != channel.id):
        raise HTTPException(422, "Choose a character belonging to this channel")
    for item, expected in ((channel, options.expected_channel_revision),
                           (character, options.expected_character_revision)):
        if expected is not None and (item is None or expected != item.revision):
            raise HTTPException(409, "A profile changed. Reload and review the latest settings before saving.")
    config = channel.settings_json or {}
    values = {key: config[key] for key in DEFAULT_KEYS if key in config}
    values.update(aspect_ratio=channel.aspect_ratio, resolution=channel.resolution)
    values.update(options.model_dump(exclude_unset=True))
    values["profile_snapshot"] = {"channel": profile_data(channel),
                                  "character": profile_data(character) if character else None}
    try:
        resolved = ProductionOptions.model_validate(values)
        if resolved.mode != "demo" and resolved.presenter_target > 0 and not character:
            raise HTTPException(422, "Choose a character or use a voiceover-only layout")
        return resolved
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()[0]["msg"]) from exc


def _identity_update(avatar: Avatar, changes: dict) -> None:
    # A new provider, voice or reference is a new identity. A wardrobe edit alone is not.
    for kind, fields in (("voice", ("voice_provider", "voice_id")),
                         ("likeness", ("presenter_provider", "provider_avatar_id", "reference_image_path"))):
        status = f"{kind}_consent_status"
        changed = any(key in changes and changes[key] != getattr(avatar, key) for key in fields)
        if kind == "likeness" and "settings_json" in changes:
            old = avatar.settings_json or {}
            changed |= any(old.get(key, default) != changes["settings_json"].get(key, default)
                           for key, default in (("reference_images", []), ("appearance", "")))
        if changed and status not in changes:
            changes[status] = ConsentStatus.PENDING
        if changed or (status in changes and getattr(avatar, status) != changes[status]):
            changes[f"{kind}_epoch"] = epoch(avatar, kind) + 1


def edit_profile(db: Session, item: Avatar | Channel, changes: dict, expected: int | None) -> dict:
    from pipeline.models.entities import ProfileRevision

    if expected is not None and item.revision != expected:
        raise HTTPException(409, "Profile changed. Reload before saving.")
    before = profile_data(item)
    if "settings_json" in changes:
        changes["settings_json"] = {**(item.settings_json or {}), **changes["settings_json"]}
    if isinstance(item, Avatar):
        _identity_update(item, changes)
    for key, value in changes.items():
        setattr(item, key, value)
    if not db.is_modified(item):
        return before
    db.add(ProfileRevision(kind="character" if isinstance(item, Avatar) else "channel",
                           profile_id=item.id, revision=item.revision, data_json=before))
    try:
        db.commit()
    except (IntegrityError, StaleDataError) as exc:
        db.rollback()
        raise HTTPException(409, "Profile changed or the channel name is already in use. Reload before saving.") from exc
    db.refresh(item)
    return profile_data(item)


def revisions(db: Session, item: Avatar | Channel) -> list[dict]:
    from pipeline.models.entities import ProfileRevision

    kind = "character" if isinstance(item, Avatar) else "channel"
    prior = db.scalars(select(ProfileRevision.data_json).where(
        ProfileRevision.kind == kind, ProfileRevision.profile_id == item.id,
    ).order_by(ProfileRevision.revision.desc()))
    return [profile_data(item), *prior]


def reference_path(character: Avatar, index: int) -> Path:
    paths = [character.reference_image_path, *(character.settings_json or {}).get("reference_images", [])]
    distinct = list(dict.fromkeys(path for path in paths if path))
    if index < 0 or index >= len(distinct):
        raise HTTPException(404, "Reference image not found")
    image = Path(distinct[index]).resolve()
    root = settings.aivatar_workspace.resolve()
    if (not any(image.is_relative_to(root / folder) for folder in ("uploads", "characters"))
            or image.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} or not image.is_file()):
        raise HTTPException(404, "Reference image not found")
    return image
