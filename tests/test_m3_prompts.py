"""Check the exact text passed from Studio direction to the provider adapters."""
import shutil

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pipeline.assets import service
from pipeline.core.config import settings
from pipeline.director.prompts import visual_prompt
from pipeline.models.entities import Channel, Project, Scene
from pipeline.presenter.service import _presenter_prompt
from pipeline.providers.mock import MockImageProvider
from pipeline.storage.db import Base
from pipeline.studio.planning import ProductionOptions, build_plan


def _options(**overrides):
    return ProductionOptions(**{
        "channel_id": "channel", "avatar_id": "host", "name": "Field notes",
        "script": "A potter rolls clay into a long coil.", "layout": "voiceover_only",
        "visual_style": "Muted ochre", "audience": "Apprentices",
        "profile_snapshot": {
            "channel": {"settings_json": {"consistency": "Soft daylight", "private": "unshared"}},
            "character": {"settings_json": {"appearance": "unshared"}},
        },
        **overrides,
    })


def _scene(shot):
    return Scene(type=shot["type"], motion=shot["motion"], layout_json={"editorial": shot})


def test_corrected_visual_uses_the_reviewed_action_and_leaves_narration_untouched():
    options = _options(aspect_ratio="9:16")
    plan = build_plan(options, 5)
    edit = {"ordinal": 1, "subject": "a coil of earthenware", "setting": "a wooden bench",
            "action": "Join the ends with a dab of slip", "camera": "high oblique detail",
            "motion": "slow_push_in", "framing": "Keep the seam centered",
            "must_show": "the seam", "must_avoid": "tools in the foreground",
            "intent": "Reveal the joining technique", "factual_accuracy": "Use unfired clay only"}
    edited = _options(aspect_ratio="9:16", edit_plan_id=plan["plan_id"], shot_edits=[edit])
    shot, = build_plan(edited, 5)["scenes"]
    prompt = shot["visual_prompt"]
    assert shot["narration"] == options.script and options.script not in prompt
    assert "Illustrate:" not in prompt and "unshared" not in prompt
    for field in ("subject", "setting", "action", "camera", "framing", "intent", "must_show",
                  "must_avoid", "factual_accuracy"):
        assert shot[field] in prompt
    for text in ("slow push in", "9:16", "Muted ochre", "Soft daylight", "Apprentices",
                 "embedded text", "captions", "watermarks"):
        assert text in prompt
    assert prompt != plan["scenes"][0]["visual_prompt"]
    assert build_plan(edited, 5)["scenes"][0]["visual_prompt"] == prompt


def test_oversized_direction_preserves_constraints_channel_and_original_labels():
    shot, = build_plan(_options(script="The chart compares rainfall by year."), 5)["scenes"]
    fields = ("subject", "action", "intent", "setting", "camera", "framing", "must_show",
              "must_avoid", "factual_accuracy")
    for field in fields:
        shot[field] = f"{field}-edit " + "雨" * 460
    style = "Ink " + "a" * 980 + ". Audience: Students " + "b" * 470 + ". Keep consistent: Paper " + "c" * 950
    prompt = visual_prompt(shot, style)
    assert len(prompt) <= 1800
    assert all(f"{field}-edit" in prompt for field in fields)
    assert "Ink" in prompt and "Audience: Students" in prompt and "Keep consistent: Paper" in prompt
    assert "Preserve original source labels" in prompt and "No added embedded text" in prompt
    assert "No embedded text" not in prompt


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Requires FFmpeg")
def test_reviewed_prompt_reaches_image_adapter_without_a_conflicting_suffix(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    monkeypatch.setattr(settings, "aivatar_image_provider", "fal_flux")
    sent = []

    class LocalImage(MockImageProvider):
        def generate(self, prompt, output_dir, **kwargs):
            sent.append(prompt)
            return super().generate(prompt, output_dir, **kwargs)

    monkeypatch.setattr(service, "image_provider", lambda _: LocalImage())
    options = _options()
    reviewed = build_plan(options, 5)
    edited = _options(edit_plan_id=reviewed["plan_id"], shot_edits=[{"ordinal": 1, "source_preference": "upload"}])
    shot, = build_plan(edited, 5)["scenes"]
    assert "Preserve original source labels" in shot["visual_prompt"]
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        project = Project(channel=Channel(name="Demo"), name=options.name, script=options.script, resolution="720p")
        project.scenes.append(Scene(ordinal=1, start=0, end=.2, type=shot["type"], layout_json={"editorial": shot},
                                    visual_prompt=shot["visual_prompt"]))
        db.add(project)
        db.commit()
        service.generate_visual_assets(db, project, mock=False)
    assert sent == [shot["visual_prompt"]]


@pytest.mark.parametrize("layout", ["split_screen", "pip", "host_with_evidence"])
def test_mixed_layout_uses_different_directions_for_host_and_supporting_image(layout):
    shot, = build_plan(_options(layout=layout, aspect_ratio="4:5",
                                script="A river otter swims across the lake."), 5)["scenes"]
    shot["motion"] = "pan_right"
    presenter = _presenter_prompt({"wardrobe": "linen jacket"}, _scene(shot))
    assert shot["action"] in shot["visual_prompt"]
    for field in ("subject", "action", "camera", "setting", "must_show", "factual_accuracy"):
        assert shot[field] not in presenter
    assert "pan right" not in presenter and "linen jacket" in presenter
    assert "No text" in presenter and "eye contact" in presenter and "4:5" in presenter
    shot["role"] = "interpret"
    assert _presenter_prompt({"wardrobe": "linen jacket"}, _scene(shot)) != presenter


def test_full_host_respects_character_and_edited_delivery_without_repeating_script():
    shot, = build_plan(_options(layout="full_host"), 5)["scenes"]
    shot.update(action="Give a small nod on the last syllable", camera="Head and shoulders", framing="Soft focus",
                must_avoid="large gestures")
    character = {"persona": "Patient guide", "appearance": "Chestnut hair", "wardrobe": "linen jacket",
                 "background": "Warm plaster", "framing": "At eye level.", "consistency": "Same key light",
                 "motion": "Blink naturally", "higgsfield_motion_prompt": "unused", "private": "unused"}
    prompt = _presenter_prompt(character, _scene(shot))
    for key in ("persona", "appearance", "wardrobe", "background", "framing", "consistency", "motion"):
        assert character[key] in prompt
    assert "unused" not in prompt and shot["narration"] not in prompt and ".." not in prompt
    assert all(shot[key] in prompt for key in ("action", "camera", "framing", "must_avoid"))
    assert "16:9" in prompt and "same face" in prompt and "supplied speech audio" in prompt
    assert "facial distortion" in prompt
    long = _presenter_prompt({"appearance": "Chestnut " * 220, "higgsfield_motion_prompt": "Blink " * 600},
                             _scene(shot))
    assert len(long) <= 1500 and "Chestnut" in long and "Blink" in long
    assert "same face" in long and "supplied speech audio" in long and shot["action"] in long


def test_legacy_presenter_prompt_is_unchanged():
    scene = Scene(type="SPLIT", motion="slow_pull_out", layout_json={"narration": "Private narration"})
    assert _presenter_prompt({"persona": "Calm", "higgsfield_motion_prompt": "Nod."}, scene) == (
        "Persona: Calm. Nod. Scene movement: slow pull out. "
        "Preserve the same face, hair, clothing, framing and identity across scenes. "
        "Keep the mouth aligned to the supplied speech audio."
    )
