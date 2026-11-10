import pytest

from engine import db
from engine.memory import store
from engine.memory.context import (
    Memory,
    build_context,
    estimate_tokens,
    find_matches,
    load_memory,
)
from engine.memory.matching import count_name, count_phrase, count_term
from engine.memory.store import Alias, Character, Phrase, StyleRule, Summary, Term
from engine.translator.segmenter import segment_chapter

SUNNY = Character(
    1,
    "Sunny",
    "صني",
    "male",
    aliases=(Alias("Sunless", "صنلس"), Alias("the old policeman", "الشرطي العجوز")),
)
RAIN = Character(1, "Rain", "رين", "female")
SPELL = Term(1, "Nightmare Spell", "تعويذة الكابوس", "term")
AWAKENED = Term(1, "Awakened", "المستيقظ", "title")
ASPECT = Term(1, "Aspect", "الجانب", "term", case_sensitive=True)
SHRUG = Phrase(None, "shrugged", "هزّ كتفيه", variants=("shrug", "shrugs", "shrugging"))


# --- matching -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "n"),
    [
        ("Sunny smiled.", 1),
        ("It was Sunny's cup.", 1),  # possessive
        ("It was Sunny’s cup.", 1),  # curly apostrophe
        ("Sunny, Sunny!", 2),
        ("A sunny day.", 0),  # capitalised name is case-sensitive
        ("Sunnyside Road.", 0),  # whole words only
        ("SunnyBoy", 0),
    ],
)
def test_name_matching(text, n):
    assert count_name("Sunny", [text]) == n


def test_lowercase_alias_is_case_insensitive_and_multiword():
    assert count_name("the old policeman", ["The old  policeman grunted."]) == 1
    assert count_name("the old policeman", ["the old policeman's face"]) == 1
    assert count_name("Rain", ["It looked like rain."]) == 0


@pytest.mark.parametrize(
    ("text", "n"),
    [
        ("the Awakened arrived", 1),
        ("two Awakeneds", 1),  # plural
        ("the Awakened's power", 1),
        ("the awakened ones", 1),  # glossary is case-insensitive by default
        ("Reawakened", 0),
    ],
)
def test_term_matching(text, n):
    assert count_term("Awakened", False, [text]) == n


def test_case_sensitive_term_and_plural_es():
    assert count_term("Aspect", True, ["His Aspect", "an aspect of it"]) == 1
    assert count_term("Witch", False, ["two witches"]) == 1


def test_phrase_variants_exact():
    forms = SHRUG.forms()
    assert count_phrase(forms, ["He shrugged.", "She shrugs.", "shrugging off", "a shrug"]) == 4
    assert count_phrase(forms, ["shrugger"]) == 0  # no inflection beyond the listed variants
    assert count_phrase(["cleared his throat"], ["He cleared his throat."]) == 1
    assert count_phrase(["cleared his throat"], ["She cleared her throat."]) == 0


# --- context building -------------------------------------------------------------

MEMORY = Memory(
    characters=(SUNNY, RAIN),
    terms=(SPELL, AWAKENED, ASPECT),
    phrases=(SHRUG,),
    style_rules=("ضع الحوار بين « ».",),
    previous_summary="استيقظ صني في الحلم.",
)


def test_find_matches_only_what_occurs():
    texts = [
        "Sunny shrugged. The old policeman sighed.",
        "How much do you know about the Nightmare Spell?",
    ]
    m = find_matches(MEMORY, texts)
    assert [h.character.name_en for h in m.characters] == ["Sunny"]
    assert m.characters[0].forms == (("Sunny", "صني"), ("the old policeman", "الشرطي العجوز"))
    assert [h.term.term_en for h in m.terms] == ["Nightmare Spell"]
    assert [h.phrase.phrase_en for h in m.phrases] == ["shrugged"]


