"""Chapter table, typed chapters, trash/restore/purge, inserting/deleting segments."""

import threading

import pytest
from conftest import FakeOllama
from fastapi.testclient import TestClient

from engine import cli, db
from engine.api import create_app, purge_trash
from engine.config import Settings
from engine.translator.segmenter import segments_from_sections


@pytest.fixture
def env(tmp_path):
    dbp = tmp_path / "c.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    conn.close()
    fake = FakeOllama()
    with TestClient(create_app(Settings(db_path=dbp), transport=fake.transport)) as c:
        yield c, fake, pid, dbp


def typed(c, pid, title, sections):
    r = c.post(f"/projects/{pid}/chapters", json={"title": title, "sections": sections})
    assert r.status_code == 201, r.text
    return r.json()


def sources(c, chapter_id):
    return [s["source_text"] for s in c.get(f"/chapters/{chapter_id}").json()["segments"]]


def positions(c, chapter_id):
    return [s["position"] for s in c.get(f"/chapters/{chapter_id}").json()["segments"]]


# --- typed chapters -------------------------------------------------------------------


def test_sections_rule():
    # several sections: one segment each (hard line breaks unwrapped), classified
    segs = segments_from_sections(["First line\nwrapped.", "  ", "“Hi,” she said.", "End."])
    assert [(s.index, s.text, s.kind) for s in segs] == [
        (0, "First line wrapped.", "narration"),
        (1, "“Hi,” she said.", "dialogue"),
        (2, "End.", "narration"),
    ]
    # exactly one section with blank-line paragraphs: the segmenter splits it
    pasted = segments_from_sections(["Chapter 3: Rain\nOne.\n\nTwo.\n\n“Three.”", ""])
    assert [(s.kind, s.text) for s in pasted] == [
        ("heading", "Chapter 3: Rain"),
        ("narration", "One."),
        ("narration", "Two."),
        ("dialogue", "“Three.”"),
    ]
    # one section without blank lines is a single segment
    assert [s.text for s in segments_from_sections(["Just one\nparagraph."])] == [
        "Just one paragraph."
    ]


def test_typed_chapter_endpoint(env):
    c, _, pid, _ = env
    ch = typed(c, pid, "الفصل 5", ["A.", "B."])
    assert ch["segment_count"] == 2
    row = c.get(f"/projects/{pid}/chapters").json()[0]
    assert (row["number"], row["title"], row["source_type"], row["total"]) == (
        1,
        "الفصل 5",
        "text",
        2,
    )
    assert row["counts"] == {"pending": 2} and row["pages"] == 0
    assert len(row["created_at"]) == 19 and row["updated_at"] >= row["created_at"]
    bad = c.post(f"/projects/{pid}/chapters", json={"title": "x", "sections": [" "]})
    assert bad.status_code == 422
    assert (
        c.post(f"/projects/{pid}/chapters", json={"title": "", "sections": ["a"]}).status_code
        == 422
    )
    assert (
        c.post("/projects/99/chapters", json={"title": "x", "sections": ["a"]}).status_code == 404
    )


# --- trash ------------------------------------------------------------------------------


def test_delete_restore_and_trash(env):
    c, _, pid, _ = env
    one = typed(c, pid, "C1", ["A.", "B."])
    two = typed(c, pid, "C2", ["C."])
    sid = c.get(f"/chapters/{one['id']}").json()["segments"][0]["id"]
    c.patch(f"/segments/{sid}", json={"final_text": "أ."})

    assert c.delete(f"/chapters/{one['id']}").status_code == 204
    assert [r["title"] for r in c.get(f"/projects/{pid}/chapters").json()] == ["C2"]
    assert c.get(f"/projects/{pid}/chapters").json()[0]["number"] == 1
    trash = c.get(f"/projects/{pid}/trash").json()
    assert [(t["id"], t["days_left"]) for t in trash] == [(one["id"], 30)]
    assert c.get(f"/chapters/{one['id']}").status_code == 404
    assert c.get("/continue").json() is None

    assert c.post(f"/chapters/{one['id']}/restore").status_code == 200
    assert [r["title"] for r in c.get(f"/projects/{pid}/chapters").json()] == ["C1", "C2"]
    assert c.get(f"/segments/{sid}/revisions").json()[-1]["after"] == "أ."  # history intact
    assert c.post(f"/chapters/{two['id']}/restore").status_code == 404  # not in the trash


