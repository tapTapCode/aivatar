from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.audio.master import cut_audio_segment
from pipeline.core.config import settings
from pipeline.studio.authorization import LOCAL_PRESENTERS, require_cached_presenter, require_presenter
from pipeline.core.credit_guard import assert_project_budget
from pipeline.director.prompts import presenter_prompt
from pipeline.models.entities import Asset, CostEntry, Project, Scene
from pipeline.providers.base import ProviderUnavailable
from pipeline.providers.registry import presenter_provider
from pipeline.render.ffmpeg import ffprobe, sha256
from pipeline.render.graph import project_dirs
from pipeline.render.media import video_stream
from pipeline.render.profile import DELIVERY_FPS, dimensions, source_quality

PRESENTER_SCENE_TYPES = {"PRESENTER", "SPLIT", "PIP"}


def _master_audio(db: Session, project_id: str) -> Asset:
    asset = db.scalars(
        select(Asset)
        .where(Asset.project_id == project_id, Asset.kind == "master_audio")
        .order_by(Asset.created_at.desc())
    ).first()
    if not asset:
        raise ValueError("Project has no master_audio asset; generate or import narration first")
    if not Path(asset.path).exists():
        raise FileNotFoundError(asset.path)
    return asset


def _existing_presenter(db: Session, project_id: str, scene_id: str) -> Asset | None:
    return db.scalars(
        select(Asset)
        .where(
            Asset.project_id == project_id,
            Asset.scene_id == scene_id,
            Asset.kind == "presenter_clip",
        )
        .order_by(Asset.created_at.desc())
    ).first()


def _measure_clip(path: Path, width: int, height: int, metadata: dict) -> dict:
    # Manual imports are already conformed, so keep their original measurements.
    previous = metadata.get("source_quality")
    if previous and previous.get("delivery") == [width, height]:
        return previous
    if previous:
        stream = {"width": previous["width"], "height": previous["height"], "avg_frame_rate": previous["fps"]}
    else:
        try:
            stream = video_stream(ffprobe(path))
        except ValueError as exc:
            raise ProviderUnavailable("Presenter media requires a video stream") from exc
    return source_quality(stream, width, height, metadata.get("requested_dimensions"))


def _presenter_prompt(character: dict, scene: Scene) -> str:
    motion = character.get("motion") or character.get("higgsfield_motion_prompt") or (
        "Natural front-facing presenter speaking to camera with realistic blinking and subtle head movement."
    )
    directions = [
        f"{field.title()}: {character[field]}"
        for field in ("persona", "appearance", "wardrobe", "background", "framing", "consistency")
        if character.get(field)
    ]
    shot = (getattr(scene, "layout_json", None) or {}).get("editorial")
    if isinstance(shot, dict) and shot.get("role"):
        return presenter_prompt(shot, scene.type, directions, motion)
    scene_motion = scene.motion.replace("_", " ") if scene.motion else "subtle natural movement"
    return " ".join([*(d + "." for d in directions), motion, f"Scene movement: {scene_motion}.",
                     "Preserve the same face, hair, clothing, framing and identity across scenes.",
                     "Keep the mouth aligned to the supplied speech audio."])


