import sqlite3

import pytest

from engine import db
from engine.memory import store
from engine.memory.store import (
    Alias,
    Character,
    InvalidEntryError,
    Phrase,
    StyleRule,
    Summary,
    Term,
)
from engine.translator.segmenter import segment_chapter


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "m.db")
    yield c
    c.close()


@pytest.fixture
def two_projects(conn):
    a = db.create_project(conn, "Shadow Slave").id
    b = db.create_project(conn, "Pride and Prejudice").id
    return conn, a, b


def test_migration_v2_to_v3_keeps_data(tmp_path):
    path = tmp_path / "v2.db"
    raw = sqlite3.connect(path)
    for i, sql in enumerate(db.MIGRATIONS[:2], start=1):
        raw.executescript(f"BEGIN;{sql};PRAGMA user_version = {i};COMMIT;")
    raw.executescript(
        """
        INSERT INTO projects (id, title) VALUES (1, 'P');
        INSERT INTO chapters (id, project_id, position, title) VALUES (1, 1, 0, 'C');
        INSERT INTO segments (chapter_id, position, kind, source_text, machine_text, status)
            VALUES (1, 0, 'narration', 'A.', 'أ.', 'machine_draft');
        INSERT INTO glossary (project_id, source_term, target_term, note)
            VALUES (1, 'Dream Realm', 'عالم الأحلام', 'n');
        INSERT INTO characters (project_id, name, arabic_name, gender)
            VALUES (1, 'Sunny', 'صني', '');
        """
    )
    raw.close()

    conn = db.connect(path)
    assert db.schema_version(conn) == len(db.MIGRATIONS) == 3
    (term,) = store.list_entries(conn, "glossary", 1)
    assert (term.term_en, term.term_ar, term.notes, term.status) == (
        "Dream Realm", "عالم الأحلام", "n", "approved"
    )  # fmt: skip
    (char,) = store.list_entries(conn, "characters", 1)
    assert (char.name_en, char.name_ar, char.gender, char.aliases) == (
        "Sunny",
        "صني",
        "unknown",
        (),
    )
    seg = db.list_segments(conn, 1)[0]
    assert (seg.machine_text, seg.glossary_warning) == ("أ.", None)
    conn.close()


def test_character_crud_with_aliases(two_projects):
    conn, a, _ = two_projects
    c = store.add(
        conn,
        Character(
            a, " Sunny ", "صني", "male",
            aliases=(Alias("Sunless", "صنلس"), Alias("the old policeman", "الشرطي العجوز")),
        ),
    )  # fmt: skip
    assert c.id and c.name_en == "Sunny"
    got = store.get(conn, "characters", c.id)
    assert got == c
    assert got.forms()[2] == ("the old policeman", "الشرطي العجوز")

    store.update(conn, "characters", c.id, name_ar="سَني", description="بطل الرواية")
    assert store.get(conn, "characters", c.id).name_ar == "سَني"
    assert store.find_by_key(conn, "characters", a, "sunny").id == c.id

    store.delete(conn, "characters", c.id)
    assert store.get(conn, "characters", c.id) is None
    with pytest.raises(KeyError):
        store.delete(conn, "characters", c.id)


@pytest.mark.parametrize(
    "entry",
    [
        Character(1, "Sunny", "", "male"),
        Character(1, "Sunny", "صني", "boy"),  # type: ignore[arg-type]
        Character(1, "Sunny", "صني", aliases=(Alias("Lizzy", ""),)),
        Term(1, "Spell", "تعويذة", category="magic"),  # type: ignore[arg-type]
        Term(1, "Spell", "تعويذة", status="maybe"),  # type: ignore[arg-type]
        Phrase(1, "shrugged", " "),
        StyleRule(1, "   "),
        Term(None, "Spell", "تعويذة"),  # type: ignore[arg-type]
    ],
)
def test_invalid_entries_rejected(two_projects, entry):
    conn, _, _ = two_projects
    with pytest.raises(InvalidEntryError):
        store.add(conn, entry)


def test_db_triggers_enforce_values_even_with_raw_sql(two_projects):
    conn, a, _ = two_projects
    with pytest.raises(sqlite3.IntegrityError, match="invalid character"):
        conn.execute(
            "INSERT INTO characters (project_id, name_en, name_ar, gender) "
            "VALUES (?, 'X', 'س', 'm')",
            (a,),
        )
    store.add(conn, Term(a, "Spell", "تعويذة"))
    with pytest.raises(sqlite3.IntegrityError, match="invalid glossary"):
        conn.execute("UPDATE glossary SET category = 'nope'")


