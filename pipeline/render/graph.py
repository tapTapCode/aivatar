from __future__ import annotations

import json
import textwrap
from pathlib import Path

from pipeline.alignment.timestamps import align_script_heuristic, caption_segments, save_timestamps
from pipeline.director.timeline import PlannedScene, serialize_timeline
from pipeline.providers.mock import MockVoiceProvider
from pipeline.render.ffmpeg import run, sha256, write_caption_segments
from pipeline.render.media import delivery_qc
from pipeline.render.profile import (
    DELIVERY_CRF, DELIVERY_ENCODER, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT, DELIVERY_PRESET,
    DELIVERY_SAMPLE_ASPECT_RATIO, DELIVERY_TIMESCALE,
)

PALETTE = ["0x0b1220", "0x16213e", "0x243b55", "0x1f2937", "0x334155", "0x111827"]


def project_dirs(workspace: Path, project_id: str) -> dict[str, Path]:
    base = workspace / "projects" / project_id
    dirs = {name: base / name for name in ["audio", "images", "videos", "presenter", "captions", "cache", "render", "logs"]}
    base.mkdir(parents=True, exist_ok=True)
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    dirs["base"] = base
    return dirs


def render_scene(scene: PlannedScene, output: Path, width: int = 1920, height: int = 1080,
                 fps: int = DELIVERY_FPS) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, round(scene.end * fps) - round(scene.start * fps))
    prompt_path = output.with_suffix(".txt")
    prompt_path.write_text("\n".join(textwrap.wrap(scene.visual_prompt, width=38)), encoding="utf-8")
    prompt_arg = str(prompt_path).replace("\\", "/").replace(":", "\\:")
    text_overlay = f"drawtext=textfile='{prompt_arg}':fontcolor=white:fontsize=42:line_spacing=12:x=90:y=(h-text_h)/2:box=1:boxcolor=black@0.38:boxborderw=28"
    if scene.type == "SPLIT":
        source = f"color=c={PALETTE[scene.ordinal % len(PALETTE)]}:s={width}x{height}:r={fps}"
        effect = (f"drawbox=x=0:y=0:w={width//2}:h={height}:color=0x1e293b:t=fill,"
                  f"drawbox=x={width//2}:y=0:w={width//2}:h={height}:color=0x1e40af@0.35:t=fill,{text_overlay}")
    elif scene.type == "PRESENTER":
        source = f"testsrc2=size={width}x{height}:rate={fps}"
        effect = "drawbox=x=0:y=0:w=iw:h=90:color=0x0b1220@0.85:t=fill"
    else:
        source = f"color=c={PALETTE[(scene.ordinal - 1) % len(PALETTE)]}:s={width}x{height}:r={fps}"
        effect = f"drawgrid=width=120:height=120:thickness=1:color=white@0.08,{text_overlay}"
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", source,
         "-vf", f"{effect},setsar={DELIVERY_SAMPLE_ASPECT_RATIO}", "-frames:v", str(frames), "-an",
         "-c:v", DELIVERY_ENCODER, "-preset", DELIVERY_PRESET, "-crf", str(DELIVERY_CRF),
         "-pix_fmt", DELIVERY_PIXEL_FORMAT, "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output)])
    return output


def render_still_with_motion(image: Path, output: Path, duration: float, motion: str, width: int = 1920, height: int = 1080, fps: int = DELIVERY_FPS, preset: str = DELIVERY_PRESET) -> Path:
    from pipeline.render.motion import image_motion_filter

    output.parent.mkdir(parents=True, exist_ok=True)
    filter_chain = f"{image_motion_filter(motion, width, height, fps, duration)},setsar={DELIVERY_SAMPLE_ASPECT_RATIO}"
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(image),
        "-vf", filter_chain, "-t", f"{duration:.3f}", "-an", "-c:v", DELIVERY_ENCODER,
        "-preset", preset, "-crf", str(DELIVERY_CRF), "-pix_fmt", DELIVERY_PIXEL_FORMAT,
        "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output),
    ])
    return output


