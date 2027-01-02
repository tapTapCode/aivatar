"""Local editorial matching, independent of the catalog database and rendering."""
from copy import deepcopy

import pytest

from pipeline.director.direction import direct_shot
from pipeline.studio.library_match import TOPICS, matches_search, rank_assets


def asset(key, *depicted, **changes):
    return {"id": key, "title": "", "depicted": list(depicted), "eligible": True,
            "source_type": "upload", "collections": [], "topics": [], **changes}


def shot(text):
    return direct_shot(text, context=text, beat_kind="example", role="demonstrate",
                       aspect_ratio="16:9", ordinal=1)


def ids(*args, **kwargs):
    return [row["id"] for row in rank_assets(*args, **kwargs)]


@pytest.mark.parametrize("line,depicted,wrong,topic", [
    ("This sample invoice lists twelve lanterns for the spring festival.", "bill", "lantern receipt", "documents"),
    ("The receipt shows that only ten lanterns reached the hall.", "receipts", "lantern invoice", "documents"),
    ("Compare the handwriting on the postcard.", "handwritten post card", "handwritten ledger", "documents"),
    ("Check the permit on the desk.", "licence", "desk ledger", "documents"),
    ("The old ledger records each payment.", "register", "old payment receipt", "documents"),
    ("Check the ledger.", "account books", "receipt", "documents"),
    ("The signed contract records a 3% increase.", "agreement", "signed letter", "documents"),
    ("Watch a turtle sweep its front flippers down over the reef.", "sea turtles", "seal flippers reef", "wildlife"),
    ("Three birds skim the water before climbing above the reeds.", "herons", "otter reeds water", "wildlife"),
    ("The bird flies above the lake.", "dove in flight", "turtle in lake", "wildlife"),
    ("The gull glides over the lake.", "sea gulls", "eagle over the lake", "wildlife"),
    ("Sunrise brings a ribbon of gold to the winding river.", "riverbank", "forest", "nature"),
])
def test_specific_shot_cannot_use_a_different_subject_with_the_same_topic(line, depicted, wrong, topic):
    options = [asset("wrong", wrong, topics=[topic]), asset("generic", topics=[topic]),
               asset("right", depicted, source_type="archive")]
    assert ids(shot(line), options) == ["right"]


def test_priority_is_stable_within_equal_matches_and_prefers_an_unused_take():
    sources = ["upload", "stock", "archive", "graphic", "reusable", "generated_still", "generated_motion"]
    items = [asset(source, "heron", source_type=source) for source in reversed(sources)]
    draft = shot("Watch the heron.")
    original = deepcopy((draft, items))
    ranked = rank_assets(draft, items)
    assert [row["id"] for row in ranked] == sources
    assert all(set(row) == {"id", "score", "reasons", "fallback"} for row in ranked)
    assert all(row["reasons"] and not row["fallback"] and 0 < row["score"] <= 100 for row in ranked)
    assert rank_assets(draft, items[::-1]) == ranked
    assert ids(draft, items, used_ids={"upload"})[0] == "stock"
    assert ids(draft, items[-1:], used_ids={"upload"}) == ["upload"]
    assert (draft, items) == original


def test_duplicate_catalog_entry_is_still_the_same_footage():
    items = [asset("a", "otter", checksum="same"), asset("b", "otter", checksum="same"),
             asset("c", "otter", checksum="new", source_type="stock")]
    rows = rank_assets(shot("An otter swims."), items, used_ids={"a"})
    assert [row["id"] for row in rows] == ["c", "a", "b"]
    assert rows[1]["reasons"] == rows[2]["reasons"]


def test_edited_direction_overrides_narration_and_each_field_breaks_ties():
    draft = {**shot("A worker is signing the agreement."), "narration": "A worker is signing the agreement.",
             "subject": "The otter", "action": "swims", "setting": "wetlands", "intent": "explain",
             "must_avoid": "eagle", "visual_prompt": "office documents"}
    specific = asset("z", "otters", source_type="stock", action="swimming", setting="marsh",
                     intent="explanation")
    competitors = [asset("a", "otter"), asset("wrong", "contract", "eagle", "office", "worker",
                                             action="swimming", setting="marsh", intent="explanation")]
    best, other = rank_assets(draft, [*competitors, specific])
    assert (best["id"], other["id"]) == ("z", "a")
    for field in ("action", "setting", "intent"):
        assert any(field in reason.lower() for reason in best["reasons"])
        assert rank_assets(draft, [{**specific, field: ""}])[0]["score"] < best["score"]