def test_block_content_and_gender_instruction():
    block = build_context(MEMORY, ["Sunny shrugged at Rain. The Awakened came."])
    t = block.text
    assert "- Sunny ← صني — ذكر. ✗ نظرت صني / كانت صني متأثرةً ✓ نظر صني / كان صني متأثرًا" in t
    assert "- Rain ← رين — أنثى. ✗ نظر رين / كان رين متأثرًا ✓ نظرت رين / كانت رين متأثرةً" in t
    assert "Sunless" not in t  # aliases only when they occur
    assert "- Awakened ← المستيقظ" in t
    assert "- shrugged ← هزّ كتفيه" in t
    assert "قواعد الأسلوب:\n- ضع الحوار بين « »." in t
    assert "استيقظ صني في الحلم." in t
    assert block.dropped == () and not block.over_budget
    assert block.tokens == estimate_tokens(t)


def test_nothing_matched_still_has_style_and_summary():
    t = build_context(MEMORY, ["Nothing here."]).text
    assert "الشخصيات" not in t and "قواعد الأسلوب" in t and "ملخّص" in t
    assert build_context(Memory(), ["x"]).text == ""


def test_budget_trims_in_order_summary_phrases_terms_never_characters():
    texts = [
        "Sunny met Rain. Awakened, Awakened, Awakened. "
        "The Nightmare Spell. His Aspect. He shrugged."
    ]
    full = build_context(MEMORY, texts, budget=10_000)
    assert full.dropped == ()

    # Budget just below the full size: only the summary goes.
    b1 = build_context(MEMORY, texts, budget=full.tokens - 1)
    assert b1.dropped == ("summary",)
    # Tighter: phrasebook next, then terms least-frequent first (Awakened x3 stays longest).
    no_summary = build_context(Memory(**{**MEMORY.__dict__, "previous_summary": ""}), texts, 10_000)
    b2 = build_context(MEMORY, texts, budget=no_summary.tokens - 1)
    assert b2.dropped == ("summary", "phrase:shrugged")
    b3 = build_context(MEMORY, texts, budget=1)
    assert b3.dropped[:2] == ("summary", "phrase:shrugged")
    assert [d for d in b3.dropped if d.startswith("term:")][-1] == "term:Awakened"
    assert "Sunny ← صني" in b3.text and "Rain ← رين" in b3.text  # characters kept
    assert "قواعد الأسلوب" in b3.text  # style rules kept
    assert b3.over_budget


# --- DB: approved only, isolation ---------------------------------------------------


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "ctx.db")
    yield c
    c.close()


def test_load_memory_approved_only_and_isolated(conn):
    a = db.create_project(conn, "Shadow Slave").id
    b = db.create_project(conn, "Other").id
    store.add(conn, Character(a, "Sunny", "صني", "male"))
    store.add(conn, Character(a, "Nephis", "نيفيس", "female", status="suggested"))
    store.add(conn, Term(a, "Dream Realm", "عالم الأحلام", status="rejected"))
    store.add(conn, Character(b, "Sunny", "سني", "female"))  # same name, other novel
    store.add(conn, Phrase(None, "shrugged", "هزّ كتفيه"))
    store.add(conn, StyleRule(None, "قاعدة عامة"))
    store.add(conn, StyleRule(b, "قاعدة خاصة بـ ب"))
    ch_a1 = db.create_chapter(conn, a, "A1", segment_chapter("x"))
    ch_b1 = db.create_chapter(conn, b, "B1", segment_chapter("x"))
    store.save_summary(conn, Summary(ch_a1.id, "ملخص أ", "m"))
    store.save_summary(conn, Summary(ch_b1.id, "ملخص ب", "m"))

    mem_a = load_memory(conn, a, ch_a1.id)
    assert [(c.name_en, c.name_ar, c.gender) for c in mem_a.characters] == [
        ("Sunny", "صني", "male")
    ]
    assert mem_a.terms == ()
    assert mem_a.style_rules == ("قاعدة عامة",)
    assert mem_a.previous_summary == "ملخص أ"
    # a chapter of another project never leaks its summary
    assert load_memory(conn, a, ch_b1.id).previous_summary == ""

    text_a = build_context(mem_a, ["Sunny and Nephis shrugged."]).text
    assert "صني" in text_a and "نيفيس" not in text_a and "سني" not in text_a
    text_b = build_context(load_memory(conn, b), ["Sunny shrugged."]).text
    assert "Sunny ← سني — أنثى." in text_b and "قاعدة خاصة بـ ب" in text_b


