from pathlib import Path

from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.profile import DELIVERY_CRF, DELIVERY_DIMENSIONS, DELIVERY_FPS, DELIVERY_PIXEL_FORMAT, DELIVERY_PRESET, DELIVERY_SAMPLE_ASPECT_RATIO, conform_filter, dimensions, source_dimensions
from pipeline.providers.mock import MockImageProvider, MockVideoProvider


def test_1080p_source_frame_matches_each_delivery_aspect_ratio():
    assert source_dimensions("16:9", "1080p") == (1920, 1080)
    assert source_dimensions("9:16", "1080p") == (1080, 1920)
    assert source_dimensions("1:1", "1080p") == (1080, 1080)
    assert source_dimensions("4:5", "1080p") == (1080, 1350)
    assert dimensions("9:16", "720p") == (720, 1280)


def test_low_fps_conform_uses_optical_flow_and_delivery_profile():
    assert "minterpolate=fps=30" in conform_filter(1920, 1080, 24)
    assert "fps=30" in conform_filter(1920, 1080, 30)
    assert DELIVERY_FPS == 30
    assert DELIVERY_CRF == 17
    assert DELIVERY_PRESET == "slow"
    assert DELIVERY_PIXEL_FORMAT == "yuv420p"
    assert DELIVERY_SAMPLE_ASPECT_RATIO == "1"
    assert DELIVERY_DIMENSIONS["1080p"]["16:9"] == (1920, 1080)


def test_mock_providers_honor_requested_native_frame(tmp_path: Path):
    image = MockImageProvider().generate("test", tmp_path / "image", width=720, height=1280)
    video = MockVideoProvider().generate("test", 0.2, tmp_path / "video", width=1080, height=1080, fps=30)
    image_info = ffprobe(image.path)
    video_info = ffprobe(video.path)
    image_stream = next(item for item in image_info["streams"] if item["codec_type"] == "video")
    video_stream = next(item for item in video_info["streams"] if item["codec_type"] == "video")
    assert (image_stream["width"], image_stream["height"]) == (720, 1280)
    assert (video_stream["width"], video_stream["height"]) == (1080, 1080)


def test_still_motion_delivery_frame_has_square_sample_aspect_ratio(tmp_path: Path):
    from pipeline.render.graph import render_still_with_motion

    image = MockImageProvider().generate("test", tmp_path / "image", width=1920, height=1080)
    rendered = render_still_with_motion(image.path, tmp_path / "rendered.mp4", 0.2, "slow_push_in")
    stream = next(item for item in ffprobe(rendered)["streams"] if item["codec_type"] == "video")
    assert (stream["width"], stream["height"]) == (1920, 1080)
    assert stream["avg_frame_rate"] == "30/1"
    assert stream["sample_aspect_ratio"] == "1:1"
