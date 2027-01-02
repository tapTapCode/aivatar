"""Shot pacing and source-word coverage, independent of beat classification."""
import pytest

from pipeline.director.timing import shot_windows


def _beats(script, *cuts):
    words = script.split()
    edges = [0, *cuts, len(words)]
    return [
        {"id": i + 1, "text": " ".join(words[a:b]), "kind": "context",
         "start_word": a, "end_word": b}
        for i, (a, b) in enumerate(zip(edges, edges[1:]))
    ]


def _check(shots, script, beats, duration):
    words = script.split()
    start, first = 0.0, 0
    for shot in shots:
        assert (shot["start"], shot["start_word"]) == (start, first)
        end, last = shot["end"], shot["end_word"]
        assert end > start and min(duration, 3) - 1e-9 <= end - start <= 6 + 1e-9
        assert first <= last <= len(words)
        assert shot["narration"].split() == words[first:last]
        if first < last:
            assert shot["beat_ids"] == [
                b["id"] for b in beats if b["start_word"] < last and b["end_word"] > first
            ]
        else:
            assert shot["narration"] == ""
            assert len(shot["beat_ids"]) == 1 and 1 <= shot["beat_ids"][0] <= len(beats)
        start, first = end, last
    assert (start, first) == (duration, len(words))


@pytest.mark.parametrize("duration", [10, 20])
def test_even_speech_preserves_five_second_cadence(duration):
    script = " ".join(f"word{i}" for i in range(duration * 2))
    beats = _beats(script)
    shots = shot_windows(script, beats, duration, 5)
    assert [shot["end"] for shot in shots] == list(range(5, duration + 1, 5))
    _check(shots, script, beats, duration)


def test_cuts_favor_nearby_beats_then_clauses_and_keep_verbatim_spans():
    script = "One.  Two three four five six seven eight nine, ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty."
    for beats, expected in [(_beats(script, 1, 12), 12), (_beats(script, 1), 9)]:
        shots = shot_windows(script, beats, 10, 5)
        assert shots[0]["end_word"] == expected
        assert shots[0]["narration"].startswith("One.  Two")
        assert shots[0]["beat_ids"] == [1, 2]
        _check(shots, script, beats, 10)


def test_aligned_timestamps_override_estimate_without_rewriting_narration():
    script = "Hello, Earth! Good morning."
    beats = _beats(script, 2)
    times = [
        {"word": "hello", "start": 0, "end": 0.8},
        {"word": "Earth", "start": 0.8, "end": 1.5},
        {"word": "Good", "start": 1.5, "end": 4.8},
        {"word": "morning", "start": 4.8, "end": 10},
    ]
    assert shot_windows(script, beats, 10, 5)[0]["end_word"] == 2
    shots = shot_windows(script, beats, 10, 5, word_times=times)
    assert shots[0]["end"] == 4.8
    assert shots[0]["narration"] == "Hello, Earth! Good"
    _check(shots, script, beats, 10)


@pytest.mark.parametrize("invalid", [
    {"word": "other"}, {"start": 0.5}, {"start": -1}, {"start": True}, {"end": 12}, {"end": 1.1},
    {"end": None}, {"end": "n/a"}, {"start": float("nan")}, {"end": float("inf")},
])
def test_incomplete_misaligned_or_malformed_timing_falls_back_as_a_whole(invalid):
    script = "First second third"
    beats = _beats(script)
    times = [
        {"word": "First", "start": 0, "end": 1},
        {"word": "second", "start": 1.1, "end": 4.7},
        {"word": "third", "start": 4.9, "end": 10},
    ]
    fallback = shot_windows(script, beats, 10, 5)
    assert shot_windows(script, beats, 10, 5, word_times=times) != fallback
    times[1].update(invalid)
    assert shot_windows(script, beats, 10, 5, word_times=times) == fallback
    assert shot_windows(script, beats, 10, 5, word_times=times[:1]) == fallback


def test_cutaways_in_long_pauses_keep_the_nearest_beat():
    script = "Stop. Listen."
    beats = _beats(script, 1)
    times = [{"word": "Stop", "start": 6, "end": 7}, {"word": "Listen", "start": 23, "end": 24}]
    shots = shot_windows(script, beats, 30, 5, word_times=times)
    assert [s["narration"] for s in shots] == ["", "Stop.", "", "", "Listen.", ""]
    assert [s["beat_ids"] for s in shots] == [[1], [1], [1], [2], [2], [2]]
    _check(shots, script, beats, 30)


def test_single_word_with_multiple_visual_changes_is_spoken_once():
    script = "Go!"
    beats = _beats(script)
    shots = shot_windows(script, beats, 20, 5)
    assert [s["narration"] for s in shots] == ["Go!", "", "", ""]
    _check(shots, script, beats, 20)


@pytest.mark.parametrize("duration", [0.3, 2.999, 3, 5.999, 6, 6.0001, 8.99, 11.8, 12.01, 36.47, 98.12345])
@pytest.mark.parametrize("target", [1, 3, 4.5, 5, 6, 15])
def test_irregular_duration_never_leaves_a_short_tail(duration, target):
    script = " ".join(f"word{i}" for i in range(39))
    beats = _beats(script, 2, 7, 11, 23, 24)
    shots = shot_windows(script, beats, duration, target)
    assert shots == shot_windows(script, beats, duration, target)
    _check(shots, script, beats, duration)


def test_two_hour_script_with_many_short_beats():
    script = "word " * 20_000
    beats = _beats(script, *range(5, 20_000, 5))
    shots = shot_windows(script, beats, 7200, 5)
    assert len(shots) == 1440
    assert sum(len(s["narration"].split()) for s in shots) == 20_000
    assert shots[-1]["end"] == 7200


@pytest.mark.parametrize(("duration", "target"), [(0, 5), (float("inf"), 5), (10, -1), (10, float("nan"))])
def test_invalid_timing_parameters_are_rejected(duration, target):
    with pytest.raises(ValueError):
        shot_windows("Hello", _beats("Hello"), duration, target)


def test_malformed_beat_spans_are_rejected():
    with pytest.raises(ValueError, match="cover"):
        shot_windows("Two words", _beats("Two"), 5, 5)
    with pytest.raises(ValueError, match="consecutive"):
        shot_windows("Two words", _beats("Two words", 1)[1:], 5, 5)