def test_cli_context_prints_batch_block(tmp_path, capsys):
    from engine import cli

    dbp = str(tmp_path / "cli.db")
    conn = db.connect(dbp)
    a = db.create_project(conn, "Shadow Slave").id
    text = "Sunny shrugged.\n\n***\n\nThe old policeman sighed.\n\nRain smiled at Sunny."
    ch = db.create_chapter(conn, a, "C1", segment_chapter(text))
    store.add(conn, SUNNY.__class__(**{**SUNNY.__dict__, "project_id": a}))
    store.add(conn, Character(a, "Rain", "رين", "female"))
    store.add(conn, Phrase(None, "shrugged", "هزّ كتفيه"))
    conn.close()

    assert cli.main(["--db", dbp, "context", str(ch.id), "--batch-size", "2"]) == 0
    out, err = capsys.readouterr()
    assert "batch 1/2: segments #0-#2" in err  # "***" (#1) is never sent
    assert "Sunny ← صني" in out and "الشرطي العجوز" in out and "هزّ كتفيه" in out
    assert "رين" not in out
    assert cli.main(["--db", dbp, "context", str(ch.id), "--batch-size", "2", "--batch", "2"]) == 0
    out, _ = capsys.readouterr()
    assert "Rain ← رين" in out and "هزّ كتفيه" not in out
    assert cli.main(["--db", dbp, "context", str(ch.id), "--batch", "9"]) == 1


def test_longest_match_wins_for_overlapping_entries():
    mem = Memory(
        characters=(SUNNY,),
        terms=(
            Term(1, "Spell", "التعويذة"),
            SPELL,  # Nightmare Spell
            Term(1, "Nightmare", "الكابوس"),
            Term(1, "First Nightmare", "الكابوس الأول"),
        ),
    )
    m = find_matches(mem, ["The Nightmare Spell chose him. His First Nightmare began."])
    assert sorted(h.term.term_en for h in m.terms) == ["First Nightmare", "Nightmare Spell"]
    m = find_matches(mem, ["The Spell is old. The Nightmare Spell is older."])
    assert {h.term.term_en: h.count for h in m.terms} == {"Spell": 1, "Nightmare Spell": 1}
    # same text: alias "the old policeman" and a term "policeman" -> alias wins
    mem2 = Memory(characters=(SUNNY,), terms=(Term(1, "policeman", "الشرطي"),))
    m = find_matches(mem2, ["The old policeman and another policeman."])
    assert m.characters[0].forms == (("the old policeman", "الشرطي العجوز"),)
    assert m.terms[0].count == 1


def test_unknown_gender_has_no_rule():
    mem = Memory(characters=(Character(1, "Kai", "كاي"),))
    line = build_context(mem, ["Kai waved."]).text.splitlines()[-1]
    assert line == "- Kai ← كاي"


def test_phrase_gender_notes():
    mem = Memory(
        phrases=(
            Phrase(None, "nodded", "أومأ برأسه", ("nod", "nods"), "adapt gender to subject"),
            Phrase(None, "shrugged", "هزّ كتفيه", ("shrug",), "male subject; female: هزّت كتفيها"),
            Phrase(None, "tsk", "تسك", (), "interjection in dialogue"),
        )
    )
    t = build_context(mem, ["She nodded and shrugged. Tsk."]).text
    assert "- nodded ← أومأ برأسه (بصيغة المذكّر؛ طابِقها مع جنس الفاعل)" in t
    assert "- shrugged ← هزّ كتفيه (للمؤنّث: هزّت كتفيها)" in t
    assert "- tsk ← تسك\n" in t + "\n"


def test_term_aliases_shown():
    mem = Memory(terms=(Term(1, "Nightmare", "كابوس", aliases=("كوابيس",)),))
    assert "- Nightmare ← كابوس (وأيضًا: كوابيس)" in build_context(mem, ["Nightmares."]).text
