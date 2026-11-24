import sqlite3

import pytest

from engine import db
from engine.translator.segmenter import segment_chapter


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "sub" / "test.db")
    yield c
    c.close()


def test_migrations_set_version_and_are_idempotent(tmp_path):
    path = tmp_path / "x.db"
    c = db.connect(path)
    assert db.schema_version(c) == len(db.MIGRATIONS)
    c.close()
    c = db.connect(path)  # re-open: no error, no re-run
    assert db.schema_version(c) == len(db.MIGRATIONS)
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"projects", "chapters", "segments", "glossary", "characters", "revisions"} <= tables
    c.close()


def test_project_and_chapter_roundtrip(conn):
    p = db.create_project(conn, "Pride and Prejudice")
    assert db.get_project(conn, p.id).title == "Pride and Prejudice"
    assert db.list_projects(conn) == [p]

    ch1 = db.create_chapter(conn, p.id, "Chapter 1", segment_chapter("A.\n\n“B,” he said."))
    ch2 = db.create_chapter(conn, p.id, "Chapter 2", segment_chapter("C."))
    assert (ch1.position, ch2.position) == (0, 1)
    assert db.list_chapters(conn, p.id) == [ch1, ch2]

    segs = db.list_segments(conn, ch1.id)
    assert [s.source_text for s in segs] == ["A.", "“B,” he said."]
    assert [s.kind for s in segs] == ["narration", "dialogue"]
    assert all(s.status == "pending" for s in segs)


def test_unicode_roundtrip(conn):
    p = db.create_project(conn, "كبرياء وتحامل")
    assert db.get_project(conn, p.id).title == "كبرياء وتحامل"


def test_machine_text_sets_draft_but_keeps_human_status(conn):
    p = db.create_project(conn, "P")
    ch = db.create_chapter(conn, p.id, "C", segment_chapter("A.\n\nB."))
    a, b = db.list_segments(conn, ch.id)

    db.save_machine_text(conn, a.id, "أ.")
    assert db.get_segment(conn, a.id).status == "machine_draft"
    assert db.list_segments(conn, ch.id, status="pending") == [db.get_segment(conn, b.id)]

    db.save_final_text(conn, a.id, "أ!", status="approved")
    db.save_machine_text(conn, a.id, "أ؟")
    seg = db.get_segment(conn, a.id)
    assert seg.status == "approved"
    assert seg.final_text == "أ!"
    assert seg.machine_text == "أ؟"


def test_final_text_records_revisions(conn):
    p = db.create_project(conn, "P")
    ch = db.create_chapter(conn, p.id, "C", segment_chapter("A."))
    (seg,) = db.list_segments(conn, ch.id)
    db.save_machine_text(conn, seg.id, "draft")
    db.save_final_text(conn, seg.id, "edit1")
    db.save_final_text(conn, seg.id, "edit2")
    revs = db.list_revisions(conn, seg.id)
    assert [(r.before, r.after, r.source) for r in revs] == [
        (None, "draft", "model"),
        ("draft", "edit1", "user"),
        ("edit1", "edit2", "user"),
    ]
    assert db.get_segment(conn, seg.id).status == "edited"
    db.save_final_text(conn, seg.id, "edit2", status="approved")  # same text: no revision
    assert len(db.list_revisions(conn, seg.id)) == 3
    assert db.get_segment(conn, seg.id).status == "approved"


def test_invalid_status_and_missing_segment(conn):
    with pytest.raises(ValueError):
        db.save_final_text(conn, 1, "x", status="done")  # type: ignore[arg-type]
    with pytest.raises(KeyError):
        db.save_final_text(conn, 999, "x")


def test_foreign_keys_enforced_and_cascade(conn):
    with pytest.raises(sqlite3.IntegrityError):
        db.create_chapter(conn, 12345, "orphan", segment_chapter("A."))
    p = db.create_project(conn, "P")
    db.create_chapter(conn, p.id, "C", segment_chapter("A."))
    with conn:
        conn.execute("DELETE FROM projects WHERE id = ?", (p.id,))
    assert conn.execute("SELECT COUNT(*) FROM segments").fetchone()[0] == 0


def test_migration_v1_to_v2_keeps_segments_and_revisions(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.executescript(db.MIGRATIONS[0] + "\nPRAGMA user_version = 1;")
    raw.executescript(
        """
        INSERT INTO projects (id, title) VALUES (1, 'P');
        INSERT INTO chapters (id, project_id, position, title) VALUES (1, 1, 0, 'C');
        INSERT INTO segments (id, chapter_id, position, kind, source_text, machine_text, status)
            VALUES (7, 1, 0, 'narration', 'A.', 'أ.', 'machine_draft');
        INSERT INTO revisions (segment_id, before, after) VALUES (7, 'أ.', 'أ!');
        """
    )
    raw.commit()
    raw.close()

    conn = db.connect(path)
    assert db.schema_version(conn) == len(db.MIGRATIONS)
    seg = db.get_segment(conn, 7)
    assert (seg.source_text, seg.machine_text, seg.status, seg.error) == (
        "A.",
        "أ.",
        "machine_draft",
        None,
    )
    assert [(r.before, r.after) for r in db.list_revisions(conn, 7)] == [("أ.", "أ!")]
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    # FK + cascade still wired to the rebuilt table.
    with conn:
        conn.execute("DELETE FROM chapters WHERE id = 1")
    assert conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 0
    conn.close()


def test_mark_failed_and_recover(conn):
    p = db.create_project(conn, "P")
    ch = db.create_chapter(conn, p.id, "C", segment_chapter("A.\n\nB."))
    a, b = db.list_segments(conn, ch.id)

    db.mark_failed(conn, a.id, "boom")
    seg = db.get_segment(conn, a.id)
    assert (seg.status, seg.error) == ("failed", "boom")
    assert [s.id for s in db.list_segments(conn, ch.id, status=("pending", "failed"))] == [
        a.id,
        b.id,
    ]

    db.save_machine_text(conn, a.id, "أ")
    seg = db.get_segment(conn, a.id)
    assert (seg.status, seg.error) == ("machine_draft", None)

    # A failed re-translation never downgrades an existing draft.
    db.mark_failed(conn, a.id, "boom again")
    seg = db.get_segment(conn, a.id)
    assert (seg.status, seg.machine_text, seg.error) == ("machine_draft", "أ", "boom again")


def test_a_refused_library_is_not_left_open(tmp_path, monkeypatch):
    """Windows keeps an open file locked, so restoring couldn't clean up after it."""
    path = tmp_path / "newer.db"
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 999")
    raw.close()
    opened = []

    class Tracked(sqlite3.Connection):
        closed = False

        def close(self):
            self.closed = True
            super().close()

    def connect(p):
        opened.append(sqlite3.Connection.__new__(Tracked))
        opened[-1].__init__(p)
        return opened[-1]

    monkeypatch.setattr(db.sqlite3, "connect", connect)
    with pytest.raises(db.DatabaseTooNewError):
        db.connect(path)
    assert [c.closed for c in opened] == [True]
