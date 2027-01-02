from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.cache.assets import AssetCache, cache_key
from pipeline.core.config import settings
from pipeline.core.enums import ProjectState
from pipeline.director.timeline import PlannedScene
from pipeline.director.visual_strategy import choose_visual_strategies, strategy_summary
from pipeline.models.entities import Asset, AssetCacheEntry, CostEntry, Project, Scene
from pipeline.motion_graphics.templates import MotionGraphicSpec, apply_motion_graphic
from pipeline.providers.registry import image_provider
from pipeline.providers.fal import FalFluxProvider
from pipeline.providers.images import FluxKleinProvider
from pipeline.providers.mock import MockImageProvider, MockVideoProvider
from pipeline.providers.video import LTXProvider
from pipeline.assets.broll import BROLL_PROVIDERS, request_duration
from pipeline.render.ffmpeg import ffprobe, sha256
from pipeline.render.graph import project_dirs, render_still_with_motion
from pipeline.render.media import normalize_video, video_stream
from pipeline.render.profile import DELIVERY_FPS, DELIVERY_PRESET, dimensions, scene_duration, source_quality
from pipeline.queue.resources import resource_limits


def _cache() -> AssetCache:
    return AssetCache(settings.aivatar_workspace / "cache" / "assets")


class SourceContract(NamedTuple):
    kind: str
    provider: str
    model: str
    parameters: dict
    key: str


def _source_contract(scene: Scene, strategy: str, aspect_ratio: str, resolution: str, *, mock: bool = False) -> SourceContract:
    width, height = dimensions(aspect_ratio, resolution)
    parameters = {"aspect_ratio": aspect_ratio, "resolution": resolution, "fps": DELIVERY_FPS,
                  "delivery_width": width, "delivery_height": height}
    if strategy in BROLL_PROVIDERS and not mock:
        adapter = BROLL_PROVIDERS[strategy]
        kind, provider, model = "video", adapter.name, adapter.model
        sizing = adapter.parameters(aspect_ratio, resolution, request_duration(scene.start, scene.end))
        width, height = sizing["width"], sizing["height"]
        parameters["request"] = sizing["request"]
    elif strategy == "ltx_video" or strategy in BROLL_PROVIDERS:
        provider = MockVideoProvider.name if mock else LTXProvider.name
        model = provider if mock else settings.aivatar_ltx_model
        parameters["duration"] = round(scene.end - scene.start, 3)
        if not mock:
            width, height = LTXProvider.request_dimensions(width, height)
            parameters.update(checkpoint=settings.aivatar_ltx_checkpoint, pipeline=settings.aivatar_ltx_pipeline,
                              quantization=settings.aivatar_ltx_quantization)
        kind = "video"
    else:
        kind = "image"
        provider = MockImageProvider.name if mock else settings.aivatar_image_provider
        model = provider
        if provider == FalFluxProvider.name:
            model = settings.fal_model
            width, height = FalFluxProvider.request_dimensions(width, height)
            parameters.update(steps=28, guidance_scale=2.5)
            if (scene.layout_json or {}).get("editorial"):
                # Legacy prompts receive an extra provider suffix.
                parameters["editorial"] = True
        elif provider == FluxKleinProvider.name:
            model = settings.aivatar_flux_model
            width, height = FluxKleinProvider.request_dimensions(width, height)
            parameters.update(steps=4, guidance_scale=1.0)
    parameters.update(width=width, height=height)
    key = cache_key(kind=kind, provider=provider, model=model, prompt=scene.visual_prompt, parameters=parameters)
    return SourceContract(kind, provider, model, parameters, key)


def _cache_hit_for_scene(scene: Scene, aspect_ratio: str, resolution: str, mock: bool) -> tuple[str, str] | None:
    cache = _cache()
    for strategy in ("ltx_video", "flux_motion"):
        key = _source_contract(scene, strategy, aspect_ratio, resolution, mock=mock).key
        hit = cache.peek(key)
        if hit:
            return key, strategy
    return None


