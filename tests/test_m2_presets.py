"""Channel templates and partial profile update validation."""
import pytest
from pydantic import ValidationError

from pipeline.models.schemas import ChannelCreate, AvatarCreate
from pipeline.product import profile_catalog
from pipeline.studio.planning import ProductionOptions, build_plan
from pipeline.studio.profile_fields import validate_character_settings, validate_channel_settings


def test_topic_presets_are_distinct_and_work_as_channel_and_production_defaults():
    presets = profile_catalog()["presets"]
    assert {p["id"] for p in presets} == {
        "documentary_explainer", "wildlife_nature", "business_finance",
        "history", "tutorial", "faceless_educational",
    }
    assert len({p["settings_json"]["visual_style"] for p in presets}) == len(presets) == 6
    for preset in presets:
        settings = preset["settings_json"]
        channel = ChannelCreate(
            name=preset["label"], style_preset=preset["id"], niche=preset["niche"],
            production_mode=preset["production_mode"], aspect_ratio=preset["aspect_ratio"],
            resolution=preset["resolution"], settings_json=settings,
        )
        assert channel.settings_json == settings
        for key in ("audience", "narration_tone", "visual_style", "music_mood", "consistency"):
            assert settings[key].strip()
        faceless = preset["id"] == "faceless_educational"
        options = ProductionOptions(
            channel_id="channel", name="Episode", script="A short introduction. " * 30,
            avatar_id=None if faceless else "host", aspect_ratio=channel.aspect_ratio,
            resolution=channel.resolution,
            **{k: v for k, v in settings.items() if k != "consistency"},
        )
        assert (build_plan(options)["presenter_seconds"] == 0) == faceless

    presets[0]["settings_json"]["visual_style"] = "Custom direction"
    assert profile_catalog()["presets"][0]["settings_json"]["visual_style"] != "Custom direction"


def test_legacy_defaults_remain_unchanged_and_partial_updates_keep_extensions():
    channel = ChannelCreate(name="Existing channel")
    assert (channel.aspect_ratio, channel.resolution, channel.settings_json) == ("16:9", "1080p", {})
    custom = {"custom": {"format": [" raw ", True, 3]}}
    assert validate_channel_settings({"captions": False, **custom}) == {"captions": False, **custom}
    assert validate_character_settings({"wardrobe": "  Blue shirt ", **custom}) == {"wardrobe": "Blue shirt", **custom}
    assert validate_character_settings({"reference_images": []}) == {"reference_images": []}


@pytest.mark.parametrize("settings", [
    {"layout": "panorama"}, {"audience": "x" * 501}, {"narration_tone": "x" * 501},
    {"visual_style": "x" * 1001}, {"music_strategy": "random"}, {"music_volume": .401},
    {"music_mood": "  "}, {"captions": "false"}, {"caption_size": 41},
    {"words_per_minute": 79}, {"presenter_target": float("nan")}, {"voice_provider": {}},
])
def test_channel_settings_reject_invalid_production_defaults(settings):
    with pytest.raises(ValidationError):
        ChannelCreate(name="Channel", settings_json=settings)


@pytest.mark.parametrize("settings", [
    {"persona": {}}, {"motion": "x" * 1001}, {"framing": 4}, {"wardrobe": []},
    {"reference_images": ["foo.jpg", " foo.jpg "]}, {"reference_images": ["  "]},
    {"reference_images": ["bad\x00name.jpg"]}, {"reference_images": [str(n) for n in range(13)]},
])
def test_character_settings_reject_invalid_direction_and_references(settings):
    with pytest.raises(ValidationError):
        AvatarCreate(name="Character", channel_id="channel", settings_json=settings)


@pytest.mark.parametrize("validate", [validate_character_settings, validate_channel_settings])
@pytest.mark.parametrize("payload", [{"history": []}, {"_revision": 4}, {"extension": [{"profile_snapshot": {}}]}])
def test_profile_metadata_cannot_be_supplied_via_settings(validate, payload):
    with pytest.raises(ValidationError, match="managed by Studio"):
        validate(payload)
