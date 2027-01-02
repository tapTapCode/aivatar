"""Measure a managed original and build local Studio library previews."""
from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from pipeline.render.ffmpeg import sha256
from pipeline.render.profile import DELIVERY_ENCODER, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT, fps_from_stream

# Pin both readers to the supported local formats. An uploaded playlist must
# never cause a probe or preview to fetch another file or open a network URL.
_IMAGES = {".png": "png_pipe", ".jpg": "jpeg_pipe", ".jpeg": "jpeg_pipe", ".webp": "webp_pipe"}
_FORMATS = {**_IMAGES, ".mp4": "mov", ".mov": "mov", ".webm": "matroska"}
_MAX_BYTES = 100 * 1024 * 1024
_MAX_PIXELS = 64 * 1024 * 1024
_PREVIEW_SECONDS = 120


def _local_input(path: Path) -> list[str]:
    suffix = path.suffix.lower()
    if suffix not in _FORMATS or path.is_symlink() or not path.is_file():
        raise ValueError("Choose a local PNG, JPEG, WebP, MP4, MOV or WebM asset.")
    if not 0 < path.stat().st_size <= _MAX_BYTES:
        raise ValueError("Choose a nonempty asset up to 100 MiB.")
    return ["-protocol_whitelist", "file", "-max_pixels", str(_MAX_PIXELS),
            "-f", _FORMATS[suffix], "-i", str(path.resolve())]


def probe_upload(path: Path) -> dict:
    """Inspect the first real video track of a local Studio image or asset upload."""
    # JPEG EXIF orientation can be on the decoded frame, MOV rotation on the stream.
    fields = ("stream=index,codec_type,codec_name,width,height,sample_aspect_ratio,"
              "avg_frame_rate,r_frame_rate,duration:stream_disposition=attached_pic"
              ":stream_tags=DURATION:stream_side_data=rotation:frame_side_data=rotation"
              ":format=duration,format_name,size")
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0", "-read_intervals", "%+#1",
             "-show_entries", fields, "-of", "json", *_local_input(path)],
            capture_output=True, check=True, timeout=15,
        )
        info = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ValueError("Could not read this image or video.") from exc
    if not info.get("streams"):
        raise ValueError("The asset needs a decodable image or video track.")
    stream = info["streams"][0]
    width, height = stream.get("width", 0), stream.get("height", 0)
    if min(width, height) < 1 or width * height > _MAX_PIXELS:
        raise ValueError("Invalid or oversized source dimensions.")
    return info


def _measure(info: dict, still: bool) -> tuple[int, int, float, float]:
    stream = info["streams"][0]
    width, height = stream["width"], stream["height"]
    sar = stream.get("sample_aspect_ratio")
    if sar not in (None, "N/A", "0:1", "1:1"):
        width = round(width * Fraction(sar.replace(":", "/")))
    rotation = next((side["rotation"] for item in [stream, *info.get("frames", [])]
                     for side in item.get("side_data_list", []) if "rotation" in side), 0)
    if rotation % 180 == 90:
        width, height = height, width
    if min(width, height) < 1 or width * height > _MAX_PIXELS:
        raise ValueError("Invalid or oversized display dimensions.")
    if still:
        return width, height, 0.0, 0.0
    # WebM often records track length as a timestamp tag. Container duration
    # alone can include trailing audio, which would overstate usable footage.
    duration = float(stream.get("duration") or 0)
    if not duration and (tag := stream.get("tags", {}).get("DURATION")):
        try:
            hours, minutes, seconds = tag.split(":")
            duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        except (ValueError, OverflowError):
            pass
    duration = duration or float(info["format"].get("duration") or 0)
    if not isfinite(duration) or duration <= 0:
        raise ValueError("The video needs a measurable positive duration.")
    return width, height, duration, fps_from_stream(stream)


def _scale(width: int, height: int, limit: int) -> str:
    # FFmpeg autorotates before filtering. Fit the *display* shape to square
    # pixels and use even dimensions for the browser-compatible 4:2:0 proxy.
    factor = min(1.0, limit / max(width, height))
    w, h = (max(2, round(side * factor / 2) * 2) for side in (width, height))
    return f"scale={w}:{h}:flags=bicubic,setsar=1"


def _previews(source: list[str], width: int, height: int, duration: float,
              thumbnail: Path, proxy: Path) -> None:
    # One decode for both outputs. Only map real video, never audio or cover art.
    output = ["-map", "0:V:0", "-an", "-map_metadata", "-1", "-map_chapters", "-1"]
    jpeg = ["-frames:v", "1", "-q:v", "3", "-update", "1"]
    video = ["-t", str(min(duration, _PREVIEW_SECONDS)), "-c:v", DELIVERY_ENCODER,
             "-pix_fmt", DELIVERY_PIXEL_FORMAT,
             "-fpsmax", str(DELIVERY_FPS), "-preset", "veryfast", "-crf", "25",
             "-maxrate", "1200k", "-bufsize", "2400k", "-movflags", "+faststart"]
    with TemporaryDirectory(dir=thumbnail.parent) as temporary:
        first, second = Path(temporary) / thumbnail.name, Path(temporary) / proxy.name
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
             *source, *output, "-vf", _scale(width, height, 320), *jpeg, str(first),
             *output, "-vf", "setpts=PTS-STARTPTS," + _scale(width, height, 720),
             *(jpeg if proxy.suffix == ".jpg" else video), str(second)],
            capture_output=True, check=True, timeout=120,
        )
        if not first.stat().st_size or not second.stat().st_size:
            raise ValueError("Could not decode the asset for preview.")
        first.replace(thumbnail)
        try:
            second.replace(proxy)
        except OSError:
            thumbnail.unlink(missing_ok=True)
            raise


def ingest(path: Path, directory: Path) -> dict:
    """Process a validated local asset into its own fresh preview directory."""
    still = path.suffix.lower() in _IMAGES
    try:
        width, height, duration, fps = _measure(probe_upload(path), still)
        checksum = sha256(path)
        if directory.is_symlink():
            raise ValueError("Invalid preview directory.")
        directory = directory.resolve()
        thumbnail = directory / "thumbnail.jpg"
        proxy = directory / ("proxy.jpg" if still else "proxy.mp4")
        if any(p.exists() or p.is_symlink() for p in (thumbnail, proxy)):
            raise ValueError("The preview files already exist.")
        directory.mkdir(parents=True, exist_ok=True)
        _previews(_local_input(path), width, height, duration, thumbnail, proxy)
    except (OSError, subprocess.SubprocessError, KeyError, ZeroDivisionError) as exc:
        raise ValueError("Unable to read this asset or create its previews.") from exc

    warnings = []
    if min(width, height) < 720:
        warnings.append("Low resolution. The short edge is under 720 pixels.")
    if not still:
        if duration < 3:
            warnings.append("Short clip. Shots longer than the original may repeat.")
        if not fps:
            warnings.append("Unknown source frame rate.")
        elif abs(fps - DELIVERY_FPS) > 0.1:
            warnings.append(f"Source is {fps:.2f} fps. Studio delivers {DELIVERY_FPS} fps.")
        if duration > _PREVIEW_SECONDS:
            warnings.append(f"Preview limited to the first {_PREVIEW_SECONDS} seconds.")
    return {
        "width": width, "height": height, "duration": duration, "fps": fps,
        "is_still": still, "warnings": warnings, "thumbnail_path": str(thumbnail),
        "proxy_path": str(proxy), "checksum": checksum,
    }
