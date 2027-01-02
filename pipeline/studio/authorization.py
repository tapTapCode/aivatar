"""Check current grants before using a saved character, including cached media."""
from __future__ import annotations

from sqlalchemy.orm import Session

from pipeline.models.entities import Asset, Avatar, Project
from pipeline.product import ConsentStatus

LOCAL_VOICES = {"mock_voice", "imported_audio"}
LOCAL_PRESENTERS = {"mock_presenter", "manual_presenter_import"}


def _live_character(db: Session, avatar_id: str | None, channel_id: str | None) -> Avatar:
    # A worker may have loaded this row before somebody revoked permission.
    avatar = db.get(Avatar, avatar_id, populate_existing=True) if avatar_id else None
    if not avatar or (channel_id is not None and avatar.channel_id != channel_id):
        raise ValueError("Choose an authorized character belonging to this channel.")
    return avatar


def _check_grants(avatar: Avatar, *, likeness: bool, pinned: dict | None = None) -> None:
    from pipeline.studio.profiles import epoch

    for permission in (("voice", "likeness") if likeness else ("voice",)):
        status = f"{permission}_consent_status"
        if getattr(avatar, status) != ConsentStatus.CONFIRMED:
            raise ValueError(f"Confirm permission to use this character's {permission}.")
        if pinned is not None and (pinned.get(status) != ConsentStatus.CONFIRMED
                                   or pinned.get(f"{permission}_epoch", 1) != epoch(avatar, permission)):
            raise ValueError(f"Character {permission} authorization changed. Review the current profile in a new draft.")


def _authorized_character(db: Session, project: Project, *, likeness: bool) -> Avatar:
    live = _live_character(db, project.avatar_id, project.channel_id)
    snapshot = (project.production_json or {}).get("profile_snapshot")
    pinned = snapshot.get("character") if snapshot else None
    if snapshot and (not pinned or pinned.get("id") != live.id or pinned.get("channel_id") != project.channel_id):
        raise ValueError("The saved character does not match the project channel and identity.")
    _check_grants(live, likeness=likeness, pinned=pinned)
    return live


def authorization_errors(db: Session, project: Project) -> list[str]:
    """Revalidate at execution time even when all voice/presenter assets already exist."""
    options = project.production_json or {}
    if options.get("mode") == "demo":
        return []
    host = options.get("presenter_target", project.presenter_target) > 0 or any(
        scene.type in {"PRESENTER", "SPLIT", "PIP"} for scene in project.scenes
    )
    if not host and options.get("narration_path"):
        return []
    try:
        avatar = _authorized_character(db, project, likeness=host)
        if not options.get("narration_path") and avatar.voice_provider not in LOCAL_VOICES:
            _match_voice(avatar, avatar.voice_provider, None)
    except ValueError as exc:
        return [str(exc)]
    return []


def _match_voice(avatar: Avatar, provider: str, voice_id: str | None) -> str | None:
    if provider != avatar.voice_provider or (voice_id and voice_id != avatar.voice_id):
        raise ValueError("Use the character's authorized voice provider and voice ID.")
    if not (avatar.voice_id or "").strip():
        raise ValueError("Save an explicit voice ID on the character before generating speech.")
    return avatar.voice_id


def require_voice(db: Session, project: Project, provider: str, voice_id: str | None) -> str | None:
    if provider in LOCAL_VOICES:
        return None
    if (project.production_json or {}).get("mode") == "demo":
        raise ValueError("Demo projects cannot generate a real voice.")
    avatar = _authorized_character(db, project, likeness=False)
    return _match_voice(avatar, provider, voice_id)


def require_preview_voice(db: Session, avatar_id: str, channel_id: str | None,
                          provider: str, voice_id: str | None) -> Avatar:
    avatar = _live_character(db, avatar_id, channel_id)
    _check_grants(avatar, likeness=False)
    _match_voice(avatar, provider, voice_id)
    return avatar


def require_presenter(db: Session, project: Project, *, provider_name: str | None = None) -> None:
    if provider_name in LOCAL_PRESENTERS:
        return
    if (project.production_json or {}).get("mode") == "demo":
        raise ValueError("Demo projects cannot generate a real presenter.")
    avatar = _authorized_character(db, project, likeness=True)
    if provider_name and provider_name != avatar.presenter_provider:
        raise ValueError("Use the character's authorized presenter provider.")


def require_cached_presenter(db: Session, project: Project, asset: Asset) -> None:
    """The clip’s actual provider must match the approved provider."""
    if asset.project_id != project.id:
        raise ValueError("The presenter clip does not belong to this project.")
    require_presenter(db, project, provider_name=asset.provider)