def plan_visual_assets(db: Session, project: Project, *, max_ltx_scenes: int | None = None,
                       mock: bool | None = None) -> dict:
    if not project.scenes:
        raise ValueError("Project must have a scene plan before visual optimization")
    planned = [
        PlannedScene(s.ordinal, s.start, s.end, s.type, s.visual_prompt, s.motion)
        for s in project.scenes
    ]
    cached_ordinals: set[int] = set()
    cache_matches: dict[int, tuple[str, str]] = {}
    options = project.production_json or {}
    aspect_ratio = options.get("aspect_ratio", project.aspect_ratio)
    resolution = options.get("resolution", project.resolution)
    if mock is None:
        mock = options.get("mode", "demo") == "demo"
    if settings.aivatar_asset_cache_enabled:
        for scene in project.scenes:
            if scene.type == "PRESENTER":
                continue
            match = _cache_hit_for_scene(scene, aspect_ratio, resolution, mock)
            if match:
                cached_ordinals.add(scene.ordinal)
                cache_matches[scene.ordinal] = match

    decisions = choose_visual_strategies(
        planned,
        total_budget_usd=project.budget_usd,
        visual_budget_fraction=settings.aivatar_visual_budget_fraction,
        max_ltx_scenes=max_ltx_scenes if max_ltx_scenes is not None else settings.aivatar_max_ltx_scenes,
        ltx_threshold=settings.aivatar_ltx_motion_threshold,
        max_ltx_scene_seconds=settings.aivatar_max_ltx_scene_seconds,
        cached_scene_ordinals=cached_ordinals,
    )
    by_ordinal = {row.scene_ordinal: row for row in decisions}
    for scene in project.scenes:
        decision = by_ordinal[scene.ordinal]
        scene.asset_strategy = decision.strategy
        scene.motion_score = decision.motion_score
        scene.estimated_visual_cost_usd = decision.estimated_cost_usd
        scene.graphic_template = decision.template
        if decision.strategy == "cache":
            key, cached_strategy = cache_matches[scene.ordinal]
            layout = dict(scene.layout_json or {})
            layout["cache_key"] = key
            layout["cached_strategy"] = cached_strategy
            scene.layout_json = layout

    summary = strategy_summary(decisions)
    project.estimated_cost_usd = round(summary["estimated_visual_cost_usd"], 4)
    db.commit()
    return {
        "project_id": project.id,
        "budget_usd": project.budget_usd,
        "visual_budget_usd": round(project.budget_usd * settings.aivatar_visual_budget_fraction, 4),
        **summary,
        "decisions": [row.as_dict() for row in decisions],
    }


def _upsert_cache_row(db: Session, key: str, kind: str, provider: str, model: str, path: Path, metadata: dict) -> None:
    row = db.get(AssetCacheEntry, key)
    now = datetime.now(timezone.utc)
    if row is None:
        row = AssetCacheEntry(
            cache_key=key,
            kind=kind,
            provider=provider,
            model=model,
            path=str(path),
            checksum=sha256(path),
            size_bytes=path.stat().st_size,
            hit_count=0,
            metadata_json=metadata,
            created_at=now,
            last_used_at=now,
        )
        db.add(row)
    else:
        row.path = str(path)
        row.checksum = sha256(path)
        row.size_bytes = path.stat().st_size
        row.last_used_at = now
        row.metadata_json = {**(row.metadata_json or {}), **metadata}


def _record_cache_hit(db: Session, key: str) -> None:
    row = db.get(AssetCacheEntry, key)
    if row:
        row.hit_count += 1
        row.last_used_at = datetime.now(timezone.utc)


def _render_source(scene: Scene, source: Path, source_kind: str, output: Path, width: int, height: int) -> Path:
    duration = scene_duration(scene.start, scene.end)
    if source_kind == "video":
        if not scene.graphic_template:
            return normalize_video(source, output, width, height, duration)
        # The overlay includes conformance in its own filter graph.
        base = source
    else:
        base = output.with_name(output.stem + "_base.mp4") if scene.graphic_template else output
        render_still_with_motion(source, base, duration, scene.motion or "subtle_zoom", width, height, DELIVERY_FPS, DELIVERY_PRESET)
    if scene.graphic_template:
        title = scene.visual_prompt.strip()[:72] or f"Scene {scene.ordinal}"
        subtitle = "Aivatar motion graphic"
        apply_motion_graphic(
            base,
            output,
            duration,
            MotionGraphicSpec(scene.graphic_template, title, subtitle),
            width=width, height=height, fps=DELIVERY_FPS,
            preset="ultrafast" if settings.aivatar_env == "test" else DELIVERY_PRESET,
        )
    return output


