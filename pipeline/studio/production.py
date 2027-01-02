"""One approved job: voice -> timed scenes -> media -> composition -> QC -> export."""
import json
from hashlib import sha256
import math
from pathlib import Path
from sqlalchemy import select, update
from pipeline.core.config import settings
from pipeline.core.enums import JobState
from pipeline.core.services import generate_master_voice
from pipeline.models.entities import Asset, Channel, Job, Scene, RenderHistory, CostEntry, now
from pipeline.assets.broll import BROLL_PROVIDERS
from pipeline.studio.planning import ProductionOptions, build_plan, broll_estimate, uncovered_visuals
from pipeline.studio.render_billing import render_credits, settle_render
from pipeline.studio.profiles import project_avatar
from pipeline.studio.authorization import authorization_errors
from pipeline.assets.service import generate_visual_assets
from pipeline.presenter.service import generate_presenter_for_scene
from pipeline.render.composite import compose_presenter_scene
from pipeline.render.ffmpeg import run, ffprobe
from pipeline.render.graph import concat_video, project_dirs
from pipeline.render.media import delivery_qc, normalize_video, video_stream
from pipeline.render.profile import (
    DELIVERY_CRF, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT, DELIVERY_PRESET, DELIVERY_TIMESCALE,
    dimensions, scene_duration, source_quality,
)
from pipeline.queue.resources import resource_limits


def latest_asset(db, project_id, kind):
    return db.scalars(select(Asset).where(Asset.project_id == project_id, Asset.kind == kind)
                      .order_by(Asset.created_at.desc())).first()


def _automatic_music(options: ProductionOptions) -> None:
    if options.music_strategy != "automatic" or options.music_path:
        return
    catalog = settings.aivatar_music_catalog_dir
    tracks = sorted(p for p in catalog.glob("*") if p.suffix.lower() in {".mp3", ".wav", ".m4a"})
    if tracks:
        options.music_path = str(tracks[int.from_bytes(sha256(options.music_mood.encode()).digest()[:8], "big") % len(tracks)])


def _assemble_timeline(clips: list[Path], timeline: Path, style: str) -> None:
    if style == "cut" or len(clips) == 1:
        concat_video(clips, timeline)
        return
    transition = {"crossfade": "fade", "fade": "fade", "wipeleft": "wipeleft", "slideright": "slideright"}.get(style, "fade")
    command = ["ffmpeg", "-y", "-loglevel", "error"]
    for clip in clips:
        command += ["-i", str(clip)]
    filters = []
    current = "[0:v]"
    elapsed = 0
    frames = [int(video_stream(ffprobe(clip))["nb_frames"]) for clip in clips]
    # Extend the outgoing frame only during the dissolve. Each incoming clip
    # starts at its narration beat, even on timelines with many transitions.
    for i in range(1, len(clips)):
        elapsed += frames[i - 1]
        overlap = min(10, frames[i] - 1)
        output = f"[v{i}]"
        filters.append(f"{current}tpad=stop_mode=clone:stop={overlap + 1}[pad{i}]")
        filters.append(f"[pad{i}][{i}:v]xfade=transition={transition}:duration={overlap / DELIVERY_FPS:.6f}:offset={elapsed / DELIVERY_FPS:.6f}{output}")
        current = output
    filters.append(f"{current}fps={DELIVERY_FPS},setsar=1[vfinal]")
    command += ["-filter_complex", ";".join(filters), "-map", "[vfinal]", "-an", "-c:v", "libx264",
                "-preset", DELIVERY_PRESET, "-crf", str(DELIVERY_CRF), "-pix_fmt", DELIVERY_PIXEL_FORMAT,
                "-video_track_timescale", str(DELIVERY_TIMESCALE), str(timeline)]
    run(command)


