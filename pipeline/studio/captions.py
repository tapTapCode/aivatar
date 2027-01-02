"""Align Studio captions to the final cut list, including silent cutaways."""
from math import ceil

from pipeline.alignment.timestamps import (
    CaptionSegment, WordTimestamp, align_script_heuristic, caption_segments,
)
from pipeline.director.timing import word_spans
from pipeline.render.profile import DELIVERY_FPS


def _caption_boundary(seconds: float) -> float:
    # Rendered clips meet on a frame boundary. libass quantizes to centiseconds.
    # Rounding up can leave the previous caption on the first frame of a new shot.
    frame = round(seconds * DELIVERY_FPS)
    return (frame * 100 // DELIVERY_FPS) / 100


def shot_captions(script: str, plan: dict, word_times: list[dict] | None) -> list[CaptionSegment]:
    tokens = script.split()
    starts, ends, aligned = word_spans(tokens, plan["duration"], word_times)
    result = []
    for shot in plan["scenes"]:
        first, last = shot["start_word"], shot["end_word"]
        if first == last:
            continue
        left, right = _caption_boundary(shot["start"]), _caption_boundary(shot["end"])
        if left >= right:
            raise ValueError("Shot is too short for a caption")
        words = []
        if aligned:
            words = [
                WordTimestamp(tokens[i], max(left, starts[i]), min(right, ends[i]))
                for i in range(first, last)
            ]
        if not words or any(w.end <= w.start for w in words):
            # Global estimates can put the tail of a long sentence over the next shot.
            local = align_script_heuristic(shot["narration"], right - left)
            words = [WordTimestamp(w.word, round(left + w.start, 3), round(left + w.end, 3)) for w in local]
        # Avoid a single orphan word at the end of a typical 3–6 second shot.
        lines = max(ceil(len(words) / 8), ceil((words[-1].end - words[0].start) / 4))
        per_line = ceil(len(words) / max(1, lines))
        result.extend(caption_segments(words, max_words=per_line))
    return result
