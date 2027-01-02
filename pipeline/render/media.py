"""Probe, normalize and verify media at the delivery boundary."""
from __future__ import annotations

from fractions import Fraction
from math import isfinite
from pathlib import Path

from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.profile import (
    DELIVERY_CODEC, DELIVERY_CRF, DELIVERY_ENCODER, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT,
    DELIVERY_PRESET, DELIVERY_TIMESCALE, conform_filter, fps_from_stream,
)


def video_stream(info: dict) -> dict:
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic"):
            return stream
    raise ValueError("Missing video stream")


def _is_still(info: dict) -> bool:
    format_name = info["format"]["format_name"]
    return format_name.startswith("image2") or format_name.endswith("_pipe")


def _rapid_motion(source: Path, duration: float) -> bool:
    """Select one cadence for the whole shot so we never switch mid-stroke."""
    # Check at most one Studio shot. Count pixels whose luma moves by >32/255
    # between successive exposures. Two consecutive changes covering >=2% of
    # the frame catch fast contours but ignore an isolated scene cut.
    graph = ("scale=320:180:flags=area,format=yuv420p,tblend=all_mode=difference,"
             "lut=y='if(gt(val,32),255,0)',signalstats,"
             "metadata=mode=print:key=lavfi.signalstats.YAVG:file=-")
    scan = run(["ffmpeg", "-nostdin", "-v", "error", "-t", str(min(6.0, duration)),
                "-i", str(source), "-map", "0:V:0", "-an", "-vf", graph, "-f", "null", "-"])
    previous = False
    for line in scan.stdout.splitlines():
        if line.startswith("lavfi.signalstats.YAVG="):
            changed = float(line.split("=", 1)[1]) >= 255 * .02
            if changed and previous:
                return True
            previous = changed
    return False


def _filter(source: Path, info: dict, width: int, height: int, fps: int, *,
            contain: bool = False, duration: float = 6.0) -> str:
    stream = video_stream(info)
    source_fps = 0 if _is_still(info) else fps_from_stream(stream)
    filters = ["setpts=PTS-STARTPTS"]
    if stream.get("sample_aspect_ratio") not in (None, "N/A", "0:1", "1:1"):
        filters.append("scale=trunc(iw*sar/2)*2:ih:flags=lanczos,setsar=1")
    preserve = 0 < source_fps < fps and _rapid_motion(source, duration)
    filters.append(conform_filter(width, height, source_fps, fps, contain=contain, preserve_frames=preserve))
    filters.append(f"settb=1/{DELIVERY_TIMESCALE}")
    return ",".join(filters)


def source_filter(source: Path, width: int, height: int, fps: int = DELIVERY_FPS, *,
                  contain: bool = False) -> str:
    return _filter(source, ffprobe(source), width, height, fps, contain=contain)


def _matches(stream: dict, width: int, height: int, fps: int) -> bool:
    return (
        (stream["width"], stream["height"]) == (width, height)
        and stream.get("codec_name") == DELIVERY_CODEC
        and stream.get("pix_fmt") == DELIVERY_PIXEL_FORMAT
        and stream.get("sample_aspect_ratio") == "1:1"
        and fps_from_stream(stream) == fps
        and not any(item.get("rotation") for item in stream.get("side_data_list", []))
    )


def _constant_cadence(path: Path, stream: dict, fps: int) -> bool:
    # B-frames are stored out of presentation order. Check actual packet spacing
    # so an average of 30 fps cannot conceal a variable-rate stream.
    step = Fraction(1, fps) / Fraction(stream["time_base"])
    if step.denominator != 1:
        return False
    packets = run(["ffprobe", "-v", "error", "-select_streams", str(stream["index"]),
                   "-show_entries", "packet=pts", "-of", "csv=p=0", str(path)])
    try:
        pts = sorted(int(line.split(",")[0]) for line in packets.stdout.splitlines() if line)
    except ValueError:
        return False
    return bool(pts) and all(timestamp == i * step.numerator for i, timestamp in enumerate(pts))


def normalize_video(source: Path, output: Path, width: int, height: int, duration: float,
                    *, fps: int = DELIVERY_FPS, preset: str = DELIVERY_PRESET,
                    contain: bool = False) -> Path:
    """Produce a silent clip on the scene frame grid. Rewrap compatible streams losslessly."""
    if not isfinite(duration) or duration <= 0 or source.resolve() == output.resolve():
        raise ValueError("Normalization needs a positive duration and a separate output file")
    info = ffprobe(source)
    stream = video_stream(info)
    still = _is_still(info)
    frames = max(1, round(duration * fps))
    seconds = float(stream.get("duration") or info["format"].get("duration") or 0)
    copy = (not still and _matches(stream, width, height, fps)
            and abs(seconds * fps - frames) < 0.01 and _constant_cadence(source, stream, fps))
    output.parent.mkdir(parents=True, exist_ok=True)
    command = ["ffmpeg", "-y", "-loglevel", "error"]
    if still:
        command += ["-loop", "1", "-framerate", str(fps)]
    elif 0 < seconds < (frames - 0.5) / fps:
        command += ["-stream_loop", "-1"]
    command += ["-i", str(source), "-map", f"0:{stream['index']}", "-an"]
    if copy:
        command += ["-c:v", "copy"]
    else:
        filters = _filter(source, info, width, height, fps, duration=duration, contain=contain) + ",tpad=stop_mode=clone:stop=-1"
        command += ["-vf", filters, "-frames:v", str(frames), "-r", str(fps),
                    "-c:v", DELIVERY_ENCODER, "-crf", str(DELIVERY_CRF), "-preset", preset,
                    "-pix_fmt", DELIVERY_PIXEL_FORMAT]
    run([*command, "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output)])
    return output


def delivery_qc(path: Path, width: int, height: int, expected_duration: float, *,
                require_audio: bool = True, tolerance: float = 0.30) -> dict:
    info = ffprobe(path)
    video = video_stream(info)
    streams = {s["codec_type"]: s for s in info["streams"]}
    audio = streams.get("audio", {})
    duration = float(info["format"]["duration"])
    if not _matches(video, width, height, DELIVERY_FPS):
        raise ValueError(f"Expected {width}x{height} H.264 yuv420p, square pixels and {DELIVERY_FPS} fps")
    if video.get("time_base") != f"1/{DELIVERY_TIMESCALE}" or not _constant_cadence(path, video, DELIVERY_FPS):
        raise ValueError("Irregular video timestamps or wrong delivery timebase")
    if require_audio and audio.get("codec_name") != "aac":
        raise ValueError("Expected AAC audio")
    timings = [duration, float(video.get("duration", 0))]
    if require_audio:
        timings.append(float(audio.get("duration", 0)))
    if any(not isfinite(t) or t <= 0 or abs(t - expected_duration) > tolerance for t in timings):
        raise ValueError(f"Delivery duration mismatch (expected {expected_duration:.3f}s, measured {timings})")
    return {"width": video["width"], "height": video["height"], "fps": fps_from_stream(video),
            "codec": video["codec_name"], "video_codec": video["codec_name"],
            "pixel_format": video["pix_fmt"], "sar": video["sample_aspect_ratio"],
            "time_base": video["time_base"], "duration": duration, "audio_codec": audio.get("codec_name"),
            "subtitle_codec": streams.get("subtitle", {}).get("codec_name"), "size_bytes": path.stat().st_size}
