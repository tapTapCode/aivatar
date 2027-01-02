"""Exercise Studio's persistent host layouts and the actual evidence framing."""
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.render.composite import compose_presenter_scene
from pipeline.render.ffmpeg import run
from pipeline.render.media import delivery_qc
from pipeline.studio.planning import ProductionOptions, broll_estimate, build_plan


def options(**overrides):
    return ProductionOptions(**{
        "channel_id": "channel", "avatar_id": "host", "name": "Field notes",
        "script": " ".join(f"word{i}" for i in range(40)), "scene_seconds": 5,
        "presenter_target": 0.5, "broll_provider": "kling_v3_4k", **overrides,
    })


@pytest.mark.parametrize(("layout", "host_kind", "host_seconds", "visual_charge"), [
    ("full_host", "PRESENTER", 20, 0),
    ("split_screen", "SPLIT", 10, 8.4),
    ("pip", "PIP", 10, 8.4),
    ("host_with_evidence", "SPLIT", 10, 8.4),
    ("voiceover_only", None, 0, 8.4),
    ("auto", "PRESENTER", 10, 4.2),
])
def test_layout_coverage_and_uncovered_cost(layout, host_kind, host_seconds, visual_charge):
    opt = options(layout=layout)
    plan = build_plan(opt, 20)
    scenes = plan["scenes"]
    assert plan["presenter_seconds"] == host_seconds
    assert len(scenes) == 4
    assert " ".join(s["narration"] for s in scenes) == opt.script
    assert {s["type"] for s in scenes if s["type"] != "FULL_VISUAL"} == ({host_kind} if host_kind else set())
    assert broll_estimate(opt, scenes) == visual_charge
    assert bool(scenes[0]["layout_json"].get("evidence")) == (layout == "host_with_evidence")
    assert build_plan(ProductionOptions(**opt.model_dump()), 20) == plan


@pytest.mark.parametrize("layout", ["full_host", "split_screen", "pip", "host_with_evidence"])
def test_explicit_host_layout_cannot_bypass_character_requirement(layout):
    with pytest.raises(ValidationError, match="character"):
        options(layout=layout, avatar_id=None, presenter_target=0)
    assert build_plan(options(layout=layout, presenter_target=0), 5)["presenter_seconds"] == 5


def test_full_host_never_splits_or_charges_for_an_unused_video_provider():
    opt = options(layout="full_host", script="river " * 59, scene_seconds=15)
    scenes = build_plan(opt, 30)["scenes"]
    assert len(scenes) == 2
    assert broll_estimate(opt, scenes) == 0


def test_voiceover_and_inherited_channel_defaults():
    assert options(avatar_id=None, layout="voiceover_only").presenter_target == 0
    with pytest.raises(ValidationError, match="character"):
        options(avatar_id=None, layout="auto", presenter_target=0.4)
    draft = ProductionOptions(channel_id="inherited", name="Draft", script="An opening.")
    assert "presenter_target" not in draft.model_fields_set


def test_visual_direction_includes_channel_but_not_private_character_data():
    opt = options(audience="Birders", profile_snapshot={
        "channel": {"settings_json": {"consistency": "Natural colors", "private": "unshared"}},
        "character": {"name": "unshared", "voice_id": "unshared", "settings_json": {"appearance": "unshared"}},
    })
    scene, = build_plan(opt, 5)["scenes"]
    prompt = scene["visual_prompt"]
    assert "Birders" in prompt and "Natural colors" in prompt
    assert "unshared" not in prompt
    assert build_plan(options(presenter_target=1), 15)["scenes"][1]["type"] == "SPLIT"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Requires FFmpeg")
@pytest.mark.parametrize(("layout", "width", "height"), [
    ("split_screen", 640, 360), ("pip", 360, 640),
    ("host_with_evidence", 640, 360), ("host_with_evidence", 360, 640),
])
def test_stills_and_short_presenter_fill_whole_scene(tmp_path: Path, layout, width, height):
    host, chart, out = tmp_path / "host.mp4", tmp_path / "chart.png", tmp_path / "out.mp4"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x180:r=30:d=0.1",
         "-c:v", "libx264", "-preset", "ultrafast", str(host)])
    # Red and green markers on opposite edges of a wide slide must both survive.
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "color=white:s=640x240,drawbox=x=0:y=0:w=50:h=240:c=red:t=fill,"
         "drawbox=x=590:y=0:w=50:h=240:c=lime:t=fill", "-frames:v", "1", str(chart)])
    aspect = "9:16" if width < height else "16:9"
    beat, = build_plan(options(layout=layout, aspect_ratio=aspect), 0.3)["scenes"]
    compose_presenter_scene(beat["type"], host, chart, out, 0.3, {**beat["layout_json"], "preset": "ultrafast"},
                            width=width, height=height)
    delivery_qc(out, width, height, 0.3, require_audio=False, tolerance=1 / 30)
    frame = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "0.26", "-i", str(out),
                                     "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    assert len(frame) == width * height * 3

    def pixel(x, y):
        start = (y * width + x) * 3
        return frame[start:start + 3]

    if layout == "host_with_evidence":
        x0, y0 = (0, 224) if width < height else (224, 0)
        middle = (y0 + height) // 2
        assert pixel(x0 + 10, middle)[0] > 210
        assert pixel(width - 10, middle)[1] > 210
        assert pixel(x0 + 10, middle)[1] < 40
        assert pixel(width - 10, middle)[0] < 40
        assert max(pixel(x0 + 10, y0 + 10)) < 65  # padded region
    host_x, host_y = (260, 540) if layout == "pip" else (90, 90)
    red, green, blue = pixel(host_x, host_y)
    assert blue > 200 and max(red, green) < 40
