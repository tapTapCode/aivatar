from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.core.services import run_authorized_presenter_render, run_mock_render
from pipeline.models.entities import Asset, Avatar, Channel, Project, RenderHistory, Scene
from pipeline.providers.mock import MockVoiceProvider
from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.graph import concat_video, qc_final
from pipeline.render.media import delivery_qc
from pipeline.render.scene_preview import render_scene_preview
from pipeline.storage.db import Base


def test_mock_and_preview_honor_project_profile(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        project = Project(name="Portrait", channel=Channel(name="Local"), script="A short note.",
                          resolution="1440p", aspect_ratio="4:5", expected_duration=0.5, state="PLANNING")
        scene = Scene(project=project, ordinal=1, start=0, end=0.5, type="FULL_VISUAL", visual_prompt="Water")
        db.add(project)
        db.commit()
        manifest = run_mock_render(db, project)
        history = db.scalars(select(RenderHistory)).one()
        assert (history.width, history.height, history.fps) == (1440, 1800, 30)
        assert history.qc_json["ok"]
        assert not qc_final(Path(manifest["final"]), 0.5, 1920, 1080)["ok"]

        preview = render_scene_preview(db, project, scene)
        project.resolution = "720p"
        resized = render_scene_preview(db, project, scene)
        assert resized != preview
        video = ffprobe(resized)["streams"][0]
        assert (video["width"], video["height"]) == (720, 900)
        assert video["time_base"] == "1/15360"


def test_fractional_cuts_keep_exact_cadence_with_mixed_encoders(tmp_path: Path):
    clips = [tmp_path / "with b-frames.mp4", tmp_path / "without b-frames.mp4"]
    for path, preset in zip(clips, ["slow", "ultrafast"], strict=True):
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
             "-frames:v", "11", "-an", "-c:v", "libx264", "-preset", preset, str(path)])
    for index, sequence in enumerate(([clips[0]] * 4, clips)):
        output = concat_video(sequence, tmp_path / f"timeline_{index}.mp4")
        delivery_qc(output, 320, 180, len(sequence) * 11 / 30, require_audio=False, tolerance=0.01)


def test_presenter_delivery_records_measured_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    source = tmp_path / "presenter.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:size=720x1280:rate=30",
         "-frames:v", "15", "-c:v", "libx264", str(source)])
    with Session(engine) as db:
        channel = Channel(name="Local")
        avatar = Avatar(name="Test host", channel=channel, voice_provider="mock_voice")
        db.add(channel)
        db.flush()
        project = Project(name="Portrait", channel=channel, avatar_id=avatar.id, script="Hello",
                          resolution="720p", aspect_ratio="9:16", expected_duration=0.5, state="PLANNING")
        scene = Scene(project=project, ordinal=1, start=0, end=0.5, type="PRESENTER")
        voice = MockVoiceProvider().generate(project.script, project.expected_duration, tmp_path)
        db.add(Asset(project=project, kind="master_audio", provider=voice.provider,
                     path=str(voice.path), duration=voice.duration))
        db.commit()
        monkeypatch.setattr("pipeline.core.services.generate_presenter_scenes",
                            lambda *args, **kwargs: [{"scene_id": scene.id, "path": source}])
        run_authorized_presenter_render(db, project)
        history = db.scalars(select(RenderHistory)).one()
        assert (history.width, history.height, history.fps) == (720, 1280, 30)
        assert history.qc_json["time_base"] == "1/15360"
