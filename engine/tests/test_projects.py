"""Editing and deleting projects (migration 11): trash, undo, purge after 30 days."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from engine import db
from engine.api import create_app
from engine.config import Settings
from engine.search import fold_ar
from engine.translator.segmenter import segment_chapter


def novel(conn, title="Pride"):
    pid = db.create_project(conn, title, "Pride and Prejudice", "Jane Austen").id
    one = db.create_chapter(conn, pid, "One", segment_chapter("It is a truth.\n\nMr Bennet."))
    two = db.create_chapter(conn, pid, "Two", segment_chapter("Elizabeth walked."))
    old = db.create_chapter(conn, pid, "Old", segment_chapter("Deleted before."))
    seg = db.list_segments(conn, one.id)[0]
    db.save_machine_text(conn, seg.id, "إنها حقيقة.", model="m")
    db.save_final_text(conn, seg.id, "إنها لحقيقة.", "approved")
    db.delete_chapter(conn, old.id)  # already in the trash before the project
    return pid, one.id, two.id, old.id


@pytest.fixture
def api(tmp_path):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        ids = novel(conn)
        other = db.create_project(conn, "Other").id
    with TestClient(create_app(Settings(db_path=path))) as client:
        yield client, ids, other, path


def titles(client):
    return [p["title"] for p in client.get("/projects").json()]


def test_edit_title_original_title_and_author(api):
    client, (pid, *_), _, _ = api
    resp = client.patch(
        f"/projects/{pid}", json={"title": "  كبرياء وتحامل ", "author": "J. Austen"}
    )
    assert resp.status_code == 200
    project = resp.json()
    assert (project["title"], project["original_title"], project["author"]) == (
        "كبرياء وتحامل",
        "Pride and Prejudice",  # not sent: unchanged
        "J. Austen",
    )
    assert client.patch(f"/projects/{pid}", json={"title": ""}).status_code == 422
    assert client.patch(f"/projects/{pid}", json={"title": "   "}).status_code == 422
    assert client.patch("/projects/999", json={"title": "x"}).status_code == 404


def test_delete_hides_the_project_and_its_chapters_everywhere(api):
    client, (pid, one, _two, _old), other, _ = api
    assert client.get("/continue").json() is not None
    assert client.delete(f"/projects/{pid}").status_code == 204
    assert titles(client) == ["Other"]
    assert client.get(f"/projects/{pid}/progress").status_code == 404
    assert client.get(f"/projects/{pid}/chapters").status_code == 404
    assert client.get(f"/projects/{pid}/search", params={"q": "truth"}).status_code == 404
    assert client.get(f"/projects/{pid}/memory/glossary").status_code == 404
    assert client.get(f"/chapters/{one}").status_code == 404
    assert client.get("/continue").json() is None  # its last edit no longer counts
    assert client.post(f"/chapters/{one}/restore").status_code == 404  # not into a hidden project
    assert client.delete(f"/projects/{pid}").status_code == 404
    (trashed,) = client.get("/projects/trash").json()
    assert (trashed["id"], trashed["title"], trashed["chapters"], trashed["days_left"]) == (
        pid,
        "Pride",
        2,  # the chapter already in the trash isn't counted
        30,
    )
    assert client.get(f"/projects/{other}/progress").status_code == 200


def test_restore_brings_back_only_the_chapters_deleted_with_it(api):
    client, (pid, one, two, old), _, path = api
    client.delete(f"/projects/{pid}")
    resp = client.post(f"/projects/{pid}/restore")
    assert resp.status_code == 200 and resp.json()["title"] == "Pride"
    assert titles(client) == ["Pride", "Other"]
    assert [c["id"] for c in client.get(f"/projects/{pid}/chapters").json()] == [one, two]
    assert [t["id"] for t in client.get(f"/projects/{pid}/trash").json()] == [old]
    assert client.get("/projects/trash").json() == []
    assert client.post(f"/projects/{pid}/restore").status_code == 404
    with db.connect(path) as conn:  # nothing was lost: segments and revisions are there
        assert db.list_segments(conn, one)[0].final_text == "إنها لحقيقة."
        assert conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] >= 2


def test_purge_after_30_days(tmp_path):
    conn = db.connect(tmp_path / "lib.db")
    pid, one, *_ = novel(conn)
    db.delete_project(conn, pid)
    with conn:
        conn.execute("UPDATE projects SET deleted_at = datetime('now', '-31 days')")
        conn.execute(
            "UPDATE chapters SET deleted_at = (SELECT deleted_at FROM projects) WHERE id = ?",
            (one,),
        )
    db.purge_trash(conn)
    assert db.list_deleted_projects(conn) == []
    with pytest.raises(KeyError):
        db.restore_project(conn, pid)
    # learning data stays
    assert conn.execute("SELECT COUNT(*) FROM segments WHERE chapter_id = ?", (one,)).fetchone()[0]
    conn.close()


def test_migration_keeps_existing_projects_visible(tmp_path):
    path = tmp_path / "v10.db"
    raw = sqlite3.connect(path)
    raw.create_function("lt_fold_ar", 1, fold_ar)  # migration 10's triggers use it
    for i, sql in enumerate(db.MIGRATIONS[:10], start=1):
        raw.executescript(f"BEGIN;{sql};PRAGMA user_version = {i};COMMIT;")
    raw.execute("INSERT INTO projects (id, title) VALUES (1, 'P')")
    raw.commit()
    raw.close()
    conn = db.connect(path)
    assert [p.title for p in db.list_projects(conn)] == ["P"]
    assert list(tmp_path.glob("v10.db.bak-v10-*"))
    conn.close()
