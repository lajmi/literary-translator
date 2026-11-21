"""Phase 6: search across chapters (FTS5) with Arabic normalisation."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from engine import cli, db, search
from engine.api import create_app
from engine.config import Settings
from engine.search import fold_ar, marks_ar, marks_en, terms
from engine.translator.segmenter import segment_chapter


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def novel(conn, title="P"):
    pid = db.create_project(conn, title).id
    ch1 = db.create_chapter(
        conn,
        pid,
        "One",
        segment_chapter(
            "The old policeman walked in.\n\nSunny walks home.\n\n“Rain,” she said.\n\n***"
        ),
    )
    ch2 = db.create_chapter(conn, pid, "Two", segment_chapter("A policeman's hat.\n\nNo match."))
    a, b, c, _ = db.list_segments(conn, ch1.id)
    d, _ = db.list_segments(conn, ch2.id)
    db.save_machine_text(conn, a.id, "دخلَ والشُّرطيُّ العجوزُ إلى المدرسة.", model="m")
    db.save_machine_text(conn, b.id, "يمشي صني إلى بيته", model="m")
    db.save_final_text(conn, b.id, "عاد صنيٌّ إلى منزله.", "approved")  # final text wins
    db.save_machine_text(conn, c.id, "«مطر»، قالت.", model="m")
    db.save_machine_text(conn, d.id, "قبعة الشرطي.", model="m")
    return pid, ch1.id, ch2.id, (a.id, b.id, c.id, d.id)


def found(conn, pid, query, **kw):
    return [h.segment_id for h in search.search(conn, pid, query, **kw).hits]


# --- normalisation -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("الشُّرْطِيُّ", "الشرطي"),  # harakat
        ("أحمد إلى آمن ٱلله", "احمد الي امن الله"),  # alef forms, alef maqsura
        ("مؤمن قائد", "مومن قايد"),  # hamza on waw / yaa
        ("مدرسة", "مدرسه"),  # taa marbuta
        ("كـــتاب", "كتاب"),  # tatweel
        ("Sunny «قال»", "Sunny «قال»"),  # nothing else changes
    ],
)
def test_fold_ar(text, folded):
    assert fold_ar(text) == folded


def test_terms_and_language():
    assert terms('  "old  policeman" walked, «قال» ') == ["old policeman", "walked", "قال"]
    assert search.detect_lang("policeman") == "en"
    assert search.detect_lang("the شرطي") == "ar"


def test_marks_point_into_the_original_text():
    text = "دخلَ والشُّرطيُّ العجوزُ"
    ((start, end),) = marks_ar(text, ["الشرطي"])
    assert text[start:end] == "الشُّرطيُّ"  # diacritics after the last letter included
    assert marks_en("Sunny walked; SUNNY's walk", ["walk"]) == ((6, 12), (22, 26))
    assert marks_en("the old  policeman", ["old policeman"]) == ((4, 18),)


# --- English source ------------------------------------------------------------------------


def test_english_words_prefixes_phrases_and_order(conn):
    pid, _, _, (a, b, c, d) = novel(conn)
    assert found(conn, pid, "walk") == [a, b]  # prefix: walked, walks; reading order
    assert found(conn, pid, "POLICEMAN") == [a, d]  # case-insensitive, possessive
    assert found(conn, pid, "old policeman") == [a]  # every word must occur
    assert found(conn, pid, '"policeman walked"') == [a]
    assert found(conn, pid, '"walked policeman"') == []
    assert found(conn, pid, "rain") == [c]
    assert found(conn, pid, "...") == []


# --- Arabic translation ------------------------------------------------------------------


def test_arabic_ignores_diacritics_hamza_taa_marbuta_and_clitics(conn):
    pid, _, _, (a, b, c, d) = novel(conn)
    assert found(conn, pid, "الشرطي") == [a, d]  # «والشُّرطيُّ» and «الشرطي»
    assert found(conn, pid, "الشُّرْطِيّ") == [a, d]  # diacritics in the query too
    assert found(conn, pid, "المدرسه") == [a]  # ة / ه
    assert found(conn, pid, "الى") == [a, b]  # إلى
    assert found(conn, pid, "منزله") == [b]  # the final text is searched...
    assert found(conn, pid, "يمشي") == []  # ...not the replaced machine draft
    assert found(conn, pid, "«مطر»") == [c]  # punctuation around the word is ignored
    assert found(conn, pid, "صني منزله") == [b]
    assert found(conn, pid, "صني الشرطي") == []


def test_short_arabic_terms_use_a_scan(conn):
    pid, _, _, (a, b, *_rest) = novel(conn)
    assert found(conn, pid, "صن") == [b]  # 2 letters: below the trigram size
    assert found(conn, pid, "عج الشرطي") == [a]


def test_scope_deleted_and_other_projects(conn):
    pid, _, ch2, (a, _b, _c, d) = novel(conn)
    other, *_ = novel(conn, "Other")
    assert found(conn, pid, "policeman", chapter_id=ch2) == [d]
    db.delete_segment(conn, a)
    assert found(conn, pid, "policeman") == [d]
    db.restore_segment(conn, a)
    db.delete_chapter(conn, ch2)
    assert found(conn, pid, "policeman") == [a]
    assert len(found(conn, other, "policeman")) == 2  # never the other novel's hits


def test_index_follows_edits_and_hard_deletes(conn):
    pid, _, _, (a, *_rest) = novel(conn)
    db.save_final_text(conn, a, "دخل الضابط.", "edited")
    assert found(conn, pid, "الضابط") == [a] and a not in found(conn, pid, "الشرطي")
    with conn:
        conn.execute("DELETE FROM segments WHERE id = ?", (a,))
    assert conn.execute("SELECT COUNT(*) FROM search_ar WHERE rowid = ?", (a,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM search_en WHERE rowid = ?", (a,)).fetchone()[0] == 0


def test_hits_carry_chapter_number_and_marks(conn):
    pid, ch1, *_ = novel(conn)
    results = search.search(conn, pid, "policeman", limit=1)
    assert (results.total, len(results.hits)) == (2, 1)
    hit = results.hits[0]
    assert (hit.chapter_id, hit.chapter_number, hit.position) == (ch1, 1, 0)
    assert hit.source[slice(*hit.source_marks[0])] == "policeman"
    hit = search.search(conn, pid, "قبعه").hits[0]
    assert (hit.chapter_number, hit.translation[slice(*hit.translation_marks[0])]) == (2, "قبعة")


def test_migration_indexes_existing_segments(tmp_path):
    """A v9 database gets an index of its existing segments, after a backup."""
    path = tmp_path / "v9.db"
    raw = sqlite3.connect(path)
    for i, sql in enumerate(db.MIGRATIONS[:9], start=1):
        raw.executescript(f"BEGIN;{sql};PRAGMA user_version = {i};COMMIT;")
    raw.executescript(
        """
        INSERT INTO projects (id, title) VALUES (1, 'P');
        INSERT INTO chapters (id, project_id, position, title) VALUES (1, 1, 0, 'C');
        INSERT INTO segments (id, chapter_id, position, kind, source_text, machine_text, status)
            VALUES (5, 1, 0, 'narration', 'The policeman.', 'الشُّرطيّ.', 'machine_draft');
        """
    )
    raw.commit()
    raw.close()
    conn = db.connect(path)
    assert db.schema_version(conn) == len(db.MIGRATIONS)
    assert found(conn, 1, "policeman") == [5] and found(conn, 1, "الشرطي") == [5]
    assert list(tmp_path.glob("v9.db.bak-v9-*"))
    conn.close()


# --- API and CLI -----------------------------------------------------------------------------


def test_api_search(tmp_path):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid, ch1, _, (a, b, *_rest) = novel(conn)
    client = TestClient(create_app(Settings(db_path=path)))
    body = client.get(f"/projects/{pid}/search", params={"q": "صني"}).json()
    assert (body["lang"], body["total"]) == ("ar", 1)
    (hit,) = body["hits"]
    assert (hit["segment_id"], hit["chapter_id"], hit["chapter_number"]) == (b, ch1, 1)
    assert hit["translation_marks"] == [[4, 9]]  # «صنيٌّ» with its diacritics
    body = client.get(f"/projects/{pid}/search", params={"q": "walk", "chapter_id": ch1}).json()
    assert [h["segment_id"] for h in body["hits"]] == [a, b]
    assert client.get("/projects/99/search", params={"q": "x"}).status_code == 404


def test_cli_search(tmp_path, capsys):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid, *_ = novel(conn)
    assert cli.main(["--db", str(path), "search", "-p", str(pid), "الشرطي"]) == 0
    out = capsys.readouterr()
    assert "ch 2 §1" in out.out and "[الشرطي]" in out.out
    assert "2 match(es) in the Arabic translation" in out.err
