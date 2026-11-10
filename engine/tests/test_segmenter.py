import pytest

from engine.translator.segmenter import (
    Segment,
    classify,
    estimate_tokens,
    group_segments,
    is_heading,
    segment_chapter,
    split_heading,
    split_paragraphs,
)


def test_split_keeps_order_and_unwraps_lines():
    text = "First line\nwrapped here.\n\n\n  Second para.  \r\n\r\nThird\n"
    assert split_paragraphs(text) == ["First line wrapped here.", "Second para.", "Third"]


def test_blank_lines_with_whitespace_split():
    assert split_paragraphs("A\n   \nB") == ["A", "B"]


def test_segment_ids_are_sequential():
    segs = segment_chapter("One.\n\nTwo.\n\nThree.")
    assert [s.index for s in segs] == [0, 1, 2]
    assert [s.text for s in segs] == ["One.", "Two.", "Three."]


def test_classify_dialogue_and_narration():
    assert classify("“You must allow me,” said he.") == "dialogue"
    assert classify('"Yes," she replied.') == "dialogue"
    assert classify("‘I am,’ he said.") == "dialogue"
    assert classify("It is a truth universally acknowledged.") == "narration"
    # Quote in the middle, but mostly speech -> dialogue
    assert classify('He said: "I have no objection to hearing it at all."') == "dialogue"
    # Short quoted word in long narration -> narration
    assert (
        classify(
            'The house, which the locals called "the Hall", stood on a hill above the village '
            "and had been empty for many years before the new tenant arrived."
        )
        == "narration"
    )


def test_estimate_tokens():
    assert estimate_tokens("") == 1
    assert estimate_tokens("a" * 40) == 10


def _segs(*lengths: int) -> list[Segment]:
    return [Segment(i, "x" * n, "narration") for i, n in enumerate(lengths)]


def test_group_respects_budget_and_order():
    groups = group_segments(_segs(200, 200, 200, 200), token_budget=100)  # 50 tokens each
    assert [[s.index for s in g] for g in groups] == [[0, 1], [2, 3]]


def test_long_paragraph_gets_own_group():
    groups = group_segments(_segs(40, 4000, 40), token_budget=100)
    assert [[s.index for s in g] for g in groups] == [[0], [1], [2]]


def test_group_max_paragraphs():
    groups = group_segments(_segs(*[4] * 5), token_budget=1000, max_paragraphs=2)
    assert [len(g) for g in groups] == [2, 2, 1]


def test_group_empty():
    assert group_segments([]) == []


@pytest.mark.parametrize(
    "line",
    [
        "Chapter 1: Nightmare Begins",
        "Chapter 1",
        "CHAPTER IV.",
        "Chapter One",
        "Chapter Twenty-One: The Return",
        "chapter 12 - Ashes",
        "Chapter 3 The Long Night",
        "Part Two",
        "Book III — Winter",
        "Prologue",
        "Epilogue: Afterwards",
        "PROLOGUE",
    ],
)
def test_is_heading(line):
    assert is_heading(line)


@pytest.mark.parametrize(
    "line",
    [
        "Part of me wanted to leave.",
        "Chapter and verse were quoted at him.",
        "The prologue was long.",
        "Chapter 1 was over, and he closed the book with a sigh.",
        "Prologue " + "x" * 100,
        "",
        "A frail-looking young man with pale skin.",
    ],
)
def test_is_not_heading(line):
    assert not is_heading(line)


def test_heading_on_its_own_line_without_blank_line():
    """Regression: the real Chapter 1 merged its heading into paragraph 0."""
    text = (
        "Chapter 1: Nightmare Begins\n"
        "A frail-looking young man with pale skin\n"
        "sat in the room.\n\n"
        "After all, his life was coming to an end."
    )
    segs = segment_chapter(text)
    assert [(s.index, s.kind, s.text) for s in segs] == [
        (0, "heading", "Chapter 1: Nightmare Begins"),
        (1, "narration", "A frail-looking young man with pale skin sat in the room."),
        (2, "narration", "After all, his life was coming to an end."),
    ]


def test_heading_followed_by_blank_line_and_bom():
    segs = segment_chapter("﻿\r\nPrologue\r\n\r\n“Wake up,” she said.")
    assert [(s.kind, s.text) for s in segs] == [
        ("heading", "Prologue"),
        ("dialogue", "“Wake up,” she said."),
    ]


def test_only_first_line_is_checked():
    text = "It began at night.\n\nChapter 2\n\nMore."
    assert [s.kind for s in segment_chapter(text)] == ["narration", "narration", "narration"]
    assert split_heading("No heading here.\nSecond line.") == (
        None,
        "No heading here.\nSecond line.",
    )
