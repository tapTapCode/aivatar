"""End-to-end Studio delivery checks using only local source media."""

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import Asset, Channel, Project, RenderHistory, Scene
from pipeline.providers.mock import MockImageProvider, MockVoiceProvider
from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.media import delivery_qc
from pipeline.storage.db import Base
from pipeline.studio.planning import ProductionOptions
from pipeline.studio.production import run_production


def _decoded_video_hash(path: Path) -> str:
    return run([
        "ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-map", "0:v:0", "-f", "hash", "-",
    ]).stdout.strip()


@pytest.mark.parametrize("short_edge", [720, 1080, 1440])
@pytest.mark.parametrize("aspect_ratio", ["16:9", "9:16", "1:1", "4:5"])
def test_native_studio_delivery(tmp_path, monkeypatch, short_edge, aspect_ratio):
    # Derive expected geometry independently of the production profile table.
    x, y = map(int, aspect_ratio.split(":"))
    width, height = short_edge * x // min(x, y), short_edge * y // min(x, y)
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path / "media")
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", Decimal(0))

    clip, audio = tmp_path / "bars.mp4", tmp_path / "tone.wav"
    run([
        "ffmpeg", "-v", "error",
        "-f", "lavfi", "-i", f"smptebars=size={width}x{height}:rate=30:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
        "-map", "0:v", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-video_track_timescale", "15360", str(clip), "-map", "1:a", str(audio),
    ])
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        channel = Channel(name="Delivery matrix")
        db.add(channel)
        db.flush()
        options = ProductionOptions(
            channel_id=channel.id, name="Native delivery", script="A short test clip.",
            aspect_ratio=aspect_ratio, resolution=f"{short_edge}p", mode="production",
            presenter_target=0, narration_path=str(audio), asset_paths=[str(clip)], captions=False,
        )
        project = Project(
            channel_id=channel.id, name=options.name, script=options.script, expected_duration=2,
            aspect_ratio=aspect_ratio, resolution=options.resolution, presenter_target=0,
            production_json=options.model_dump(),
        )
        db.add(project)
        db.commit()
        result = run_production(db, project)
        assert project.state == "COMPLETED"
        history = db.scalars(select(RenderHistory).where(RenderHistory.project_id == project.id)).one()
        assert (history.width, history.height, history.fps) == (width, height, 30)
        assert history.qc_json["source_quality"]["state"] == "native"
        delivery = history.qc_json["delivery"]
        assert (delivery["width"], delivery["height"], delivery["fps"]) == (width, height, 30)
        assert (delivery["codec"], delivery["pixel_format"]) == ("h264", "yuv420p")
        assert (delivery["sar"], delivery["time_base"]) == ("1:1", "1/15360")

    final = Path(result["final"])
    streams = ffprobe(final)["streams"]
    video, = [stream for stream in streams if stream["codec_type"] == "video"]
    narration, = [stream for stream in streams if stream["codec_type"] == "audio"]
    assert (video["width"], video["height"]) == (width, height)
    assert video["avg_frame_rate"] == video["r_frame_rate"] == "30/1"
    assert int(video["nb_frames"]) == 60
    assert (video["codec_name"], video["pix_fmt"]) == ("h264", "yuv420p")
    assert (video["sample_aspect_ratio"], video["time_base"]) == ("1:1", "1/15360")
    assert narration["codec_name"] == "aac"
    assert float(narration["duration"]) == pytest.approx(2, abs=1 / 30)
    if short_edge == 1440 and aspect_ratio == "16:9":
        assert _decoded_video_hash(final) == _decoded_video_hash(clip)


def test_mixed_studio_sources_keep_timing_and_report_original_quality(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    still = MockImageProvider().generate("original", tmp_path, width=1280, height=720).path
    low = tmp_path / "low.mp4"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=1",
         "-c:v", "libx264", str(low)])
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        channel = Channel(name="Mixed sources")
        db.add(channel)
        db.flush()
        # These three hand-cut, one-second scenes predate the 3–6s Studio director.
        options = ProductionOptions(channel_id=channel.id, name="Mixed", script="A short story.",
                                    director_version=1,
                                    resolution="720p", presenter_target=0, mode="demo",
                                    asset_paths=[str(still), str(low)], captions=False)
        project = Project(channel=channel, name=options.name, script=options.script,
                          resolution=options.resolution, production_json=options.model_dump())
        master = MockVoiceProvider().generate(options.script, 3, tmp_path)
        project.assets.append(Asset(kind="master_audio", provider=master.provider, path=str(master.path), duration=3))
        for i, (start, end) in enumerate([(0, 0.92), (0.92, 1.9), (1.9, 3)], 1):
            project.scenes.append(Scene(ordinal=i, start=start, end=end, type="FULL_VISUAL"))
        db.add(project)
        db.commit()
        result = run_production(db, project)
        assert [a.scene_id for a in project.assets if a.kind == "visual"] == [project.scenes[-1].id]
        summary = db.scalars(select(RenderHistory)).one().qc_json["source_quality"]
        assert summary["state"] == "upscaled"
        assert [s["fps"] for s in summary["sources"]] == [None, 24, None]
        delivery_qc(Path(result["final"]), 1280, 720, 3, tolerance=0.01)


def test_qc_checks_packet_spacing_even_with_a_matching_average(tmp_path):
    source = tmp_path / "uneven.mp4"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=1",
         "-vf", "settb=1/60,setpts=PTS+eq(N\\,10)", "-fps_mode", "vfr", "-enc_time_base", "1:60",
         "-video_track_timescale", "15360", "-bf", "0", str(source)])
    assert ffprobe(source)["streams"][0]["avg_frame_rate"] == "30/1"
    with pytest.raises(ValueError, match="Irregular video timestamps"):
        delivery_qc(source, 320, 180, 1, require_audio=False)
