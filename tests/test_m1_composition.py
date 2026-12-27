from pathlib import Path
import shutil

import pytest

from pipeline.motion_graphics.templates import MotionGraphicSpec, apply_motion_graphic
from pipeline.render.composite import compose_presenter_scene
from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.profile import DELIVERY_TIMESCALE, dimensions


pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Requires FFmpeg")


@pytest.mark.parametrize("layout,aspect", [("PIP", "9:16"), ("SPLIT", "1:1"), ("GRAPHIC", "4:5")])
def test_composite_delivery_from_low_fps_inputs(tmp_path: Path, layout: str, aspect: str):
    source = tmp_path / "source.mp4"
    run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=24:duration=0.25",
         "-vf", "setsar=4/3", "-c:v", "libx264", str(source)])
    output = tmp_path / "result.mp4"
    width, height = dimensions(aspect, "1440p")
    duration = 0.21  # 6.3 frames, rounded on the same grid as the source normalizer.
    if layout == "GRAPHIC":
        apply_motion_graphic(source, output, duration, MotionGraphicSpec("lower_third", "Test", start=0),
                             width=width, height=height, preset="ultrafast")
    else:
        compose_presenter_scene(layout, source, source, output, duration, {"preset": "ultrafast"},
                                width=width, height=height)
    video, = ffprobe(output)["streams"]
    assert (video["width"], video["height"]) == (width, height)
    assert video["codec_name"] == "h264"
    assert video["pix_fmt"] == "yuv420p"
    assert video["sample_aspect_ratio"] == "1:1"
    assert video["avg_frame_rate"] == "30/1"
    assert video["time_base"] == f"1/{DELIVERY_TIMESCALE}"
    assert video["nb_frames"] == "6"


def test_matching_presenter_video_preserves_encoded_packets(tmp_path: Path):
    source = tmp_path / "presenter.mp4"
    run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=0.2",
         "-c:v", "libx264", "-preset", "ultrafast", "-video_track_timescale", str(DELIVERY_TIMESCALE), str(source)])
    output = compose_presenter_scene("PRESENTER", source, None, tmp_path / "composed.mp4", 0.2, width=1280, height=720)

    def stream_hash(path: Path) -> str:
        return run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-map", "0:v:0",
                    "-c:v", "copy", "-f", "streamhash", "-"]).stdout

    assert stream_hash(output) == stream_hash(source)
