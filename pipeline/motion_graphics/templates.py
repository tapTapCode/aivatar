from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pipeline.render.ffmpeg import run
from pipeline.render.media import source_filter
from pipeline.render.profile import (
    DELIVERY_CRF, DELIVERY_ENCODER, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT, DELIVERY_PRESET, DELIVERY_TIMESCALE,
)


@dataclass(slots=True)
class MotionGraphicSpec:
    template: str
    title: str
    subtitle: str = ""
    start: float = 0.35
    hold: float = 3.8


def _escape(text: str) -> str:
    # FFmpeg drawtext escaping for dynamically generated project strings.
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def graphic_filter(spec: MotionGraphicSpec, width: int = 1920, height: int = 1080) -> str:
    title = _escape(spec.title[:90])
    subtitle = _escape(spec.subtitle[:120])
    end = spec.start + spec.hold
    enable = f"between(t,{spec.start:.2f},{end:.2f})"
    common = "fontcolor=white:shadowcolor=black@0.55:shadowx=2:shadowy=2"

    # Keep the 1080p layout proportions, fitting the card within portrait frames.
    scale = min(width / 1140, height / 1080)

    def px(value: int) -> int:
        return max(1, round(value * scale))

    if spec.template == "lower_third":
        return (
            f"drawbox=x={px(70)}:y=ih-{px(245)}:w={px(980)}:h={px(150)}:color=0x07111f@0.80:t=fill:enable='{enable}',"
            f"drawtext=text='{title}':x={px(105)}:y=h-{px(215)}:fontsize={px(52)}:{common}:enable='{enable}',"
            f"drawtext=text='{subtitle}':x={px(107)}:y=h-{px(148)}:fontsize={px(28)}:fontcolor=white@0.78:enable='{enable}'"
        )
    if spec.template == "callout":
        return (
            f"drawbox=x=iw-{px(650)}:y={px(115)}:w={px(560)}:h={px(230)}:color=0x0b3a78@0.88:t=fill:enable='{enable}',"
            f"drawtext=text='{title}':x=w-{px(610)}:y={px(155)}:fontsize={px(58)}:{common}:enable='{enable}',"
            f"drawtext=text='{subtitle}':x=w-{px(608)}:y={px(245)}:fontsize={px(28)}:fontcolor=white@0.82:enable='{enable}'"
        )
    if spec.template == "keyword_highlight":
        return (
            f"drawbox=x={px(220)}:y=ih/2-{px(95)}:w=iw-{px(440)}:h={px(190)}:color=black@0.62:t=fill:enable='{enable}',"
            f"drawtext=text='{title}':x=(w-text_w)/2:y=(h-text_h)/2:fontsize={px(68)}:{common}:enable='{enable}'"
        )
    # section_header is the safe default.
    return (
        f"drawbox=x=0:y=0:w=iw:h=ih:color=0x06101d@0.46:t=fill:enable='{enable}',"
        f"drawbox=x={px(150)}:y=ih/2-{px(125)}:w={px(12)}:h={px(250)}:color=0x2f80ff@0.95:t=fill:enable='{enable}',"
        f"drawtext=text='{title}':x={px(195)}:y=h/2-{px(78)}:fontsize={px(72)}:{common}:enable='{enable}',"
        f"drawtext=text='{subtitle}':x={px(198)}:y=h/2+{px(28)}:fontsize={px(34)}:fontcolor=white@0.80:enable='{enable}'"
    )


def apply_motion_graphic(
    source: Path,
    output: Path,
    duration: float,
    spec: MotionGraphicSpec,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = DELIVERY_FPS,
    preset: str = DELIVERY_PRESET,
) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    vf = (f"{source_filter(source, width, height, fps)},tpad=stop_mode=clone:stop_duration={duration},"
          f"{graphic_filter(spec, width, height)}")
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(source), "-vf", vf,
        "-frames:v", str(max(1, round(duration * fps))), "-an", "-c:v", DELIVERY_ENCODER, "-preset", preset,
        "-crf", str(DELIVERY_CRF), "-pix_fmt", DELIVERY_PIXEL_FORMAT,
        "-video_track_timescale", str(DELIVERY_TIMESCALE), str(output),
    ])
    return output