def test_purge_after_30_days_keeps_history_removes_images(env, tmp_path):
    c, _, pid, dbp = env
    ch = typed(c, pid, "Old", ["A."])
    sid = c.get(f"/chapters/{ch['id']}").json()["segments"][0]["id"]
    c.patch(f"/segments/{sid}", json={"final_text": "أ."})
    images = dbp.parent / "images"
    images.mkdir()
    (images / "page.png").write_bytes(b"png")
    conn = db.connect(dbp)
    db.add_chapter_sources(conn, ch["id"], [db.ChapterSource(1, "scan.png", "page.png", "ocr")])
    c.delete(f"/chapters/{ch['id']}")
    assert purge_trash(Settings(db_path=dbp)) == 0  # deleted today: stays in the trash
    with conn:
        conn.execute(
            "UPDATE chapters SET deleted_at = datetime('now', '-31 days') WHERE id = ?", (ch["id"],)
        )
    assert purge_trash(Settings(db_path=dbp)) == 1
    assert c.get(f"/projects/{pid}/trash").json() == []
    assert c.post(f"/chapters/{ch['id']}/restore").status_code == 404
    assert not (images / "page.png").exists()
    assert [r.after for r in db.list_revisions(conn, sid)] == ["أ."]  # learning data kept
    assert (
        conn.execute("SELECT COUNT(*) FROM segments WHERE chapter_id = ?", (ch["id"],)).fetchone()[
            0
        ]
        == 1
    )
    conn.close()


def test_purge_runs_on_startup(tmp_path):
    dbp = tmp_path / "s.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    ch = db.create_chapter(conn, pid, "Old", segments_from_sections(["A."]))
    db.delete_chapter(conn, ch.id)
    with conn:
        conn.execute("UPDATE chapters SET deleted_at = datetime('now', '-40 days')")
    conn.close()
    with TestClient(create_app(Settings(db_path=dbp))) as c:
        assert c.get(f"/projects/{pid}/trash").json() == []


# --- inserting / deleting segments ----------------------------------------------------


def test_insert_top_after_and_with_translation(env):
    c, _, pid, _ = env
    ch = typed(c, pid, "C", ["A.", "C."])
    a, cc = c.get(f"/chapters/{ch['id']}").json()["segments"]
    r = c.post(
        f"/chapters/{ch['id']}/segments", json={"source_text": "B.", "after_segment_id": a["id"]}
    )
    assert r.status_code == 201 and r.json()["status"] == "pending"
    c.post(
        f"/chapters/{ch['id']}/segments",
        json={"source_text": "“Top,” he said.", "after_segment_id": None},
    )
    mine = c.post(
        f"/chapters/{ch['id']}/segments",
        json={"source_text": "D.", "after_segment_id": cc["id"], "final_text": "د."},
    ).json()
    assert sources(c, ch["id"]) == ["“Top,” he said.", "A.", "B.", "C.", "D."]
    assert positions(c, ch["id"]) == [0, 1, 2, 3, 4]
    assert (mine["status"], mine["final_text"]) == ("edited", "د.")
    assert [
        (r["source"], r["after"]) for r in c.get(f"/segments/{mine['id']}/revisions").json()
    ] == [("user", "د.")]
    assert c.get(f"/chapters/{ch['id']}").json()["segments"][0]["kind"] == "dialogue"
    bad = {"source_text": "x", "after_segment_id": 999}
    assert c.post(f"/chapters/{ch['id']}/segments", json=bad).status_code == 422
    assert c.post(f"/chapters/{ch['id']}/segments", json={"source_text": " "}).status_code == 422