def concat_video(clips: list[Path], output: Path) -> Path:
    """Join conformed, silent scenes without rounding boundaries to MP4 milliseconds."""
    if not clips:
        raise ValueError("No video scenes to assemble")
    descriptions = []
    entries = []
    for clip in clips:
        probe = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_data_hash", "sha256",
                     "-show_entries", "stream=codec_name,extradata_hash,has_b_frames,time_base,nb_frames",
                     "-of", "json", str(clip)])
        stream = json.loads(probe.stdout)["streams"][0]
        frames = int(stream.pop("nb_frames"))
        descriptions.append(stream)
        escaped = str(clip.resolve()).replace("'", "'\\''")
        entries.extend([f"file '{escaped}'", f"duration {frames / DELIVERY_FPS:.9f}"])

    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if all(description == descriptions[0] for description in descriptions):
        concat = output.with_suffix(".ffconcat")
        concat.write_text("\n".join(entries), encoding="utf-8")
        cmd += ["-f", "concat", "-safe", "0", "-i", str(concat), "-map", "0:v:0", "-c:v", "copy"]
    else:
        # Mixing encoder configurations can leave non-monotonic decode timestamps on stream copy.
        for path in clips:
            cmd += ["-i", str(path)]
        inputs = "".join(f"[{i}:v]" for i in range(len(clips)))
        cmd += ["-filter_complex", f"{inputs}concat=n={len(clips)}:v=1:a=0[v]", "-map", "[v]",
                "-c:v", DELIVERY_ENCODER, "-crf", str(DELIVERY_CRF), "-preset", DELIVERY_PRESET,
                "-pix_fmt", DELIVERY_PIXEL_FORMAT, "-r", str(DELIVERY_FPS)]
    run([*cmd, "-an", "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output)])
    return output


def qc_final(path: Path, expected_duration: float, width: int = 1920, height: int = 1080, tolerance: float = 0.30) -> dict:
    try:
        measured = delivery_qc(path, width, height, expected_duration, tolerance=tolerance)
    except ValueError as exc:
        return {"ok": False, "errors": [str(exc)]}
    return {**measured, "ok": True, "errors": []}


def render_mock_project(workspace: Path, project_id: str, script: str, scenes: list[PlannedScene], duration: float,
                        force: bool = False, *, width: int = 1920, height: int = 1080) -> dict:
    dirs = project_dirs(workspace, project_id)
    (dirs["base"] / "script.txt").write_text(script, encoding="utf-8")
    timeline = serialize_timeline(scenes, duration)
    (dirs["base"] / "timeline.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
    (dirs["base"] / "project.json").write_text(json.dumps({"id": project_id, "duration": duration, "mode": "mock"}, indent=2), encoding="utf-8")

    voice = MockVoiceProvider().generate(script, duration, dirs["audio"])
    words = align_script_heuristic(script, voice.duration)
    timestamps = dirs["audio"] / "timestamps.json"
    save_timestamps(timestamps, words, "heuristic_mock", voice.duration)
    captions = caption_segments(words)
    srt = dirs["captions"] / "captions.srt"
    vtt = dirs["captions"] / "captions.vtt"
    write_caption_segments(captions, srt, vtt)

    rendered: list[Path] = []
    for scene in scenes:
        out = dirs["render"] / f"scene_{scene.ordinal:03}_{width}x{height}_{DELIVERY_FPS}fps.mp4"
        if force or not out.exists():
            render_scene(scene, out, width, height)
        rendered.append(out)

    visual = concat_video(rendered, dirs["render"] / "timeline_video.mp4")
    final = dirs["base"] / "final.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(visual), "-i", str(voice.path), "-i", str(srt), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", str(final)])
    qc = qc_final(final, duration, width, height)
    manifest = {
        "project_id": project_id,
        "mode": "mock",
        "scenes": [{"ordinal": scene.ordinal, "path": str(path), "sha256": sha256(path)} for scene, path in zip(scenes, rendered, strict=True)],
        "master_audio": str(voice.path),
        "timestamps": str(timestamps),
        "captions_srt": str(srt),
        "captions_vtt": str(vtt),
        "final": str(final),
        "final_sha256": sha256(final),
        "qc": qc,
    }
    (dirs["render"] / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if not qc["ok"]:
        raise RuntimeError(f"QC failed: {qc['errors']}")
    return manifest