def _finish_video(timeline: Path, audio: Path, output: Path, duration: float, options: ProductionOptions, captions: Path):
    command = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(timeline), "-i", str(audio)]
    if options.music_path:
        command += ["-stream_loop", "-1", "-i", options.music_path]
        graph = (f"[1:a]asplit=2[narration][trigger];[2:a]volume={options.music_volume}[music];"
                 "[music][trigger]sidechaincompress=threshold=0.025:ratio=8:attack=20:release=350[ducked];"
                 "[narration][ducked]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[audio]")
        command += ["-filter_complex", graph, "-map", "0:v:0", "-map", "[audio]"]
    else:
        command += ["-map", "0:v:0", "-map", "1:a:0", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11"]
    filters = []
    if options.captions and captions.exists():
        # A controlled, local path is escaped for FFmpeg's filter grammar, not a shell.
        escaped = str(captions.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "'\\''")
        filters.append(f"subtitles=filename='{escaped}':force_style='FontName=DejaVu Sans,FontSize={options.caption_size},Outline=2,Shadow=0,MarginV=32,MarginL=32,MarginR=32,Alignment=2'")
    if filters:
        command += ["-vf", ",".join(filters), "-c:v", "libx264", "-preset", DELIVERY_PRESET,
                    "-crf", str(DELIVERY_CRF), "-pix_fmt", DELIVERY_PIXEL_FORMAT]
    else:
        command += ["-c:v", "copy"]
    command += ["-c:a", "aac", "-b:a", "192k", "-t", str(duration), "-video_track_timescale",
                str(DELIVERY_TIMESCALE), "-movflags", "+faststart", str(output)]
    run(command)


def _source_summary(sources: list[dict]) -> dict:
    states = {item["state"] for item in sources}
    for state in ("downgraded", "upscaled", "unknown", "native"):
        if state in states:
            return {"state": state, "sources": sources}
    return {"state": "unknown", "sources": sources}


def run_production(db, project, progress=lambda stage, fraction: None, *, job: Job | None = None,
                   retry_failed: bool = False):
    errors = authorization_errors(db, project)
    if errors:
        raise ValueError("; ".join(errors))
    options = ProductionOptions(**project.production_json)
    _automatic_music(options)
    demo = options.mode == "demo"
    dirs = project_dirs(settings.aivatar_workspace, project.id)
    avatar = project_avatar(db, project)
    channel = db.get(Channel, project.channel_id)
    progress("Preparing narration", .06)
    provider = "mock_voice" if demo else ("imported_audio" if options.narration_path else
                    avatar.voice_provider if avatar else (channel.settings_json or {}).get("voice_provider", "ai33"))
    master = latest_asset(db, project.id, "master_audio")
    if master and master.provider != provider:
        raise ValueError("Saved narration does not match the approved provider. Save a new draft.")
    if not master or not Path(master.path).is_file():
        project.state = "CREATED"
        db.commit()
        generate_master_voice(db, project, provider, voice_id=avatar.voice_id if avatar else None,
                              source_path=options.narration_path if not demo else None)
        master = latest_asset(db, project.id, "master_audio")
    duration = master.duration
    progress("Planning scenes", .16)
    plan = build_plan(options, duration)
    if not project.scenes:
        for beat in plan["scenes"]:
            db.add(Scene(project_id=project.id, ordinal=beat["ordinal"], start=beat["start"], end=beat["end"],
                         type=beat["type"], visual_prompt=beat["visual_prompt"], motion=beat["motion"],
                         asset_strategy="presenter_only" if beat["type"] == "PRESENTER" else
                                        (options.broll_provider if options.broll_provider in BROLL_PROVIDERS else "flux_motion"),
                         layout_json={**beat.get("layout_json", {}), "narration": beat["narration"]}))
        project.presenter_actual = plan["presenter_seconds"] / duration
        project.state = "PLANNING"
        db.commit(); db.refresh(project)
    profile_refs = {key: {"id": value["id"], "name": value["name"], "revision": value["revision"]}
                    for key, value in options.profile_snapshot.items() if value}
    # The exported plan is the actual persisted scene plan, including manual corrections.
    (dirs["base"] / "production-plan.json").write_text(json.dumps({"name": project.name, "duration": duration,
        "mode": options.mode, "script": project.script, "profiles": profile_refs, "layout": options.layout,
        "narration_tone": options.narration_tone, "audience": options.audience,
        "scenes": [{"ordinal": s.ordinal, "start": s.start, "end": s.end, "type": s.type,
                    "visual_prompt": s.visual_prompt, "narration": (s.layout_json or {}).get("narration", "")}
                   for s in project.scenes]}, indent=2), encoding="utf-8")
    progress("Preparing supporting visuals", .22)
    # Reuses provider-source cache after an interruption. Demo cache is isolated from paid media.
    # Uploaded creator assets take priority; the provider fills only scenes without a supplied asset.
    visual_scenes = [scene for scene in project.scenes if scene.type != "PRESENTER"]
    missing = {scene.id for scene in visual_scenes[len(options.asset_paths):]}
    if missing:
        if not demo and options.broll_provider in BROLL_PROVIDERS:
            # Imported narration or manual changes can alter the count after preflight.
            actual = [{"type": s.type, "start": s.start, "end": s.end} for s in project.scenes]
            presenter = sum(4 * math.ceil((s.end - s.start) / 60)
                            for s in project.scenes if s.type != "FULL_VISUAL")
            if broll_estimate(options, actual) + presenter > options.budget_usd:
                raise ValueError("Replanned B-roll and presenter costs exceed the project budget.")
            approved = (job.payload_json or {}).get("approved_visual_count") if job is not None else None
            if approved is None:
                # Direct calls and jobs saved before approval counts were recorded.
                approved = len(uncovered_visuals(options, build_plan(options)["scenes"]))
            if len(missing) > approved:
                raise ValueError("Narration needs additional paid B-roll. Review the new plan or add more uploads.")
        generate_visual_assets(db, project, mock=demo, scene_ids=missing, retry_failed=retry_failed,
                               approved_broll_provider=options.broll_provider)
    visuals = {}
    for asset in db.scalars(select(Asset).where(Asset.project_id == project.id, Asset.kind == "visual")
                            .order_by(Asset.created_at.desc())).all():
        if asset.scene_id and asset.scene_id not in visuals and Path(asset.path).is_file():
            visuals[asset.scene_id] = asset
    width, height = dimensions(options.aspect_ratio, options.resolution)
    clips = []
    sources = []
    uploaded_index = 0
    for index, scene in enumerate(project.scenes):
        progress(f"Producing scene {index + 1}/{len(project.scenes)}", .45 + .38 * index / len(project.scenes))
        presenter = None
        visual_source = None
        if scene.type != "PRESENTER" and uploaded_index < len(options.asset_paths):
            visual_source = Path(options.asset_paths[uploaded_index])
            uploaded_index += 1
            quality = source_quality(video_stream(ffprobe(visual_source)), width, height)
            if visual_source.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                quality["fps"] = None
            sources.append({"name": visual_source.name, "scene": scene.ordinal, **quality})
        elif scene.type != "PRESENTER" and scene.id in visuals:
            visual = visuals[scene.id]
            visual_source = Path(visual.path)
            quality = (visual.metadata_json or {}).get("source_quality") or {"state": "unknown"}
            sources.append({"name": visual.provider, "scene": scene.ordinal, **quality})
        if scene.type in {"PRESENTER", "SPLIT", "PIP"}:
            with resource_limits.reserve("presenter"):
                result = generate_presenter_for_scene(db, project, scene,
                    provider_name="mock_presenter" if demo else avatar.presenter_provider, allow_fallback=False)
                presenter = Path(result["path"])
                sources.append({"name": presenter.name, "scene": scene.ordinal,
                                **(result.get("source_quality") or {"state": "unknown"})})
        output = dirs["render"] / f"studio_scene_{scene.ordinal:04}.mp4"
        seconds = scene_duration(scene.start, scene.end)
        with resource_limits.reserve("ffmpeg"):
            if presenter:
                compose_presenter_scene(scene.type, presenter, visual_source, output, seconds,
                    layout={**(scene.layout_json or {}), "preset": DELIVERY_PRESET, "background_color": options.background_color},
                    width=width, height=height, fps=DELIVERY_FPS)
            else:
                if not visual_source:
                    raise ValueError(f"Missing visual for scene {scene.ordinal}")
                normalize_video(visual_source, output, width, height, seconds)
        scene.render_path = str(output)
        db.commit()
        clips.append(output)
    progress("Mixing music and assembling video", .85)
    timeline = dirs["render"] / "studio_timeline.mp4"
    final = dirs["base"] / "final.mp4"
    pending = dirs["base"] / "pending_final.mp4"
    project.state = "RENDERING"; db.commit()
    with resource_limits.reserve("ffmpeg"):
        if len(clips) == 1:
            timeline = clips[0]
        else:
            _assemble_timeline(clips, timeline, options.transition_style)
        _finish_video(timeline, Path(master.path), pending, duration, options, dirs["captions"] / "captions.srt")
    progress("Checking exported video", .96)
    delivery = delivery_qc(pending, width, height, duration)
    actual_duration = delivery["duration"]
    progress("Finalizing delivery", .99)
    errors = authorization_errors(db, project)
    if errors:
        raise ValueError("; ".join(errors))
    try:
        if job is not None:
            finished = now()
            updated = db.execute(update(Job).where(
                Job.id == job.id, Job.state == JobState.RUNNING.value, Job.cancel_requested.is_(False),
            ).values(state=JobState.COMPLETED.value, progress=1, finished_at=finished, heartbeat_at=finished))
            if updated.rowcount != 1:
                raise RuntimeError("Studio render stopped before delivery.")
        credits = settle_render(db, project.id, render_credits(actual_duration, demo))
        result = {"final": str(final), "duration": actual_duration, "mode": options.mode, "render_credits": credits}
        if job is not None:
            job.payload_json = {**(job.payload_json or {}), "stage": "Delivered", "result": result}
        project.state = "COMPLETED"
        project.final_duration = actual_duration
        project.error = None
        project.actual_cost_usd = sum(c.actual_cost_usd for c in db.scalars(
            select(CostEntry).where(CostEntry.project_id == project.id)).all())
        db.add(RenderHistory(project_id=project.id, output_path=str(final.resolve()), duration=actual_duration,
            width=width, height=height, fps=DELIVERY_FPS, qc_json={"mode": options.mode, "audio": True,
            "source_quality": _source_summary(sources), "delivery": delivery,
            "profiles": profile_refs, "layout": options.layout,
            "captions": options.captions, "music": bool(options.music_path), "render_credits": credits,
            "timestamp_source": "provider timestamps when available, otherwise heuristic"}))
        db.flush()
        pending.replace(final)
        db.commit()
    except Exception:
        # The worker records failures separately from the staged debit.
        db.rollback()
        raise
    return result