def test_delete_renumbers_writes_revision_and_restores(env):
    c, fake, pid, _ = env
    ch = typed(c, pid, "C", ["A.", "B.", "C.", "D."])
    a, b, cc, d = c.get(f"/chapters/{ch['id']}").json()["segments"]
    c.patch(f"/segments/{b['id']}", json={"final_text": "ب."})

    assert c.delete(f"/segments/{b['id']}").status_code == 204
    assert sources(c, ch["id"]) == ["A.", "C.", "D."]
    assert positions(c, ch["id"]) == [0, 1, 2]
    revs = c.get(f"/projects/{pid}/chapters").json()  # (deleted segment not counted)
    assert revs[0]["total"] == 3
    assert c.get(f"/segments/{b['id']}/revisions").status_code == 404  # hidden
    conn = db.connect(env[3])
    last = db.list_revisions(conn, b["id"])[-1]
    assert (last.action, last.before, last.after, last.source_snapshot) == (
        "deleted",
        "ب.",
        None,
        "B.",
    )

    # undo puts it back in place
    r = c.post(f"/segments/{b['id']}/restore")
    assert r.status_code == 200 and r.json()["final_text"] == "ب."
    assert sources(c, ch["id"]) == ["A.", "B.", "C.", "D."]
    assert positions(c, ch["id"]) == [0, 1, 2, 3]
    assert db.list_revisions(conn, b["id"])[-1].action == "restored"
    assert c.post(f"/segments/{b['id']}/restore").status_code == 404

    # restoring into a chapter that got shorter puts it at the end
    c.delete(f"/segments/{d['id']}")
    for s in (a, b, cc):
        c.delete(f"/segments/{s['id']}")
    c.post(f"/segments/{d['id']}/restore")
    assert sources(c, ch["id"]) == ["D."]

    # hidden segments are never translated
    c.post(f"/segments/{a['id']}/restore")
    c.post(f"/chapters/{ch['id']}/translate", params={"extract": False, "summarize": False})
    sent = [p for req in fake.requests for p in req]
    assert "B." not in sent and "C." not in sent
    conn.close()


def test_concurrent_inserts_and_deletes_keep_positions_contiguous(tmp_path):
    dbp = tmp_path / "race.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    ch = db.create_chapter(conn, pid, "C", segments_from_sections([f"S{i}." for i in range(10)]))
    first = db.list_segments(conn, ch.id)[0].id
    conn.close()
    errors = []

    def worker(n: int) -> None:
        c = db.connect(dbp)
        try:
            for i in range(15):
                seg = db.insert_segment(c, ch.id, f"T{n}-{i}.", after_segment_id=first)
                if i % 3 == 0:
                    db.delete_segment(c, seg.id)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    conn = db.connect(dbp)
    segs = db.list_segments(conn, ch.id)
    assert [s.position for s in segs] == list(range(len(segs)))
    assert len(segs) == 10 + 4 * 10  # 15 inserted, 5 deleted per thread
    assert segs[0].source_text == "S0." and segs[-1].source_text == "S9."
    conn.close()


# --- CLI --------------------------------------------------------------------------------


def test_cli_chapters_and_trash(tmp_path, capsys):
    dbp = str(tmp_path / "cli.db")
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    ch = db.create_chapter(conn, pid, "C1", segments_from_sections(["A."]), "text")
    conn.close()
    run = lambda *a: cli.main(["--db", dbp, *a])  # noqa: E731
    assert run("chapters", "list", "-p", str(pid)) == 0
    assert "C1\ttext\t0/1 approved" in capsys.readouterr().out
    assert run("chapters", "delete", str(ch.id)) == 0
    assert run("trash", "list", "-p", str(pid)) == 0
    assert "C1" in capsys.readouterr().out
    assert run("chapters", "restore", str(ch.id)) == 0
    assert run("chapters", "restore", str(ch.id)) == 1
    assert run("trash", "purge") == 0
    assert "history kept" in capsys.readouterr().out
