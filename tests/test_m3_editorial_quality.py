"""Regressions from the live two-topic editorial review."""
import pytest

from pipeline.director.direction import direct_shot
from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.media import normalize_video, source_filter
from pipeline.studio.captions import shot_captions
from pipeline.studio.planning import ProductionOptions, build_plan


TURTLE = "Watch the turtle sweep its front flippers down over the reef."
COFFEE = "Watch a thin stream of milk curl through the dark coffee."


def options(script):
    return ProductionOptions(name="Cut test", script=script, channel_id="test",
                             mode="demo", layout="voiceover_only", scene_seconds=5)


@pytest.mark.parametrize("aspect", ["16:9", "9:16", "4:5", "1:1"])
def test_paired_motion_has_clearance_on_both_sides(aspect):
    for line in (TURTLE, "A heron spreads its wings."):
        shot = direct_shot(line, context=line, beat_kind="example", role="demonstrate",
                           aspect_ratio=aspect, ordinal=2)
        assert "Head-on" in shot["camera"] and shot["motion"] == "static"
        assert "both" in shot["must_show"] and "both" in shot["framing"]
        assert aspect in shot["framing"] and "caption" in shot["framing"]
    host = direct_shot(TURTLE, context=TURTLE, beat_kind="hook", role="establish",
                       aspect_ratio=aspect, ordinal=1)
    assert "presenter" in host["must_show"] and "animal" not in host["camera"]


def test_original_caption_overrun_stops_on_the_cut():
    script = TURTLE + " " + COFFEE
    plan = build_plan(options(script), 10)
    segments = shot_captions(script, plan, None)
    assert " ".join(s.text for s in segments if s.end <= 5) == TURTLE
    assert " ".join(s.text for s in segments if s.start >= 5) == COFFEE
    assert all(s.end <= 5 or s.start >= 5 for s in segments)
    assert segments[-1].end == 10


def test_provider_pauses_survive_and_silent_cuts_do_not_repeat_words():
    script = "First. Last."
    words = [{"word": "First", "start": .4, "end": 1.2},
             {"word": "Last", "start": 13, "end": 14.4}]
    plan = build_plan(options(script), 15, word_times=words)
    assert len(plan["scenes"]) == 3
    captions = shot_captions(script, plan, words)
    assert [(s.text, s.start, s.end) for s in captions] == [("First.", .4, 1.2), ("Last.", 13, 14.4)]


def test_fractional_cut_and_invalid_word_track_preserve_text():
    script = "One two three four five six seven eight nine ten eleven twelve."
    plan = build_plan(options(script), 10.134)
    captions = shot_captions(script, plan, [{"word": "invalid"}])
    cut = round(plan["scenes"][0]["end"] * 30) / 30
    assert len(captions) == 4
    assert 0 <= cut - captions[1].end < .01
    assert captions[2].start == captions[1].end
    assert " ".join(s.text for s in captions) == script


@pytest.mark.parametrize("fast", [True, False])
def test_protect_fast_edges_and_keep_optical_flow_for_stable_footage(tmp_path, fast):
    source = tmp_path / "input.mp4"
    video = "color=black:size=320x180:rate=24:duration=1"
    if fast:
        video += ",drawbox=x=80:y=40:w=140:h=90:c=white:t=fill:enable='lt(mod(n,2),1)'"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", video, "-c:v", "libx264", str(source)])
    graph = source_filter(source, 320, 180)
    assert ("minterpolate=" in graph) == (not fast)
    out = normalize_video(source, tmp_path / "out.mp4", 320, 180, 1)
    stream = ffprobe(out)["streams"][0]
    assert stream["avg_frame_rate"] == "30/1" and int(stream["nb_frames"]) == 30
