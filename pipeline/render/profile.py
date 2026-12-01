"""Shared production media profile.

Every generated asset is requested and conformed to the selected delivery frame;
we do not rely on a final 720p-to-1080p stretch to make an export look finished.
"""
from __future__ import annotations

from fractions import Fraction


DELIVERY_FPS = 30
DELIVERY_CRF = 17
DELIVERY_PRESET = "slow"
DELIVERY_PIXEL_FORMAT = "yuv420p"
DELIVERY_SAMPLE_ASPECT_RATIO = "1"
DELIVERY_DIMENSIONS = {
    "1080p": {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)},
    "720p": {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720), "4:5": (720, 900)},
}


def dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    return DELIVERY_DIMENSIONS[resolution][aspect_ratio]


def source_dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    """Return the native generation frame for a project.

    A 1080p project asks providers for its full 1080p delivery frame.  The LTX
    worker snaps dimensions to its required multiple of 32, then its output is
    conformed with high-quality scaling rather than blindly stretched.
    """
    return dimensions(aspect_ratio, resolution)


def fps_from_stream(stream: dict) -> float:
    value = str(stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1")
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return 0.0


def conform_filter(width: int, height: int, source_fps: float = 0.0, fps: int = DELIVERY_FPS) -> str:
    """High-quality scale/crop, optional motion interpolation, and display SAR."""
    filters = [
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos",
        f"crop={width}:{height}",
    ]
    # Native 24/25 fps model output receives optical-flow interpolation.  Do not
    # interpolate clips that are already at the delivery frame rate.
    if source_fps and source_fps < fps - 0.25:
        filters.append(f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1")
    else:
        filters.append(f"fps={fps}")
    filters.append(f"setsar={DELIVERY_SAMPLE_ASPECT_RATIO}")
    return ",".join(filters)