def test_narrated_behavior_and_setting_distinguish_similar_takes():
    line = "An otter swims through the wetland."
    items = [asset("a", "otter", action="observe", setting="forest"),
             asset("b", "otter", action="swimming", setting="marsh")]
    assert ids(shot(line), items) == ["b", "a"]
    assert not any("Action" in reason for reason in rank_assets(shot(line), items)[1]["reasons"])


def test_fallback_is_explicit_exact_last_and_only_for_unmatched_eligible_items():
    items = [
        asset("wrong", "receipt", collections=["General B-roll"]),
        asset("fallback", "forest", collections=[" GENERAL "]),
        asset("matched", "heron", collections=["general"], source_type="generated_motion"),
        asset("blocked", "heron", eligible=False, collections=["general"]),
        asset("unverified", "heron", eligible="true", collections=["general"]),
        {"id": "unchecked", "depicted": ["heron"], "collections": ["general"]},
    ]
    draft = shot("A heron flies above the water.")
    assert ids(draft, items) == ["matched"]
    assert ids(draft, items, fallback_collection=" ") == ["matched"]
    ranked = rank_assets(draft, items, fallback_collection="General", used_ids={"matched"})
    assert [(row["id"], row["fallback"]) for row in ranked] == [("matched", False), ("fallback", True)]
    assert "fallback" in " ".join(ranked[-1]["reasons"]).lower()


def test_generic_overlap_and_nonvisual_metadata_do_not_nominate_assets():
    item = asset("wrong", "cinematic natural lighting", "close up detail", "shot",
                 title="An original clip", action="follow the movement", setting="natural light",
                 intent="make the example concrete", owner="Turtle", restrictions="avoid birds",
                 collections=["Invoice"], license="Forest")
    for line in ("A turtle swims.", "Look at the invoice.", "Show an original close up shot.",
                 "Watch birds in the forest.", "A cat sits beside a window."):
        assert rank_assets(shot(line), [item]) == []
    assert ids({"subject": "cat"}, [asset("no", "caterpillar"), asset("yes", "cats")]) == ["yes"]
    assert rank_assets({}, [item]) == []


@pytest.mark.parametrize("line,wrong", [
    ("A wax seal rests on the desk.", "Harbor seal swimming"),
    ("A bat hangs from the roof.", "Baseball bat"),
    ("A bright red apple.", "Bright red shoes"),
    ("A cinematic documentary shot.", "Cinematic documentary footage of polar bear"),
    ("An engineer inspects the telescope at the harbor.", "Boat in the harbor"),
    ("Sunrise brings a ribbon of gold to the winding river.", "Sunrise at a mountain lake"),
])
def test_polysemy_and_descriptive_overlap_are_insufficient(line, wrong):
    assert not rank_assets(shot(line), [asset("wrong", title=wrong)])


def test_title_only_and_legacy_narration_can_identify_the_subject():
    item = asset("river", title="Winding river")
    assert ids({"narration": "A river at dawn"}, [item]) == ["river"]


def test_search_combines_visual_tags_collection_and_rights_including_blocked_items():
    item = asset("a", "seagulls", "reefs", collections=["Coastal records"], topics=["nature"],
                 title="Airborne", owner="J. García", setting="marsh", action="gliding", eligible=False)
    assert matches_search(item, "")
    assert matches_search(item, "Airb garc")
    assert matches_search(item, "gull  NATURE coastal García")
    assert matches_search(item, "bird reef glide wetland")
    assert matches_search(item, "wildlife")
    assert not matches_search(item, "airborne forest")
    assert TOPICS == ("nature", "wildlife", "people", "office", "documents", "technology", "tools",
                      "machinery", "products", "travel", "history", "science", "education")
