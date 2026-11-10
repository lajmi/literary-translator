import pytest

from engine.translator.postprocess import (
    is_bracketed,
    normalize_quotes,
    postprocess,
    remove_empty_quotes,
    unescape_entities,
)


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        # straight quotes
        ('"نعم"، قال.', "«نعم»، قال."),
        ('قال: "نعم".', "قال: «نعم»."),
        ('"أهلًا"، قالت، "كيف حالك؟"', "«أهلًا»، قالت، «كيف حالك؟»"),
        # curly quotes
        ("“نعم”، قال.", "«نعم»، قال."),
        # nested quotes inside an existing guillemet quotation
        ('«عن تلك "القوى السحرية" التي ذكرتها»', "«عن تلك «القوى السحرية» التي ذكرتها»"),
        # unbalanced: quotation continues into the next paragraph
        ('"وكان ذلك آخر ما قاله', "«وكان ذلك آخر ما قاله"),
        # already correct, and spacing inside guillemets
        ("«نعم»", "«نعم»"),
        ("« نعم »", "«نعم»"),
        ('" نعم "', "«نعم»"),
        # after a dash or bracket, a straight quote opens
        ('—"لا!"', "—«لا!»"),
        ('("لا")', "(«لا»)"),
        # single quotes / apostrophes untouched
        ("‘فكرة’ don't", "‘فكرة’ don't"),
        ("بلا اقتباس", "بلا اقتباس"),
        ("", ""),
    ],
)
def test_normalize_quotes(src, expected):
    assert normalize_quotes(src) == expected


def test_idempotent():
    s = '"أهلًا"، قالت، “كيف حالك؟”'
    assert normalize_quotes(normalize_quotes(s)) == normalize_quotes(s)


def test_multiline_keeps_newlines():
    assert normalize_quotes('"أ"\n"ب"') == "«أ»\n«ب»"


# --- entities -----------------------------------------------------------------


def test_unescape_entities():
    assert (
        unescape_entities("تلك &#x27;القوى&#x27; &quot;هنا&quot; &amp;") == "تلك 'القوى' \"هنا\" &"
    )
    assert unescape_entities("بلا كيانات") == "بلا كيانات"


# --- empty / dangling guillemets ---------------------------------------------


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("ثم التفت إلى ساني: «»", "ثم التفت إلى ساني:"),  # report #40, run 1
        ("ثم التفت إلى ساني: «", "ثم التفت إلى ساني:"),  # report #40, run 2
        ("قال « » ثم صمت.", "قال ثم صمت."),
        ("«نعم»", "«نعم»"),
        ("«وكان ذلك آخر ما قاله", "«وكان ذلك آخر ما قاله"),  # opening with content stays
    ],
)
def test_remove_empty_quotes(src, expected):
    assert remove_empty_quotes(src) == expected


# --- bracketed system text ----------------------------------------------------

BRACKET_SRC = "[Aspirant! Welcome to the Nightmare Spell. Prepare for your First Trial...]"


@pytest.mark.parametrize(
    ("translation", "expected"),
    [
        ("«أيها الطامح! أهلًا بك.»", "[أيها الطامح! أهلًا بك.]"),  # report #90 (gemma)
        ('"أيها الطامح!"', "[أيها الطامح!]"),
        ("أيها الطامح!", "[أيها الطامح!]"),
        ("[أيها الطامح!]", "[أيها الطامح!]"),
        ("  [أيها الطامح!]  ", "[أيها الطامح!]"),
    ],
)
def test_bracketed_source_keeps_brackets(translation, expected):
    assert postprocess(translation, BRACKET_SRC, "narration") == expected


def test_is_bracketed():
    assert is_bracketed(BRACKET_SRC)
    assert is_bracketed("  [x]  ")
    assert not is_bracketed("He said [quietly] no.")
    assert not is_bracketed("[")


# --- dialogue wrapping --------------------------------------------------------


def test_dialogue_without_guillemets_is_wrapped():
    assert postprocess("ما اسمك يا ولد؟", '"What’s your name, kid?"', "dialogue") == (
        "«ما اسمك يا ولد؟»"
    )


def test_dialogue_with_quotes_untouched():
    assert postprocess("«نعم»، قالت.", '"Yes," she said.', "dialogue") == "«نعم»، قالت."
    # straight quotes are normalized, not double-wrapped
    assert postprocess('"نعم"، قالت.', '"Yes," she said.', "dialogue") == "«نعم»، قالت."


def test_narration_is_never_wrapped():
    assert postprocess("تنهد الشرطي.", "The policeman sighed.", "narration") == "تنهد الشرطي."


def test_postprocess_full_chain():
    # entity + straight quotes + trailing empty pair, in a dialogue segment
    out = postprocess("&quot;لا&quot; «»", '"No."', "dialogue")
    assert out == "«لا»"


def test_doubled_opening_quote_is_not_lost():
    assert normalize_quotes('""Hi," he said."') == "««Hi,» he said.»"
