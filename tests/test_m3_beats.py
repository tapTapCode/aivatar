"""Word alignment, editorial boundaries and role labels for local direction."""
import pytest

from pipeline.director.beats import segment_beats


def checked_beats(script):
    beats = segment_beats(script)
    assert beats == segment_beats(script)
    words = script.split()
    cursor = 0
    for index, beat in enumerate(beats, 1):
        assert beat["id"] == index
        assert beat["start_word"] == cursor < beat["end_word"]
        assert beat["text"] in script
        assert beat["text"].split() == words[cursor:beat["end_word"]]
        cursor = beat["end_word"]
    assert cursor == len(words)
    return beats


def test_rhetorical_roles_are_about_the_writing():
    script = (
        "Can you hear it? The key is rhythm, because each interval matters. "
        "According to the records, it rose 12%. For example, compare these bars. "
        "However, we have another option. A bell rings. Finally, try it yourself."
    )
    beats = checked_beats(script)
    assert [b["kind"] for b in beats] == [
        "hook", "claim", "explanation", "evidence", "example", "transition", "context", "conclusion",
    ]
    assert beats[1]["text"] == "The key is rhythm,"
    assert beats[2]["text"] == "because each interval matters."


@pytest.mark.parametrize("sentences", [
    ["Dr. J. R. Chen reviewed the U.S. census at 3.15 p.m. on Friday.", "The rate hit 7.25%."],
    ["See Fig. 2 for details, e.g. the second row.", "Use v2.3.4 from example.org."],
    ["The capital is in the U.S.", "Then we cross the border."],
    ["She whispered, “Are you ready?”", "Go!", "Wait…", "Yes.", "Again?!"],
    ["Try red, white, and blue together.", "Nowhere should we cut a list."],
    ["¿Qué pasó?", "¡Mira!", "لماذا؟", "नमस्ते दुनिया।", "「始めよう！」", "第一句。第二句。"],
    ["Isang tanong lang.", "Bakit kaya?", "Lakad na!"],
    ["No.", "Maybe.", "No. 5 has the answer."],
    ["2025.", "What changed?"],
    ["Meet me at 9 a.m. Friday.", "Leave at 4 p.m.", "Then go."],
    ["1. Bring the notes.", "2. Read the instructions.", "3. Begin."],
])
def test_boundaries_respect_short_sentences_abbreviations_and_unicode(sentences):
    assert [b["text"] for b in checked_beats(" ".join(sentences))] == sentences


def test_verbatim_whitespace_paragraphs_and_repetition():
    beats = checked_beats("\tGo   now\r\nGo   now\n\nWhat\u00a0if\tI said so?  ")
    assert [b["text"] for b in beats] == ["Go   now", "Go   now", "What\u00a0if\tI said so?"]
    assert [b["start_word"] for b in beats] == [0, 2, 4]


@pytest.mark.parametrize("clauses", [
    ["The lights went out;", "the audience kept singing."],
    ["The answer is simple:", "start with a small step."],
    ["The room was empty —", "the last person had left."],
    ["Ice melts,", "but vapor rises."],
    ["First comes the water", "and then we add sugar", "and finally we mix everything."],
    ["We made a change", "because everyone needed more time."],
    ["This is easily tested,", "for example, compare both sides."],
    ["Something has changed,", "which means we should check again."],
])
def test_meaningful_clause_breaks(clauses):
    assert [b["text"] for b in checked_beats(" ".join(clauses))] == clauses


def test_signposts_use_whole_words_and_numbers_can_supply_evidence():
    beats = checked_beats(
        "Look here. Nowhere is safe. Butter melts. The share rose 3.2 percent. "
        "A study found a connection. Research shows a pattern."
    )
    assert [b["kind"] for b in beats] == ["hook", "context", "context", "evidence", "evidence", "evidence"]


def test_long_unpunctuated_script_is_balanced_without_losing_the_tail():
    beats = checked_beats(" ".join(f"term{i}" for i in range(3201)))
    sizes = [beat["end_word"] - beat["start_word"] for beat in beats]
    assert max(sizes) <= 32
    assert max(sizes) - min(sizes) <= 1


def test_blank_and_single_word_scripts():
    assert checked_beats(" \t \n ") == []
    assert checked_beats("   Listen! ") == [
        {"id": 1, "text": "Listen!", "kind": "hook", "start_word": 0, "end_word": 1},
    ]
