from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.render.ffmpeg import run
from pipeline.render.media import normalize_video, source_filter
from pipeline.render.profile import (
    DELIVERY_CRF, DELIVERY_ENCODER, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT, DELIVERY_PRESET, DELIVERY_TIMESCALE,
)


def _rounded_alpha(radius: int) -> str:
    r = max(0, int(radius))
    if not r:
        return "format=rgba"
    # Alpha-out pixels lying outside any of the four corner quarter-circles.
    outside = (
        f"gt(lt(X,{r})*lt(Y,{r})*gt(pow(X-{r},2)+pow(Y-{r},2),pow({r},2))"
        f"+gt(X,W-{r})*lt(Y,{r})*gt(pow(X-(W-{r}),2)+pow(Y-{r},2),pow({r},2))"
        f"+lt(X,{r})*gt(Y,H-{r})*gt(pow(X-{r},2)+pow(Y-(H-{r}),2),pow({r},2))"
        f"+gt(X,W-{r})*gt(Y,H-{r})*gt(pow(X-(W-{r}),2)+pow(Y-(H-{r}),2),pow({r},2)),0)"
    )
    return f"format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if({outside},0,255)'"


def compose_full_presenter(
    presenter: Path,
    output: Path,
    duration: float,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = DELIVERY_FPS,
    preset: str = DELIVERY_PRESET,
) -> Path:
    return normalize_video(presenter, output, width, height, duration, fps=fps, preset=preset)


def compose_split(
    presenter: Path,
    visual: Path,
    output: Path,
    duration: float,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = DELIVERY_FPS,
    presenter_side: str = "left",
    presenter_ratio: float = 0.40,
    margin: int = 22,
    border: int = 3,
    corner_radius: int = 22,
    preset: str = DELIVERY_PRESET,
) -> Path:
    if presenter_ratio not in {0.35, 0.40, 0.50}:
        raise ValueError("presenter_ratio must be one of 0.35, 0.40, 0.50")
    presenter_side = "right" if presenter_side == "right" else "left"
    pw = int(round(width * presenter_ratio))
    vw = width - pw
    inner_pw = max(64, pw - 2 * margin)
    inner_ph = max(64, height - 2 * margin)
    px = margin if presenter_side == "left" else width - pw + margin
    vx = pw if presenter_side == "left" else 0
    border_x = px - border
    border_y = margin - border
    border_w = inner_pw + 2 * border
    border_h = inner_ph + 2 * border

    filter_complex = (
        f"[1:v]{source_filter(visual, vw, height, fps)}[vis];"
        f"[0:v]{source_filter(presenter, inner_pw, inner_ph, fps)},{_rounded_alpha(corner_radius)}[pres];"
        f"color=c=0x0b1220:s={width}x{height}:r={fps}:d={duration}[bg];"
        f"[bg][vis]overlay=x={vx}:y=0[tmp1];"
        f"[tmp1]drawbox=x={border_x}:y={border_y}:w={border_w}:h={border_h}:color=white@0.65:t=fill[tmp2];"
        f"[tmp2][pres]overlay=x={px}:y={margin}:format=auto[out]"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(presenter), "-i", str(visual),
        "-filter_complex", filter_complex, "-map", "[out]", "-frames:v", str(max(1, round(duration * fps))), "-an",
        "-c:v", DELIVERY_ENCODER, "-preset", preset, "-crf", str(DELIVERY_CRF), "-pix_fmt", DELIVERY_PIXEL_FORMAT,
        "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output),
    ])
    return output


def compose_pip(
    presenter: Path,
    visual: Path,
    output: Path,
    duration: float,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = DELIVERY_FPS,
    position: str = "bottom_right",
    size: float = 0.28,
    margin: int = 40,
    border: int = 4,
    corner_radius: int = 30,
    shadow: int = 14,
    preset: str = DELIVERY_PRESET,
) -> Path:
    if not 0.15 <= size <= 0.60:
        raise ValueError("PIP size must be between 0.15 and 0.60")
    # Chroma-subsampled video requires even panel dimensions.
    pip_w = 2 * round(width * size / 2)
    pip_h = 2 * round(min(pip_w * 9 / 8, height * 0.72) / 2)
    positions = {
        "top_left": (margin, margin),
        "top_right": (width - pip_w - margin, margin),
        "bottom_left": (margin, height - pip_h - margin),
        "bottom_right": (width - pip_w - margin, height - pip_h - margin),
    }
    x, y = positions.get(position, positions["bottom_right"])
    filter_complex = (
        f"[1:v]{source_filter(visual, width, height, fps)},tpad=stop_mode=clone:stop_duration={duration}[vis];"
        f"[0:v]{source_filter(presenter, pip_w, pip_h, fps)},{_rounded_alpha(corner_radius)}[pres];"
        f"[vis]drawbox=x={x-shadow}:y={y-shadow}:w={pip_w+shadow*2}:h={pip_h+shadow*2}:color=black@0.35:t=fill[tmp0];"
        f"[tmp0]drawbox=x={x-border}:y={y-border}:w={pip_w+border*2}:h={pip_h+border*2}:color=white@0.75:t=fill[tmp1];"
        f"[tmp1][pres]overlay=x={x}:y={y}:format=auto[out]"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(presenter), "-i", str(visual),
        "-filter_complex", filter_complex, "-map", "[out]", "-frames:v", str(max(1, round(duration * fps))), "-an",
        "-c:v", DELIVERY_ENCODER, "-preset", preset, "-crf", str(DELIVERY_CRF), "-pix_fmt", DELIVERY_PIXEL_FORMAT,
        "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output),
    ])
    return output


def compose_presenter_scene(
    scene_type: str,
    presenter: Path,
    visual: Path | None,
    output: Path,
    duration: float,
    layout: dict[str, Any] | None = None,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = DELIVERY_FPS,
) -> Path:
    layout = layout or {}
    if scene_type == "PRESENTER":
        return compose_full_presenter(presenter, output, duration, width=width, height=height, fps=fps, preset=str(layout.get("preset", DELIVERY_PRESET)))
    if visual is None:
        raise ValueError(f"{scene_type} requires a visual clip")
    if scene_type == "SPLIT":
        return compose_split(
            presenter,
            visual,
            output,
            duration,
            width=width,
            height=height,
            fps=fps,
            presenter_side=str(layout.get("presenter_side", "left")),
            presenter_ratio=float(layout.get("presenter_ratio", 0.40)),
            margin=int(layout.get("margin", 22)),
            border=int(layout.get("border", 3)),
            corner_radius=int(layout.get("corner_radius", 22)),
            preset=str(layout.get("preset", DELIVERY_PRESET)),
        )
    if scene_type == "PIP":
        return compose_pip(
            presenter,
            visual,
            output,
            duration,
            width=width,
            height=height,
            fps=fps,
            position=str(layout.get("position", "bottom_right")),
            size=float(layout.get("size", 0.28)),
            margin=int(layout.get("margin", 40)),
            border=int(layout.get("border", 4)),
            corner_radius=int(layout.get("corner_radius", 30)),
            shadow=int(layout.get("shadow", 14)),
            preset=str(layout.get("preset", DELIVERY_PRESET)),
        )
    raise ValueError(f"Unsupported presenter scene type: {scene_type}")
