from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import Asset, Channel, Project, Scene
from pipeline.presenter.service import generate_presenter_for_scene
from pipeline.providers.mock import MockVoiceProvider
from pipeline.providers.presenter import (
    AuthorizedHeyGenProvider, AuthorizedHiggsfieldProvider, HeyGenClient, HiggsfieldClient,
)
from pipeline.render.ffmpeg import run
from pipeline.render.profile import dimensions
from pipeline.storage.db import Base


@pytest.mark.parametrize("aspect", ["16:9", "9:16", "1:1", "4:5"])
@pytest.mark.parametrize("tier", ["720p", "1080p", "1440p"])
def test_presenter_requests_supported_sizes(tmp_path, monkeypatch, aspect, tier):
    monkeypatch.setattr(settings, "heygen_api_key", "fixture")
    monkeypatch.setattr(settings, "higgsfield_api_key", "fixture")
    requests = []

    def record(self, method, path, **kwargs):
        requests.append(kwargs["json"])
        return {"data": {"id": "fixture"}}

    monkeypatch.setattr(HeyGenClient, "_json_request", record)
    monkeypatch.setattr(HeyGenClient, "upload_asset", lambda *args: "audio")
    monkeypatch.setattr(HeyGenClient, "wait", lambda *args, **kwargs: {"video_url": "fixture"})
    monkeypatch.setattr(HeyGenClient, "download", lambda *args: None)
    options = dict(avatar_id="fixture", resolution=tier, aspect_ratio=aspect)
    capped = "1080p" if tier == "1440p" else tier
    provider = AuthorizedHeyGenProvider()
    provider.generate(tmp_path, 3, tmp_path, **options, api_mode="legacy_v2")
    w, h = dimensions(aspect, capped)
    assert requests[-1]["dimension"] == {"width": w, "height": h}
    provider.generate(tmp_path, 3, tmp_path, **options, api_mode="v3", engine="avatar_iv")
    assert requests[-1]["resolution"] == capped
    assert requests[-1]["aspect_ratio"] == aspect
    provider.generate(tmp_path, 3, tmp_path, **options, api_mode="v3", engine="heygen-avatar-6")
    assert requests[-1]["resolution"] == ("2k" if tier == "1440p" else "1080p")
    assert requests[-1]["aspect_ratio"] == aspect

    monkeypatch.setattr(HiggsfieldClient, "_request", record)
    monkeypatch.setattr(HiggsfieldClient, "upload_file", lambda *args: "fixture")
    monkeypatch.setattr(HiggsfieldClient, "wait", lambda *args, **kwargs: {"video_url": "fixture"})
    monkeypatch.setattr(HiggsfieldClient, "download", lambda *args: None)
    AuthorizedHiggsfieldProvider().generate(tmp_path, 3, tmp_path, **options, reference_image_path=tmp_path)
    assert requests[-1]["resolution"] == capped


def test_import_and_resume_preserve_raw_presenter_quality(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    source = tmp_path / "input.mp4"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=0.4", str(source)])
    master = MockVoiceProvider().generate("fixture", 0.4, tmp_path / "master").path
    with Session(engine) as db:
        project = Project(name="Example", script="Fixture", channel=Channel(name="Test"), resolution="1440p")
        project.assets.append(Asset(provider="mock_voice", kind="master_audio", path=str(master)))
        scene = Scene(ordinal=1, start=0, end=0.4, type="PRESENTER")
        project.scenes.append(scene)
        db.add(project)
        db.commit()
        created = generate_presenter_for_scene(db, project, scene, manual_clip_path=str(source))
        resumed = generate_presenter_for_scene(db, project, scene)
        metadata = db.scalar(select(Asset).where(Asset.kind == "presenter_clip")).metadata_json
        quality = metadata["source_quality"]
        assert resumed["reused"] and quality == resumed["source_quality"] == created["source_quality"]
        assert quality["state"] == "upscaled"
        assert (quality["width"], quality["height"], quality["fps"]) == (320, 180, 24)
        assert quality["delivery"] == [2560, 1440]
