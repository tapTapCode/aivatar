"""Delivery frames, encoder settings and source measurements shared by all render paths."""
from __future__ import annotations

from fractions import Fraction
from typing import Literal


DELIVERY_FPS = 30
DELIVERY_TIMESCALE = 15360
DELIVERY_CODEC = "h264"
DELIVERY_ENCODER = "libx264"
Resolution = Literal["720p", "1080p", "1440p"]
AspectRatio = Literal["16:9", "9:16", "1:1", "4:5"]
DELIVERY_CRF = 17
DELIVERY_PRESET = "slow"
DELIVERY_PIXEL_FORMAT = "yuv420p"
DELIVERY_SAMPLE_ASPECT_RATIO = "1"
DELIVERY_DIMENSIONS = {
    "1440p": {"16:9": (2560, 1440), "9:16": (1440, 2560), "1:1": (1440, 1440), "4:5": (1440, 1800)},
    "1080p": {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)},
    "720p": {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720), "4:5": (720, 900)},
}


def dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    return DELIVERY_DIMENSIONS[resolution][aspect_ratio]


def source_dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    """Target frame before applying provider-specific limits."""
    return dimensions(aspect_ratio, resolution)


def fps_from_stream(stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = Fraction(str(stream.get(key)))
        except (ValueError, ZeroDivisionError):
            continue
        if rate > 0:
            return float(rate)
    return 0.0


def source_quality(stream: dict, width: int, height: int, requested: tuple[int, int] | None = None) -> dict:
    """Measure the original frame before any local scaling. Report request limits separately."""
    w, h = stream.get("width", 0), stream.get("height", 0)
    if any(item.get("rotation", 0) % 180 for item in stream.get("side_data_list", [])):
        w, h = h, w
    state = "unknown"
    if w and h:
        state = "native" if w >= width and h >= height else "upscaled"
        if state == "upscaled" and requested and (requested[0] < width or requested[1] < height):
            state = "downgraded"
    return {"state": state, "width": w, "height": h, "fps": fps_from_stream(stream),
            "requested": list(requested) if requested else None, "delivery": [width, height],
            "upscaled": state in {"upscaled", "downgraded"}}


def scene_duration(start: float, end: float) -> float:
    """Round absolute boundaries to the same frame grid to prevent cumulative drift."""
    return (round(end * DELIVERY_FPS) - round(start * DELIVERY_FPS)) / DELIVERY_FPS


def conform_filter(width: int, height: int, source_fps: float = 0.0, fps: int = DELIVERY_FPS, *,
                   contain: bool = False, preserve_frames: bool = False) -> str:
    """Conform motion and display SAR. Fit evidence without cropping its edges."""
    if contain:
        filters = [
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x0b1220",
        ]
    else:
        filters = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos",
            f"crop={width}:{height}",
        ]
    # Keep original exposures on shots with rapid motion or occlusion. Optical
    # flow can invent a second edge in these cases, especially on moving limbs.
    if 0 < source_fps < fps and not preserve_frames:
        # Interpolate at source size and pad the look-ahead window at EOF.
        filters[0:0] = ["tpad=stop_mode=clone:stop=2",
                        f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"]
    else:
        filters.append(f"fps={fps}:round=near")
    filters.append(f"setsar={DELIVERY_SAMPLE_ASPECT_RATIO}")
    return ",".join(filters)