def generate_presenter_for_scene(
    db: Session,
    project: Project,
    scene: Scene,
    *,
    provider_name: str | None = None,
    force: bool = False,
    allow_fallback: bool = True,
    manual_clip_path: str | None = None,
) -> dict[str, Any]:
    if scene.type not in PRESENTER_SCENE_TYPES:
        raise ValueError(f"Scene {scene.ordinal} ({scene.type}) does not contain a presenter")
    if scene.project_id != project.id:
        raise ValueError("The presenter scene does not belong to this project.")
    width, height = dimensions(project.aspect_ratio, project.resolution)
    existing = _existing_presenter(db, project.id, scene.id)
    if existing and (existing.locked or scene.locked) and force:
        raise ValueError("Scene or presenter asset is locked; unlock it before regeneration")
    if existing and Path(existing.path).exists() and not force:
        require_cached_presenter(db, project, existing)
        metadata = existing.metadata_json or {}
        quality = _measure_clip(Path(existing.path), width, height, metadata)
        if metadata.get("source_quality") != quality:
            existing.metadata_json = {**metadata, "source_quality": quality}
            db.commit()
        return {
            "scene_id": scene.id,
            "provider": existing.provider,
            "path": existing.path,
            "duration": existing.duration,
            "reused": True,
            "metadata": existing.metadata_json,
            "source_quality": quality,
        }

    from pipeline.studio.profiles import project_avatar

    avatar = project_avatar(db, project) if project.avatar_id else None
    primary = provider_name or (avatar.presenter_provider if avatar else "mock_presenter")
    if manual_clip_path:
        primary = "manual_presenter_import"
    if primary in LOCAL_PRESENTERS:
        # Mock/manual requests may never fall through to a real identity provider.
        avatar = None
    require_presenter(db, project, provider_name=primary)

    master = _master_audio(db, project.id)
    dirs = project_dirs(settings.aivatar_workspace, project.id)
    segment_path = dirs["audio"] / "presenter_segments" / f"scene_{scene.ordinal:03}.wav"
    cut_audio_segment(Path(master.path), scene.start, scene.end, segment_path)

    # Keep allow_fallback in the public signature for older clients. A grant
    # covers one provider, so never forward a portrait or speech to a backup.
    require_presenter(db, project, provider_name=primary)
    provider = presenter_provider(primary)
    try:
        estimated_cost = None
        if primary in {"authorized_heygen", "authorized_higgsfield"}:
            estimated_cost = assert_project_budget(
                db,
                project,
                scene.end - scene.start,
            )
        character_settings = (avatar.settings_json if avatar else {}) or {}
        result = provider.generate(
            segment_path,
            scene.end - scene.start,
            dirs["presenter"],
            project_id=project.id,
            scene_id=scene.id,
            avatar_id=avatar.provider_avatar_id if avatar else None,
            reference_image_path=avatar.reference_image_path if avatar else None,
            source_path=manual_clip_path,
            resolution=project.resolution,
            aspect_ratio=project.aspect_ratio,
            width=width,
            height=height,
            fps=DELIVERY_FPS,
            title=f"{project.name} / scene {scene.ordinal}",
            prompt=_presenter_prompt(character_settings, scene),
            model=character_settings.get("higgsfield_model"),
        )
        metadata = dict(result.metadata or {})
        if primary == "mock_presenter":
            metadata["requested_dimensions"] = [width, height]
        metadata["source_quality"] = _measure_clip(result.path, width, height, metadata)
        if estimated_cost is not None and result.estimated_cost_usd <= 0:
            result.estimated_cost_usd = estimated_cost
    except (ProviderUnavailable, FileNotFoundError, RuntimeError, TimeoutError) as exc:
        raise ProviderUnavailable(f"Presenter generation failed: {primary}: {exc}") from exc

    # Replace unlocked previous versions in the active asset set but preserve locked history.
    if existing and not existing.locked:
        db.delete(existing)
    metadata = {
        **metadata,
        "master_start": scene.start,
        "master_end": scene.end,
        "segment_audio": str(segment_path),
        "fallback_failures": [],
    }
    asset = Asset(
        project_id=project.id,
        scene_id=scene.id,
        kind="presenter_clip",
        provider=primary,
        path=str(result.path),
        duration=result.duration,
        checksum=sha256(result.path),
        metadata_json=metadata,
    )
    db.add(asset)
    gpu_seconds = float(metadata.get("gpu_seconds") or 0.0)
    db.add(
        CostEntry(
            project_id=project.id,
            provider=primary,
            asset_type="presenter",
            gpu_seconds=gpu_seconds,
            estimated_cost_usd=result.estimated_cost_usd,
            actual_cost_usd=result.actual_cost_usd,
            external_cost_usd=result.actual_cost_usd,
            metadata_json={"scene_id": scene.id, **metadata},
        )
    )
    # Any existing composite for this scene is now stale.
    scene.render_path = None
    scene.render_hash = None
    db.add(scene)
    db.commit()
    db.refresh(asset)
    return {
        "scene_id": scene.id,
        "provider": primary,
        "path": str(result.path),
        "duration": result.duration,
        "reused": False,
        "metadata": metadata,
        "source_quality": metadata["source_quality"],
    }


def generate_presenter_scenes(
    db: Session,
    project: Project,
    *,
    provider_name: str | None = None,
    force: bool = False,
    allow_fallback: bool = True,
) -> list[dict[str, Any]]:
    output = []
    for scene in project.scenes:
        if scene.type in PRESENTER_SCENE_TYPES:
            output.append(
                generate_presenter_for_scene(
                    db,
                    project,
                    scene,
                    provider_name=provider_name,
                    force=force,
                    allow_fallback=allow_fallback,
                )
            )
    return output
