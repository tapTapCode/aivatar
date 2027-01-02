"""Deterministic, narration-aligned shot boundaries for the Studio director."""
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from math import ceil, floor, isfinite

_MIN_SECONDS = 3
_MAX_SECONDS = 6
_CLAUSE_ENDS = (",", ";", ":", "—", "–", "--", "，", "；", "：", "،", "؛")
_PUNCTUATION = """.,!?;:…“”"'‘’()[]{}«»。？！、，：；،؛؟"""


def _spoken_form(word: str) -> str:
    # Providers often omit punctuation or change capitalization.
    token = word.strip().casefold()
    return token.strip(_PUNCTUATION) or token


def _word_spans(
    words: list[str], duration: float, word_times: list[dict] | None,
) -> tuple[list[float], list[float], bool]:
    """Trust a complete, aligned timestamp track or estimate the entire track."""
    if isinstance(word_times, list) and len(word_times) == len(words):
        starts, ends = [], []
        previous = 0.0
        for word, item in zip(words, word_times):
            if not isinstance(item, dict):
                break
            label = item.get("word") or item.get("text")
            if not isinstance(label, str) or _spoken_form(label) != _spoken_form(word):
                break
            if isinstance(item.get("start"), bool) or isinstance(item.get("end"), bool):
                break
            try:
                start, end = float(item["start"]), float(item["end"])
            except (KeyError, TypeError, ValueError, OverflowError):
                break
            if not previous <= start < end <= duration:
                break
            starts.append(start)
            ends.append(end)
            previous = end
        else:
            return starts, ends, True
    boundaries = [round(i * duration / len(words), 3) for i in range(1, len(words))]
    return [0.0, *boundaries], [*boundaries, duration], False


def _cuts(
    words: list[str], beat_ends: set[int], starts: list[float], ends: list[float],
    duration: float, target: float,
) -> Iterator[tuple[float, int]]:
    target = max(_MIN_SECONDS, min(target, _MAX_SECONDS))
    min_count = ceil(duration / _MAX_SECONDS)
    max_count = floor(duration / _MIN_SECONDS)
    count = max(min_count, min(max_count, round(duration / target)))
    previous = 0.0
    for index in range(1, count):
        # Reserve a feasible length for every remaining shot, including the tail.
        remaining = count - index
        earliest = max(previous + _MIN_SECONDS, duration - remaining * _MAX_SECONDS)
        latest = min(previous + _MAX_SECONDS, duration - remaining * _MIN_SECONDS)
        ideal = min(max(round(index * duration / count, 3), earliest), latest)

        # A pause is a range of good cut times. Only visit gaps intersecting
        # this shot's feasible range, even for a two-hour narration.
        best = None
        for i in range(bisect_left(starts, earliest), bisect_right(ends, latest) + 1):
            left = ends[i - 1] if i else 0.0
            right = starts[i] if i < len(words) else duration
            cut = min(max(ideal, left), right)
            # A beat can move the cut by one second, a clause by half.
            bonus = 0.0
            if 0 < i < len(words):
                if i in beat_ends:
                    bonus = 1.0
                elif words[i - 1].rstrip("\"'”’»)]}").endswith(_CLAUSE_ENDS):
                    bonus = 0.5
            candidate = (abs(cut - ideal) - bonus, -bonus, cut, i)
            if best is None or candidate < best:
                best = candidate
        if best is None:
            # A single word spans all feasible cuts. Change visuals without
            # repeating that word in the narration of a later shot.
            previous, end_word = ideal, bisect_left(starts, ideal)
        else:
            previous, end_word = best[2:]
        yield previous, end_word
    yield duration, len(words)


def shot_windows(
    script: str, beats: list[dict], duration: float, target: float, *,
    word_times: list[dict] | None = None,
) -> list[dict]:
    """Return contiguous shots in seconds with half-open word ranges in script.split()."""
    if not (isfinite(duration) and duration > 0 and isfinite(target) and target > 0):
        raise ValueError("duration and target must be positive and finite")
    tokens = list(re.finditer(r"\S+", script))
    words = [token[0] for token in tokens]
    beat_ends = []
    for index, beat in enumerate(beats, 1):
        start = beat_ends[-1] if beat_ends else 0
        if (beat["id"] != index or beat["start_word"] != start
                or not start < beat["end_word"] <= len(words)):
            raise ValueError("Expected consecutive beats in script order")
        beat_ends.append(beat["end_word"])
    if not beat_ends or beat_ends[-1] != len(words):
        raise ValueError("Beats must cover the entire non-empty script")

    starts, ends, _ = _word_spans(words, duration, word_times)
    shots = []
    start, first = 0.0, 0
    for end, last in _cuts(words, set(beat_ends), starts, ends, duration, target):
        if first < last:
            narration = script[tokens[first].start():tokens[last - 1].end()]
            first_beat = bisect_right(beat_ends, first) + 1
            last_beat = bisect_left(beat_ends, last) + 1
            beat_ids = list(range(first_beat, last_beat + 1))
        else:
            # A silent cutaway inherits the closest spoken beat, including
            # leading and trailing silence. Its word range stays empty.
            narration = ""
            after = first < len(words) and (first == 0 or starts[first] - end < start - ends[first - 1])
            context = first if after else first - 1
            beat_ids = [bisect_right(beat_ends, context) + 1]
        shots.append({
            "start": start, "end": end, "start_word": first, "end_word": last,
            "beat_ids": beat_ids, "narration": narration,
        })
        start, first = end, last
    return shots


def retime_reviewed(shots: list[dict], script: str, duration: float,
                    word_times: list[dict] | None = None) -> None:
    """Keep the reviewed words attached to the same shots as speech timing settles."""
    from pipeline.director.editorial import PlanChanged

    count = len(shots)
    if duration > count * _MAX_SECONDS or (count > 1 and duration < count * _MIN_SECONDS):
        raise PlanChanged("Recorded speech needs a different number of shots. Review the recorded narration again.")
    starts, ends, aligned = _word_spans(script.split(), duration, word_times)
    scale = duration / shots[-1]["end"]
    previous = 0.0
    for i, shot in enumerate(shots):
        remaining = count - i - 1
        boundary = shot["end_word"]
        if remaining == 0:
            cut = duration
        else:
            low = max(previous + _MIN_SECONDS, duration - remaining * _MAX_SECONDS)
            high = min(previous + _MAX_SECONDS, duration - remaining * _MIN_SECONDS)
            # Prefer the actual pause, falling back to proportional timing when
            # no words were spoken during this part of the original plan.
            desired = shot["end"] * scale
            if aligned and shot["narration"] and shots[i + 1]["narration"]:
                desired = min(starts[boundary], max(ends[boundary - 1], desired))
            cut = round(min(high, max(low, desired)), 3)
            if abs(cut - desired) > 0.75:
                raise PlanChanged("A recorded phrase moved beyond the edited shot. Review the new timing.")
        shot["start"], shot["end"] = previous, cut
        previous = cut