def test_duplicate_key_is_rejected(two_projects):
    conn, a, b = two_projects
    store.add(conn, Term(a, "Spell", "تعويذة"))
    with pytest.raises(InvalidEntryError):
        store.add(conn, Term(a, "Spell", "سحر"))
    store.add(conn, Term(b, "Spell", "سحر"))  # same term in another project is fine


def test_projects_are_isolated(two_projects):
    conn, a, b = two_projects
    store.add(conn, Character(a, "Sunny", "صني", "male"))
    store.add(conn, Term(a, "Nightmare Spell", "تعويذة الكابوس"))
    store.add(conn, Phrase(a, "shrugged", "هزّ كتفيه"))
    store.add(conn, StyleRule(a, "قاعدة خاصة بالمشروع أ"))
    assert store.list_entries(conn, "characters", b) == []
    assert store.list_entries(conn, "glossary", b) == []
    assert store.effective_phrasebook(conn, b) == []
    assert store.effective_style_rules(conn, b) == []
    # deleting a project removes its memory only
    store.add(conn, Term(b, "Longbourn", "لونغبورن"))
    with conn:
        conn.execute("DELETE FROM projects WHERE id = ?", (a,))
    assert conn.execute("SELECT COUNT(*) FROM glossary").fetchone()[0] == 1


def test_phrasebook_project_overrides_global(two_projects):
    conn, a, b = two_projects
    store.add(conn, Phrase(None, "shrugged", "هزّ كتفيه", variants=("shrug", "shrugs", "shrugging")))
    store.add(conn, Phrase(None, "cleared his throat", "تنحنح"))
    store.add(conn, Phrase(a, "Shrugged", "رفع كتفيه"))
    eff_a = {p.phrase_en.casefold(): p.phrase_ar for p in store.effective_phrasebook(conn, a)}
    eff_b = {p.phrase_en.casefold(): p.phrase_ar for p in store.effective_phrasebook(conn, b)}
    assert eff_a == {"shrugged": "رفع كتفيه", "cleared his throat": "تنحنح"}
    assert eff_b == {"shrugged": "هزّ كتفيه", "cleared his throat": "تنحنح"}
    with pytest.raises(InvalidEntryError):  # unique per scope, case-insensitive
        store.add(conn, Phrase(None, "SHRUGGED", "x"))


def test_variants_are_cleaned():
    p = store.validate(
        Phrase(None, "shrugged", "هز كتفيه", variants=(" shrug", "shrug", "Shrugged", ""))
    )
    assert p.variants == ("shrug",)


def test_style_rules_order_and_replace(two_projects):
    conn, a, _ = two_projects
    store.add(conn, StyleRule(None, "عامة ١"))
    store.add(conn, StyleRule(None, "عامة ٢"))
    store.add(conn, StyleRule(a, "خاصة ١"))
    assert [r.rule_ar for r in store.effective_style_rules(conn, a)] == [
        "عامة ١",
        "عامة ٢",
        "خاصة ١",
    ]
    store.replace_style_rules(conn, None, ["جديدة", " ", "ثانية"])
    assert [(r.position, r.rule_ar) for r in store.list_entries(conn, "style", None)] == [
        (1, "جديدة"),
        (2, "ثانية"),
    ]


def test_summary_upsert_and_previous_chapter(two_projects):
    conn, a, _ = two_projects
    c1 = db.create_chapter(conn, a, "C1", segment_chapter("A."))
    c2 = db.create_chapter(conn, a, "C2", segment_chapter("B."))
    assert db.previous_chapter(conn, c2.id) == c1
    assert db.previous_chapter(conn, c1.id) is None
    store.save_summary(conn, Summary(c1.id, "ملخص أول", "m1"))
    store.save_summary(conn, Summary(c1.id, "ملخص ثانٍ", "m2"))
    s = store.get_summary(conn, c1.id)
    assert (s.summary_ar, s.generated_by_model) == ("ملخص ثانٍ", "m2")


def test_glossary_warning_roundtrip(two_projects):
    conn, a, _ = two_projects
    ch = db.create_chapter(conn, a, "C", segment_chapter("Sunny smiled."))
    (seg,) = db.list_segments(conn, ch.id)
    db.save_machine_text(conn, seg.id, "ابتسم.", glossary_warning=["Sunny"])
    assert db.get_segment(conn, seg.id).glossary_warning == ["Sunny"]
    db.save_machine_text(conn, seg.id, "ابتسم صني.")
    assert db.get_segment(conn, seg.id).glossary_warning is None
