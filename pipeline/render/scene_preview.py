from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.studio.authorization import require_cached_presenter
from pipeline.models.entities import Asset, Project, Scene
from pipeline.providers.mock import MockVideoProvider
from pipeline.render.composite import compose_presenter_scene
from pipeline.render.ffmpeg import sha256
from pipeline.render.graph import project_dirs, render_scene, render_still_with_motion
from pipeline.render.media import normalize_video
from pipeline.render.profile import DELIVERY_FPS, dimensions


def latest_scene_asset(db: Session, scene_id: str, kind: str) -> Asset | None:
    return db.scalars(
        select(Asset)
        .where(Asset.scene_id == scene_id, Asset.kind == kind)
        .order_by(Asset.created_at.desc())
    ).first()


def render_scene_preview(
    db: Session,
    project: Project,
    scene: Scene,
    *,
    visual_path: str | None = None,
    force: bool = False,
) -> Path:
    if scene.project_id != project.id:
        raise ValueError("The preview scene does not belong to this project.")
    presenter = None
    if scene.type in {"PRESENTER", "SPLIT", "PIP"}:
        presenter = latest_scene_asset(db, scene.id, "presenter_clip")
        if not presenter or not Path(presenter.path).exists():
            raise ValueError("Scene has no presenter_clip; generate the presenter first")
        require_cached_presenter(db, project, presenter)
    dirs = project_dirs(settings.aivatar_workspace, project.id)
    width, height = dimensions(project.aspect_ratio, project.resolution)
    output = dirs["render"] / f"preview_scene_{scene.ordinal:03}_{width}x{height}_{DELIVERY_FPS}fps.mp4"
    if not force and not visual_path and scene.render_path == str(output) and scene.render_hash and output.exists():
        return output

    duration = scene.end - scene.start
    visual = None
    if scene.type != "PRESENTER":
        if visual_path:
            visual = Path(visual_path)
            if not visual.is_file():
                raise FileNotFoundError(visual)
        else:
            existing = latest_scene_asset(db, scene.id, "visual") or latest_scene_asset(db, scene.id, "visual_clip")
            if existing and Path(existing.path).is_file():
                visual = Path(existing.path)
        if visual and visual.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            visual = render_still_with_motion(visual, dirs["cache"] / f"preview_{scene.id}.mp4",
                                              duration, scene.motion, width, height)

    if presenter:
        if scene.type in {"SPLIT", "PIP"} and visual is None:
            visual = MockVideoProvider().generate(
                scene.visual_prompt, duration, dirs["cache"] / f"preview_visual_{scene.id}",
                width=width, height=height, fps=DELIVERY_FPS,
            ).path
        layout = {"presenter_side": scene.presenter_position, **(scene.layout_json or {})}
        compose_presenter_scene(scene.type, Path(presenter.path), visual, output, duration, layout,
                                width=width, height=height, fps=DELIVERY_FPS)
    elif visual:
        normalize_video(visual, output, width, height, duration)
    else:
        from pipeline.director.timeline import PlannedScene

        render_scene(
            PlannedScene(scene.ordinal, scene.start, scene.end, scene.type, scene.visual_prompt, scene.motion),
            output, width, height, DELIVERY_FPS,
        )
    scene.render_path = str(output)
    scene.render_hash = sha256(output)
    db.add(scene)
    db.commit()
    return output