def generate_visual_assets(db: Session, project: Project, *, mock: bool = True, force: bool = False,
                           retry_failed: bool = False,
                           approved_broll_provider: str | None = None,
                           scene_ids: set[str] | None = None) -> list[dict]:
    if not project.scenes:
        raise ValueError("Project must be planned first")
    if any(not scene.asset_strategy for scene in project.scenes):
        plan_visual_assets(db, project, mock=mock)
    dirs = project_dirs(settings.aivatar_workspace, project.id)
    options = project.production_json or {}
    if not mock and options.get("mode") == "demo" and options.get("broll_provider") in BROLL_PROVIDERS:
        raise ValueError("Demo projects cannot submit paid B-roll requests.")
    # The legacy asset-batch endpoint doesn't pass a scene filter. Never
    # replace a Studio upload with a generation, including forced batches.
    if not mock and options.get("broll_provider") in BROLL_PROVIDERS and options.get("asset_paths"):
        visuals = [s for s in project.scenes if s.type != "PRESENTER"]
        uncovered = {s.id for s in visuals[len(options["asset_paths"]):]}
        scene_ids = uncovered if scene_ids is None else scene_ids & uncovered
    aspect_ratio = options.get("aspect_ratio", project.aspect_ratio)
    resolution = options.get("resolution", project.resolution)
    width, height = dimensions(aspect_ratio, resolution)
    cache = _cache()
    results: list[dict] = []

    if project.state == ProjectState.PLANNING.value:
        project.state = ProjectState.ASSETS_GENERATING.value
        db.commit()

    try:
        for scene in project.scenes:
            if scene_ids is not None and scene.id not in scene_ids:
                continue
            if scene.type == "PRESENTER" or scene.asset_strategy == "presenter_only":
                continue
            duration = scene.end - scene.start
            strategy = scene.asset_strategy
            cached_strategy = (scene.layout_json or {}).get("cached_strategy") if strategy == "cache" else None
            generation_strategy = cached_strategy or strategy
            if not mock and options.get("broll_provider") in BROLL_PROVIDERS:
                generation_strategy = options["broll_provider"]
            elif not mock and generation_strategy == "kling_v3_4k":
                raise ValueError("Select Kling 4K in Studio before generating paid Kling footage.")
            adapter = None if mock else BROLL_PROVIDERS.get(generation_strategy)
            # Recompute even for a saved cache plan: tier, mock mode or provider may have changed.
            source_kind, provider_name, model, params, key = _source_contract(
                scene, generation_strategy, aspect_ratio, resolution, mock=mock,
            )
            requested = params["width"], params["height"]
            source_ext = ".mp4" if source_kind == "video" else ".png"
            local_source = dirs["cache"] / f"source_scene_{scene.ordinal:03}{source_ext}"
            cache_hit = None if force or not settings.aivatar_asset_cache_enabled else cache.get(key)
            provider_result = None

            if cache_hit:
                cache.materialize(cache_hit, local_source)
                _record_cache_hit(db, key)
                source_provider = f"cache:{cache_hit.metadata.get('provider', provider_name)}"
            else:
                if adapter:
                    # Legacy batches may reuse a cache hit but only Studio can
                    # authorize new requests after its budget and coverage checks.
                    if scene_ids is None or generation_strategy != approved_broll_provider:
                        raise ValueError("Review and approve paid B-roll generation in Studio.")
                    with resource_limits.reserve("video_gpu"):
                        provider_result = adapter().generate(
                            scene.visual_prompt, request_duration(scene.start, scene.end),
                            dirs["videos"] / f"scene_{scene.ordinal:03}" / key,
                            aspect_ratio=aspect_ratio, resolution=resolution, retry_failed=retry_failed,
                        )
                elif source_kind == "video":
                    provider = MockVideoProvider() if mock else LTXProvider()
                    with resource_limits.reserve("video_gpu"):
                        provider_result = provider.generate(
                            scene.visual_prompt,
                            duration,
                            dirs["videos"] / f"scene_{scene.ordinal:03}",
                            project_id=project.id,
                            scene_id=scene.id,
                            width=params["width"],
                            height=params["height"],
                            fps=DELIVERY_FPS,
                        )
                else:
                    provider = MockImageProvider() if mock else image_provider(settings.aivatar_image_provider)
                    image_prompt = scene.visual_prompt
                    if provider_name == "fal_flux" and not (scene.layout_json or {}).get("editorial"):
                        image_prompt = (
                            f"{scene.visual_prompt}. Create a clean cinematic supporting visual with no words, "
                            "no letters, no numbers, no captions, no labels, no logos, no watermark, and no UI text. "
                            "Leave all explanatory text to the video caption layer."
                        )
                    with resource_limits.reserve("image_gpu"):
                        provider_result = provider.generate(
                            image_prompt,
                            dirs["images"] / f"scene_{scene.ordinal:03}",
                            project_id=project.id,
                            scene_id=scene.id,
                            width=params["width"],
                            height=params["height"],
                        )
                source_provider = provider_result.provider
                local_source.parent.mkdir(parents=True, exist_ok=True)
                # Materialized cache hits can be hard links to a different tier's immutable source.
                local_source.unlink(missing_ok=True)
                shutil.copyfile(provider_result.path, local_source)

            stream = video_stream(ffprobe(local_source))
            quality = source_quality(stream, width, height, requested)
            if adapter:
                receipt = provider_result.metadata if provider_result else cache_hit.metadata.get("source_quality", {})
                quality.update(model=model, request_id=receipt.get("request_id"), request=params["request"])
            if source_kind == "image":
                # Still-image demuxers report a synthetic default frame rate.
                quality["fps"] = None
            if provider_name == LTXProvider.name:
                # Distilled LTX always includes a model-side 2x spatial upsampling stage.
                quality["provider_upscale_factor"] = 2
                if quality["state"] == "native":
                    quality["state"] = "upscaled"
                    quality["upscaled"] = True
            if provider_result is not None and settings.aivatar_asset_cache_enabled:
                cache_hit = cache.put(key, local_source, {
                    "kind": source_kind, "provider": source_provider, "model": model,
                    "parameters": params, "prompt": scene.visual_prompt, "source_quality": quality,
                })
                _upsert_cache_row(db, key, source_kind, source_provider, model, cache_hit.path, cache_hit.metadata)

            visual = dirs["videos"] / f"visual_scene_{scene.ordinal:03}.mp4"
            with resource_limits.reserve("ffmpeg"):
                _render_source(scene, local_source, source_kind, visual, width, height)
            checksum = sha256(visual)
            db.add(Asset(
                project_id=project.id,
                scene_id=scene.id,
                kind="visual",
                provider=source_provider,
                path=str(visual),
                duration=duration,
                checksum=checksum,
                cache_key=key,
                metadata_json={
                    "strategy": strategy,
                    "generation_strategy": generation_strategy,
                    "source_kind": source_kind,
                    "source_path": str(local_source),
                    "source_quality": quality,
                    "model": model,
                    "cache_hit": provider_result is None,
                    "motion": scene.motion,
                    "graphic_template": scene.graphic_template,
                },
            ))
            if provider_result is not None:
                meta = provider_result.metadata or {}
                db.add(CostEntry(
                    project_id=project.id,
                    provider=provider_result.provider,
                    asset_type=source_kind,
                    gpu_model=meta.get("gpu_model"),
                    gpu_seconds=float(meta.get("gpu_seconds") or meta.get("runtime_seconds") or 0.0),
                    estimated_cost_usd=provider_result.estimated_cost_usd,
                    actual_cost_usd=provider_result.actual_cost_usd,
                    metadata_json={**meta, "strategy": strategy, "scene_id": scene.id},
                ))
            else:
                db.add(CostEntry(
                    project_id=project.id,
                    provider="asset_cache",
                    asset_type=source_kind,
                    estimated_cost_usd=0.0,
                    actual_cost_usd=0.0,
                    metadata_json={"cache_key": key, "scene_id": scene.id, "saved_generation": True},
                ))
            results.append({
                "scene_id": scene.id,
                "ordinal": scene.ordinal,
                "strategy": strategy,
                "source_kind": source_kind,
                "cache_hit": provider_result is None,
                "cache_key": key,
                "visual": str(visual),
                "source_quality": quality,
                "sha256": checksum,
            })
            db.commit()

        if project.state == ProjectState.ASSETS_GENERATING.value:
            project.state = ProjectState.ASSETS_READY.value
        project.actual_cost_usd = round(sum(x.actual_cost_usd for x in db.scalars(select(CostEntry).where(CostEntry.project_id == project.id)).all()), 4)
        db.commit()
        return results
    except Exception:
        project.state = ProjectState.FAILED.value
        db.commit()
        raise
