"""Pure editorial direction checks. No media or model calls."""
import pytest

from pipeline.director.direction import classify_subject, direct_shot
from pipeline.render.motion import image_motion_filter


def shot(text, *, context=None, kind="example", role="demonstrate", aspect="16:9", ordinal=1):
    return direct_shot(text, context=context if context is not None else text,
                       beat_kind=kind, role=role, aspect_ratio=aspect, ordinal=ordinal)


@pytest.mark.parametrize("text,category,source,check", [
    ("Two engineers greet visitors at the factory.", "people", "stock", "likeness"),
    ("The river bends around a mountain.", "locations", "stock", "location"),
    ("A red fox runs across the forest floor.", "wildlife", "stock", "species"),
    ("A translucent bead catches the light.", "objects", "generated", "illustration"),
    ("A nurse adjusts the microscope.", "tools", "generated", "technique"),
    ("Heat melts the wax into a pool.", "processes", "generated", "order"),
    ("The signed contract records a 3% increase.", "documents", "upload", "wording"),
    ("The graph compares rainfall over time.", "charts", "graphic", "scales"),
    ("Click the chart settings in the toolbar.", "interfaces", "screen_recording", "controls"),
    ("The product packaging reveals the new charger.", "product", "upload", "model"),
    ("An archival photograph shows the old city.", "historical_material", "archive", "provenance"),
])
def test_subject_guides_coverage_and_fact_checks(text, category, source, check):
    result = shot(text)
    assert (result["category"], result["source_preference"]) == (category, source)
    assert classify_subject(text.upper()) == category
    assert text in result["subject"]
    assert check in result["factual_accuracy"]
    assert "embedded text" in result["must_avoid"] and "logos" in result["must_avoid"]
    assert "quotations, figures or historical sources" in result["factual_accuracy"]
    assert set(result) == {"intent", "subject", "category", "setting", "action", "camera", "motion",
                           "framing", "source_preference", "must_show", "must_avoid", "factual_accuracy"}
    assert all(isinstance(value, str) and 0 < len(value) <= 500 for value in result.values())
    assert len(result["motion"]) <= 40
    assert result == shot(text)


@pytest.mark.parametrize("text,expected", [
    ("A bright apple rests beside a patterned carpet.", "objects"),
    ("In 1897, the bridge opened.", "historical_material"),
    ("The samples differ by 12.5%.", "charts"),
    ("The product weighs 1897 grams.", "product"),
    ("Compare the handwriting on this postcard.", "documents"),
    ("Some crystals form a lattice.", "objects"),
    ("The remaining 100 sales form the basis of our monthly comparison.", "charts"),
    ("Sign the application form.", "documents"),
])
def test_cues_respect_word_boundaries_and_context(text, expected):
    assert classify_subject(text) == expected


def test_context_recovers_an_incomplete_or_silent_cut_without_drowning_out_a_new_subject():
    beat = "The owl stays hidden until the sky grows dark."
    for fragment in ("until the sky grows dark.", ""):
        decision = shot(fragment, context=beat)
        assert decision["category"] == "wildlife"
        assert "owl" in decision["subject"]
    decision = shot("A chart compares their ranges.", context=beat)
    assert decision["category"] == "charts" and "owl" not in decision["subject"]
    assert "source labels" in decision["must_avoid"]


def test_long_or_unspaced_narration_keeps_bounded_subject_and_the_local_cue():
    text = "detail " * 400 + "the newspaper" + " held up" * 400
    decision = shot(text)
    assert "newspaper" in decision["subject"] and len(decision["subject"]) <= 500
    assert 0 < len(shot("山" * 10000)["subject"]) <= 500
    with pytest.raises(ValueError, match="narration"):
        shot("  ", context="")


def test_host_roles_focus_on_performance_and_retain_the_topic():
    text = "A chart shows the pattern."
    decisions = [shot(text, role=role) for role in ("establish", "interpret", "return", "conclude")]
    assert {item["category"] for item in decisions} == {"charts"}
    assert {item["source_preference"] for item in decisions} == {"presenter"}
    assert len({item["action"] for item in decisions}) == 4
    assert all("presenter" in item["must_show"] for item in decisions)


def test_beat_and_frame_change_the_instructions_without_changing_the_subject():
    text = "The bridge curves toward the village."
    kinds = ("hook", "claim", "explanation", "evidence", "example", "transition", "conclusion", "context")
    assert len({shot(text, kind=kind)["intent"] for kind in kinds}) == len(kinds)
    frames = [shot(text, aspect=ratio)["framing"] for ratio in ("16:9", "9:16", "4:5", "1:1")]
    assert len({frame.split(".", 1)[-1] for frame in frames}) == 4
    assert all("caption" in frame for frame in frames)
    first, second = (shot(text, ordinal=i) for i in (1, 2))
    assert first["camera"] != second["camera"] and first["motion"] != second["motion"]
    for move in (first["motion"], second["motion"]):
        assert "zoompan" in image_motion_filter(move, 640, 360, 30, 4)


@pytest.mark.parametrize("animal", ["gull", "herons", "crabs", "seals", "bats", "nesting shorebirds"])
def test_specific_wildlife_outweighs_ambiguous_verbs_and_locations(animal):
    assert classify_subject(f"A researcher records the {animal} along the coast.") == "wildlife"


@pytest.mark.parametrize("text,category", [
    ("A wax seal rests beside a baseball bat.", "objects"),
    ("Students join the fire drill.", "people"),
    ("Tap the handle of the hammer.", "tools"),
    ("A power drill sits next to the worker.", "tools"),
    ("Clear the browser history.", "interfaces"),
    ("A single gull can glide for hours.", "wildlife"),
])
def test_homonyms_do_not_override_specific_subjects(text, category):
    assert classify_subject(text) == category


def test_keep_the_subject_when_a_timed_cut_only_contains_a_location():
    beat = "For example, a gull glides over the lake."
    result = shot("over the lake.", context=beat)
    assert result["category"] == "wildlife"
    assert result["subject"] == "a gull glides over the lake."
    assert "over the lake" in result["setting"]
    assert "lake" not in shot(beat, role="interpret")["setting"]


def test_abstract_claim_prefers_a_conceptual_illustration_over_an_invented_object():
    result = shot("The underlying assumption may change the outcome.", kind="claim")
    assert result["source_preference"] == "graphic"
    assert "assumption" in result["subject"] and "unverified causation" in result["factual_accuracy"]
    assert shot("The cube has six faces.", kind="claim")["source_preference"] == "generated"


def test_environment_and_business_cutaways_keep_their_own_context():
    for text in ("Ripples appear among the reeds.", "Follow the wake until it fades downstream."):
        result = shot(text)
        assert result["category"] == "locations"
        assert "water" in result["setting"] and "evidence" in result["factual_accuracy"]
    assert shot("An otter swims downstream.")["category"] == "wildlife"
    assert shot("Last month ended with 1,100 orders.")["category"] == "charts"
    assert shot("A customer checks 12 orders on the dashboard.")["category"] == "interfaces"
    assert shot("Wake the laptop from sleep.")["category"] == "product"
