"""Offline, word-aligned editorial beats for unmodified narration."""
from __future__ import annotations

import re
from collections.abc import Iterator

_WORD = re.compile(r"\S+")
_CLOSERS = "\"'”’»›)]}」』】）》"
_TERMINALS = ("!", "?", "！", "？", "。", "｡", "؟", "۔", "।", "॥", "።")
_PREFIXES = {
    "mr.", "mrs.", "ms.", "dr.", "prof.", "rev.", "sr.", "jr.", "st.", "mt.",
    "fig.", "vs.", "e.g.", "i.e.", "p.", "pp.", "approx.", "dept.",
}
_INITIALS = re.compile(r"(?:[^\W\d_]\.)+")
_WEEKDAY = re.compile(r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b", re.I)
_SENTENCE_STARTS = {"A", "It", "We", "They", "Then", "This", "That", "The", "But", "He", "She", "Now"}
_COMMAS = (",", "，", "،")
_MAX_WORDS = 32

# These cues describe the role of the narration, independent of the channel's topic.
_CUES = (
    ("conclusion", r"(?:and )?finally|in (?:short|summary|conclusion)|to (?:sum up|recap)|"
                   r"ultimately|the (?:bottom line|takeaway)"),
    ("example", r"for (?:example|instance)|imagine|consider|suppose|as an example"),
    ("explanation", r"(?:that['’]s )?because|therefore|in other words|(?:which|that|this) means|"
                    r"this is (?:why|how)|the reason|as a result"),
    ("evidence", r"according to|in fact|(?:a |the )?(?:data|evidence|results|research|records|studies|study) "
                 r"(?:(?:show|suggest|reveal|indicate|report)s?|found)"),
    ("transition", r"but|yet|however|instead|meanwhile|whereas|although|by contrast|"
                   r"on the other hand|next|(?:and )?then|now"),
    ("claim", r"(?:the )?(?:key|point|claim|truth|problem) is|we (?:need|must|should)|i (?:think|believe)"),
)
_KIND = re.compile("|".join(rf"(?P<{kind}>{pattern})\b" for kind, pattern in _CUES), re.I)
_MEASUREMENT = re.compile(r"\d(?:\s*(?:%|％|٪|percent\b|times\b)|\s+out of\b)", re.I)


def _sentence_end(word: str, following: str, *, first: bool) -> bool:
    word = word.rstrip(_CLOSERS)
    if word.endswith(_TERMINALS):
        return True
    if word.endswith(("...", "…")):
        return not following[0].islower()
    if not word.endswith("."):
        return False
    short = word.lstrip("\"'“‘«([")
    lower = short.casefold()
    if lower in _PREFIXES or (first and len(short) <= 3 and short[:-1].isdigit()):
        return False
    if lower == "no." and following[0].isdigit():
        return False
    if lower in {"a.m.", "p.m."} and _WEEKDAY.match(following):
        return False
    if lower in {"etc.", "a.m.", "p.m.", "inc.", "ph.d."}:
        return not following[0].islower()
    if _INITIALS.fullmatch(short):
        # Personal initials and acronyms often precede a proper name.
        if len(short) == 2:
            return not (short[0].isupper() and following[0].isupper())
        return following in _SENTENCE_STARTS
    return True


def _clauses(words: list[str], start: int, end: int) -> Iterator[tuple[int, int]]:
    """Prefer complete clauses and keep short introductory phrases with their subjects."""
    for cut in range(start + 2, end - 1):
        left, right = cut - start, end - cut
        if min(left, right) < 2:
            continue
        prev = words[cut - 1].rstrip(_CLOSERS)
        cue = words[cut].casefold().rstrip(",，،")
        pair = (cue, words[cut + 1].casefold().rstrip(","))
        # Avoid turning a list such as "red, white, and blue" into three beats.
        contrast = cue in {"but", "yet", "so", "while", "instead", "however", "then"} and right >= 3
        compound = cue in {"and", "or"} and min(left, right) >= 4 and not words[cut + 1].endswith(_COMMAS)
        long_clause = min(left, right) >= 7 and not words[cut - 2].endswith(_COMMAS)
        comma_break = prev.endswith(_COMMAS) and (contrast or compound or long_clause)
        pause = prev.endswith((";", "；", "؛", ":", "：", "—", "–", "--"))
        discourse = min(left, right) >= 3 and (
            cue in {"because", "whereas", "although", "however", "but", "therefore", "meanwhile"}
            or pair in {
                ("for", "example"), ("for", "instance"), ("which", "means"), ("that", "means"),
                ("and", "then"), ("and", "finally"), ("in", "conclusion"),
            }
        )
        if pause or comma_break or discourse:
            yield start, cut
            start = cut
    yield start, end


def _kind(text: str, *, first: bool) -> str:
    if first:
        return "hook"
    lead = " ".join(text.split()).lstrip("\"'“‘«([")
    cue = _KIND.match(lead)
    if cue:
        return cue.lastgroup or "context"
    if _MEASUREMENT.search(lead):
        return "evidence"
    return "context"


def segment_beats(script: str) -> list[dict]:
    """Return verbatim spans with half-open word offsets into script.split().

    Whitespace is the same unit used by narration alignment. Even punctuation
    inside a single unspaced token cannot create a second timed word.
    """
    tokens = list(_WORD.finditer(script))
    words = [token[0] for token in tokens]
    beats = []
    start = 0
    for end, token in enumerate(tokens, 1):
        if end < len(tokens):
            gap = script[token.end():tokens[end].start()]
            if "\n" not in gap and "\r" not in gap and not _sentence_end(
                token[0], words[end], first=end == start + 1
            ):
                continue
        for left, right in _clauses(words, start, end):
            # Balance long uninterrupted passages so the last beat isn't a tiny remainder.
            size = right - left
            count = (size + _MAX_WORDS - 1) // _MAX_WORDS
            for i in range(count):
                lo = left + i * size // count
                hi = left + (i + 1) * size // count
                text = script[tokens[lo].start():tokens[hi - 1].end()]
                beats.append({
                    "id": len(beats) + 1, "text": text, "kind": _kind(text, first=not beats),
                    "start_word": lo, "end_word": hi,
                })
        start = end
    return beats
