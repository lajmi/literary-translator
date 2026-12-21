"""Applying a changed name/term form to a novel's existing translations."""

import pytest
from fastapi.testclient import TestClient

from engine import db
from engine.api import create_app
from engine.config import Settings
from engine.memory.rename import MODEL_LABEL, replace_form
from engine.translator.segmenter import segment_chapter


@pytest.mark.parametrize(
    ("text", "old", "new", "expected", "count"),
    [
        ("قال الشرطي العجوز.", "الشرطي العجوز", "الكهل", "قال الكهل.", 1),
        # clitics before the form are kept; the article is kept
        ("وبالشرطي العجوز", "الشرطي العجوز", "الكهل", "وبالكهل", 1),
        ("فالشرطي العجوز", "الشرطي العجوز", "الكهل", "فالكهل", 1),
        # ل + ال → لل, kept with the new article, or back to ل without one
        ("للشرطي العجوز", "الشرطي العجوز", "الكهل", "للكهل", 1),
        ("للشرطي العجوز", "الشرطي العجوز", "ساني", "لساني", 1),
        # diacritics and hamza forms in the text still match
        ("قال الشُّرْطِيُّ العَجُوزُ.", "الشرطي العجوز", "الكهل", "قال الكهل.", 1),
        # a form without the article also matches with it, and keeps it
        ("رأى الكابوس", "كابوس", "حلم", "رأى الحلم", 1),
        ("رأى كابوسا", "كابوس", "حلم", "رأى كابوسا", 0),  # whole words only
        # names, several occurrences, other words untouched
        ("نظر ساني إلى ساني.", "ساني", "صني", "نظر صني إلى صني.", 2),
        ("سانيات", "ساني", "صني", "سانيات", 0),
        ("وساني", "ساني", "صني", "وصني", 1),
        # spaces between words of a form may differ
        ("الشرطي  العجوز", "الشرطي العجوز", "الكهل", "الكهل", 1),
        ("", "ساني", "صني", "", 0),
    ],
)
def test_replace_form(text, old, new, expected, count):
    assert replace_form(text, old, new) == (expected, count)


@pytest.fixture
def api(tmp_path):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = db.create_project(conn, "Novel").id
        one = db.create_chapter(conn, pid, "One", segment_chapter("A.\n\nB.\n\nC."))
        two = db.create_chapter(conn, pid, "Two", segment_chapter("D."))
        gone = db.create_chapter(conn, pid, "Gone", segment_chapter("E."))
        other = db.create_project(conn, "Other").id
        far = db.create_chapter(conn, other, "Far", segment_chapter("F."))
        a, b, c = db.list_segments(conn, one.id)
        d = db.list_segments(conn, two.id)[0]
        e = db.list_segments(conn, gone.id)[0]
        f = db.list_segments(conn, far.id)[0]
        for seg in (a, b, c, d, e, f):
            db.save_machine_text(conn, seg.id, "قال ساني شيئًا.", model="m")
        db.save_final_text(conn, b.id, "قال ساني وحده.", "approved")
        db.save_machine_text(conn, c.id, "لا شيء هنا.", model="m")
        db.delete_chapter(conn, gone.id)
    with TestClient(create_app(Settings(db_path=path))) as client:
        yield client, pid, path, (a.id, b.id, c.id, d.id, e.id, f.id)


def texts(path, ids):
    with db.connect(path) as conn:
        return [
            conn.execute(
                "SELECT status, final_text, machine_text FROM segments WHERE id = ?", (i,)
            ).fetchone()
            for i in ids
        ]


def test_preview_counts_and_writes_nothing(api):
    client, pid, path, ids = api
    before = texts(path, ids)
    resp = client.post(f"/projects/{pid}/memory/rename/preview", json={"old": "ساني", "new": "صني"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["segments"], body["chapters"], body["human"], body["occurrences"]) == (
        3,
        2,
        1,
        3,
    )
    first = body["examples"][0]
    assert (first["before"], first["after"], first["chapter_title"]) == (
        "قال ساني شيئًا.",
        "قال صني شيئًا.",
        "One",
    )
    assert texts(path, ids) == before


def test_apply_rewrites_with_revisions_and_keeps_statuses(api):
    client, pid, path, (a, b, c, d, e, f) = api
    resp = client.post(f"/projects/{pid}/memory/rename", json={"old": "ساني", "new": "صني"})
    assert resp.json()["segments"] == 3
    rows = texts(path, (a, b, c, d, e, f))
    assert tuple(rows[0]) == ("machine_draft", None, "قال صني شيئًا.")
    assert tuple(rows[1]) == ("approved", "قال صني وحده.", "قال ساني شيئًا.")
    assert rows[2]["machine_text"] == "لا شيء هنا."
    assert rows[3]["machine_text"] == "قال صني شيئًا."
    assert rows[4]["machine_text"] == "قال ساني شيئًا."  # chapter in the trash
    assert rows[5]["machine_text"] == "قال ساني شيئًا."  # other project
    with db.connect(path) as conn:
        revs = conn.execute(
            "SELECT segment_id, before, after, source, model FROM revisions "
            "WHERE after LIKE '%صني%' ORDER BY segment_id"
        ).fetchall()
    assert [tuple(r) for r in revs] == [
        (a, "قال ساني شيئًا.", "قال صني شيئًا.", "model", MODEL_LABEL),
        (b, "قال ساني وحده.", "قال صني وحده.", "user", None),
        (d, "قال ساني شيئًا.", "قال صني شيئًا.", "model", MODEL_LABEL),
    ]
    # nothing left to change
    again = client.post(f"/projects/{pid}/memory/rename", json={"old": "ساني", "new": "صني"})
    assert again.json()["segments"] == 0


def test_paragraph_edited_meanwhile_is_left_alone(api):
    from engine.memory import rename

    _, pid, path, (a, b, *_) = api
    with db.connect(path) as conn:
        changes = rename.find_changes(conn, pid, "ساني", "صني")
        db.save_final_text(conn, b, "نص جديد عن ساني.", "edited")
        rename.apply_changes(conn, changes)
    rows = texts(path, (a, b))
    assert rows[0]["machine_text"] == "قال صني شيئًا."
    assert rows[1]["final_text"] == "نص جديد عن ساني."


def test_same_form_or_unknown_project(api):
    client, pid, _, _ = api
    same = client.post(
        f"/projects/{pid}/memory/rename/preview", json={"old": "ساني", "new": "سانِي"}
    )
    assert same.json()["segments"] == 0
    missing = client.post("/projects/999/memory/rename", json={"old": "ساني", "new": "صني"})
    assert missing.status_code == 404
