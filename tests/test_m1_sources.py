from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pipeline.assets import service
from pipeline.core.config import settings
from pipeline.models.entities import Channel, Project, Scene
from pipeline.providers.mock import MockImageProvider, MockVideoProvider
from pipeline.providers.video import LTXProvider
from pipeline.render.ffmpeg import ffprobe
from pipeline.render.profile import DELIVERY_DIMENSIONS
from pipeline.storage.db import Base


@pytest.mark.parametrize("strategy", ["flux_motion", "ltx_video"])
def test_requests_match_provider_grid_and_are_isolated_by_delivery_tier(monkeypatch, strategy):
    scene = Scene(start=0, end=1, visual_prompt="rural landscape")
    monkeypatch.setattr(settings, "aivatar_image_provider", "fal_flux")
    keys = set()
    for tier, profiles in DELIVERY_DIMENSIONS.items():
        for aspect, (w, h) in profiles.items():
            live = service._source_contract(scene, strategy, aspect, tier)
            mock = service._source_contract(scene, strategy, aspect, tier, mock=True)
            assert (mock.parameters["width"], mock.parameters["height"]) == (w, h)
            assert live.parameters["fps"] == 30
            width, height = live.parameters["width"], live.parameters["height"]
            if strategy == "flux_motion":
                assert (width, height) == {(2560, 1440): (2048, 1152), (1440, 2560): (1152, 2048)}.get((w, h), (w, h))
            else:
                assert width % 64 == height % 64 == 0
                assert w <= width < w + 64 and h <= height < h + 64
            keys.update([live.key, mock.key])
    assert len(keys) == 24


def test_flux_klein_requests_cover_delivery_without_truncating(monkeypatch):
    monkeypatch.setattr(settings, "aivatar_image_provider", "flux_klein")
    scene = Scene(start=0, end=1, visual_prompt="rural landscape")
    params = service._source_contract(scene, "flux_motion", "4:5", "1440p").parameters
    assert (params["width"], params["height"]) == (1440, 1808)


def test_ltx_video_tracks_provider_upscale_and_conforms_output(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)

    def fake_ltx(self, prompt, duration, output_dir, **kwargs):
        assert (kwargs["width"], kwargs["height"], kwargs["fps"]) == (768, 1280, 30)
        result = MockVideoProvider().generate(prompt, duration, output_dir, **kwargs)
        result.provider = self.name
        return result

    monkeypatch.setattr(LTXProvider, "generate", fake_ltx)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        project = Project(channel=Channel(name="Video"), name="Test video", script="Original",
                          resolution="720p", aspect_ratio="9:16")
        project.scenes.append(Scene(ordinal=1, start=0, end=0.3, type="FULL_VISUAL",
                                    visual_prompt="wildlife", asset_strategy="ltx_video"))
        db.add(project)
        db.commit()
        result = service.generate_visual_assets(db, project, mock=False)[0]
        assert result["source_quality"]["state"] == "upscaled"
        assert result["source_quality"]["provider_upscale_factor"] == 2
        render = ffprobe(Path(result["visual"]))["streams"][0]
        assert (render["width"], render["height"], render["avg_frame_rate"]) == (720, 1280, "30/1")


def test_source_provenance_survives_cache_hit_and_profile_change(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    monkeypatch.setattr(settings, "aivatar_asset_cache_enabled", True)
    monkeypatch.setattr(settings, "aivatar_image_provider", "fal_flux")
    requests = []

    class FakeFal:
        def generate(self, prompt, output_dir, **kwargs):
            requests.append((kwargs["width"], kwargs["height"]))
            result = MockImageProvider().generate(prompt, output_dir, **kwargs)
            result.provider = "fal_flux"
            return result

    monkeypatch.setattr(service, "image_provider", lambda _: FakeFal())
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        project = Project(channel=Channel(name="Delivery"), name="Test", script="Original",
                          resolution="1440p", aspect_ratio="16:9")
        scene = Scene(ordinal=1, start=0, end=0.2, type="FULL_VISUAL", visual_prompt="field")
        project.scenes.append(scene)
        db.add(project)
        db.commit()
        first = service.generate_visual_assets(db, project, mock=False)[0]
        assert requests == [(2048, 1152)]
        assert first["source_quality"]["state"] == "downgraded"
        assert first["source_quality"]["width"] == 2048
        assert project.assets[0].metadata_json["source_quality"] == first["source_quality"]
        render = ffprobe(Path(first["visual"]))["streams"][0]
        assert (render["width"], render["height"]) == (2560, 1440)
        second = service.generate_visual_assets(db, project, mock=False)[0]
        assert second["cache_hit"] and second["source_quality"] == first["source_quality"]
        scene.asset_strategy = "cache"
        scene.layout_json = {"cache_key": second["cache_key"], "cached_strategy": "flux_motion"}
        project.resolution = "720p"
        db.commit()
        third = service.generate_visual_assets(db, project, mock=False)[0]
        assert requests == [(2048, 1152), (1280, 720)]
        assert third["cache_key"] != second["cache_key"]
        assert third["source_quality"]["state"] == "native"
        original = service._cache().peek(first["cache_key"])
        assert ffprobe(original.path)["streams"][0]["width"] == 2048
